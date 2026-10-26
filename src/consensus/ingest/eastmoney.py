"""Eastmoney research-report list adapter (reportapi.eastmoney.com/report/list).

Only this module talks to the Eastmoney JSON list. Tests replace `fetch_reports` (or use respx) and never hit the
network. Rate limiting is shared between worker processes through Redis key `ingest:last_em`; retries use tenacity
with the backoff base from settings (`CC_RETRY_BASE_S`, 0 in tests).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt

from consensus.core.cache import get_redis
from consensus.core.config import get_settings
from consensus.core.log import logger

LIST_URL = "https://reportapi.eastmoney.com/report/list"
PDF_URL_TEMPLATE = "https://pdf.dfcfw.com/pdf/H3_{}_1.pdf"
REPORT_ID_RE = re.compile(r"[A-Z]{2}[0-9]{8,30}")
STOCK_CODE_RE = re.compile(r"[0-9]{6}")
PAGE_SIZE = 100
LAST_REQUEST_KEY = "ingest:last_em"

# spec §4.3a: predictLastYearEps / ThisYear / NextYear / NextTwoYear -> currentYear -1/+0/+1/+2
_EPS_FIELDS = (
    ("predictLastYearEps", -1),
    ("predictThisYearEps", 0),
    ("predictNextYearEps", 1),
    ("predictNextTwoYearEps", 2),
)

_local_last_request = 0.0


class EastmoneyError(RuntimeError):
    """Malformed upstream payload."""


@dataclass(frozen=True)
class EmAuthor:
    em_author_id: str
    name: str


@dataclass(frozen=True)
class EmForecast:
    fiscal_year: int
    value: Decimal


@dataclass(frozen=True)
class EmReport:
    """One normalized row of the Eastmoney list (no DB knowledge)."""

    report_id: str
    stock_code: str
    stock_name: str
    broker_name: str
    title: str
    report_date: date
    industry: str | None
    page_count: int | None
    em_rating_raw: str | None
    broker_rating_raw: str | None
    target_price: Decimal | None
    pdf_url: str
    authors: tuple[EmAuthor, ...]
    forecasts: tuple[EmForecast, ...]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal(value: Any) -> Decimal | None:
    text = _text(value)
    if text is None:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        logger.warning("eastmoney: cannot parse decimal {!r}", value)
        return None
    return number if number.is_finite() else None


def _positive_decimal(value: Any) -> Decimal | None:
    """indvAimPriceT: empty string or 0 means no target price (spec §4.3a)."""
    number = _decimal(value)
    if number is None or number <= 0:
        return None
    return number


def _int(value: Any) -> int | None:
    text = _text(value)
    if text is None:
        return None
    try:
        number = int(float(text))
    except ValueError:
        return None
    return number if number > 0 else None


def _date(value: Any) -> date | None:
    text = _text(value)
    if text is None:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _authors(value: Any) -> tuple[EmAuthor, ...]:
    """`author` is ["11000254035.陈伟奇", ...] -> (id, name) in signature order."""
    if not isinstance(value, list):
        return ()
    out: list[EmAuthor] = []
    seen: set[str] = set()
    for item in value:
        text = _text(item)
        if not text or "." not in text:
            continue
        em_id, _, name = text.partition(".")
        em_id = em_id.strip()
        name = name.strip()
        if not em_id or not name or not em_id.isdigit() or em_id in seen:
            continue
        seen.add(em_id)
        out.append(EmAuthor(em_author_id=em_id, name=name))
    return tuple(out)


def parse_row(row: dict[str, Any], current_year: int) -> EmReport | None:
    """Normalize one `data[]` row. Invalid identity (infoCode / stockCode) -> None (logged, skipped)."""
    code = _text(row.get("stockCode")) or ""
    if not STOCK_CODE_RE.fullmatch(code):
        logger.warning("eastmoney: skip row with invalid stockCode {!r}", row.get("stockCode"))
        return None
    info_code = _text(row.get("infoCode")) or ""
    if not REPORT_ID_RE.fullmatch(info_code):
        logger.warning("eastmoney: skip row with invalid infoCode {!r}", row.get("infoCode"))
        return None
    report_date = _date(row.get("publishDate"))
    if report_date is None:
        logger.warning("eastmoney: skip {} without a valid publishDate", info_code)
        return None

    forecasts: list[EmForecast] = []
    if current_year > 0:
        for field, offset in _EPS_FIELDS:
            value = _decimal(row.get(field))
            if value is None:
                continue
            forecasts.append(EmForecast(fiscal_year=current_year + offset, value=value))

    return EmReport(
        report_id=info_code,
        stock_code=code,
        stock_name=_text(row.get("stockName")) or "",
        broker_name=(_text(row.get("orgSName")) or _text(row.get("orgName")) or "").strip(),
        title=_text(row.get("title")) or "",
        report_date=report_date,
        industry=_text(row.get("indvInduName")),
        page_count=_int(row.get("attachPages")),
        em_rating_raw=_text(row.get("emRatingName")),
        broker_rating_raw=_text(row.get("sRatingName")),
        target_price=_positive_decimal(row.get("indvAimPriceT")),
        pdf_url=PDF_URL_TEMPLATE.format(info_code),
        authors=_authors(row.get("author")),
        forecasts=tuple(forecasts),
    )


def parse_payload(payload: dict[str, Any]) -> tuple[int, list[EmReport]]:
    """Parse one page -> (currentYear, reports)."""
    current_year = _int(payload.get("currentYear")) or 0
    rows = payload.get("data") or []
    if not isinstance(rows, list):
        raise EastmoneyError("eastmoney: response 'data' is not a list")
    reports = [r for r in (parse_row(row, current_year) for row in rows if isinstance(row, dict)) if r]
    return current_year, reports


def _rate_limit() -> None:
    """At most one list request per settings.eastmoney_min_interval_s, shared across processes via Redis."""
    global _local_last_request
    interval = get_settings().eastmoney_min_interval_s
    if interval <= 0:
        return
    now = time.time()
    last: float | None = None
    try:
        raw = get_redis().get(LAST_REQUEST_KEY)
        if raw:
            last = float(raw)
    except Exception as exc:  # Redis is an optimisation here; never fail ingest because of it
        logger.debug("eastmoney: rate limit Redis unavailable: {}", exc)
    if last is None:
        last = _local_last_request
    wait = interval - (now - last) if last else 0.0
    if wait > 0:
        time.sleep(wait)
    now = time.time()
    _local_last_request = now
    try:
        get_redis().set(LAST_REQUEST_KEY, f"{now}")
    except Exception as exc:
        logger.debug("eastmoney: cannot persist rate limit timestamp: {}", exc)


def _backoff(retry_state: Any) -> float:
    base = get_settings().retry_base_s
    return float(min(32.0, base * (2 ** (retry_state.attempt_number - 1))))


@retry(
    retry=retry_if_exception_type((httpx.HTTPError, EastmoneyError, ValueError)),
    wait=_backoff,
    stop=stop_after_attempt(5),
    reraise=True,
)
def _get_json(params: dict[str, Any]) -> dict[str, Any]:
    _rate_limit()
    response = httpx.get(
        LIST_URL,
        params=params,
        timeout=20.0,
        headers={"User-Agent": "Mozilla/5.0 (compatible; consensus-ingest)"},
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise EastmoneyError("eastmoney: unexpected response type")
    return payload


def _params(stock_code: str, start: date, end: date, page_no: int) -> dict[str, Any]:
    return {
        "sortColumns": "publishDate",
        "sortTypes": "-1",
        "pageSize": str(PAGE_SIZE),
        "pageNo": str(page_no),
        "reportName": "RPTA_WEB_RESEARCHREPORT",
        "columns": "ALL",
        "source": "WEB",
        "client": "WEB",
        "code": stock_code,
        "industryCode": "*",
        "industry": "*",
        "rating": "*",
        "ratingChange": "*",
        "beginTime": start.isoformat(),
        "endTime": end.isoformat(),
    }


def fetch_reports(stock_code: str, start: date, end: date) -> list[EmReport]:
    """All reports for one stock in [start, end] (pages until TotalPage; per page retried 5 times)."""
    if not STOCK_CODE_RE.fullmatch(stock_code):
        raise ValueError(f"invalid stock code {stock_code!r}")
    first = _get_json(_params(stock_code, start, end, 1))
    _, reports = parse_payload(first)
    total_pages = _int(first.get("TotalPage")) or 1
    for page_no in range(2, total_pages + 1):
        payload = _get_json(_params(stock_code, start, end, page_no))
        _, page_reports = parse_payload(payload)
        reports.extend(page_reports)
    return reports
