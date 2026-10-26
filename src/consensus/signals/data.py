"""Read the signal-study panels from MySQL (spec §4.7): snapshots, revision events and prices.

Target fiscal year rule (README 「评审修订」, spec §4.7):
  * rev_mom uses the same calendar-year pair (t.year, t.year + 1) at both t and t-63,
    each blended with its own date weight; rev_mom = fwd(t) / fwd(t-63) - 1.
    The blended pair is only used when BOTH years have >= 3 brokers at BOTH dates.
  * if either calendar year is missing, fall back to the earliest fiscal year >= FY1(t)
    that has >= 3 brokers at BOTH t and t-63, and use that single year at both dates.
  * |fwd(t-63)| < 0.01 -> that stock has no signal in that month.
  * breadth counts eps revisions with fiscal_year = t.year over the last 63 trading days;
    fewer than 3 revisions -> no signal.
Cross-sections always use the CURRENT CSI 300 constituents (no historical membership).
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
from sqlalchemy import bindparam, text

from consensus.core import fiscal
from consensus.core.db import session_scope
from consensus.core.tradedays import trading_days

INDEX_CODE = "000300"
REV_MOM_LOOKBACK = 63
BREADTH_WINDOW = 63
MIN_FWD_BASE = 0.01
MIN_BREADTH_REVISIONS = 3
FALLBACK_MIN_BROKERS = 3


# ------------------------------------------------------------------ calendar / universe
def index_bounds() -> tuple[date, date] | None:
    with session_scope() as s:
        row = s.execute(
            text("SELECT MIN(trade_date), MAX(trade_date) FROM prices WHERE kind = 'index' AND code = :code"),
            {"code": INDEX_CODE},
        ).one()
    if row[0] is None or row[1] is None:
        return None
    return row[0], row[1]


def load_calendar() -> list[date]:
    """Trading calendar = distinct CSI 300 index closes (core.tradedays)."""
    bounds = index_bounds()
    if bounds is None:
        return []
    return trading_days(bounds[0], bounds[1])


def current_csi300() -> list[str]:
    with session_scope() as s:
        rows = s.execute(text("SELECT code FROM stocks WHERE in_csi300 = 1 ORDER BY code")).all()
    return [str(r[0]) for r in rows]


def month_end_pairs(
    days: list[date], date_from: date | None = None, date_to: date | None = None
) -> list[tuple[date, date]]:
    """(month-end t, next month-end) pairs whose t lies in [date_from, date_to]."""
    by_month: dict[tuple[int, int], date] = {}
    for d in sorted(days):
        by_month[(d.year, d.month)] = d
    keys = sorted(by_month)
    out: list[tuple[date, date]] = []
    for i, key in enumerate(keys[:-1]):
        t = by_month[key]
        if date_from is not None and t < date_from:
            continue
        if date_to is not None and t > date_to:
            continue
        out.append((t, by_month[keys[i + 1]]))
    return out


# ------------------------------------------------------------------ reads
def latest_snapshots(asof: date) -> dict[tuple[str, int], tuple[float, int]]:
    """Latest eps snapshot per (current CSI 300 stock, fiscal year) with asof <= ``asof``."""
    with session_scope() as s:
        rows = s.execute(
            text(
                "SELECT stock_code, fiscal_year, mean, n_brokers FROM ("
                "  SELECT cs.stock_code, cs.fiscal_year, cs.mean, cs.n_brokers,"
                "         ROW_NUMBER() OVER (PARTITION BY cs.stock_code, cs.fiscal_year"
                "                            ORDER BY cs.asof_date DESC, cs.id DESC) AS rn"
                "  FROM consensus_snapshots cs"
                "  JOIN stocks st ON st.code = cs.stock_code AND st.in_csi300 = 1"
                "  WHERE cs.metric = 'eps' AND cs.asof_date <= :d"
                ") x WHERE rn = 1"
            ),
            {"d": asof},
        ).all()
    return {(str(r[0]), int(r[1])): (float(r[2]), int(r[3])) for r in rows}


def _closes(codes: list[str], dates: list[date]) -> dict[tuple[str, date], float]:
    if not codes or not dates:
        return {}
    stmt = text(
        "SELECT code, trade_date, close_qfq FROM prices "
        "WHERE kind = 'stock' AND code IN :codes AND trade_date IN :dates"
    ).bindparams(bindparam("codes", expanding=True), bindparam("dates", expanding=True))
    with session_scope() as s:
        rows = s.execute(stmt, {"codes": codes, "dates": dates}).all()
    return {(str(r[0]), r[1]): float(r[2]) for r in rows}


def _forward_return(closes: dict[tuple[str, date], float], code: str, t: date, next_t: date) -> float | None:
    p0 = closes.get((code, t))
    p1 = closes.get((code, next_t))
    if not p0 or not p1 or p0 <= 0:
        return None
    return p1 / p0 - 1.0


def _blend(
    when: date,
    values: dict[int, float],
    years: tuple[int, int],
) -> float:
    weight = float(fiscal.fwd_weight(when))
    return weight * values[years[0]] + (1.0 - weight) * values[years[1]]


def _fallback_year(
    code: str,
    t: date,
    snap_t: dict[tuple[str, int], tuple[float, int]],
    snap_lookback: dict[tuple[str, int], tuple[float, int]],
) -> int | None:
    years = {fy for (c, fy) in list(snap_t) + list(snap_lookback) if c == code and fy >= fiscal.fy1(t)}
    for fy in sorted(years):
        a = snap_t.get((code, fy))
        b = snap_lookback.get((code, fy))
        if a is None or b is None:
            continue
        if a[1] >= FALLBACK_MIN_BROKERS and b[1] >= FALLBACK_MIN_BROKERS:
            return fy
    return None


def rev_mom_panel(date_from: date | None = None, date_to: date | None = None) -> pd.DataFrame:
    """Monthly revision-momentum panel: month, stock_code, signal, fwd_ret, fy."""
    days = load_calendar()
    if not days:
        return pd.DataFrame(columns=["month", "stock_code", "signal", "fwd_ret", "fy"])
    pos = {d: i for i, d in enumerate(days)}
    codes = current_csi300()
    rows: list[dict[str, Any]] = []

    for t, next_t in month_end_pairs(days, date_from, date_to):
        i = pos[t]
        if i < REV_MOM_LOOKBACK:
            continue
        lookback = days[i - REV_MOM_LOOKBACK]
        snap_t = latest_snapshots(t)
        snap_l = latest_snapshots(lookback)
        closes = _closes(codes, [t, next_t])
        years = (t.year, t.year + 1)
        month = f"{t.year:04d}-{t.month:02d}"

        for code in codes:
            pair_t = {y: snap_t[(code, y)][0] for y in years if (code, y) in snap_t}
            pair_l = {y: snap_l[(code, y)][0] for y in years if (code, y) in snap_l}
            used_fy: int
            if len(pair_t) == 2 and len(pair_l) == 2:
                # The blended pair is only usable when BOTH fiscal years have >= 3 brokers
                # at BOTH t and t-63; otherwise this stock has no signal in this month.
                covered = all(
                    snap_t[(code, y)][1] >= FALLBACK_MIN_BROKERS
                    and snap_l[(code, y)][1] >= FALLBACK_MIN_BROKERS
                    for y in years
                )
                if not covered:
                    continue
                fwd_t = _blend(t, pair_t, years)
                fwd_l = _blend(lookback, pair_l, years)
                used_fy = t.year
            else:
                used_fy = _fallback_year(code, t, snap_t, snap_l) or 0
                if not used_fy:
                    continue
                fwd_t = snap_t[(code, used_fy)][0]
                fwd_l = snap_l[(code, used_fy)][0]

            if abs(fwd_l) < MIN_FWD_BASE:
                continue
            signal = fwd_t / fwd_l - 1.0
            fwd_ret = _forward_return(closes, code, t, next_t)
            if fwd_ret is None:
                continue
            rows.append(
                {
                    "month": month,
                    "stock_code": code,
                    "signal": signal,
                    "fwd_ret": fwd_ret,
                    "fy": used_fy,
                }
            )
    return pd.DataFrame(rows, columns=["month", "stock_code", "signal", "fwd_ret", "fy"])


def breadth_panel(date_from: date | None = None, date_to: date | None = None) -> pd.DataFrame:
    """Monthly breadth panel: month, stock_code, signal, fwd_ret, fy (= t.year)."""
    days = load_calendar()
    if not days:
        return pd.DataFrame(columns=["month", "stock_code", "signal", "fwd_ret", "fy"])
    pos = {d: i for i, d in enumerate(days)}
    codes = current_csi300()
    rows: list[dict[str, Any]] = []

    for t, next_t in month_end_pairs(days, date_from, date_to):
        i = pos[t]
        start = days[max(0, i - BREADTH_WINDOW + 1)]
        with session_scope() as s:
            rev_rows = s.execute(
                text(
                    "SELECT re.stock_code, re.direction, COUNT(*) AS c"
                    " FROM revision_events re"
                    " JOIN stocks st ON st.code = re.stock_code AND st.in_csi300 = 1"
                    " WHERE re.kind = 'eps_revision' AND re.metric = 'eps'"
                    "   AND re.fiscal_year = :fy AND re.event_date BETWEEN :a AND :t"
                    " GROUP BY re.stock_code, re.direction"
                ),
                {"fy": t.year, "a": start, "t": t},
            ).all()
        counts: dict[str, dict[str, int]] = {}
        for code, direction, c in rev_rows:
            counts.setdefault(str(code), {})[str(direction)] = int(c)

        closes = _closes(codes, [t, next_t])
        month = f"{t.year:04d}-{t.month:02d}"
        for code in codes:
            by_dir = counts.get(code)
            if not by_dir:
                continue
            total = sum(by_dir.values())
            if total < MIN_BREADTH_REVISIONS:
                continue
            signal = (by_dir.get("up", 0) - by_dir.get("down", 0)) / total
            fwd_ret = _forward_return(closes, code, t, next_t)
            if fwd_ret is None:
                continue
            rows.append(
                {
                    "month": month,
                    "stock_code": code,
                    "signal": signal,
                    "fwd_ret": fwd_ret,
                    "fy": t.year,
                }
            )
    return pd.DataFrame(rows, columns=["month", "stock_code", "signal", "fwd_ret", "fy"])


def upgrade_events(date_from: date | None = None, date_to: date | None = None) -> pd.DataFrame:
    """rating_change / direction=up events for current CSI 300 stocks."""
    days = load_calendar()
    if not days:
        return pd.DataFrame(columns=["stock_code", "event_date"])
    start = date_from or days[0]
    end = date_to or days[-1]
    with session_scope() as s:
        rows = s.execute(
            text(
                "SELECT re.stock_code, re.event_date FROM revision_events re"
                " JOIN stocks st ON st.code = re.stock_code AND st.in_csi300 = 1"
                " WHERE re.kind = 'rating_change' AND re.direction = 'up'"
                "   AND re.event_date BETWEEN :a AND :b"
                " ORDER BY re.stock_code, re.event_date"
            ),
            {"a": start, "b": end},
        ).all()
    return pd.DataFrame(rows, columns=["stock_code", "event_date"])


def event_prices(codes: list[str], days: list[date]) -> pd.DataFrame:
    """Daily stock closes plus the CSI 300 index for the event window."""
    if not days:
        return pd.DataFrame(columns=["code", "trade_date", "close"])
    wanted = sorted({*codes, INDEX_CODE})
    stmt = text(
        "SELECT code, trade_date, close_qfq FROM prices WHERE code IN :codes AND trade_date BETWEEN :a AND :b"
    ).bindparams(bindparam("codes", expanding=True))
    with session_scope() as s:
        rows = s.execute(stmt, {"codes": wanted, "a": days[0], "b": days[-1]}).all()
    return pd.DataFrame(
        [(str(r[0]), r[1], float(r[2])) for r in rows],
        columns=["code", "trade_date", "close"],
    )
