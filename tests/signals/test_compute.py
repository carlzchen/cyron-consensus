"""Pure-function tests for the signal study (synthetic panels, no Docker)."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from consensus.signals import compute


def _weekdays(start: date, n: int) -> list[date]:
    out: list[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _flat_index(days: list[date], level: float = 100.0) -> list[tuple[str, date, float]]:
    return [("000300", d, level) for d in days]


# ------------------------------------------------------------------ AC1: RankIC / ICIR / quintiles
def test_ac1_perfect_monotone_panel_has_ic_one_and_monotone_quintiles() -> None:
    rows = []
    for m in range(24):
        month = f"{2023 + m // 12:04d}-{m % 12 + 1:02d}"
        for i in range(30):
            rows.append(
                {
                    "month": month,
                    "stock_code": f"{i:06d}",
                    "signal": float(i),
                    "fwd_ret": 0.001 * i,
                }
            )
    stats = compute.rank_ic_stats(pd.DataFrame(rows))

    assert len(stats["months"]) == 24
    assert all(row["ic"] == pytest.approx(1.0, abs=1e-12) for row in stats["months"])
    assert all(row["n"] == 30 for row in stats["months"])
    assert stats["ic_mean"] == pytest.approx(1.0, abs=1e-12)
    assert stats["t_stat"] > 1e6  # perfect monotonicity -> zero IC dispersion -> capped huge t

    quintiles = stats["quintiles"]
    assert [q["q"] for q in quintiles] == [1, 2, 3, 4, 5]
    means = [q["mean_ret"] for q in quintiles]
    assert means == sorted(means)
    assert len(set(means)) == 5


def test_random_panel_has_near_zero_ic() -> None:
    rng = np.random.default_rng(20261026)
    rows = []
    for m in range(12):
        month = f"2024-{m + 1:02d}"
        signals = rng.normal(size=400)
        returns = rng.normal(scale=0.05, size=400)
        for i, (s, r) in enumerate(zip(signals, returns, strict=True)):
            rows.append(
                {
                    "month": month,
                    "stock_code": f"{i:06d}",
                    "signal": float(s),
                    "fwd_ret": float(r),
                }
            )
    stats = compute.rank_ic_stats(pd.DataFrame(rows))
    assert abs(stats["ic_mean"]) < 0.1
    assert abs(stats["icir"]) < 1.0


def test_edge_cross_section_below_20_is_skipped() -> None:
    rows = []
    for i in range(19):
        rows.append({"month": "2024-01", "stock_code": f"{i:06d}", "signal": float(i), "fwd_ret": 0.01 * i})
    for i in range(20):
        rows.append({"month": "2024-02", "stock_code": f"{i:06d}", "signal": float(i), "fwd_ret": 0.01 * i})
    stats = compute.rank_ic_stats(pd.DataFrame(rows))
    assert [row["month"] for row in stats["months"]] == ["2024-02"]
    assert stats["months"][0]["ic"] == pytest.approx(1.0)
    assert stats["months"][0]["n"] == 20


# ------------------------------------------------------------------ AC2: event study
def test_ac2_three_upgrade_events_one_percent_daily_give_car20_020() -> None:
    days = _weekdays(date(2025, 1, 6), 60)
    event_idx = 10
    codes = ["000001", "000002", "000003"]

    prices = _flat_index(days)
    for code in codes:
        prices.append((code, days[event_idx - 1], 100.0))
        # day 0 (the event day itself) is flat, then 20 days of +1% excess return.
        prices.append((code, days[event_idx], 100.0))
        for k in range(1, 21):
            prices.append((code, days[event_idx + k], 100.0 * (1.01**k)))

    events = pd.DataFrame([{"stock_code": code, "event_date": days[event_idx]} for code in codes])
    result = compute.event_car(events, pd.DataFrame(prices, columns=["code", "trade_date", "close"]), days)

    assert result["n_events"] == 3
    assert len(result["car"]) == 21
    assert result["car20_mean"] == pytest.approx(0.20, abs=1e-6)
    assert result["car"][20]["mean"] == pytest.approx(0.20, abs=1e-6)
    assert result["car"][0]["mean"] == pytest.approx(0.0)


def test_edge_event_date_on_non_trading_day_moves_to_next_trading_day() -> None:
    days = _weekdays(date(2025, 1, 6), 40)  # Mon 6 Jan ... Fri 10 Jan, Mon 13 Jan ...
    saturday = date(2025, 1, 11)
    monday = date(2025, 1, 13)
    prices = _flat_index(days)
    prices += [
        ("000001", date(2025, 1, 10), 100.0),
        ("000001", monday, 102.0),  # +2% on the first trading day on/after Saturday
        ("000001", days[6], 102.0),
    ]
    events = pd.DataFrame([{"stock_code": "000001", "event_date": saturday}])
    result = compute.event_car(events, pd.DataFrame(prices, columns=["code", "trade_date", "close"]), days)
    assert result["n_events"] == 1
    assert result["car"][0]["mean"] == pytest.approx(0.02, abs=1e-12)


def test_edge_repeated_upgrade_within_five_trading_days_keeps_first() -> None:
    days = _weekdays(date(2025, 1, 6), 60)
    events = pd.DataFrame(
        [
            {"stock_code": "000001", "event_date": days[5]},
            {"stock_code": "000001", "event_date": days[10]},  # exactly 5 trading days later
            {"stock_code": "000001", "event_date": days[16]},  # 11 trading days after the kept one
        ]
    )
    kept = compute.dedupe_events(events, days)
    assert [row[2] for row in kept] == [5, 16]

    prices = pd.DataFrame(_flat_index(days), columns=["code", "trade_date", "close"])
    result = compute.event_car(events, prices, days)
    assert result["n_events"] == 2


def test_edge_suspended_day_counts_as_zero_excess() -> None:
    days = _weekdays(date(2025, 1, 6), 40)
    idx = 5
    prices = _flat_index(days)
    prices += [
        ("000001", days[idx - 1], 100.0),
        ("000001", days[idx], 100.0),
        # days[idx + 1] is missing (suspended)
        ("000001", days[idx + 2], 102.0),
    ]
    events = pd.DataFrame([{"stock_code": "000001", "event_date": days[idx]}])
    result = compute.event_car(events, pd.DataFrame(prices, columns=["code", "trade_date", "close"]), days)
    assert result["n_events"] == 1
    assert result["car"][1]["mean"] == pytest.approx(0.0, abs=1e-12)  # suspension day
    assert result["car"][2]["mean"] == pytest.approx(0.02, abs=1e-12)  # resume vs last close
