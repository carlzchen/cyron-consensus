"""Data-panel and task tests for signals (needs Docker/MySQL)."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from consensus.core import jobs
from consensus.core.testing import factories
from consensus.signals import data, repo

pytestmark = pytest.mark.integration

MONTH_FROM = date(2024, 10, 1)
MONTH_TO = date(2024, 10, 31)


def _weekdays(start: date, end: date) -> list[date]:
    out: list[date] = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _last_day(days: list[date], year: int, month: int) -> date:
    return max(d for d in days if d.year == year and d.month == month)


def _seed_market(n: int = 25) -> tuple[list[date], date, date, date, list[str]]:
    """Index calendar Jun-Nov 2024, n CSI 300 stocks and prices at t / next month-end."""
    days = _weekdays(date(2024, 6, 3), date(2024, 11, 29))
    for d in days:
        factories.price("000300", d, "100", kind="index")

    t = _last_day(days, 2024, 10)
    next_t = _last_day(days, 2024, 11)
    lookback = days[days.index(t) - 63]

    codes = [f"{i + 1:06d}" for i in range(n)]
    for i, code in enumerate(codes):
        factories.stock(code, name=f"测试{i:02d}", in_csi300=True)
        factories.price(code, t, str(10 + i * 0.1))
        factories.price(code, next_t, str(10.5 + i * 0.1))
    return days, t, next_t, lookback, codes


def _snapshots(code: str, t: date, lookback: date, base: float, *, n: int = 5) -> None:
    for fy in (2024, 2025):
        factories.snapshot(code, lookback, str(base), fiscal_year=fy, n=n)
        factories.snapshot(code, t, str(base + 0.01), fiscal_year=fy, n=n)


def test_ac5_fwd_lookback_below_threshold_drops_the_stock_from_the_cross_section(
    mysql: str,
) -> None:
    _days, t, _next_t, lookback, codes = _seed_market()
    for i, code in enumerate(codes[:-1]):
        base = 1.0 + 0.01 * i
        _snapshots(code, t, lookback, base)
    # Last stock: fwd(t-63) = 0.005 < 0.01 -> no signal that month.
    _snapshots(codes[-1], t, lookback, 0.005, n=5)

    panel = data.rev_mom_panel(MONTH_FROM, MONTH_TO)

    assert set(panel["stock_code"]) == set(codes[:-1])
    assert codes[-1] not in set(panel["stock_code"])
    assert len(panel) == 24
    assert set(panel["month"]) == {"2024-10"}
    assert set(panel["fy"]) == {2024}


def test_edge_blended_pair_with_fewer_than_three_brokers_has_no_signal(
    mysql: str,
) -> None:
    _days, t, _next_t, lookback, codes = _seed_market()
    for i, code in enumerate(codes[:24]):
        _snapshots(code, t, lookback, 1.0 + 0.01 * i)

    # Both calendar years exist at both dates, but 2024 has 2 brokers and 2025 has 1.
    # The blended path requires >= 3 brokers for BOTH years -> no signal, no fallback.
    for fy, n in ((2024, 2), (2025, 1)):
        factories.snapshot(codes[24], lookback, "1.0", fiscal_year=fy, n=n)
        factories.snapshot(codes[24], t, "1.1", fiscal_year=fy, n=n)

    panel = data.rev_mom_panel(MONTH_FROM, MONTH_TO)

    assert codes[24] not in set(panel["stock_code"])
    assert len(panel) == 24
    assert set(panel["month"]) == {"2024-10"}


def test_edge_target_fiscal_year_with_fewer_than_three_brokers_has_no_signal(
    mysql: str,
) -> None:
    _days, t, _next_t, lookback, codes = _seed_market()
    for i, code in enumerate(codes[:22]):
        _snapshots(code, t, lookback, 1.0 + 0.01 * i)

    # 2024 is covered by only 2 brokers at both points and 2025 is absent entirely,
    # so the fallback has no year with >= 3 brokers -> no signal.
    for when, value in ((lookback, "1.0"), (t, "1.1")):
        factories.snapshot(codes[22], when, value, fiscal_year=2024, n=2)

    # Fallback: 2024 has only 1 broker, so the earliest year with >= 3 brokers
    # at both t and t-63 is 2026 -> the stock IS in the panel and records fy=2026.
    for when, value in ((lookback, "1.0"), (t, "1.05")):
        factories.snapshot(codes[23], when, value, fiscal_year=2024, n=1)
    for when, value in ((lookback, "1.0"), (t, "1.1")):
        factories.snapshot(codes[23], when, value, fiscal_year=2026, n=5)

    panel = data.rev_mom_panel(MONTH_FROM, MONTH_TO)

    assert codes[22] not in set(panel["stock_code"])
    fallback = panel[panel["stock_code"] == codes[23]]
    assert len(fallback) == 1
    assert int(fallback.iloc[0]["fy"]) == 2026
    assert float(fallback.iloc[0]["signal"]) == pytest.approx(0.1, abs=1e-12)
    assert len(panel) == 23


def test_breadth_uses_fiscal_year_t_year_and_needs_three_revisions(mysql: str) -> None:
    days, t, _next_t, _lookback, codes = _seed_market()
    event_date = days[days.index(t) - 5]

    def add_revisions(code: str, count: int, direction: str = "up", fy: int = 2024) -> None:
        for _ in range(count):
            report_id = factories.report(stock_code=code, report_date=event_date)
            factories.revision(
                report_id,
                kind="eps_revision",
                direction=direction,
                fiscal_year=fy,
                event_date=event_date,
            )

    for code in codes[:20]:
        add_revisions(code, 3, "up")
    add_revisions(codes[20], 2, "up")  # total < 3 -> no signal
    add_revisions(codes[21], 3, "up", fy=2025)  # wrong fiscal year -> ignored

    panel = data.breadth_panel(MONTH_FROM, MONTH_TO)

    assert len(panel) == 20
    assert set(panel["stock_code"]) == set(codes[:20])
    assert set(panel["signal"]) == {1.0}
    assert set(panel["fy"]) == {2024}


def test_task_writes_signal_run_and_job_result(mysql: str, monkeypatch) -> None:
    from consensus.signals.tasks import run as signals_run

    monkeypatch.setattr("consensus.core.progress.report", lambda *args, **kwargs: None)

    _days, t, _next_t, lookback, codes = _seed_market()
    for i, code in enumerate(codes):
        _snapshots(code, t, lookback, 1.0 + 0.01 * i)

    job_id = jobs.create("signal_run", {"kind": "rev_mom_ic"}, created_by=None)
    result = signals_run(
        job_id=job_id, kind="rev_mom_ic", date_from=MONTH_FROM.isoformat(), date_to=MONTH_TO.isoformat()
    )

    assert result is not None
    run_id = int(result["signal_run_id"])
    run = repo.get(run_id)
    assert run is not None
    assert run["kind"] == "rev_mom_ic"
    payload = run["result"]
    assert payload["months"][0]["month"] == "2024-10"
    assert payload["months"][0]["fy"] == 2024
    assert payload["months"][0]["ic"] == pytest.approx(1.0)
    assert len(payload["caveats"]) == 5

    job = jobs.get(job_id)
    assert job is not None
    assert job["status"] == "succeeded"
    assert json.loads(job["result"])["signal_run_id"] == run_id
