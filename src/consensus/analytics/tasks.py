"""analytics Celery tasks (names per contracts/tasks.yaml).

- ``consensus.analytics.recompute_stock(stock_code, start=None)``: rebuild the stock's revision events and its
  snapshot series for every trading day in ``[start or CC_HISTORY_START, today_cn]``. Guarded by the Redis lock
  ``analytics:{code}`` for 900 s: a caller that cannot take the lock only sets ``dirty:analytics:{code}`` and
  returns; the lock holder checks (and deletes) that flag before releasing and runs the body once more, so a
  forecast written during a recompute still lands in the snapshots (README 评审修订).
- ``consensus.analytics.recompute_all(job_id, start=None)``: the same body for every CSI 300 stock, with job
  progress (`core.jobs`); it calls the function directly instead of enqueuing per-stock tasks.
- ``consensus.analytics.snapshot_daily()``: beat 19:40 — write ``asof = today_cn`` for every CSI 300 stock, even
  when the stock has no new report today (the 90-day window keeps its older forecasts). Revision events are not
  touched.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from consensus.analytics import compute, store
from consensus.core import cache, jobs
from consensus.core.cache import get_redis
from consensus.core.celery_app import celery_app
from consensus.core.config import get_settings
from consensus.core.log import logger
from consensus.core.timeutil import today_cn

#: Lock lifetime of one stock recompute (README 评审修订).
LOCK_TTL_S = 900
#: Set by a caller that lost the lock; consumed by the holder before it releases the lock.
DIRTY_KEY = "dirty:analytics:{code}"


def _default_start() -> date:
    return date.fromisoformat(get_settings().history_start)


def _as_date(value: str | date | None) -> date:
    if value is None:
        return _default_start()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _snapshots(reports: list[compute.ReportRow], start: date, end: date) -> list[compute.SnapshotRow]:
    """Snapshots for every trading day in [start, end], restricted to FY1..FY1+2 of each day."""
    # A forecast can only be in a window when start - 90 < report_date <= end; drop the rest up front.
    earliest = start - timedelta(days=compute.WINDOW_DAYS)
    forecasts = [f for r in reports for f in r.forecasts if earliest < f.report_date <= end]
    rows: list[compute.SnapshotRow] = []
    for day in store.trading_days(start, end):
        years = compute.fy_window(day)
        rows += [s for s in compute.consensus_snapshot(forecasts, day) if s.fiscal_year in years]
    return rows


def _recompute_once(stock_code: str, start: date) -> None:
    end = today_cn()
    reports = store.load_reports(stock_code)
    revisions = compute.revision_events(reports)
    snapshots = _snapshots(reports, start, end)
    store.replace_stock(stock_code, start, snapshots, revisions)
    cache.invalidate(f"consensus:{stock_code}")


def _consume_dirty(stock_code: str) -> bool:
    """Delete the dirty flag atomically; True when another caller asked for one more pass."""
    return bool(get_redis().delete(DIRTY_KEY.format(code=stock_code)))


def recompute_locked(stock_code: str, start: date | None = None) -> bool:
    """Body shared by `recompute_stock` and `recompute_all`.

    Returns False when another worker is already recomputing this stock (the dirty flag is set for it).
    """
    begin = start or _default_start()
    with cache.lock(f"analytics:{stock_code}", LOCK_TTL_S) as acquired:
        if not acquired:
            get_redis().set(DIRTY_KEY.format(code=stock_code), "1", ex=LOCK_TTL_S)
            logger.info(f"analytics: {stock_code} is already being recomputed; marked dirty")
            return False
        while True:
            _recompute_once(stock_code, begin)
            if not _consume_dirty(stock_code):
                return True


@celery_app.task(name="consensus.analytics.recompute_stock")
def recompute_stock(stock_code: str, start: str | None = None) -> bool:
    return recompute_locked(stock_code, _as_date(start))


@celery_app.task(name="consensus.analytics.recompute_all")
def recompute_all(job_id: int, start: str | None = None) -> None:
    begin = _as_date(start)

    def body() -> dict[str, Any]:
        codes = store.csi300_codes()
        done = 0
        for code in codes:
            jobs.check_cancelled(job_id)
            recompute_locked(code, begin)
            done += 1
            jobs.set_progress(job_id, int(done * 100 / max(1, len(codes))), f"{code} {done}/{len(codes)}")
        return {"stocks": done}

    jobs.run_job(job_id, None, body)


@celery_app.task(name="consensus.analytics.snapshot_daily")
def snapshot_daily() -> int:
    """Write today's snapshot for every CSI 300 stock; returns the number of rows written."""
    today = today_cn()
    years = compute.fy_window(today)
    written = 0
    for code in store.csi300_codes():
        forecasts = [f for r in store.load_reports(code) for f in r.forecasts]
        rows = [s for s in compute.consensus_snapshot(forecasts, today) if s.fiscal_year in years]
        store.replace_day_snapshots(code, today, rows)
        cache.invalidate(f"consensus:{code}")
        written += len(rows)
    logger.info(f"analytics: snapshot_daily wrote {written} rows for {today}")
    return written
