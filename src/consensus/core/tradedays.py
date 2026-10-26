"""Trading calendar: dates with a CSI 300 index close in `prices`; weekdays if prices are empty (spec, data-model#prices)."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import text

from consensus.core.db import session_scope


def trading_days(start: date, end: date) -> list[date]:
    with session_scope() as s:
        rows = s.execute(
            text(
                "SELECT trade_date FROM prices WHERE kind = 'index' AND code = '000300' "
                "AND trade_date BETWEEN :a AND :b ORDER BY trade_date"
            ),
            {"a": start, "b": end},
        ).all()
        any_price = rows or s.execute(text("SELECT 1 FROM prices WHERE kind = 'index' LIMIT 1")).first()
    if any_price:
        return [r[0] for r in rows]
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def next_trading_day(d: date, days: list[date]) -> date | None:
    """First trading day >= d in the (sorted) list."""
    for x in days:
        if x >= d:
            return x
    return None
