"""Fiscal-year helpers (spec §4.4).

fy1(d): the fiscal year a reader calls "FY1" on date d (display / grouping): d.year from 1 May, else d.year - 1.
The 12-month forward blend uses the CALENDAR year of d, so it is continuous across 30 April / 1 May:
    fwd(d) = w * EPS(d.year) + (1 - w) * EPS(d.year + 1),   w = (31 Dec of d.year - d).days / 365, clipped to [0, 1].
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal


def fy1(d: date) -> int:
    return d.year if (d.month, d.day) >= (5, 1) else d.year - 1


def fwd_years(d: date) -> tuple[int, int]:
    return d.year, d.year + 1


def fwd_weight(d: date) -> Decimal:
    w = Decimal((date(d.year, 12, 31) - d).days) / Decimal(365)
    return max(Decimal(0), min(Decimal(1), w))


def fwd_value(d: date, this_year_value: Decimal, next_year_value: Decimal) -> Decimal:
    """Blend of EPS(d.year) and EPS(d.year + 1)."""
    w = fwd_weight(d)
    return w * this_year_value + (1 - w) * next_year_value
