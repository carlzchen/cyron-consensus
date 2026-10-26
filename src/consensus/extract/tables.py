"""Forecast-table extraction from parsed research reports (module README §1).

Pure functions only: no database access, no LLM calls, no global state.  The
input is the MinerU/Docling :class:`~consensus.core.types.ParsedDocument`
stored in Mongo ``parsed_docs``.

Public API (T07 calls exactly this)::

    parse_forecast_tables(doc: ParsedDocument, report_date: date) -> TableResult

``TableResult`` is a dataclass with:

* ``forecasts: list[TableForecast]`` — one row per (metric, fiscal year);
* ``issues: list[tuple[field, issue, detail]]`` — the ``issue`` values are the
  ``extraction_issues.issue`` codes (``table_not_found`` / ``unit_unknown``);
* ``table_found: bool`` — ``False`` means the LLM fallback has to run.

``TableForecast`` is a dataclass with:

* ``metric`` — ``"revenue"`` / ``"net_profit"`` / ``"eps"``;
* ``fiscal_year`` — e.g. ``2028`` (``26E`` becomes ``2026``);
* ``value`` — :class:`decimal.Decimal`, in 亿元 for ``revenue`` / ``net_profit``
  and 元/股 for ``eps``;
* ``page`` — PDF page (1-based) of the parsed table block;
* ``unit_raw`` — the unit token found in the document (``"百万元"`` /
  ``"万元"`` / ``"亿元"`` / ``"元"``) or ``None`` when no unit is stated.

Units: an explicit 百万元 / 万元 / 亿元 / 元 is converted to 亿元 exactly
(``元`` → ×1e-8).  Only a *missing* unit falls back to 百万元 and records a
``unit_unknown`` issue.  EPS is always 元/股.

Table selection follows README §1 priorities: (1) caption / first cell / title
mentions 盈利预测 / 主要财务指标 / 财务摘要 / 关键财务, (2) mentions 利润表,
(3) any other table with forecast year columns.  The highest priority level
that yields at least one metric wins; the three metrics may come from different
tables of the same level (the first table providing a metric wins).

The parser reads the caption and the footnote from ``Block.text``: MinerU puts
caption + footnote + cell text in that field (see ``tests/fixtures/parsed``),
so a unit declared only in ``table_footnote`` (e.g. ``单位：百万元``) is found.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup

from consensus.core.types import Block, ParsedDocument

REVENUE = "revenue"
NET_PROFIT = "net_profit"
EPS = "eps"

_METRIC_ORDER = (REVENUE, NET_PROFIT, EPS)

_PRIMARY_KEYWORDS = ("盈利预测", "主要财务指标", "财务摘要", "关键财务")
_SECONDARY_KEYWORDS = ("利润表",)

# Row labels (matched after whitespace removal).  Order matters only for rows
# that could match more than one pattern; the current patterns are disjoint.
_METRIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (REVENUE, re.compile(r"营业收入|营业总收入|主营业务收入|营收")),
    (NET_PROFIT, re.compile(r"归母净利润|归属于母公司.*净利润|归属母公司净利润|归母净利")),
    (EPS, re.compile(r"EPS|每股收益|摊薄每股收益|每股收益\(元\)", re.IGNORECASE)),
)

# Growth / margin rows must never be read as the metric itself (营收增速 / 收入增速 …).
_EXCLUDE_TOKENS = ("增长率", "增速", "同比", "%", "+/-")

_YEAR_FULL = re.compile(r"^(20\d{2})([AE])?$")
_YEAR_SHORT = re.compile(r"^(\d{2})([AE])$")

# Order is significant: "百万元" contains "万元", "亿元" contains "元".
_UNIT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("百万元", re.compile(r"百万元|百万")),
    ("万元", re.compile(r"万元")),
    ("亿元", re.compile(r"亿元|亿")),
    ("元", re.compile(r"元")),
)
_DECLARED_UNIT = re.compile(r"单位\s*[:：]?\s*(百万元|万元|亿元|元)")
# Factors that turn a printed value into 亿元.  An explicit 元 is a real scale
# (1 亿元 = 1e8 元); only a *missing* unit falls back to 百万元.
_TO_YI = {
    "百万元": Decimal("0.01"),
    "万元": Decimal("0.0001"),
    "亿元": Decimal("1"),
    "元": Decimal("1e-8"),
}
_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class TableForecast:
    """One forecast cell, already converted to 亿元 (revenue/net_profit) or 元 (eps)."""

    metric: str
    fiscal_year: int
    value: Decimal
    page: int
    unit_raw: str | None = None


@dataclass
class TableResult:
    """Outcome of :func:`parse_forecast_tables`."""

    forecasts: list[TableForecast] = field(default_factory=list)
    issues: list[tuple[str, str, str]] = field(default_factory=list)
    table_found: bool = False


@dataclass
class _MetricRows:
    forecasts: list[TableForecast]
    issues: list[tuple[str, str, str]]


def parse_forecast_tables(doc: ParsedDocument, report_date: date) -> TableResult:
    """Extract revenue / net profit / EPS forecasts from the tables of ``doc``.

    ``report_date`` decides whether a year column without an ``A``/``E`` marker
    is a forecast (``year > report_date.year - 1``).
    """
    candidates: list[tuple[int, Block, list[list[str]], str]] = []
    for index, block in enumerate(doc.blocks):
        if block.type != "table" or not block.html:
            continue
        grid = _table_grid(block.html)
        if not grid:
            continue
        first_cell = _first_cell(grid[0])
        previous = doc.blocks[index - 1] if index else None
        title = _clean_text(previous.text) if previous is not None and previous.type == "title" else ""
        context = _clean_text(" ".join(part for part in (block.text, first_cell, title) if part))
        candidates.append((_priority(context), block, grid, context))

    for priority in (1, 2, 3):
        adopted: dict[str, _MetricRows] = {}
        for candidate_priority, block, grid, context in candidates:
            if candidate_priority != priority:
                continue
            for metric, rows in _parse_table(block, grid, context, report_date).items():
                if metric not in adopted:
                    adopted[metric] = rows
        if adopted:
            present = [metric for metric in _METRIC_ORDER if metric in adopted]
            return TableResult(
                forecasts=[f for metric in present for f in adopted[metric].forecasts],
                issues=[issue for metric in present for issue in adopted[metric].issues],
                table_found=True,
            )

    return TableResult(
        forecasts=[],
        issues=[("forecast", "table_not_found", "no table with a forecast year header was found")],
        table_found=False,
    )


def _priority(context: str) -> int:
    if any(keyword in context for keyword in _PRIMARY_KEYWORDS):
        return 1
    if any(keyword in context for keyword in _SECONDARY_KEYWORDS):
        return 2
    return 3


def _parse_table(
    block: Block,
    grid: list[list[str]],
    context: str,
    report_date: date,
) -> dict[str, _MetricRows]:
    columns, header_index = _forecast_columns(grid, report_date)
    if not columns:
        return {}
    header_text = _clean_text(" ".join(cell for row in grid[: header_index + 1] for cell in row if cell))
    results: dict[str, _MetricRows] = {}
    for row_index, row in enumerate(grid):
        if row_index == header_index:
            continue
        name = _first_cell(row)
        metric = _match_metric(name)
        if metric is None or metric in results:
            continue
        # Row label first, then the table title/header cells, then an explicit
        # "单位：X" declaration.  A bare 元 elsewhere in the caption/footnote is
        # ignored for revenue/net_profit: it usually belongs to another row
        # (e.g. "摊薄每股收益（元）") and would scale the value by 1e-8 wrongly.
        unit = _detect_unit(name) or _detect_unit(header_text) or _declared_unit(context)
        if unit is None:
            bare = _detect_unit(context)
            unit = bare if bare != "元" else None
        factor, unit_raw, issue = _unit_for(metric, unit, block.page)
        forecasts: list[TableForecast] = []
        seen_years: set[int] = set()
        for column, year in sorted(columns.items()):
            if column >= len(row) or year in seen_years:
                continue
            value = _parse_value(row[column])
            if value is None:
                continue
            seen_years.add(year)
            forecasts.append(TableForecast(metric, year, value * factor, block.page, unit_raw))
        if not forecasts:
            continue
        results[metric] = _MetricRows(forecasts, [issue] if issue is not None else [])
    return results


def _unit_for(
    metric: str, unit: str | None, page: int
) -> tuple[Decimal, str | None, tuple[str, str, str] | None]:
    """Return ``(factor, unit_raw, issue)`` for one metric row."""
    if metric == EPS:
        # EPS is always 元/股; a table-level scale does not apply to it.
        return Decimal(1), unit or "元", None
    if unit in _TO_YI:
        return _TO_YI[unit], unit, None
    # Only a *missing* unit falls back to 百万元 (the usual A-share layout); the
    # assumption is flagged so the fallback stays visible downstream.
    detail = f"unit missing for {metric} on page {page}; assumed 百万元"
    return _TO_YI["百万元"], None, (f"forecast.{metric}", "unit_unknown", detail)


def _table_grid(html: str) -> list[list[str]]:
    """Expand a table into a rectangular-ish grid, honouring colspan / rowspan."""
    soup = BeautifulSoup(html, "lxml")
    rows: list[list[str]] = []
    spans: dict[int, tuple[str, int]] = {}
    for tr in soup.find_all("tr"):
        row: list[str] = []
        cells = tr.find_all(["td", "th"], recursive=False)
        cell_index = 0
        column = 0
        while cell_index < len(cells) or column in spans:
            if column in spans:
                text, remaining = spans[column]
                row.append(text)
                if remaining <= 1:
                    del spans[column]
                else:
                    spans[column] = (text, remaining - 1)
                column += 1
                continue
            cell = cells[cell_index]
            cell_index += 1
            text = _clean_text(cell.get_text(" ", strip=True))
            colspan = _span(cell.get("colspan"))
            rowspan = _span(cell.get("rowspan"))
            for offset in range(colspan):
                row.append(text)
                if rowspan > 1:
                    spans[column + offset] = (text, rowspan - 1)
            column += colspan
        while column in spans:
            text, remaining = spans[column]
            row.append(text)
            if remaining <= 1:
                del spans[column]
            else:
                spans[column] = (text, remaining - 1)
            column += 1
        rows.append(row)
    return rows


def _span(value: object) -> int:
    try:
        span = int(str(value))
    except (TypeError, ValueError):
        return 1
    return span if span > 1 else 1


def _forecast_columns(grid: list[list[str]], report_date: date) -> tuple[dict[int, int], int]:
    """Map column index -> fiscal year for forecast columns; return the header row."""
    for row_index, row in enumerate(grid):
        columns: dict[int, int] = {}
        for column, cell in enumerate(row):
            parsed = _parse_year(cell)
            if parsed is None:
                continue
            year, marker = parsed
            if marker == "A":
                continue
            if marker is None and year <= report_date.year - 1:
                continue
            columns[column] = year
        if columns:
            return columns, row_index
    return {}, -1


def _parse_year(cell: str) -> tuple[int, str | None] | None:
    token = re.sub(r"\s+", "", cell or "")
    match = _YEAR_FULL.match(token)
    if match:
        return int(match.group(1)), match.group(2)
    match = _YEAR_SHORT.match(token)
    if match:
        return 2000 + int(match.group(1)), match.group(2)
    return None


def _match_metric(name: str) -> str | None:
    if not name or any(token in name for token in _EXCLUDE_TOKENS):
        return None
    for metric, pattern in _METRIC_PATTERNS:
        if pattern.search(name):
            return metric
    return None


def _parse_value(cell: str) -> Decimal | None:
    token = _clean_text(cell).replace(",", "").replace("，", "").replace(" ", "")
    if not any(char.isdigit() for char in token):
        # "—", "-", "", "N/A", "不适用" …
        return None
    token = token.replace("−", "-").replace("–", "-")
    negative = token.startswith("(") and token.endswith(")")
    if negative:
        token = token[1:-1]
    if not _NUMBER.match(token):
        return None
    try:
        value = Decimal(token)
    except InvalidOperation:  # pragma: no cover - defensive
        return None
    return -value if negative else value


def _detect_unit(text: str) -> str | None:
    for unit, pattern in _UNIT_RULES:
        if pattern.search(text):
            return unit
    return None


def _declared_unit(text: str) -> str | None:
    match = _DECLARED_UNIT.search(text)
    return match.group(1) if match else None


def _first_cell(row: list[str]) -> str:
    return _clean_text(next((cell for cell in row if cell), ""))


def _clean_text(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", " ", normalized.replace("\u00a0", " ")).strip()
