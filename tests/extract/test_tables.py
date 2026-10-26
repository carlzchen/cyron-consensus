"""Tests for consensus.extract.tables (module README §1, task T06)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from consensus.core.types import Block, Page, ParsedDocument
from consensus.extract.tables import TableResult, parse_forecast_tables

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "parsed"


def _load(name: str) -> ParsedDocument:
    data = json.loads((_FIXTURES / name).read_text(encoding="utf-8"))
    return ParsedDocument.model_validate(data)


def _doc(*blocks: Block) -> ParsedDocument:
    return ParsedDocument(
        parser="mineru",
        parser_version="test",
        page_count=1,
        pages=[Page(page=1, text="")],
        blocks=list(blocks),
    )


def _table_block(html: str, *, text: str = "", page: int = 1, idx: int = 0) -> Block:
    return Block(idx=idx, page=page, type="table", text=text, html=html)


def _table(rows: list[list[str]]) -> str:
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><tbody>{body}</tbody></table>"


def _values(result: TableResult, metric: str) -> dict[int, Decimal]:
    return {f.fiscal_year: f.value for f in result.forecasts if f.metric == metric}


def _issues(result: TableResult) -> list[tuple[str, str, str]]:
    return list(result.issues)


# --- acceptance criteria ----------------------------------------------------


def test_ac1_guosen_sample_forecasts() -> None:
    """AC1: AP202609101829204192 → 2026-2028 revenue / net profit / EPS."""
    result = parse_forecast_tables(_load("AP202609101829204192.json"), date(2026, 9, 10))

    assert result.table_found is True
    assert _values(result, "revenue") == {
        2026: Decimal("4890.77"),
        2027: Decimal("5245.61"),
        2028: Decimal("5571.46"),
    }
    assert _values(result, "net_profit") == {
        2026: Decimal("470.23"),
        2027: Decimal("511.39"),
        2028: Decimal("552.46"),
    }
    assert _values(result, "eps") == {
        2026: Decimal("6.18"),
        2027: Decimal("6.73"),
        2028: Decimal("7.27"),
    }
    # 2024 / 2025 are actuals (unmarked header years, not > report year - 1).
    assert {f.fiscal_year for f in result.forecasts} == {2026, 2027, 2028}
    assert {f.page for f in result.forecasts} == {1}
    assert {f.unit_raw for f in result.forecasts if f.metric != "eps"} == {"百万元"}
    assert {f.unit_raw for f in result.forecasts if f.metric == "eps"} == {"元"}


def test_ac2_pacific_sample_forecasts() -> None:
    """AC2: AP202609031828952674 → 2026-2028 values, 2025A dropped."""
    result = parse_forecast_tables(_load("AP202609031828952674.json"), date(2026, 9, 1))

    assert result.table_found is True
    assert _values(result, "revenue") == {
        2026: Decimal("4870.94"),
        2027: Decimal("5200.62"),
        2028: Decimal("5573.73"),
    }
    assert _values(result, "net_profit") == {
        2026: Decimal("472.85"),
        2027: Decimal("508.23"),
        2028: Decimal("549.31"),
    }
    assert _values(result, "eps") == {
        2026: Decimal("6.20"),
        2027: Decimal("6.66"),
        2028: Decimal("7.20"),
    }
    assert 2025 not in {f.fiscal_year for f in result.forecasts}
    assert {f.page for f in result.forecasts} == {2}


def test_ac3_document_without_year_tables() -> None:
    """AC3: no year table anywhere → table_found=false + table_not_found."""
    doc = _doc(
        Block(idx=0, page=1, type="title", text="公司点评"),
        Block(idx=1, page=1, type="text", text="本报告只有文字，没有盈利预测表。"),
        _table_block(
            _table([["指标", "数值"], ["营业收入", "489077"]]),
            idx=2,
            text="基础数据",
        ),
    )

    result = parse_forecast_tables(doc, date(2026, 9, 10))

    assert result.table_found is False
    assert result.forecasts == []
    assert any(issue == "table_not_found" for _, issue, _ in result.issues)


def test_ac4_unit_only_in_table_footnote() -> None:
    """AC4: unit from the table footnote (unit：百万元) must be used.

    MinerU merges caption + table_footnote + cell text into ``Block.text`` (the
    fixtures show this layout), so the footnote is the ``单位：百万元`` line.
    """
    html = _table(
        [
            ["", "2026E", "2027E", "2028E"],
            ["营业收入", "489,077", "524,561", "557,146"],
        ]
    )
    block = _table_block(
        html,
        text="盈利预测和财务指标\n资料来源:公司公告\n单位：百万元",
    )

    result = parse_forecast_tables(_doc(block), date(2026, 9, 10))

    assert result.table_found is True
    assert _values(result, "revenue") == {
        2026: Decimal("4890.77"),
        2027: Decimal("5245.61"),
        2028: Decimal("5571.46"),
    }
    assert not any(issue == "unit_unknown" for _, issue, _ in result.issues)
    assert {f.unit_raw for f in result.forecasts} == {"百万元"}


def test_ac5_metric_rows_without_year_header() -> None:
    """AC5: metric rows but no year header → table_found=false."""
    html = _table(
        [
            ["指标", "数值"],
            ["营业收入", "489,077"],
            ["归母净利润", "47,023"],
            ["每股收益", "6.18"],
        ]
    )
    block = _table_block(html, text="盈利预测和财务指标")

    result = parse_forecast_tables(_doc(block), date(2026, 9, 10))

    assert result.table_found is False
    assert result.forecasts == []


# --- edge cases ------------------------------------------------------------


def test_edge_two_digit_years() -> None:
    """26E / 27E are two-digit years; 25A is an actual and must be dropped."""
    html = _table(
        [
            ["", "25A", "26E", "27E"],
            ["营业收入(百万元)", "458,502", "489,077", "524,561"],
        ]
    )
    result = parse_forecast_tables(_doc(_table_block(html, text="盈利预测和财务指标")), date(2026, 9, 1))

    assert _values(result, "revenue") == {2026: Decimal("4890.77"), 2027: Decimal("5245.61")}


def test_edge_header_without_ae_markers_uses_report_year() -> None:
    """Unmarked header years: only years > report_date.year - 1 are forecasts."""
    html = _table(
        [
            ["", "2024", "2025", "2026", "2027"],
            ["营业收入(百万元)", "409,084", "458,502", "489,077", "524,561"],
        ]
    )
    block = _table_block(html, text="盈利预测和财务指标")

    at_2026 = parse_forecast_tables(_doc(block), date(2026, 9, 10))
    assert _values(at_2026, "revenue") == {2026: Decimal("4890.77"), 2027: Decimal("5245.61")}

    # A 2027 report treats 2026 as history: the threshold moves with report_date.
    at_2027 = parse_forecast_tables(_doc(block), date(2027, 3, 1))
    assert _values(at_2027, "revenue") == {2027: Decimal("5245.61")}


def test_edge_colspan_cells_keep_column_alignment() -> None:
    """colspan in the caption/header and in row labels must not shift values."""
    html = (
        "<table><tbody>"
        '<tr><td colspan="2">盈利预测和财务指标</td><td>2026E</td><td>2027E</td></tr>'
        '<tr><td colspan="2">营业收入(百万元)</td><td>489,077</td><td>524,561</td></tr>'
        '<tr><td colspan="2">归母净利润(百万元)</td><td>47,023</td><td>51,139</td></tr>'
        "</tbody></table>"
    )
    result = parse_forecast_tables(_doc(_table_block(html)), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("4890.77"), 2027: Decimal("5245.61")}
    assert _values(result, "net_profit") == {2026: Decimal("470.23"), 2027: Decimal("511.39")}


def test_edge_thousands_separator_and_parentheses_negative() -> None:
    html = _table(
        [
            ["", "2026E", "2027E"],
            ["归母净利润(百万元)", "(1,234)", "48,907"],
        ]
    )
    result = parse_forecast_tables(_doc(_table_block(html, text="盈利预测和财务指标")), date(2026, 9, 10))

    assert _values(result, "net_profit") == {2026: Decimal("-12.34"), 2027: Decimal("489.07")}


def test_edge_dash_and_empty_cells_are_skipped() -> None:
    html = _table(
        [
            ["", "2026E", "2027E", "2028E", "2029E"],
            ["营业收入(百万元)", "—", "-", "", "489,077"],
        ]
    )
    result = parse_forecast_tables(_doc(_table_block(html, text="盈利预测和财务指标")), date(2026, 9, 10))

    assert _values(result, "revenue") == {2029: Decimal("4890.77")}
    assert len(result.forecasts) == 1


def test_edge_growth_rows_are_excluded() -> None:
    html = _table(
        [
            ["", "2026E", "2027E"],
            ["营业收入(百万元)", "489,077", "524,561"],
            ["营业收入增长率(%)", "6.7", "7.3"],
            ["(+/-%)", "6.7", "7.3"],
            ["归母净利润(百万元)", "47,023", "51,139"],
            ["净利润同比增长", "7.0", "8.8"],
            ["每股收益(元)", "6.18", "6.73"],
            ["EPS同比(%)", "7.0", "8.8"],
        ]
    )
    result = parse_forecast_tables(_doc(_table_block(html, text="盈利预测和财务指标")), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("4890.77"), 2027: Decimal("5245.61")}
    assert _values(result, "net_profit") == {2026: Decimal("470.23"), 2027: Decimal("511.39")}
    assert _values(result, "eps") == {2026: Decimal("6.18"), 2027: Decimal("6.73")}
    assert len(result.forecasts) == 6


def test_edge_speed_rows_are_excluded() -> None:
    """营收增速 / 净利润增速 rows must not be read as the metric itself."""
    html = _table(
        [
            ["", "2026E", "2027E"],
            ["营业收入(百万元)", "489,077", "524,561"],
            ["营收增速", "6.7", "7.3"],
            ["营业收入增速(%)", "6.7", "7.3"],
            ["归母净利润(百万元)", "47,023", "51,139"],
            ["归母净利润增速", "7.0", "8.8"],
        ]
    )
    result = parse_forecast_tables(_doc(_table_block(html, text="盈利预测和财务指标")), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("4890.77"), 2027: Decimal("5245.61")}
    assert _values(result, "net_profit") == {2026: Decimal("470.23"), 2027: Decimal("511.39")}
    assert len(result.forecasts) == 4


def test_edge_unit_wanyuan() -> None:
    html = _table([["", "2026E"], ["营业收入(万元)", "48,907,700"]])
    result = parse_forecast_tables(_doc(_table_block(html)), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("4890.77")}
    assert {f.unit_raw for f in result.forecasts} == {"万元"}


def test_edge_unit_yiyuan() -> None:
    html = _table([["", "2026E"], ["营业收入(亿元)", "4,890.77"]])
    result = parse_forecast_tables(_doc(_table_block(html)), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("4890.77")}
    assert {f.unit_raw for f in result.forecasts} == {"亿元"}


def test_edge_unit_yuan_on_revenue_is_converted_from_yuan() -> None:
    """An explicit 元 on revenue/net_profit is ×1e-8 (not the 百万元 fallback)."""
    html = _table(
        [
            ["", "2026E"],
            ["营业收入（元）", "48,907,700"],
            ["归母净利润（元）", "4,702,300"],
        ]
    )
    result = parse_forecast_tables(_doc(_table_block(html, text="盈利预测和财务指标")), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("0.489077")}
    assert _values(result, "net_profit") == {2026: Decimal("0.047023")}
    assert {f.unit_raw for f in result.forecasts} == {"元"}
    assert not any(issue == "unit_unknown" for _, issue, _ in result.issues)


def test_edge_missing_unit_defaults_to_baiwan_with_issue() -> None:
    html = _table(
        [
            ["", "2026E"],
            ["营业收入", "489,077"],
            ["归母净利润", "47,023"],
            ["每股收益", "6.18"],
        ]
    )
    # The EPS row mentions 元; that bare 元 must not turn revenue into ×1e-8.
    block = _table_block(html, text="盈利预测和财务指标\n每股收益（元） 6.18")
    result = parse_forecast_tables(_doc(block), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("4890.77")}
    assert _values(result, "net_profit") == {2026: Decimal("470.23")}
    assert _values(result, "eps") == {2026: Decimal("6.18")}

    unit_issues = [field for field, issue, _ in result.issues if issue == "unit_unknown"]
    assert unit_issues == ["forecast.revenue", "forecast.net_profit"]
    assert {f.unit_raw for f in result.forecasts if f.metric == "revenue"} == {None}
    assert {f.unit_raw for f in result.forecasts if f.metric == "eps"} == {"元"}


def test_edge_same_metric_prefers_higher_priority_table() -> None:
    """Same metric in several tables → the highest-priority table wins."""
    primary = _table_block(
        _table([["盈利预测和财务指标", "2026E"], ["营业收入(百万元)", "100"]]),
        idx=0,
        text="盈利预测和财务指标",
    )
    income_statement = _table_block(
        _table(
            [
                ["利润表（百万元）", "2026E"],
                ["营业收入", "999"],
                ["归属于母公司净利润", "50"],
            ]
        ),
        idx=1,
        text="利润表（百万元）",
    )

    result = parse_forecast_tables(_doc(primary, income_statement), date(2026, 9, 10))

    assert _values(result, "revenue") == {2026: Decimal("1.00")}
    # Priority 1 already produced a metric, so the lower priority table is unused.
    assert _values(result, "net_profit") == {}


def test_edge_three_metrics_from_two_tables_of_same_priority() -> None:
    revenue_table = _table_block(
        _table([["盈利预测", "2026E"], ["营业收入(百万元)", "489,077"]]),
        idx=0,
        text="盈利预测",
    )
    ratio_table = _table_block(
        _table(
            [
                ["主要财务指标", "2026E"],
                ["归母净利润(百万元)", "47,023"],
                ["每股收益(元)", "6.18"],
            ]
        ),
        idx=1,
        text="主要财务指标",
    )

    result = parse_forecast_tables(_doc(revenue_table, ratio_table), date(2026, 9, 10))

    assert result.table_found is True
    assert _values(result, "revenue") == {2026: Decimal("4890.77")}
    assert _values(result, "net_profit") == {2026: Decimal("470.23")}
    assert _values(result, "eps") == {2026: Decimal("6.18")}
