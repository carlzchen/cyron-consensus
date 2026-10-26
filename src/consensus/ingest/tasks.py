"""ingest Celery tasks (names per contracts/tasks.yaml): universe_sync, backfill, incremental, prices_sync."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from consensus.core import jobs
from consensus.core.celery_app import celery_app
from consensus.core.config import get_settings
from consensus.core.db import session_scope
from consensus.core.log import logger
from consensus.core.tasks import enqueue
from consensus.core.timeutil import CN, today_cn, utcnow
from consensus.ingest import akshare_src, eastmoney, repo, service

INDEX_CODE = "000300"


@dataclass
class StoreStats:
    reports: int = 0
    forecasts: int = 0
    changed_dates: set[date] = field(default_factory=set)


def _parse_date(value: str | date | None, default: date) -> date:
    if value is None:
        return default
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _start_date(value: str | date | None) -> date:
    return _parse_date(value, _parse_date(get_settings().history_start, today_cn()))


def _report_changed(
    old: dict[str, Any] | None,
    old_forecasts: dict[tuple[str, int, str], Any],
    mapped: service.MappedReport,
) -> bool:
    """New report, rating change, effective target-price change or EPS change -> needs a recompute."""
    if old is None:
        return True
    if (old["em_rating_raw"], old["em_rating_norm"]) != (mapped.em_rating_raw, mapped.em_rating_norm):
        return True
    if old["broker_rating_raw"] != mapped.broker_rating_raw:
        return True
    if old["target_price_source"] != "pdf" and old["target_price"] != mapped.target_price:
        return True
    return any(old_forecasts.get((f.metric, f.fiscal_year, f.source)) != f.value for f in mapped.forecasts)


def store_reports(reports: list[eastmoney.EmReport]) -> StoreStats:
    """Map and upsert one batch of Eastmoney rows; never deletes forecasts and never changes reports.status."""
    stats = StoreStats()
    for em_report in reports:
        mapped = service.map_report(em_report)
        with session_scope() as session:
            repo.upsert_stock(session, mapped.stock_code, mapped.stock_name, mapped.exchange, mapped.industry)
            broker_id = repo.upsert_broker(session, mapped.broker_name)
            old = repo.get_report_mutable(session, mapped.report_id)
            old_forecasts = repo.forecast_map(session, mapped.report_id)
            repo.upsert_report(session, mapped, broker_id)
            analyst_ids = [
                repo.upsert_analyst(session, author.em_author_id, author.name, broker_id)
                for author in mapped.authors
            ]
            repo.upsert_report_analysts(session, mapped.report_id, analyst_ids)
            for forecast in mapped.forecasts:
                repo.upsert_forecast(session, mapped, forecast, broker_id)
        if _report_changed(old, old_forecasts, mapped):
            stats.changed_dates.add(mapped.report_date)
        stats.reports += 1
        stats.forecasts += len(mapped.forecasts)
    return stats


def _universe_sync_body() -> dict[str, Any]:
    names = akshare_src.fetch_a_code_name()
    members = akshare_src.fetch_csi300_members()
    merged: dict[str, tuple[str, bool, Decimal | None]] = {}
    for code, name in names:
        merged[code] = (name, False, None)
    for member in members:
        existing = merged.get(member.code)
        name = (existing[0] if existing else "") or member.name
        if not name:
            logger.warning("universe_sync: CSI 300 member {} has no name, skipped", member.code)
            continue
        merged[member.code] = (name, True, member.weight)
    rows = [(code, name, in_csi, weight) for code, (name, in_csi, weight) in sorted(merged.items())]
    count, alias_count = repo.sync_universe(rows)
    return {"stocks": count, "csi300": len(members), "aliases": alias_count}


def _ingest_codes(
    codes: list[str], start: date, end: date, job_id: int | None, *, recompute_all: bool = False
) -> dict[str, Any]:
    """Fetch + store every code; one bad stock is recorded in result.failed but does not fail the job.

    Backfill (recompute_all=True) enqueues recompute_stock for EVERY processed stock (AC5); incremental only for
    stocks with new reports or rating/forecast changes.
    """
    result: dict[str, Any] = {
        "stocks": len(codes),
        "reports": 0,
        "forecasts": 0,
        "per_stock": [],
        "failed": [],
    }
    total = len(codes) or 1
    for index, code in enumerate(codes, start=1):
        jobs.check_cancelled(job_id)
        entry: dict[str, Any] = {"code": code, "reports": 0, "error": None}
        try:
            reports = eastmoney.fetch_reports(code, start, end)
            stats = store_reports(reports)
        except Exception as exc:  # one stock fails (after adapter retries); keep going
            logger.warning("ingest: stock {} failed: {}", code, exc)
            entry["error"] = f"{type(exc).__name__}: {exc}"
            result["failed"].append(code)
        else:
            entry["reports"] = stats.reports
            result["reports"] += stats.reports
            result["forecasts"] += stats.forecasts
            if recompute_all or stats.changed_dates:
                recompute_start = min(stats.changed_dates) if stats.changed_dates else start
                enqueue(
                    "consensus.analytics.recompute_stock",
                    stock_code=code,
                    start=recompute_start.isoformat(),
                )
        result["per_stock"].append(entry)
        if job_id is not None:
            jobs.set_progress(job_id, int(index * 100 / total), f"{code} ({entry['reports']} reports)")
    enqueue("consensus.pipeline.enqueue_pending")
    return result


def _backfill_body(
    job_id: int | None, start: str | date | None, stock_codes: list[str] | None
) -> dict[str, Any]:
    if stock_codes is None:
        if repo.count_stocks() == 0:
            _universe_sync_body()
        codes = repo.list_csi300_codes()
    else:
        codes = list(stock_codes)
    return _ingest_codes(codes, _start_date(start), today_cn(), job_id, recompute_all=True)


def _incremental_key() -> str:
    return f"ingest_incremental:{utcnow().astimezone(CN):%Y-%m-%dT%H:%M}"


def _incremental_body(job_id: int | None, days: int) -> dict[str, Any]:
    end = today_cn()
    start = end - timedelta(days=days)
    if repo.count_stocks() == 0:
        _universe_sync_body()
    result = _ingest_codes(repo.list_csi300_codes(), start, end, job_id, recompute_all=False)
    if utcnow().astimezone(CN).hour < 12:
        enqueue("consensus.brief.generate_all")
    return result


def _prices_body(job_id: int | None, start: str | date | None) -> dict[str, Any]:
    start_date = _start_date(start)
    end = today_cn()
    codes = repo.list_csi300_codes()
    if not codes:
        _universe_sync_body()
        codes = repo.list_csi300_codes()
    result: dict[str, Any] = {
        "stocks": len(codes),
        "prices": 0,
        "index_rows": 0,
        "per_stock": [],
        "failed": [],
    }
    total = len(codes) or 1
    for index, code in enumerate(codes, start=1):
        jobs.check_cancelled(job_id)
        entry: dict[str, Any] = {"code": code, "prices": 0, "error": None}
        try:
            points = akshare_src.fetch_stock_hist(code, start_date, end)
            count = repo.upsert_prices(
                [(point.code, point.kind, point.trade_date, point.close) for point in points]
            )
        except Exception as exc:  # one stock fails; the rest of the market still syncs
            logger.warning("prices_sync: stock {} failed: {}", code, exc)
            entry["error"] = f"{type(exc).__name__}: {exc}"
            result["failed"].append(code)
        else:
            entry["prices"] = count
            result["prices"] += count
        result["per_stock"].append(entry)
        if job_id is not None:
            jobs.set_progress(job_id, int(index * 100 / (total + 1)), code)
    try:
        index_points = akshare_src.fetch_index_hist(INDEX_CODE, start_date, end)
        index_count = repo.upsert_prices(
            [(point.code, point.kind, point.trade_date, point.close) for point in index_points]
        )
    except Exception as exc:
        logger.warning("prices_sync: index {} failed: {}", INDEX_CODE, exc)
        result["index_error"] = f"{type(exc).__name__}: {exc}"
        result["failed"].append(INDEX_CODE)
    else:
        result["index_rows"] = index_count
        result["prices"] += index_count
    if job_id is not None:
        jobs.set_progress(job_id, 100, INDEX_CODE)
    return result


@celery_app.task(name="consensus.ingest.universe_sync")
def universe_sync(job_id: int | None = None) -> dict[str, Any] | None:
    return jobs.run_job(job_id, None, _universe_sync_body)


@celery_app.task(name="consensus.ingest.backfill")
def backfill(
    job_id: int | None = None, start: str | None = None, stock_codes: list[str] | None = None
) -> dict[str, Any] | None:
    return jobs.run_job(job_id, None, lambda: _backfill_body(job_id, start, stock_codes))


@celery_app.task(name="consensus.ingest.incremental")
def incremental(job_id: int | None = None, days: int = 7) -> dict[str, Any] | None:
    if job_id is None:
        job_id = jobs.create("ingest_incremental", {"days": days}, idempotency_key=_incremental_key())
    return jobs.run_job(job_id, None, lambda: _incremental_body(job_id, days))


@celery_app.task(name="consensus.ingest.prices_sync")
def prices_sync(job_id: int | None = None, start: str | None = None) -> dict[str, Any] | None:
    return jobs.run_job(job_id, None, lambda: _prices_body(job_id, start))
