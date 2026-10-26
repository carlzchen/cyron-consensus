"""Consensus and revision arithmetic (spec §4.4–§4.6).

Pure functions: no database, no Redis, no clock, no I/O. `store.py` builds the input rows from SQL and
`tasks.py` persists the results. Values are `Decimal` end to end and every result is quantised to 6 places
(half up) so the values fit `DECIMAL(20,6)`.

Public API
----------
- ``fy_window(asof)`` -> ``(FY1, FY2, FY3)``: the three fiscal years a snapshot is written for (spec §4.4).
  FY1 = year of `asof` from 1 May, else year - 1, so the window changes on 30 April / 1 May.
- ``consensus_snapshot(forecasts, asof)`` -> ``list[SnapshotRow]``: spec §4.5, one row per
  ``(metric, fiscal_year)`` that has at least one broker inside the window. FY filtering is the caller's job
  (``tasks.py`` keeps ``fy_window(asof)``); this function reports every group in the window.
- ``revision_events(reports)`` -> ``list[RevisionRow]``: spec §4.6 (eps_revision, rating_change, tp_change,
  initiate). `reports` may arrive in any order; rows are processed by ``(report_date, report_id)``.

Rules (keep in sync with spec §4.5/§4.6 and the module README):
- Window: ``asof - 90 days < report_date <= asof`` — the 90th day back is NOT included.
- Per ``(broker, metric, fiscal_year)``: the latest report **that has that forecast** wins; two reports of the
  same broker on the same day -> the larger ``report_id``; inside one report ``pdf`` beats ``eastmoney``.
- ``mean`` / ``median`` / ``high`` / ``low``; ``std`` is the sample standard deviation (n - 1), NULL for n = 1;
  ``dispersion = std / |mean|``, NULL when ``std`` is NULL or ``|mean| < 0.01``.
- Revision: new value vs the same broker's previous value for the same ``(metric, fiscal_year)`` when that
  previous report is at most 180 days older. ``direction = sign(new - old)``;
  ``change_pct = (new - old) / |old|`` when ``|old| >= 0.01``, otherwise NULL and the absolute difference is
  compared with the flat threshold; ``|change_pct| < 0.005`` -> ``flat``.
- Rating (``em_rating_norm`` only — pdf ratings are display-only): previous report of the same broker within
  365 days -> ``rating_change`` when both levels are known and differ; no previous report within 365 days ->
  ``initiate`` (direction ``flat``).
- Target price: ``tp_change`` vs the same broker's previous report that has a target price within 180 days,
  with the same direction / change_pct / flat rules as a forecast revision.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from consensus.core.fiscal import fy1

#: Consensus window: `asof - WINDOW_DAYS` is exclusive, `asof` is inclusive (spec §4.5).
WINDOW_DAYS = 90
#: Forecast revisions compare against a previous forecast at most this many days older (spec §4.6).
REVISION_LOOKBACK_DAYS = 180
#: Rating changes compare against the previous report at most this many days older (spec §4.6).
RATING_LOOKBACK_DAYS = 365
#: Target-price changes follow the forecast-revision window.
TP_LOOKBACK_DAYS = 180
#: |change_pct| below this is flat (0.5%).
FLAT_PCT = Decimal("0.005")
#: When |old| < 0.01 no percentage is computed and |new - old| below this is flat (0.5 in absolute terms).
FLAT_ABS = Decimal("0.005")
#: |old| below this -> change_pct is NULL (spec §4.6).
MIN_PCT_BASE = Decimal("0.01")
#: |mean| below this -> dispersion is NULL (spec §4.5).
MIN_DISPERSION_MEAN = Decimal("0.01")

SIX_PLACES = Decimal("0.000001")

METRICS = ("eps", "net_profit", "revenue")


def q6(value: Decimal) -> Decimal:
    """Round half up to the 6 places the DECIMAL(20,6) columns store."""
    return Decimal(value).quantize(SIX_PLACES, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class ForecastRow:
    """One row of `forecasts` (spec §4.3). ``stock_code`` is carried for the snapshot row's key."""

    report_id: str
    broker_id: int
    report_date: date
    metric: str
    fiscal_year: int
    value: Decimal
    source: str = "eastmoney"
    stock_code: str = ""


@dataclass(frozen=True)
class ReportRow:
    """One `reports` row with the effective forecasts of that report attached.

    Only ``em_rating_norm`` is part of the calculation (pdf ratings must not create events, spec §4.6).
    """

    report_id: str
    stock_code: str
    broker_id: int
    report_date: date
    em_rating_norm: int | None = None
    target_price: Decimal | None = None
    forecasts: tuple[ForecastRow, ...] = ()


@dataclass(frozen=True)
class SnapshotRow:
    """One row of `consensus_snapshots` (data-model.md#consensus_snapshots)."""

    stock_code: str
    metric: str
    fiscal_year: int
    asof_date: date
    n_brokers: int
    mean: Decimal
    median: Decimal
    high: Decimal
    low: Decimal
    std: Decimal | None = None
    dispersion: Decimal | None = None


@dataclass(frozen=True)
class RevisionRow:
    """One row of `revision_events` (data-model.md#revision_events). Non-eps kinds use metric '' / fy 0."""

    report_id: str
    prev_report_id: str | None
    stock_code: str
    broker_id: int
    event_date: date
    kind: str
    direction: str
    metric: str = ""
    fiscal_year: int = 0
    old_value: Decimal | None = None
    new_value: Decimal | None = None
    change_pct: Decimal | None = None


def fy_window(asof: date) -> tuple[int, int, int]:
    """FY1..FY1+2 for `asof` (spec §4.4): 30 April -> year-1..year+1, 1 May -> year..year+2."""
    first = fy1(asof)
    return first, first + 1, first + 2


def effective_forecasts(forecasts: Sequence[ForecastRow]) -> list[ForecastRow]:
    """One forecast per ``(report_id, metric, fiscal_year)``: within one report pdf beats eastmoney."""
    rank = {"eastmoney": 0, "pdf": 1}
    best: dict[tuple[str, str, int], ForecastRow] = {}
    for f in forecasts:
        key = (f.report_id, f.metric, f.fiscal_year)
        current = best.get(key)
        if current is None or rank.get(f.source, 0) > rank.get(current.source, 0):
            best[key] = f
    return [best[k] for k in sorted(best)]


def consensus_snapshot(forecasts: Sequence[ForecastRow], asof: date) -> list[SnapshotRow]:
    """Consensus statistics per ``(metric, fiscal_year)`` as of `asof` (spec §4.5)."""
    window_start = asof - timedelta(days=WINDOW_DAYS)
    rows = effective_forecasts(forecasts)
    stock_code = next((f.stock_code for f in rows if f.stock_code), "")

    # (metric, fiscal_year, broker) -> (report_date, report_id, value); latest report with that forecast wins.
    latest: dict[tuple[str, int, int], tuple[date, str, Decimal]] = {}
    for f in rows:
        if not window_start < f.report_date <= asof:
            continue
        key = (f.metric, f.fiscal_year, f.broker_id)
        current = latest.get(key)
        if current is None or (f.report_date, f.report_id) > (current[0], current[1]):
            latest[key] = (f.report_date, f.report_id, f.value)

    groups: dict[tuple[str, int], list[Decimal]] = {}
    for (metric, fiscal_year, _broker), (_d, _r, value) in latest.items():
        groups.setdefault((metric, fiscal_year), []).append(value)

    return [
        _snapshot_row(stock_code, metric, fiscal_year, asof, groups[(metric, fiscal_year)])
        for metric, fiscal_year in sorted(groups)
    ]


def _snapshot_row(
    stock_code: str, metric: str, fiscal_year: int, asof: date, values: Sequence[Decimal]
) -> SnapshotRow:
    ordered = sorted(values)
    n = len(values)
    mean_raw = sum(ordered, Decimal(0)) / n
    if n % 2:
        median = ordered[n // 2]
    else:
        median = (ordered[n // 2 - 1] + ordered[n // 2]) / 2
    std = None
    if n >= 2:
        variance = sum(((v - mean_raw) ** 2 for v in ordered), Decimal(0)) / (n - 1)
        std = q6(variance.sqrt())
    dispersion = None
    if std is not None and abs(mean_raw) >= MIN_DISPERSION_MEAN:
        dispersion = q6(std / abs(mean_raw))
    return SnapshotRow(
        stock_code=stock_code,
        metric=metric,
        fiscal_year=fiscal_year,
        asof_date=asof,
        n_brokers=n,
        mean=q6(mean_raw),
        median=q6(median),
        high=q6(ordered[-1]),
        low=q6(ordered[0]),
        std=std,
        dispersion=dispersion,
    )


def revision_events(reports: Sequence[ReportRow]) -> list[RevisionRow]:
    """All revision events implied by `reports` (spec §4.6), ordered chronologically.

    The caller feeds every report of a stock (oldest data included): the whole revision history is derived
    again on each recompute, so a late report or a re-extraction never leaves stale rows behind.
    """
    out: list[RevisionRow] = []
    last_report: dict[tuple[str, int], ReportRow] = {}
    last_forecast: dict[tuple[str, int, str, int], tuple[date, str, Decimal]] = {}
    last_target: dict[tuple[str, int], tuple[date, str, Decimal]] = {}

    for r in sorted(reports, key=lambda row: (row.report_date, row.report_id)):
        key = (r.stock_code, r.broker_id)
        previous = last_report.get(key)

        # Rating events: em_rating_norm only (pdf ratings are display-only).
        if r.em_rating_norm is not None:
            new_level = Decimal(r.em_rating_norm)
            if previous is None or (r.report_date - previous.report_date).days > RATING_LOOKBACK_DAYS:
                out.append(
                    RevisionRow(
                        report_id=r.report_id,
                        prev_report_id=None,
                        stock_code=r.stock_code,
                        broker_id=r.broker_id,
                        event_date=r.report_date,
                        kind="initiate",
                        direction="flat",
                        new_value=new_level,
                    )
                )
            elif previous.em_rating_norm is not None and previous.em_rating_norm != r.em_rating_norm:
                old_level = Decimal(previous.em_rating_norm)
                out.append(
                    RevisionRow(
                        report_id=r.report_id,
                        prev_report_id=previous.report_id,
                        stock_code=r.stock_code,
                        broker_id=r.broker_id,
                        event_date=r.report_date,
                        kind="rating_change",
                        direction="up" if new_level > old_level else "down",
                        old_value=old_level,
                        new_value=new_level,
                    )
                )

        # Target price: same direction / change_pct / flat rules as a forecast revision.
        if r.target_price is not None:
            previous_target = last_target.get(key)
            if previous_target is not None:
                gap = (r.report_date - previous_target[0]).days
                if gap <= TP_LOOKBACK_DAYS:
                    direction, change_pct = _change(r.target_price, previous_target[2])
                    out.append(
                        RevisionRow(
                            report_id=r.report_id,
                            prev_report_id=previous_target[1],
                            stock_code=r.stock_code,
                            broker_id=r.broker_id,
                            event_date=r.report_date,
                            kind="tp_change",
                            direction=direction,
                            old_value=q6(previous_target[2]),
                            new_value=q6(r.target_price),
                            change_pct=change_pct,
                        )
                    )
            last_target[key] = (r.report_date, r.report_id, r.target_price)

        # Forecasts: every metric (eps / net_profit / revenue) and every fiscal year.
        for f in effective_forecasts(r.forecasts):
            fk = (r.stock_code, r.broker_id, f.metric, f.fiscal_year)
            previous_forecast = last_forecast.get(fk)
            if previous_forecast is not None:
                gap = (r.report_date - previous_forecast[0]).days
                if gap <= REVISION_LOOKBACK_DAYS:
                    direction, change_pct = _change(f.value, previous_forecast[2])
                    out.append(
                        RevisionRow(
                            report_id=r.report_id,
                            prev_report_id=previous_forecast[1],
                            stock_code=r.stock_code,
                            broker_id=r.broker_id,
                            event_date=r.report_date,
                            kind="eps_revision",
                            metric=f.metric,
                            fiscal_year=f.fiscal_year,
                            old_value=q6(previous_forecast[2]),
                            new_value=q6(f.value),
                            change_pct=change_pct,
                            direction=direction,
                        )
                    )
            last_forecast[fk] = (r.report_date, r.report_id, f.value)

        last_report[key] = r

    return out


def _change(new: Decimal, old: Decimal) -> tuple[str, Decimal | None]:
    """``(direction, change_pct)`` of a revision; ``change_pct`` is NULL when ``|old| < 0.01``."""
    diff = new - old
    if abs(old) >= MIN_PCT_BASE:
        change_pct = diff / abs(old)
        if abs(change_pct) < FLAT_PCT:
            return "flat", q6(change_pct)
        return ("up" if diff > 0 else "down"), q6(change_pct)
    if abs(diff) < FLAT_ABS:
        return "flat", None
    return ("up" if diff > 0 else "down"), None
