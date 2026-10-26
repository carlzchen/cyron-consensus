"""Integration tests for the analytics recompute tasks (Docker: MySQL + Redis).

Acceptance criteria AC5 / AC7 / AC8 and the task-level edge cases of T03 live here; the pure arithmetic is
covered by `test_compute.py`. Everything runs with a frozen clock so "today" is deterministic.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import time_machine
from sqlalchemy import text

from consensus.core import jobs
from consensus.core.db import session_scope
from consensus.core.testing import factories

pytestmark = pytest.mark.integration

#: 12:00 Asia/Shanghai, so `today_cn()` is 2026-09-30.
FROZEN = datetime(2026, 9, 30, 4, 0, tzinfo=UTC)
TODAY = date(2026, 9, 30)
FISCAL_YEARS = (2026, 2027, 2028)
METRIC_DEFAULTS = (("eps", "6.0"), ("net_profit", "10.0"), ("revenue", "100.0"))


@contextmanager
def frozen_at(moment: datetime = FROZEN) -> Iterator[None]:
    with time_machine.travel(moment, tick=False):
        yield


def seed_full(
    code: str = "000333",
    broker_name: str = "国信证券",
    report_date: date = date(2026, 9, 10),
    *,
    in_csi300: bool = True,
) -> tuple[str, int]:
    """One stock, one broker, one report with 3 metrics x FY1..FY1+2 (= 9 snapshot groups)."""
    factories.stock(code, in_csi300=in_csi300)
    broker_id = factories.broker(broker_name)
    report_id = factories.report(code, broker_id, report_date=report_date)
    for fiscal_year in FISCAL_YEARS:
        for metric, value in METRIC_DEFAULTS:
            factories.forecast(report_id, metric=metric, fiscal_year=fiscal_year, value=value)
    return report_id, broker_id


def snapshot_rows(code: str, asof: date | None = None) -> list[Any]:
    sql = (
        "SELECT metric, fiscal_year, asof_date, n_brokers, mean, median, std, high, low, dispersion "
        "FROM consensus_snapshots WHERE stock_code = :code"
    )
    params: dict[str, Any] = {"code": code}
    if asof is not None:
        sql += " AND asof_date = :asof"
        params["asof"] = asof
    sql += " ORDER BY asof_date, metric, fiscal_year"
    with session_scope() as s:
        return list(s.execute(text(sql), params).mappings().all())


def revision_rows(code: str) -> list[Any]:
    with session_scope() as s:
        return list(
            s.execute(
                text(
                    "SELECT report_id, prev_report_id, kind, metric, fiscal_year, old_value, new_value, "
                    "change_pct, direction, event_date FROM revision_events WHERE stock_code = :code "
                    "ORDER BY event_date, report_id, kind"
                ),
                {"code": code},
            )
            .mappings()
            .all()
        )


def count_snapshots(code: str) -> int:
    with session_scope() as s:
        return int(
            s.execute(
                text("SELECT COUNT(*) FROM consensus_snapshots WHERE stock_code = :code"), {"code": code}
            ).scalar_one()
        )


def weekdays(start: date, end: date) -> list[date]:
    days: list[date] = []
    day = start
    while day <= end:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


# ------------------------------------------------------------------ AC5
def test_ac5_recompute_stock_writes_every_trading_day_and_is_idempotent(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks
    from consensus.core.cache import get_redis

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 10))
        seed_full("000001", "中信证券", date(2026, 9, 10))
        r = get_redis()
        r.set("cache:consensus:000333:eps:2026-09-30", "{}")
        r.set("cache:consensus:000001:eps:2026-09-30", "{}")

        assert tasks.recompute_stock.run("000333") is True
        assert tasks.recompute_stock.run("000001") is True

        expected_days = weekdays(date(2026, 9, 10), TODAY)
        expected_groups = {("eps", 2026), ("eps", 2027), ("eps", 2028)}
        expected_groups |= {("net_profit", fy) for fy in FISCAL_YEARS}
        expected_groups |= {("revenue", fy) for fy in FISCAL_YEARS}

        for code in ("000333", "000001"):
            rows = snapshot_rows(code)
            assert {row["asof_date"] for row in rows} == set(expected_days)
            for day in expected_days:
                per_day = [row for row in rows if row["asof_date"] == day]
                assert {(row["metric"], row["fiscal_year"]) for row in per_day} == expected_groups
                assert all(row["n_brokers"] == 1 for row in per_day)
                assert all(
                    row["mean"] == {"eps": 6, "net_profit": 10, "revenue": 100}[row["metric"]]
                    for row in per_day
                )
            # the weekend inside the range has no snapshot (weekday calendar: prices are empty)
            assert snapshot_rows(code, date(2026, 9, 12)) == []
            assert snapshot_rows(code, date(2026, 9, 13)) == []
            assert count_snapshots(code) == len(expected_days) * 9

        # FY1..FY1+2 only: a forecast for an older/newer fiscal year is not written
        factories.forecast(
            seed_full("000002", "招商证券", date(2026, 9, 10))[0], fiscal_year=2024, value="5.0"
        )
        tasks.recompute_stock.run("000002")
        assert {row["fiscal_year"] for row in snapshot_rows("000002", TODAY)} == set(FISCAL_YEARS)

        # re-running changes nothing (idempotent) and invalidates the consensus cache
        before = count_snapshots("000333")
        assert tasks.recompute_stock.run("000333") is True
        assert count_snapshots("000333") == before
        assert r.get("cache:consensus:000333:eps:2026-09-30") is None
        assert r.get("cache:consensus:000001:eps:2026-09-30") is None


# ------------------------------------------------------------------ AC7
def test_ac7_snapshot_daily_writes_today_for_a_stock_with_no_new_report(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 20))  # 10 days old: still inside the 90-day window
        seed_full("000001", "中信证券", date(2026, 9, 20))
        seed_full("000002", "招商证券", TODAY)  # the only stock with a report today
        seed_full("600519", "贵州证券", date(2026, 9, 20), in_csi300=False)

        assert tasks.snapshot_daily.run() == 27

        for code in ("000333", "000001", "000002"):
            rows = snapshot_rows(code, TODAY)
            assert len(rows) == 9
            assert {row["metric"] for row in rows} == {"eps", "net_profit", "revenue"}
            assert {row["fiscal_year"] for row in rows} == set(FISCAL_YEARS)
            assert all(row["n_brokers"] == 1 for row in rows)
        assert snapshot_rows("600519", TODAY) == []

        # the daily task never recomputes revision events
        assert revision_rows("000333") == []

        # running again is idempotent
        assert tasks.snapshot_daily.run() == 27
        assert count_snapshots("000001") == 9


# ------------------------------------------------------------------ AC8
def test_ac8_lost_lock_marks_dirty_and_the_holder_runs_once_more(
    mysql: str, redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from consensus.analytics import store, tasks
    from consensus.core.cache import get_redis

    with frozen_at():
        _report_id, broker_id = seed_full("000333", "国信证券", date(2026, 9, 10))
        real_replace = store.replace_stock
        passes: list[int] = []

        def hook(stock_code: str, start: date, snapshots: Any, revisions: Any) -> None:
            passes.append(len(revisions))
            real_replace(stock_code, start, snapshots, revisions)
            if len(passes) == 1:
                # a new forecast is written while this pass is finishing ...
                later = factories.report("000333", broker_id, report_date=date(2026, 9, 25))
                factories.forecast(later, fiscal_year=2026, value="9.0")
                # ... and the concurrent caller cannot get the lock, so it only sets the dirty flag
                assert tasks.recompute_stock.run("000333") is False
                assert get_redis().get("dirty:analytics:000333") == "1"

        monkeypatch.setattr(store, "replace_stock", hook)

        assert tasks.recompute_stock.run("000333") is True
        assert len(passes) == 2
        assert get_redis().get("dirty:analytics:000333") is None

        eps_2026 = next(
            row
            for row in snapshot_rows("000333", TODAY)
            if row["metric"] == "eps" and row["fiscal_year"] == 2026
        )
        assert eps_2026["mean"] == 9  # the second pass saw the forecast written during the first
        assert count_snapshots("000333") == len(weekdays(date(2026, 9, 10), TODAY)) * 9


def test_no_lock_returns_without_computing_and_sets_dirty(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks
    from consensus.core import cache
    from consensus.core.cache import get_redis

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 10))
        with cache.lock("analytics:000333", 900) as held:
            assert held
            assert tasks.recompute_stock.run("000333") is False
            assert get_redis().get("dirty:analytics:000333") == "1"

        assert count_snapshots("000333") == 0
        assert revision_rows("000333") == []


def test_dirty_flag_set_just_before_release_triggers_another_pass(
    mysql: str, redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller can set dirty between the holder's last consume and the lock release -> lock again."""
    from consensus.analytics import store, tasks
    from consensus.core.cache import get_redis

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 10))
        real_replace = store.replace_stock
        real_consume = tasks._consume_dirty
        state: dict[str, int | None] = {"passes": 0, "flag_set_at": None}

        def hook(stock_code: str, start: date, snapshots: Any, revisions: Any) -> None:
            state["passes"] = int(state["passes"] or 0) + 1
            real_replace(stock_code, start, snapshots, revisions)

        def consume(stock_code: str) -> bool:
            got = real_consume(stock_code)
            if not got and state["flag_set_at"] is None:
                # simulate a concurrent caller that lost the lock just before the release
                get_redis().set(f"dirty:analytics:{stock_code}", "1", ex=900)
                state["flag_set_at"] = state["passes"]
            return got

        monkeypatch.setattr(store, "replace_stock", hook)
        monkeypatch.setattr(tasks, "_consume_dirty", consume)

        assert tasks.recompute_stock.run("000333") is True
        assert state["flag_set_at"] == 1
        assert int(state["passes"] or 0) > 1  # a pass ran after the late flag was set
        assert get_redis().exists("dirty:analytics:000333") == 0


def test_snapshot_daily_skips_a_stock_while_a_recompute_holds_its_lock(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks
    from consensus.core import cache
    from consensus.core.cache import get_redis

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 20))
        seed_full("000001", "中信证券", date(2026, 9, 20))
        with cache.lock("analytics:000333", 900) as held:
            assert held
            assert tasks.snapshot_daily.run() == 9  # only the stock whose lock is free
            assert get_redis().get("dirty:analytics:000333") == "1"

        assert snapshot_rows("000333", TODAY) == []
        assert len(snapshot_rows("000001", TODAY)) == 9
        # the flag stays for the running recompute (it writes today's snapshot and consumes it)
        assert get_redis().get("dirty:analytics:000333") == "1"


# ------------------------------------------------------------------ window / FY1 switch
def test_recompute_with_start_keeps_older_snapshots(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 10))
        tasks.recompute_stock.run("000333")
        before = count_snapshots("000333")
        assert before > 0

        tasks.recompute_stock.run("000333", start="2026-09-25")

        assert count_snapshots("000333") == before
        assert snapshot_rows("000333", date(2026, 9, 24)) != []
        assert snapshot_rows("000333", date(2026, 9, 28)) != []


def test_fy1_switches_between_april_30_and_may_1(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks

    with frozen_at(datetime(2026, 5, 5, 4, 0, tzinfo=UTC)):
        factories.stock("000333")
        broker_id = factories.broker("国信证券")
        report_id = factories.report("000333", broker_id, report_date=date(2026, 4, 1))
        factories.forecast(report_id, fiscal_year=2025, value="5.5")
        factories.forecast(report_id, fiscal_year=2026, value="6.0")

        tasks.recompute_stock.run("000333", start="2026-04-29")

        april = {(row["metric"], row["fiscal_year"]) for row in snapshot_rows("000333", date(2026, 4, 30))}
        may = {(row["metric"], row["fiscal_year"]) for row in snapshot_rows("000333", date(2026, 5, 1))}

    # 30 April: FY1 = 2025 -> FY2025 and FY2026 are in the window; 1 May: FY1 = 2026 -> FY2025 dropped.
    assert april == {("eps", 2025), ("eps", 2026)}
    assert may == {("eps", 2026)}


def test_snapshots_follow_the_index_calendar_when_prices_exist(mysql: str, redis: Any) -> None:
    """Trading days come from the CSI 300 index closes in `prices`, not from weekdays."""
    from consensus.analytics import tasks

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 18))
        calendar = [date(2026, 9, 18), date(2026, 9, 22), date(2026, 9, 28), date(2026, 9, 30)]
        for day in calendar:
            factories.price("000300", day, "4000", kind="index")

        tasks.recompute_stock.run("000333")

        days = {row["asof_date"] for row in snapshot_rows("000333")}

    assert days == set(calendar)


# ------------------------------------------------------------------ store reads / rating rules
def test_store_uses_pdf_forecasts_over_eastmoney(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks

    with frozen_at():
        factories.stock("000333")
        broker_id = factories.broker("国信证券")
        report_id = factories.report("000333", broker_id, report_date=date(2026, 9, 10))
        factories.forecast(report_id, fiscal_year=2026, value="6.0")
        factories.forecast(report_id, fiscal_year=2026, value="6.5", source="pdf")

        tasks.recompute_stock.run("000333")

        row = next(
            row
            for row in snapshot_rows("000333", TODAY)
            if row["metric"] == "eps" and row["fiscal_year"] == 2026
        )
    assert row["n_brokers"] == 1
    assert row["mean"] == 6.5


def test_rating_events_come_from_em_rating_norm_only(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks

    with frozen_at():
        factories.stock("000333")
        broker_id = factories.broker("国信证券")
        first = factories.report(
            "000333", broker_id, report_date=date(2026, 6, 1), em_rating_norm=4, pdf_rating_norm=4
        )
        # pdf rating moved 4 -> 5 but the Eastmoney rating did not: no rating_change
        factories.report(
            "000333", broker_id, report_date=date(2026, 8, 1), em_rating_norm=4, pdf_rating_norm=5
        )
        third = factories.report(
            "000333", broker_id, report_date=date(2026, 9, 1), em_rating_norm=5, pdf_rating_norm=5
        )

        tasks.recompute_stock.run("000333")

        rating_events = [
            (row["report_id"], row["kind"], row["direction"])
            for row in revision_rows("000333")
            if row["kind"] in ("rating_change", "initiate")
        ]
    assert rating_events == [(first, "initiate", "flat"), (third, "rating_change", "up")]


# ------------------------------------------------------------------ recompute_all
def test_recompute_all_runs_every_csi300_stock(mysql: str, redis: Any) -> None:
    from consensus.analytics import tasks

    with frozen_at():
        seed_full("000333", "国信证券", date(2026, 9, 20))
        seed_full("000001", "中信证券", date(2026, 9, 20))
        seed_full("600519", "贵州证券", date(2026, 9, 20), in_csi300=False)

        job_id = jobs.create("analytics_recompute", {})
        tasks.recompute_all.run(job_id)

        job = jobs.get(job_id)
        assert job is not None
        result = json.loads(job["result"]) if isinstance(job["result"], str) else job["result"]

        assert job["status"] == "succeeded"
        assert job["progress"] == 100
        assert result == {"stocks": 2}
        assert count_snapshots("000333") > 0
        assert count_snapshots("000001") > 0
        assert count_snapshots("600519") == 0
