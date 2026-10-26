"""akshare adapter: CSI 300 membership/weights, all-A-share code table, daily qfq prices.

akshare is only imported inside the fetch functions (it pulls pandas and is slow); tests monkeypatch the fetch
functions and feed the recorded `tests/fixtures/eastmoney/*.json` records to the parse_* helpers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from consensus.core.log import logger
from consensus.ingest.service import normalize_name


@dataclass(frozen=True)
class Csi300Member:
    code: str
    name: str
    weight: Decimal


@dataclass(frozen=True)
class PricePoint:
    code: str
    kind: str
    trade_date: date
    close: Decimal


def _records(data: Any) -> list[dict[str, Any]]:
    """Accept a pandas DataFrame (akshare) or an already-normalized list of records."""
    if data is None:
        return []
    if hasattr(data, "to_dict"):
        return list(data.to_dict("records"))
    return [row for row in data if isinstance(row, dict)]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    if text is None:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _decimal(value: Any) -> Decimal | None:
    text = _text(value)
    if text is None:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def parse_code_name(records: Any) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for row in _records(records):
        code = _text(row.get("code"))
        name = _text(row.get("name"))
        if not code or not name or not code.isdigit() or len(code) != 6:
            continue
        out.append((code, normalize_name(name)))
    return out


def parse_csi300(records: Any) -> list[Csi300Member]:
    out: list[Csi300Member] = []
    for row in _records(records):
        code = _text(row.get("成分券代码"))
        name = _text(row.get("成分券名称"))
        weight = _decimal(row.get("权重"))
        if not code or not code.isdigit() or len(code) != 6 or weight is None:
            continue
        out.append(Csi300Member(code=code, name=normalize_name(name or ""), weight=weight))
    return out


def parse_hist(records: Any, *, code: str, kind: str) -> list[PricePoint]:
    out: list[PricePoint] = []
    for row in _records(records):
        trade_date = _date(row.get("日期"))
        close = _decimal(row.get("收盘"))
        row_code = _text(row.get("股票代码")) or code
        if trade_date is None or close is None or close <= 0 or len(row_code) != 6:
            continue
        out.append(PricePoint(code=row_code, kind=kind, trade_date=trade_date, close=close))
    return out


def fetch_a_code_name() -> list[tuple[str, str]]:
    import akshare as ak

    return parse_code_name(ak.stock_info_a_code_name())


def fetch_csi300_members() -> list[Csi300Member]:
    import akshare as ak

    return parse_csi300(ak.index_stock_cons_weight_csindex(symbol="000300"))


def fetch_csi300_weights() -> dict[str, Decimal]:
    return {m.code: m.weight for m in fetch_csi300_members()}


def fetch_stock_hist(code: str, start: date, end: date) -> list[PricePoint]:
    import akshare as ak

    frame = ak.stock_zh_a_hist(
        symbol=code,
        period="daily",
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
        adjust="qfq",
    )
    points = parse_hist(frame, code=code, kind="stock")
    if not points:
        logger.debug("akshare: no stock history for {}", code)
    return points


def fetch_index_hist(code: str, start: date, end: date) -> list[PricePoint]:
    import akshare as ak

    frame = ak.index_zh_a_hist(
        symbol=code,
        period="daily",
        start_date=start.strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
    )
    points = parse_hist(frame, code=code, kind="index")
    if not points:
        logger.debug("akshare: no index history for {}", code)
    return points
