"""Pure statistics for the signal study (spec §4.7). No database access here.

Inputs are pandas DataFrames so the functions can be tested on synthetic panels:
  * rank_ic_stats(panel): panel columns month / stock_code / signal / fwd_ret.
  * event_car(events, prices, trading_days): events columns stock_code / event_date;
    prices columns code / trade_date / close (the CSI 300 index is code 000300).
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_left
from datetime import date, datetime
from typing import Any

from scipy.stats import spearmanr

MIN_CROSS_SECTION = 20
CAR_WINDOW = 20
DEDUPE_TRADING_DAYS = 5
INDEX_CODE = "000300"

# A perfectly monotone panel has zero cross-month IC dispersion, so t / ICIR are
# mathematically infinite. Keep the JSON finite and obviously large instead.
ZERO_DISPERSION_STAT = 1e12

IC_COLUMNS = ("month", "stock_code", "signal", "fwd_ret")


def _finite(v: float) -> bool:
    return math.isfinite(v)


def _t_stat(values: list[float]) -> tuple[float, float, float, float]:
    """(mean, sample std, mean/std, mean/std*sqrt(n)); zero dispersion -> large finite t."""
    n = len(values)
    if n == 0:
        return 0.0, 0.0, 0.0, 0.0
    mean = float(sum(values) / n)
    if n < 2:
        return mean, 0.0, 0.0, 0.0
    sd = float(statistics.stdev(values))
    if sd == 0.0:
        stat = math.copysign(ZERO_DISPERSION_STAT, mean) if mean else 0.0
        return mean, 0.0, stat, stat
    t = mean / (sd / math.sqrt(n))
    return mean, sd, mean / sd, t


def _quintile_labels(group: Any) -> list[int]:
    """Balanced 1..5 labels after sorting by signal (ties broken by stock_code)."""
    n = len(group)
    return [min(5, (i * 5) // n + 1) for i in range(n)]


def rank_ic_stats(panel: Any, min_n: int = MIN_CROSS_SECTION) -> dict[str, Any]:
    """Monthly cross-sectional Spearman RankIC, IC summary and quintile mean forward returns.

    Months with fewer than ``min_n`` valid stocks are skipped (edge case: 截面 n < 20).
    Quintile means are computed inside each month and then averaged over months.
    """
    if panel is None or len(panel) == 0:
        return {
            "months": [],
            "ic_mean": 0.0,
            "ic_std": 0.0,
            "icir": 0.0,
            "t_stat": 0.0,
            "quintiles": [],
        }
    missing = [c for c in IC_COLUMNS if c not in panel.columns]
    if missing:
        raise ValueError(f"panel missing columns: {missing}")

    month_rows: list[dict[str, Any]] = []
    ics: list[float] = []
    quintile_values: dict[int, list[float]] = {q: [] for q in range(1, 6)}

    for month, raw in panel.groupby("month", sort=True):
        group = raw.dropna(subset=["signal", "fwd_ret"])
        n = len(group)
        if n < min_n:
            continue
        if group["signal"].nunique() < 2 or group["fwd_ret"].nunique() < 2:
            # RankIC is undefined when either side has no variation.
            continue
        ic = float(spearmanr(group["signal"].to_numpy(), group["fwd_ret"].to_numpy()).statistic)
        if not _finite(ic):
            continue
        ics.append(ic)
        month_rows.append({"month": str(month), "ic": ic, "n": int(n)})

        ordered = group.sort_values(["signal", "stock_code"], kind="mergesort").reset_index(drop=True)
        labels = _quintile_labels(ordered)
        ordered = ordered.assign(_q=labels)
        for q, part in ordered.groupby("_q"):
            quintile_values[int(q)].append(float(part["fwd_ret"].mean()))

    mean, sd, icir, t_stat = _t_stat(ics)
    quintiles = [
        {
            "q": q,
            "mean_ret": float(sum(vals) / len(vals)) if vals else 0.0,
        }
        for q, vals in sorted(quintile_values.items())
    ]
    return {
        "months": month_rows,
        "ic_mean": mean,
        "ic_std": sd,
        "icir": icir,
        "t_stat": t_stat,
        "quintiles": quintiles,
    }


def _as_date(v: Any) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def dedupe_events(
    events: Any, trading_days: list[date], window: int = DEDUPE_TRADING_DAYS
) -> list[tuple[str, date, int]]:
    """Map event dates to the first trading day on/after them and drop repeated upgrades.

    ``window`` counts trading-day steps: a second upgrade for the same stock at most
    ``window`` steps after the previous kept upgrade is ignored (same stock 5 个交易日内只保留第一个).
    """
    if len(trading_days) == 0 or events is None or len(events) == 0:
        return []
    days = sorted(trading_days)
    pos = {d: i for i, d in enumerate(days)}
    by_day = sorted(days)

    rows: list[tuple[str, date, int]] = []
    for rec in events[["stock_code", "event_date"]].itertuples(index=False):
        code = str(rec[0])
        ev = _as_date(rec[1])
        i = bisect_left(by_day, ev)
        if i >= len(by_day):
            continue
        rows.append((code, ev, pos[by_day[i]]))

    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    kept: list[tuple[str, date, int]] = []
    last: dict[str, int] = {}
    for code, ev, idx in rows:
        if code in last and idx - last[code] <= window:
            continue
        kept.append((code, ev, idx))
        last[code] = idx
    return kept


def _price_map(prices: Any) -> dict[tuple[str, date], float]:
    out: dict[tuple[str, date], float] = {}
    if prices is None or len(prices) == 0:
        return out
    for rec in prices[["code", "trade_date", "close"]].itertuples(index=False):
        out[(str(rec[0]), _as_date(rec[1]))] = float(rec[2])
    return out


def _carry_forward(closes: dict[tuple[str, date], float], code: str, days: list[date]) -> list[float | None]:
    """Stock close aligned to the trading calendar; a missing (suspended) day carries the last close."""
    out: list[float | None] = []
    last: float | None = None
    for d in days:
        price = closes.get((code, d))
        if price is not None and price > 0:
            last = price
        out.append(last)
    return out


def _excess(
    series: list[float | None],
    idx: int,
    closes: dict[tuple[str, date], float],
    day: date,
    prev: date,
) -> float:
    p0 = series[idx - 1] if idx >= 1 else None
    p1 = series[idx]
    i0 = closes.get((INDEX_CODE, prev))
    i1 = closes.get((INDEX_CODE, day))
    # Suspended day (carried last close -> return 0) or no usable price -> excess 0.
    if p0 is None or p1 is None or p0 <= 0 or p1 <= 0:
        return 0.0
    stock_ret = p1 / p0 - 1.0
    index_ret = (i1 / i0 - 1.0) if i0 and i1 and i0 > 0 and i1 > 0 else 0.0
    return stock_ret - index_ret


def event_car(
    events: Any,
    prices: Any,
    trading_days: list[date],
    window: int = CAR_WINDOW,
    dedupe_window: int = DEDUPE_TRADING_DAYS,
) -> dict[str, Any]:
    """Rating-upgrade event study: CAR[0..window] of excess returns.

    day 0 is the event date or the first trading day after it; day 0's return is
    included. A stock without a close on a day contributes 0 excess for that day.
    Events without a full 0..window window are dropped so the cross-section is comparable.
    """
    days = sorted(set(trading_days))
    kept = dedupe_events(events, days, dedupe_window)
    closes = _price_map(prices)

    paths: list[list[float]] = []
    for code, _ev, idx in kept:
        if idx < 1 or idx + window >= len(days):
            continue
        series = _carry_forward(closes, code, days)
        car = 0.0
        path: list[float] = []
        for k in range(window + 1):
            day = days[idx + k]
            prev = days[idx + k - 1]
            car += _excess(series, idx + k, closes, day, prev)
            path.append(car)
        paths.append(path)

    points: list[dict[str, Any]] = []
    for k in range(window + 1):
        values = [p[k] for p in paths]
        mean, _sd, _icir, t_stat = _t_stat(values)
        points.append({"day": k, "mean": mean, "t": t_stat})

    n_events = len(paths)
    return {
        "n_events": n_events,
        "car": points,
        "car20_mean": float(points[-1]["mean"]),
        "car20_t": float(points[-1]["t"]),
    }
