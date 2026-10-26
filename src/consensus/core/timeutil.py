"""Time helpers: store UTC, display Asia/Shanghai; report/trade dates are China dates."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")


def utcnow() -> datetime:
    return datetime.now(UTC)


def today_cn() -> date:
    return utcnow().astimezone(CN).date()


def to_cn(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(CN)


def as_utc(dt: datetime) -> datetime:
    """Naive datetimes read from MySQL DATETIME columns are UTC by convention."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
