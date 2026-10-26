"""ingest business logic (pure functions first): spec §4.3a Eastmoney field mapping."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from consensus.core.ratings import normalize_rating
from consensus.ingest.eastmoney import EmReport

STOCK_CODE_RE = re.compile(r"[0-9]{6}")
_COMPANY_SUFFIXES = ("股份有限公司", "有限公司", "集团", "控股", "股份")


@dataclass(frozen=True)
class MappedAuthor:
    em_author_id: str
    name: str


@dataclass(frozen=True)
class MappedForecast:
    metric: str
    fiscal_year: int
    value: Decimal
    source: str = "eastmoney"
    method: str = "eastmoney"


@dataclass(frozen=True)
class MappedReport:
    """One Eastmoney list row mapped to the columns of reports/forecasts/report_analysts."""

    report_id: str
    stock_code: str
    stock_name: str
    exchange: str
    broker_name: str
    title: str
    report_date: date
    industry: str | None
    page_count: int | None
    em_rating_raw: str | None
    em_rating_norm: int | None
    broker_rating_raw: str | None
    target_price: Decimal | None
    target_price_source: str | None
    pdf_url: str
    authors: tuple[MappedAuthor, ...]
    forecasts: tuple[MappedForecast, ...]


def exchange_for(code: str) -> str:
    """data-model stocks.exchange: 6/9 -> SH, 0/3 -> SZ, 4/8 -> BJ."""
    if not STOCK_CODE_RE.fullmatch(code):
        raise ValueError(f"invalid stock code {code!r}")
    if code[0] in "69":
        return "SH"
    if code[0] in "48":
        return "BJ"
    return "SZ"


def normalize_name(name: str) -> str:
    """NFKC + remove all whitespace (aliases are stored normalised, data-model stock_aliases)."""
    return "".join(unicodedata.normalize("NFKC", name).split())


def strip_company_suffix(name: str) -> str:
    """Remove trailing 股份有限公司/有限公司/集团/控股/股份 repeatedly; empty when nothing is left."""
    out = name
    changed = True
    while changed:
        changed = False
        for suffix in _COMPANY_SUFFIXES:
            if out.endswith(suffix) and len(out) > len(suffix):
                out = out[: -len(suffix)]
                changed = True
                break
    return out


def alias_rows(name: str) -> list[tuple[str, str]]:
    """(source, alias) pairs for one stock: short_name always, stripped when different."""
    short = normalize_name(name)
    if not short:
        return []
    rows = [("short_name", short)]
    stripped = strip_company_suffix(short)
    if stripped and stripped != short:
        rows.append(("stripped", stripped))
    return rows


def clean_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def map_report(report: EmReport) -> MappedReport:
    """Map one normalized Eastmoney row to DB-ready values (spec §4.3a)."""
    rating_raw = clean_text(report.em_rating_raw)
    target = report.target_price if report.target_price is not None and report.target_price > 0 else None
    return MappedReport(
        report_id=report.report_id,
        stock_code=report.stock_code,
        stock_name=normalize_name(report.stock_name),
        exchange=exchange_for(report.stock_code),
        broker_name=report.broker_name.strip(),
        title=report.title.strip(),
        report_date=report.report_date,
        industry=clean_text(report.industry),
        page_count=report.page_count,
        em_rating_raw=rating_raw,
        em_rating_norm=normalize_rating(rating_raw),
        broker_rating_raw=clean_text(report.broker_rating_raw),
        target_price=target,
        target_price_source="eastmoney" if target is not None else None,
        pdf_url=report.pdf_url,
        authors=tuple(MappedAuthor(em_author_id=a.em_author_id, name=a.name) for a in report.authors),
        forecasts=tuple(
            MappedForecast(metric="eps", fiscal_year=f.fiscal_year, value=f.value) for f in report.forecasts
        ),
    )
