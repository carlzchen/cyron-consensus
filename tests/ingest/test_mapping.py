"""Eastmoney row parsing + spec §4.3a mapping (pure functions, recorded samples only)."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import date
from decimal import Decimal

import httpx
import pytest
import respx

from consensus.ingest import eastmoney, service

FIRST_ID = "AP202609101829204192"


def _first_row(em_fixture) -> dict:
    return copy.deepcopy(em_fixture("report_list_raw_000333.json")["data"][0])


def _first_report(em_fixture) -> eastmoney.EmReport:
    payload = em_fixture("report_list_raw_000333.json")
    _, reports = eastmoney.parse_payload(payload)
    return next(r for r in reports if r.report_id == FIRST_ID)


def test_ac1_first_report_field_mapping(em_fixture):
    """AC1: fixture row -> rating 增持/4, broker rating 优于大市, 6 pages, 3 analysts, eps 2026/27/28."""
    payload = em_fixture("report_list_raw_000333.json")
    current_year, _reports = eastmoney.parse_payload(payload)
    assert current_year == 2026
    mapped = service.map_report(_first_report(em_fixture))

    assert mapped.report_id == FIRST_ID
    assert mapped.stock_code == "000333"
    assert mapped.em_rating_raw == "增持"
    assert mapped.em_rating_norm == 4
    assert mapped.broker_rating_raw == "优于大市"
    assert mapped.page_count == 6
    assert mapped.report_date == date(2026, 9, 10)
    assert mapped.pdf_url == "https://pdf.dfcfw.com/pdf/H3_AP202609101829204192_1.pdf"
    assert [a.em_author_id for a in mapped.authors] == ["11000254035", "11000355552", "11000510331"]
    assert [a.name for a in mapped.authors] == ["陈伟奇", "王兆康", "李晶"]
    assert {f.fiscal_year: f.value for f in mapped.forecasts} == {
        2026: Decimal("6.18"),
        2027: Decimal("6.73"),
        2028: Decimal("7.27"),
    }
    assert all(
        f.metric == "eps" and f.source == "eastmoney" and f.method == "eastmoney" for f in mapped.forecasts
    )


def test_fiscal_year_conversion_uses_current_year(em_fixture):
    row = _first_row(em_fixture)
    row["predictLastYearEps"] = "5.5000000000"
    payload = {"currentYear": 2025, "TotalPage": 1, "data": [row]}
    _, reports = eastmoney.parse_payload(payload)
    mapped = service.map_report(reports[0])
    assert {f.fiscal_year: f.value for f in mapped.forecasts} == {
        2024: Decimal("5.5"),
        2025: Decimal("6.18"),
        2026: Decimal("6.73"),
        2027: Decimal("7.27"),
    }


def test_empty_eps_skips_that_fiscal_year(em_fixture):
    """edge: predictXxxEps 为空串 -> 跳过该财年 (first sample row has empty predictLastYearEps)."""
    row = _first_row(em_fixture)
    assert row["predictLastYearEps"] == ""
    mapped = service.map_report(eastmoney.parse_row(row, 2026))
    assert {f.fiscal_year for f in mapped.forecasts} == {2026, 2027, 2028}


def test_empty_or_zero_target_price_is_none(em_fixture):
    """edge: indvAimPriceT 为空串或 "0" -> target_price 为空."""
    row = _first_row(em_fixture)
    for raw in ("", "0", "0.0000", None):
        row["indvAimPriceT"] = raw
        report = eastmoney.parse_row(row, 2026)
        mapped = service.map_report(report)
        assert mapped.target_price is None
        assert mapped.target_price_source is None
    row["indvAimPriceT"] = "45.5000000000"
    mapped = service.map_report(eastmoney.parse_row(row, 2026))
    assert mapped.target_price == Decimal("45.5")
    assert mapped.target_price_source == "eastmoney"


def test_empty_or_unknown_rating(em_fixture):
    """edge: 空串 -> NULL; 映射表没有的写法 -> norm NULL, raw kept."""
    row = _first_row(em_fixture)
    row["emRatingName"] = ""
    mapped = service.map_report(eastmoney.parse_row(row, 2026))
    assert mapped.em_rating_raw is None
    assert mapped.em_rating_norm is None

    row["emRatingName"] = "非常看好"
    mapped = service.map_report(eastmoney.parse_row(row, 2026))
    assert mapped.em_rating_raw == "非常看好"
    assert mapped.em_rating_norm is None


def test_invalid_info_code_is_skipped(em_fixture):
    row = _first_row(em_fixture)
    assert eastmoney.REPORT_ID_RE.match(FIRST_ID)
    row["infoCode"] = "BAD2026"
    assert eastmoney.parse_row(row, 2026) is None
    row["infoCode"] = "../injection"
    assert eastmoney.parse_row(row, 2026) is None


def test_invalid_stock_code_is_skipped(em_fixture):
    row = _first_row(em_fixture)
    row["stockCode"] = "333"
    assert eastmoney.parse_row(row, 2026) is None


def test_exchange_inference():
    """AC3: exchange from the first digit."""
    assert service.exchange_for("600519") == "SH"
    assert service.exchange_for("900901") == "SH"
    assert service.exchange_for("000333") == "SZ"
    assert service.exchange_for("300750") == "SZ"
    assert service.exchange_for("430047") == "BJ"
    assert service.exchange_for("830799") == "BJ"
    with pytest.raises(ValueError, match="invalid stock code"):
        service.exchange_for("12345")


def test_alias_short_and_stripped():
    """AC3: short_name always, stripped only when different; suffixes removed repeatedly."""
    assert service.alias_rows("美的集团") == [("short_name", "美的集团"), ("stripped", "美的")]
    assert service.alias_rows("美的集团股份有限公司") == [
        ("short_name", "美的集团股份有限公司"),
        ("stripped", "美的"),
    ]
    assert service.alias_rows("中国石油化工股份有限公司") == [
        ("short_name", "中国石油化工股份有限公司"),
        ("stripped", "中国石油化工"),
    ]
    assert service.alias_rows("万科A") == [("short_name", "万科A")]
    assert service.normalize_name("万  科Ａ") == "万科A"


def test_parse_authors_skips_malformed_entries(em_fixture):
    row = _first_row(em_fixture)
    row["author"] = ["11000254035.陈伟奇", "bad-entry", "11000355552.王兆康"]
    report = eastmoney.parse_row(row, 2026)
    assert [a.em_author_id for a in report.authors] == ["11000254035", "11000355552"]


def test_pagination_fetches_every_page(em_fixture):
    """README: TotalPage=2 -> two requests, all rows returned."""
    payload = em_fixture("report_list_raw_000333.json")
    page_two = copy.deepcopy(payload)
    page_two["pageNo"] = 2
    page_two["data"] = page_two["data"][:3]
    with respx.mock(base_url="https://reportapi.eastmoney.com") as mock:
        route = mock.get("/report/list").mock(
            side_effect=[
                httpx.Response(200, json=payload),
                httpx.Response(200, json=page_two),
            ]
        )
        reports = eastmoney.fetch_reports("000333", date(2024, 10, 26), date(2026, 10, 26))
    assert len(reports) == 53
    assert route.call_count == 2
    assert route.calls[1].request.url.params["pageNo"] == "2"
    assert route.calls[0].request.url.params["code"] == "000333"


def test_retries_five_times_then_raises(em_fixture):
    """edge/AC4 basis: upstream 500 on every attempt -> error after 5 tries (backoff base 0 in tests)."""
    with respx.mock(base_url="https://reportapi.eastmoney.com") as mock:
        route = mock.get("/report/list").mock(return_value=httpx.Response(500))
        with pytest.raises(httpx.HTTPStatusError):
            eastmoney.fetch_reports("000333", date(2024, 10, 26), date(2026, 10, 26))
    assert route.call_count == 5


def test_parse_payload_skips_bad_rows(em_fixture):
    payload = em_fixture("report_list_raw_000333.json")
    bad = copy.deepcopy(payload["data"][0])
    bad["infoCode"] = "NOPE"
    payload = {**payload, "data": [bad, *payload["data"][1:]]}
    _, reports = eastmoney.parse_payload(payload)
    assert all(r.report_id != "NOPE" for r in reports)
    assert len(reports) == 49


def test_em_report_is_dataclass_replaceable(em_fixture):
    """Helpers used by task tests: report identity can be rewritten without touching the stored sample."""
    report = replace(_first_report(em_fixture), stock_code="000001", report_id="AP202609101829200001")
    assert report.stock_code == "000001"
    assert report.forecasts[0].fiscal_year == 2026
