"""ingest repo / upsert behaviour against MySQL (integration)."""

from __future__ import annotations

import copy
from decimal import Decimal

import pytest
from sqlalchemy import text

from consensus.core.db import session_scope
from consensus.core.testing import factories
from consensus.ingest import eastmoney, repo, tasks

pytestmark = pytest.mark.integration

FIRST_ID = "AP202609101829204192"


def _reports(em_fixture, limit: int | None = None) -> list[eastmoney.EmReport]:
    _, reports = eastmoney.parse_payload(em_fixture("report_list_raw_000333.json"))
    return reports[:limit] if limit is not None else reports


def _first(em_fixture) -> eastmoney.EmReport:
    return next(r for r in _reports(em_fixture) if r.report_id == FIRST_ID)


def _scalar(sql: str, params: dict | None = None):
    with session_scope() as s:
        return s.execute(text(sql), params or {}).scalar_one()


def _rows(sql: str, params: dict | None = None) -> list[dict]:
    with session_scope() as s:
        return [dict(r) for r in s.execute(text(sql), params or {}).mappings().all()]


def test_ac1_report_forecasts_and_analysts_are_stored(mysql, em_fixture):
    stats = tasks.store_reports([_first(em_fixture)])

    assert stats.reports == 1
    assert stats.forecasts == 3
    report = _rows("SELECT * FROM reports WHERE report_id = :r", {"r": FIRST_ID})[0]
    assert report["stock_code"] == "000333"
    assert report["status"] == "meta_only"
    assert report["em_rating_raw"] == "增持"
    assert report["em_rating_norm"] == 4
    assert report["broker_rating_raw"] == "优于大市"
    assert report["page_count"] == 6
    assert report["report_date"].isoformat() == "2026-09-10"
    assert str(report["pdf_url"]) == "https://pdf.dfcfw.com/pdf/H3_AP202609101829204192_1.pdf"

    forecasts = _rows(
        "SELECT metric, fiscal_year, value, source, method FROM forecasts WHERE report_id = :r "
        "ORDER BY fiscal_year",
        {"r": FIRST_ID},
    )
    assert [(f["metric"], f["fiscal_year"], f["value"], f["source"], f["method"]) for f in forecasts] == [
        ("eps", 2026, Decimal("6.180000"), "eastmoney", "eastmoney"),
        ("eps", 2027, Decimal("6.730000"), "eastmoney", "eastmoney"),
        ("eps", 2028, Decimal("7.270000"), "eastmoney", "eastmoney"),
    ]

    analysts = _rows(
        "SELECT a.em_author_id, a.name, b.name AS broker, ra.position "
        "FROM report_analysts ra JOIN analysts a ON a.id = ra.analyst_id "
        "JOIN brokers b ON b.id = a.broker_id WHERE ra.report_id = :r ORDER BY ra.position",
        {"r": FIRST_ID},
    )
    assert [(a["em_author_id"], a["name"], a["broker"], a["position"]) for a in analysts] == [
        ("11000254035", "陈伟奇", "国信证券", 0),
        ("11000355552", "王兆康", "国信证券", 1),
        ("11000510331", "李晶", "国信证券", 2),
    ]


def test_ac2_second_ingest_keeps_row_counts(mysql, em_fixture):
    batch = _reports(em_fixture, limit=5)
    tasks.store_reports(batch)
    tables = ("stocks", "brokers", "analysts", "reports", "report_analysts", "forecasts")
    before = {t: _scalar(f"SELECT COUNT(*) FROM {t}") for t in tables}
    stats = tasks.store_reports(batch)
    after = {t: _scalar(f"SELECT COUNT(*) FROM {t}") for t in tables}
    assert after == before
    assert stats.changed_dates == set()


def test_existing_pdf_target_price_and_status_are_not_overwritten(mysql, em_fixture):
    """edge: target_price_source=pdf -> re-ingest keeps PDF target; status is never changed."""
    factories.stock("000333")
    factories.report(
        "000333",
        report_id=FIRST_ID,
        status="extracted",
        em_rating_raw="中性",
        em_rating_norm=3,
        target_price=Decimal("100"),
        target_price_source="pdf",
    )
    tasks.store_reports([_first(em_fixture)])
    report = _rows("SELECT * FROM reports WHERE report_id = :r", {"r": FIRST_ID})[0]
    assert report["target_price"] == Decimal("100.000000")
    assert report["target_price_source"] == "pdf"
    assert report["status"] == "extracted"
    # mutable metadata still refreshed
    assert report["em_rating_raw"] == "增持"
    assert report["em_rating_norm"] == 4
    assert report["page_count"] == 6


def test_reingest_never_deletes_forecasts(mysql, em_fixture):
    tasks.store_reports([_first(em_fixture)])
    factories.forecast(FIRST_ID, fiscal_year=2025, value="5.0", source="pdf", method="table")
    tasks.store_reports([_first(em_fixture)])
    rows = _rows(
        "SELECT fiscal_year, source, value FROM forecasts WHERE report_id = :r ORDER BY source, fiscal_year",
        {"r": FIRST_ID},
    )
    assert len(rows) == 4
    assert ("pdf", 2025, Decimal("5.000000")) in [(r["source"], r["fiscal_year"], r["value"]) for r in rows]
    assert len([r for r in rows if r["source"] == "eastmoney"]) == 3


def test_report_stock_missing_is_inserted_with_inferred_exchange(mysql, em_fixture):
    """edge: 报告股票不在 stocks -> 先插入（exchange 由代码推断）."""
    assert repo.get_stock("000333") is None
    tasks.store_reports([_first(em_fixture)])
    stock = repo.get_stock("000333")
    assert stock is not None
    assert stock["name"] == "美的集团"
    assert stock["exchange"] == "SZ"
    assert stock["in_csi300"] == 0
    assert stock["csi300_weight"] is None


def test_unknown_rating_keeps_raw_and_null_norm(mysql, em_fixture):
    row = copy.deepcopy(em_fixture("report_list_raw_000333.json")["data"][0])
    row["emRatingName"] = "非常看好"
    report = eastmoney.parse_row(row, 2026)
    tasks.store_reports([report])
    stored = _rows("SELECT em_rating_raw, em_rating_norm FROM reports WHERE report_id = :r", {"r": FIRST_ID})[
        0
    ]
    assert stored["em_rating_raw"] == "非常看好"
    assert stored["em_rating_norm"] is None


def test_upsert_report_updates_metadata_when_target_absent(mysql, em_fixture):
    """eastmoney -> absent target clears an eastmoney target, but a pdf one is protected (previous test)."""
    factories.stock("000333")
    factories.report(
        "000333",
        report_id=FIRST_ID,
        target_price=Decimal("88.8"),
        target_price_source="eastmoney",
        em_rating_raw="中性",
        em_rating_norm=3,
    )
    tasks.store_reports([_first(em_fixture)])
    report = _rows("SELECT * FROM reports WHERE report_id = :r", {"r": FIRST_ID})[0]
    assert report["target_price"] is None
    assert report["target_price_source"] is None
