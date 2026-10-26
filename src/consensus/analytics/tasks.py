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


def _mark_dirty(stock_code: str) -> None:
    """Ask the current lock holder for one more pass (also used when we ourselves must retry)."""
    get_redis().set(DIRTY_KEY.format(code=stock_code), "1", ex=LOCK_TTL_S)


def _consume_dirty(stock_code: str) -> bool:
    """Delete the dirty flag atomically; True when another caller asked for one more pass."""
    return bool(get_redis().delete(DIRTY_KEY.format(code=stock_code)))


def _dirty_pending(stock_code: str) -> bool:
    """Peek the dirty flag without deleting it (checked after the lock is released)."""
    return bool(get_redis().exists(DIRTY_KEY.format(code=stock_code)))


def recompute_locked(stock_code: str, start: date | None = None) -> bool:
    """Body shared by `recompute_stock` and `recompute_all`.

    Returns False when another worker is already recomputing this stock and this call did not compute
    anything (the dirty flag is set for the running worker).
    """
    begin = start or _default_start()
    computed = False
    while True:
        with cache.lock(f"analytics:{stock_code}", LOCK_TTL_S) as acquired:
            if not acquired:
                _mark_dirty(stock_code)
                logger.info(f"analytics: {stock_code} is already being recomputed; marked dirty")
                return computed
            # While we hold the lock, a caller that lost the race only sets dirty; re-run inside the lock.
            while True:
                _recompute_once(stock_code, begin)
                computed = True
                if not _consume_dirty(stock_code):
                    break
        # The lock is released now. A caller can have set dirty between our last consume and this release
        # (it only fails to acquire while we hold the lock), so re-check and take the lock again instead of
        # losing that update.
        if not _dirty_pending(stock_code):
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


def _write_today(stock_code: str, today: date, years: tuple[int, int, int]) -> int:
    """Write (or rewrite) the snapshot of `today` for one stock; returns the number of rows."""
    forecasts = [f for r in store.load_reports(stock_code) for f in r.forecasts]
    rows = [s for s in compute.consensus_snapshot(forecasts, today) if s.fiscal_year in years]
    store.replace_day_snapshots(stock_code, today, rows)
    cache.invalidate(f"consensus:{stock_code}")
    return len(rows)


@celery_app.task(name="consensus.analytics.snapshot_daily")
def snapshot_daily() -> int:
    """Write today's snapshot for every CSI 300 stock; returns the number of rows written.

    Takes the per-stock recompute lock: when another worker is recomputing the stock we skip it (that run
    writes today's snapshot as well) and leave the dirty flag so the holder does one more pass.
    """
    today = today_cn()
    years = compute.fy_window(today)
    written = 0
    skipped = 0
    for code in store.csi300_codes():
        with cache.lock(f"analytics:{code}", LOCK_TTL_S) as acquired:
            if not acquired:
                _mark_dirty(code)
                skipped += 1
                logger.info(f"analytics: snapshot_daily skipped {code}; a recompute holds the lock")
                continue
            written += _write_today(code, today, years)
    logger.info(f"analytics: snapshot_daily wrote {written} rows for {today} (skipped {skipped})")
    return written
