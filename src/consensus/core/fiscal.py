"""FY1 and 12-month forward weights (spec §4.4)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal


def fy1(d: date) -> int:
    return d.year if (d.month, d.day) >= (5, 1) else d.year - 1


def fwd_weight(d: date) -> Decimal:
    """Weight of FY1 in the 12-month forward blend: days to FY1 year end / 365, clipped to [0, 1]."""
    end = date(fy1(d), 12, 31)
    w = Decimal((end - d).days) / Decimal(365)
    return max(Decimal(0), min(Decimal(1), w))


def fwd_value(d: date, fy1_value: Decimal, fy2_value: Decimal) -> Decimal:
    w = fwd_weight(d)
    return w * fy1_value + (1 - w) * fy2_value
