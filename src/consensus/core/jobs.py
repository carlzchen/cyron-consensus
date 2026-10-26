"""jobs table helpers (planning/data-model.md#jobs)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from consensus.core import progress
from consensus.core.db import session_scope
from consensus.core.timeutil import utcnow

JOB_KINDS = (
    "ingest_universe",
    "ingest_backfill",
    "ingest_incremental",
    "analytics_recompute",
    "pipeline_sweep",
    "parse_report",
    "extract_report",
    "index_report",
    "changes_report",
    "graph_rebuild",
    "prices_sync",
    "brief_generate",
    "eval_run",
    "signal_run",
)


def create(
    kind: str, params: dict[str, Any], created_by: int | None = None, idempotency_key: str | None = None
) -> int:
    """Insert a queued job. With an idempotency_key that already exists, returns the existing job id."""
    if kind not in JOB_KINDS:
        raise ValueError(f"unknown job kind {kind}")
    try:
        with session_scope() as s:
            r = s.execute(
                text(
                    "INSERT INTO jobs (kind, params, idempotency_key, created_by, created_at) "
                    "VALUES (:k, :p, :i, :u, :now)"
                ),
                {
                    "k": kind,
                    "p": json.dumps(params, ensure_ascii=False, default=str),
                    "i": idempotency_key,
                    "u": created_by,
                    "now": utcnow(),
                },
            )
            return int(r.lastrowid)  # type: ignore[attr-defined]
    except IntegrityError:
        with session_scope() as s:
            return int(
                s.execute(
                    text("SELECT id FROM jobs WHERE idempotency_key = :i"), {"i": idempotency_key}
                ).scalar_one()
            )


def start(job_id: int, celery_task_id: str | None = None) -> bool:
    """queued -> running. Returns False if the job is not queued (already taken or cancelled)."""
    with session_scope() as s:
        n = s.execute(  # type: ignore[attr-defined]
            text(
                "UPDATE jobs SET status = 'running', started_at = :now, celery_task_id = "
                "COALESCE(:t, celery_task_id) WHERE id = :id AND status = 'queued'"
            ),
            {"id": job_id, "t": celery_task_id, "now": utcnow()},
        ).rowcount
    if n:
        progress.report(job_id, 0, "started")
    return bool(n)


def set_progress(job_id: int, pct: int, message: str = "") -> None:
    with session_scope() as s:
        s.execute(
            text("UPDATE jobs SET progress = :p, message = :m WHERE id = :id AND status = 'running'"),
            {"id": job_id, "p": max(0, min(100, int(pct))), "m": message[:500]},
        )
    progress.report(job_id, pct, message)


def succeed(job_id: int, result: dict[str, Any] | None = None) -> None:
    with session_scope() as s:
        s.execute(
            text(
                "UPDATE jobs SET status = 'succeeded', progress = 100, result = :r, finished_at = :now "
                "WHERE id = :id AND status = 'running'"
            ),
            {"id": job_id, "r": json.dumps(result or {}, ensure_ascii=False, default=str), "now": utcnow()},
        )
    progress.report(job_id, 100, "done", status="succeeded")


def fail(job_id: int, error: str) -> None:
    with session_scope() as s:
        s.execute(
            text(
                "UPDATE jobs SET status = 'failed', error = :e, finished_at = :now "
                "WHERE id = :id AND status IN ('queued', 'running')"
            ),
            {"id": job_id, "e": error[:2000], "now": utcnow()},
        )
    progress.report(job_id, 100, error[:200], status="failed")


def is_cancelled(job_id: int) -> bool:
    with session_scope() as s:
        return (
            s.execute(text("SELECT status FROM jobs WHERE id = :id"), {"id": job_id}).scalar() == "cancelled"
        )


class JobCancelled(Exception):
    """Raised by check_cancelled() inside a job body; run_job() turns it into a clean exit."""


def check_cancelled(job_id: int | None) -> None:
    """Call between units of work in long jobs (e.g. per stock)."""
    if job_id is not None and is_cancelled(job_id):
        raise JobCancelled(str(job_id))


def run_job(job_id: int | None, celery_task_id: str | None, body: Callable[[], dict[str, Any] | None]) -> Any:
    """Uniform job lifecycle for tasks with a job row: start -> body() -> succeed(result) | fail(error).
    job_id None (e.g. beat-triggered optional jobs) just runs body(). Cancelled jobs stop quietly; a job that is not
    queued any more (already taken / cancelled) is not run again."""
    if job_id is None:
        return body()
    if not start(job_id, celery_task_id):
        return None
    try:
        result = body()
    except JobCancelled:
        return None
    except Exception as e:
        fail(job_id, f"{type(e).__name__}: {e}")
        raise
    succeed(job_id, result or {})
    return result


def get(job_id: int) -> dict[str, Any] | None:
    with session_scope() as s:
        row = s.execute(text("SELECT * FROM jobs WHERE id = :id"), {"id": job_id}).mappings().first()
        return dict(row) if row else None
