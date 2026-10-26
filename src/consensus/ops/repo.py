"""ops storage access (SQL via core.db + text())."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from consensus.core.db import session_scope
from consensus.core.timeutil import utcnow


def get_job(job_id: int) -> dict[str, Any] | None:
    with session_scope() as s:
        row = s.execute(text("SELECT * FROM jobs WHERE id = :id"), {"id": job_id}).mappings().first()
    return dict(row) if row else None


def list_jobs(
    *, status: str | None, kind: str | None, limit: int, offset: int
) -> tuple[list[dict[str, Any]], int]:
    where = " WHERE 1 = 1"
    params: dict[str, Any] = {}
    if status is not None:
        where += " AND status = :status"
        params["status"] = status
    if kind is not None:
        where += " AND kind = :kind"
        params["kind"] = kind
    with session_scope() as s:
        total = int(s.execute(text("SELECT COUNT(*) FROM jobs" + where), params).scalar_one())
        rows = (
            s.execute(
                text(
                    "SELECT * FROM jobs"
                    + where
                    + " ORDER BY created_at DESC, id DESC LIMIT :limit OFFSET :offset"
                ),
                {**params, "limit": limit, "offset": offset},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows], total


def set_celery_task_id(job_id: int, celery_task_id: str) -> None:
    with session_scope() as s:
        s.execute(
            text("UPDATE jobs SET celery_task_id = :t WHERE id = :id"),
            {"id": job_id, "t": celery_task_id},
        )


def prepare_retry(job_id: int) -> bool:
    """failed -> queued, clearing error/progress and the previous run's timestamps."""
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE jobs SET status = 'queued', error = NULL, progress = 0, message = NULL, "
                "started_at = NULL, finished_at = NULL WHERE id = :id AND status = 'failed'"
            ),
            {"id": job_id},
        ).rowcount  # type: ignore[attr-defined]
    return bool(n)


def mark_cancelled(job_id: int) -> bool:
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE jobs SET status = 'cancelled', finished_at = :now "
                "WHERE id = :id AND status IN ('queued', 'running')"
            ),
            {"id": job_id, "now": utcnow()},
        ).rowcount  # type: ignore[attr-defined]
    return bool(n)


def mysql_data_bytes() -> int:
    with session_scope() as s:
        value = s.execute(
            text(
                "SELECT COALESCE(SUM(COALESCE(data_length, 0) + COALESCE(index_length, 0)), 0) "
                "FROM information_schema.tables WHERE table_schema = DATABASE()"
            )
        ).scalar_one()
    return int(value)


def unmapped_ratings() -> list[dict[str, Any]]:
    sql = """
        SELECT raw, source, COUNT(*) AS cnt, MIN(report_id) AS example_report_id
        FROM (
            SELECT em_rating_raw AS raw, 'eastmoney' AS source, report_id
            FROM reports
            WHERE em_rating_raw IS NOT NULL AND em_rating_raw <> '' AND em_rating_norm IS NULL
            UNION ALL
            SELECT pdf_rating_raw AS raw, 'pdf' AS source, report_id
            FROM reports
            WHERE pdf_rating_raw IS NOT NULL AND pdf_rating_raw <> '' AND pdf_rating_norm IS NULL
        ) AS unmapped
        GROUP BY raw, source
        ORDER BY cnt DESC, raw ASC, source ASC
    """
    with session_scope() as s:
        rows = s.execute(text(sql)).mappings().all()
    return [dict(r) for r in rows]
