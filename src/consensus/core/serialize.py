"""JSON helpers: Decimal -> plain string (no exponent), datetimes -> ISO 8601 UTC with Z."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from consensus.core.timeutil import as_utc


def dec(v: Decimal | int | float | str | None, places: int | None = None) -> str | None:
    if v is None:
        return None
    d = v if isinstance(v, Decimal) else Decimal(str(v))
    if places is not None:
        d = d.quantize(Decimal(1).scaleb(-places))
    s = format(d.normalize(), "f") if places is None else format(d, "f")
    return "0" if s in ("-0", "") else s


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return as_utc(dt).isoformat().replace("+00:00", "Z")


def jsonable(v: Any) -> Any:
    """Recursively convert Decimal/date/datetime for JSON columns and API payloads."""
    if isinstance(v, Decimal):
        return dec(v)
    if isinstance(v, datetime):
        return iso(v)
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: jsonable(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [jsonable(x) for x in v]
    return v
