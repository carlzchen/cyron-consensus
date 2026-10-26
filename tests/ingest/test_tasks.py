"""ingest Celery tasks: universe sync, backfill/incremental, prices (integration, adapters monkeypatched)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
import respx
from sqlalchemy import text

from consensus.core import jobs, progress
from consensus.core.config import get_settings
from consensus.core.db import session_scope
from consensus.core.testing import factories
from consensus.ingest import akshare_src, eastmoney, repo, tasks

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _frozen_time(time_machine):
    time_machine.move_to(datetime(2026, 10, 26, 11, 30, tzinfo=UTC), tick=False)
    return time_machine


@pytest.fixture(autouse=True)
def _no_redis_progress(monkeypatch):
    """Job lifecycle writes progress to Redis; the ingest tests only care about jobs rows and task effects."""
    monkeypatch.setattr(progress, "report", lambda *args, **kwargs: None)


def _scalar(sql: str, params: dict | None = None):
    with session_scope() as s:
        return s.execute(text(sql), params or {}).scalar_one()


def _rows(sql: str, params: dict | None = None) -> list[dict]:
    with session_scope() as s:
        return [dict(r) for r in s.execute(text(sql), params or {}).mappings().all()]


def _sample_reports(em_fixture) -> list[eastmoney.EmReport]:
    _, reports = eastmoney.parse_payload(em_fixture("report_list_raw_000333.json"))
    return reports


def _report_for(em_fixture, code: str, index: int = 0) -> eastmoney.EmReport:
    """A recorded sample row rewritten to another stock with a unique report_id (same payload otherwise)."""
    base = _sample_reports(em_fixture)[index]
    return dataclasses.replace(
        base,
        stock_code=code,
        report_id=f"AP20260910182920{code}{index}",
    )


def _members(em_fixture) -> list[akshare_src.Csi300Member]:
    return akshare_src.parse_csi300(em_fixture("csi300_cons_weight.json")["records"])


def _names(em_fixture) -> list[tuple[str, str]]:
    return akshare_src.parse_code_name(em_fixture("a_code_name.json")["records"])


# ------------------------------------------------------------------ AC3 universe
def test_ac3_universe_sync_marks_csi300_weights_and_aliases(mysql, em_fixture, monkeypatch):
    members = _members(em_fixture)
    names = _names(em_fixture)
    monkeypatch.setattr(akshare_src, "fetch_a_code_name", lambda: names)
    monkeypatch.setattr(akshare_src, "fetch_csi300_members", lambda: members)

    result = tasks.universe_sync.run()

    expected = len(names) + len({m.code for m in members} - {code for code, _ in names})
    assert result["stocks"] == expected
    assert _scalar("SELECT COUNT(*) FROM stocks") == expected

    stock = _rows("SELECT name, exchange, in_csi300, csi300_weight FROM stocks WHERE code = '000333'")[0]
    assert stock["name"] == "美的集团"
    assert stock["exchange"] == "SZ"
    assert stock["in_csi300"] == 1
    assert stock["csi300_weight"] == Decimal("1.573000")

    other = _rows("SELECT in_csi300, csi300_weight FROM stocks WHERE code = '000006'")[0]
    assert other["in_csi300"] == 0
    assert other["csi300_weight"] is None

    weights = {m.code: m.weight for m in members}
    total_weight = _scalar("SELECT SUM(csi300_weight) FROM stocks WHERE in_csi300 = 1")
    assert total_weight == sum(weights.values())
    assert _scalar("SELECT COUNT(*) FROM stocks WHERE in_csi300 = 1") == len(weights)

    aliases = _rows("SELECT alias, source FROM stock_aliases WHERE stock_code = '000333' ORDER BY source")
    assert {(a["alias"], a["source"]) for a in aliases} == {
        ("美的集团", "short_name"),
        ("美的", "stripped"),
    }
    # 万  科Ａ -> 万科A: one short alias, no duplicate stripped alias
    assert _rows("SELECT alias FROM stock_aliases WHERE stock_code = '000002'") == [{"alias": "万科A"}]
    assert _scalar("SELECT COUNT(*) FROM stock_aliases") == _scalar(
        "SELECT COUNT(*) FROM (SELECT DISTINCT stock_code, alias FROM stock_aliases) x"
    )


# ------------------------------------------------------------------ AC4 / AC5 backfill
def test_ac4_one_failing_stock_does_not_fail_the_job(mysql, em_fixture, monkeypatch):
    factories.stock("000333", in_csi300=True)
    factories.stock("000001", "平安银行", in_csi300=True)
    good = _report_for(em_fixture, "000333")

    def fake_fetch(code, start, end):
        if code == "000001":
            raise eastmoney.EastmoneyError("upstream down")
        return [good]

    monkeypatch.setattr(eastmoney, "fetch_reports", fake_fetch)
    job_id = jobs.create("ingest_backfill", {"stock_codes": ["000333", "000001"]})

    result = tasks.backfill.run(job_id=job_id, stock_codes=["000333", "000001"])

    job = jobs.get(job_id)
    assert job is not None
    assert job["status"] == "succeeded"
    assert result["failed"] == ["000001"]
    assert result["reports"] == 1
    failed = next(row for row in result["per_stock"] if row["code"] == "000001")
    assert failed["reports"] == 0
    assert "upstream down" in failed["error"]
    assert _scalar("SELECT COUNT(*) FROM reports WHERE report_id = :r", {"r": good.report_id}) == 1


def test_ac5_backfill_enqueues_one_recompute_per_stock_then_enqueue_pending(
    mysql, em_fixture, monkeypatch, fake_queue
):
    codes = ["000333", "000001"]
    for code in codes:
        factories.stock(code, in_csi300=True)
    monkeypatch.setattr(eastmoney, "fetch_reports", lambda code, start, end: [_report_for(em_fixture, code)])
    job_id = jobs.create("ingest_backfill", {})

    result = tasks.backfill.run(job_id=job_id, stock_codes=codes)

    assert result["failed"] == []
    recomputes = fake_queue.of("consensus.analytics.recompute_stock")
    assert [call["stock_code"] for call in recomputes] == codes
    assert all(call["start"] == "2026-09-10" for call in recomputes)
    assert fake_queue.names()[-1] == "consensus.pipeline.enqueue_pending"
    assert jobs.get(job_id)["status"] == "succeeded"


def test_ac4_upstream_500s_are_retried_then_stock_marked_failed(mysql, em_fixture):
    """AC4: the Eastmoney API returns 500 five times for one stock; the other ingests and the job succeeds."""
    factories.stock("000333", in_csi300=True)
    factories.stock("000001", "平安银行", in_csi300=True)
    row = dict(em_fixture("report_list_raw_000333.json")["data"][0])
    payload = {"currentYear": 2026, "TotalPage": 1, "pageNo": 1, "data": [row]}

    def responder(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("code") == "000001":
            return httpx.Response(500)
        return httpx.Response(200, json=payload)

    with respx.mock(base_url="https://reportapi.eastmoney.com") as mock:
        route = mock.get("/report/list").mock(side_effect=responder)
        job_id = jobs.create("ingest_backfill", {})
        result = tasks.backfill.run(job_id=job_id, stock_codes=["000333", "000001"])

    assert route.call_count == 6  # five failed attempts for 000001 + one success for 000333
    assert result["failed"] == ["000001"]
    assert result["reports"] == 1
    assert jobs.get(job_id)["status"] == "succeeded"
    assert _scalar("SELECT COUNT(*) FROM reports WHERE stock_code = '000333'") == 1


def test_backfill_enqueues_recompute_for_every_processed_stock(mysql, em_fixture, monkeypatch, fake_queue):
    """AC5: backfill enqueues recompute_stock even when the report metadata did not change."""
    factories.stock("000333", in_csi300=True)
    report = _report_for(em_fixture, "000333")
    tasks.store_reports([report])  # already in DB
    monkeypatch.setattr(eastmoney, "fetch_reports", lambda code, start, end: [report])

    result = tasks.backfill.run(
        job_id=jobs.create("ingest_backfill", {}), start="2026-09-01", stock_codes=["000333"]
    )

    assert result["failed"] == []
    recomputes = fake_queue.of("consensus.analytics.recompute_stock")
    assert len(recomputes) == 1
    assert recomputes[0]["stock_code"] == "000333"
    # no changed reports -> fall back to the backfill window start
    assert recomputes[0]["start"] == "2026-09-01"


def test_backfill_result_shape_and_per_stock_counts(mysql, em_fixture, monkeypatch):
    factories.stock("000333", in_csi300=True)
    monkeypatch.setattr(eastmoney, "fetch_reports", lambda code, start, end: _sample_reports(em_fixture)[:2])
    job_id = jobs.create("ingest_backfill", {})
    result = tasks.backfill.run(job_id=job_id, stock_codes=["000333"])
    assert set(result) == {"stocks", "reports", "forecasts", "per_stock", "failed"}
    assert result["stocks"] == 1
    assert result["reports"] == 2
    assert result["forecasts"] == 6
    assert result["per_stock"][0]["code"] == "000333"
    assert result["per_stock"][0]["error"] is None


# ------------------------------------------------------------------ AC6 prices
def test_ac6_prices_sync_writes_stock_and_index_closes(mysql, em_fixture, monkeypatch):
    factories.stock("000333", in_csi300=True)
    stock_records = em_fixture("hist_qfq_000333.json")["records"]
    index_records = em_fixture("index_hist_000300.json")["records"]
    calls: list[tuple[str, date, date]] = []

    def fake_stock_hist(code, start, end):
        calls.append((code, start, end))
        return akshare_src.parse_hist(stock_records, code=code, kind="stock")

    def fake_index_hist(code, start, end):
        calls.append((code, start, end))
        return akshare_src.parse_hist(index_records, code=code, kind="index")

    monkeypatch.setattr(akshare_src, "fetch_stock_hist", fake_stock_hist)
    monkeypatch.setattr(akshare_src, "fetch_index_hist", fake_index_hist)

    job_id = jobs.create("prices_sync", {})
    result = tasks.prices_sync.run(job_id=job_id, start="2026-09-01")

    assert result["stocks"] == 1
    assert result["prices"] == 66
    assert jobs.get(job_id)["status"] == "succeeded"
    stock_close = _scalar(
        "SELECT close_qfq FROM prices WHERE code = '000333' AND kind = 'stock' AND trade_date = :d",
        {"d": date(2026, 9, 1)},
    )
    assert stock_close == Decimal("87.490000")
    index_close = _scalar(
        "SELECT close_qfq FROM prices WHERE code = '000300' AND kind = 'index' AND trade_date = :d",
        {"d": date(2026, 9, 1)},
    )
    assert index_close == Decimal("4611.440000")

    # review: every sync re-fetches the WHOLE window (qfq history changes after ex-dividend), never appends
    calls.clear()
    tasks.prices_sync.run(job_id=jobs.create("prices_sync", {}))
    assert calls[0][1] == date.fromisoformat(get_settings().history_start)
    assert _scalar("SELECT COUNT(*) FROM prices") == 66
    again = _scalar(
        "SELECT close_qfq FROM prices WHERE code = '000333' AND kind = 'stock' AND trade_date = :d",
        {"d": date(2026, 9, 1)},
    )
    assert again == Decimal("87.490000")


def test_prices_sync_one_failing_stock_does_not_abort_the_run(mysql, em_fixture, monkeypatch):
    """Review: per-stock failure is recorded in result and the rest of the market still syncs."""
    factories.stock("000001", "平安银行", in_csi300=True)
    factories.stock("000333", "美的集团", in_csi300=True)
    stock_records = em_fixture("hist_qfq_000333.json")["records"]
    index_records = em_fixture("index_hist_000300.json")["records"]

    def fake_stock_hist(code, start, end):
        if code == "000333":
            raise RuntimeError("history unavailable")
        return [
            dataclasses.replace(point, code=code)
            for point in akshare_src.parse_hist(stock_records, code=code, kind="stock")
        ]

    def fake_index_hist(code, start, end):
        return akshare_src.parse_hist(index_records, code=code, kind="index")

    monkeypatch.setattr(akshare_src, "fetch_stock_hist", fake_stock_hist)
    monkeypatch.setattr(akshare_src, "fetch_index_hist", fake_index_hist)

    job_id = jobs.create("prices_sync", {})
    result = tasks.prices_sync.run(job_id=job_id, start="2026-09-01")

    assert result["failed"] == ["000333"]
    assert result["stocks"] == 2
    assert result["prices"] == 66  # 33 rows for 000001 + 33 index rows
    assert result["index_rows"] == 33
    assert jobs.get(job_id)["status"] == "succeeded"
    assert _scalar("SELECT COUNT(*) FROM prices WHERE code = '000001' AND kind = 'stock'") == 33
    assert _scalar("SELECT COUNT(*) FROM prices WHERE code = '000333'") == 0
    assert _scalar("SELECT COUNT(*) FROM prices WHERE code = '000300' AND kind = 'index'") == 33


# ------------------------------------------------------------------ incremental
def test_incremental_current_year_change_keeps_old_fiscal_years(mysql, em_fixture, monkeypatch, fake_queue):
    """edge: currentYear 变化后不删除旧财年预测."""
    factories.stock("000333", in_csi300=True)
    base = _sample_reports(em_fixture)[0]
    tasks.store_reports([base])
    old_years = _scalar(
        "SELECT GROUP_CONCAT(fiscal_year ORDER BY fiscal_year) FROM forecasts WHERE report_id = :r",
        {"r": base.report_id},
    )
    assert old_years == "2026,2027,2028"

    payload = em_fixture("report_list_raw_000333.json")
    new_row = {
        **payload["data"][0],
        "infoCode": "AP202710101829204192",
        "publishDate": "2027-10-10 00:00:00.000",
        "predictLastYearEps": "6.1800000000",
        "predictThisYearEps": "7.0000000000",
        "predictNextYearEps": "7.5000000000",
        "predictNextTwoYearEps": "8.0000000000",
    }
    _, new_reports = eastmoney.parse_payload({"currentYear": 2027, "TotalPage": 1, "data": [new_row]})
    monkeypatch.setattr(eastmoney, "fetch_reports", lambda code, start, end: new_reports)

    tasks.incremental.run(job_id=jobs.create("ingest_incremental", {}), days=7)

    assert _scalar("SELECT COUNT(*) FROM reports WHERE report_id = :r", {"r": base.report_id}) == 1
    assert (
        _scalar(
            "SELECT COUNT(*) FROM forecasts WHERE report_id = :r AND fiscal_year IN (2026, 2027, 2028)",
            {"r": base.report_id},
        )
        == 3
    )
    assert (
        _scalar(
            "SELECT COUNT(*) FROM forecasts WHERE report_id = :r AND fiscal_year IN (2027, 2028, 2029)",
            {"r": new_reports[0].report_id},
        )
        == 3
    )


def test_incremental_only_recomputes_stocks_with_changes(mysql, em_fixture, monkeypatch, fake_queue):
    factories.stock("000333", in_csi300=True)
    report = _report_for(em_fixture, "000333")
    tasks.store_reports([report])
    monkeypatch.setattr(eastmoney, "fetch_reports", lambda code, start, end: [report])

    tasks.incremental.run(job_id=jobs.create("ingest_incremental", {}), days=7)

    assert fake_queue.of("consensus.analytics.recompute_stock") == []
    assert fake_queue.names()[-1] == "consensus.pipeline.enqueue_pending"


def test_incremental_beat_run_creates_idempotent_job_and_morning_brief(
    mysql, em_fixture, monkeypatch, fake_queue, time_machine
):
    time_machine.move_to(datetime(2026, 10, 25, 23, 30, tzinfo=UTC), tick=False)  # 07:30 Beijing
    factories.stock("000333", in_csi300=True)
    monkeypatch.setattr(
        eastmoney, "fetch_reports", lambda code, start, end: [_report_for(em_fixture, "000333")]
    )

    result = tasks.incremental.run(days=7)

    assert result["reports"] == 1
    job = _rows("SELECT id, kind, params, idempotency_key, status FROM jobs")[0]
    assert job["idempotency_key"] == "ingest_incremental:2026-10-26T07:30"
    assert job["status"] == "succeeded"
    assert fake_queue.names()[-1] == "consensus.brief.generate_all"

    calls_before = list(fake_queue.names())
    assert tasks.incremental.run(days=7) is None  # same minute -> existing job, not started again
    assert fake_queue.names() == calls_before
    assert _scalar("SELECT COUNT(*) FROM jobs") == 1


def test_universe_sync_runs_when_stocks_empty(mysql, em_fixture, monkeypatch):
    members = _members(em_fixture)
    names = _names(em_fixture)
    monkeypatch.setattr(akshare_src, "fetch_a_code_name", lambda: names)
    monkeypatch.setattr(akshare_src, "fetch_csi300_members", lambda: members)
    monkeypatch.setattr(eastmoney, "fetch_reports", lambda code, start, end: [])
    result = tasks.backfill.run(job_id=jobs.create("ingest_backfill", {}))
    assert repo.count_stocks() > 0
    assert result["stocks"] == len(repo.list_csi300_codes())
    assert result["failed"] == []
