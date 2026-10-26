"""pipeline storage access (SQL via core.db + text(), Mongo parsed_docs).

Every state transition is a conditional UPDATE whose row count decides whether this worker owns the report;
that is what makes concurrent downloads/parses safe without extra locks.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import text

from consensus.core import mongo
from consensus.core.db import session_scope
from consensus.core.timeutil import utcnow

STATUSES = (
    "meta_only",
    "pending",
    "downloading",
    "downloaded",
    "parsing",
    "parsed",
    "extracting",
    "extracted",
    "download_failed",
    "parse_failed",
    "extract_failed",
)

STAGES = ("index", "changes", "graph")
STAGE_STATES = ("pending", "done", "failed")

# status -> (stable status to return to, task to enqueue)
STUCK_FALLBACK = {
    "downloading": ("pending", "consensus.pipeline.download_report"),
    "parsing": ("downloaded", "consensus.pipeline.parse_report"),
    "extracting": ("parsed", "consensus.extract.extract_report"),
}
FAILED_FALLBACK = {
    "download_failed": ("pending", "consensus.pipeline.download_report"),
    "parse_failed": ("downloaded", "consensus.pipeline.parse_report"),
    "extract_failed": ("parsed", "consensus.extract.extract_report"),
}
STABLE_TASKS = {
    "pending": "consensus.pipeline.download_report",
    "downloaded": "consensus.pipeline.parse_report",
    "parsed": "consensus.extract.extract_report",
}


def _ok(rowcount: int) -> bool:
    return int(rowcount or 0) == 1


def get_report(report_id: str) -> dict[str, Any] | None:
    with session_scope() as s:
        row = (
            s.execute(text("SELECT * FROM reports WHERE report_id = :id"), {"id": report_id})
            .mappings()
            .first()
        )
    return dict(row) if row else None


def claim(report_id: str, expected: str, next_status: str) -> bool:
    """Atomically take a report from `expected` to `next_status`."""
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = :next, updated_at = :now "
                "WHERE report_id = :id AND status = :expected"
            ),
            {"id": report_id, "expected": expected, "next": next_status, "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def meta_only_candidates(cutoff: date) -> list[dict[str, Any]]:
    """Watched stocks only, inside the parse window, with a usable PDF URL, oldest first."""
    with session_scope() as s:
        rows = (
            s.execute(
                text(
                    "SELECT r.report_id, r.stock_code, r.report_date FROM reports r "
                    "WHERE r.status = 'meta_only' AND r.report_date >= :cutoff "
                    "AND r.pdf_url IS NOT NULL AND r.pdf_url <> '' "
                    "AND EXISTS (SELECT 1 FROM watchlist_items wi WHERE wi.stock_code = r.stock_code) "
                    "ORDER BY r.stock_code, r.report_date, r.report_id"
                ),
                {"cutoff": cutoff},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def mark_pending(report_id: str) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = 'pending', queued_at = :now, updated_at = :now "
                "WHERE report_id = :id AND status = 'meta_only'"
            ),
            {"id": report_id, "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def mark_download_failed(report_id: str, error: str) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = 'download_failed', attempts = attempts + 1, "
                "last_error = :error, updated_at = :now "
                "WHERE report_id = :id AND status = 'downloading'"
            ),
            {"id": report_id, "error": error[:1000], "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def mark_downloaded(report_id: str, sha256: str, size: int, object_key: str) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = 'downloaded', pdf_sha256 = :sha, pdf_size = :size, "
                "pdf_object_key = :key, attempts = 0, last_error = NULL, queued_at = :now, "
                "updated_at = :now WHERE report_id = :id AND status = 'downloading'"
            ),
            {
                "id": report_id,
                "sha": sha256,
                "size": size,
                "key": object_key,
                "now": now,
            },
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def mark_parsed(report_id: str, parser: str, page_count: int) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = 'parsed', parser = :parser, page_count = :pages, "
                "attempts = 0, last_error = NULL, index_status = 'pending', "
                "changes_status = 'pending', graph_status = 'pending', queued_at = :now, "
                "updated_at = :now WHERE report_id = :id AND status = 'parsing'"
            ),
            {"id": report_id, "parser": parser, "pages": page_count, "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def mark_parse_unavailable(report_id: str, error: str) -> bool:
    """Model server temporarily unavailable: back to downloaded, failure count untouched.

    queued_at is cleared so the next sweep can retry without waiting for the 24 h de-duplication window.
    """
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = 'downloaded', last_error = :error, queued_at = NULL, "
                "updated_at = :now WHERE report_id = :id AND status = 'parsing'"
            ),
            {"id": report_id, "error": error[:1000], "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def mark_parse_failed(report_id: str, error: str) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = 'parse_failed', attempts = attempts + 1, "
                "last_error = :error, updated_at = :now "
                "WHERE report_id = :id AND status = 'parsing'"
            ),
            {"id": report_id, "error": error[:1000], "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def find_duplicate(report_id: str, sha256: str) -> list[str]:
    """Other reports with the same PDF that already have parsed content."""
    with session_scope() as s:
        rows = s.execute(
            text(
                "SELECT report_id FROM reports WHERE pdf_sha256 = :sha AND report_id <> :id "
                "AND status IN ('parsed', 'extracted') ORDER BY updated_at DESC"
            ),
            {"sha": sha256, "id": report_id},
        ).all()
    return [str(r[0]) for r in rows]


def find_parsed_doc(report_id: str) -> dict[str, Any] | None:
    doc = mongo.get_db()[mongo.PARSED_DOCS].find_one({"_id": report_id})
    return dict(doc) if doc else None


def replace_parsed_doc(report_id: str, doc: dict[str, Any]) -> None:
    payload = dict(doc)
    payload["_id"] = report_id
    payload["created_at"] = utcnow()
    mongo.get_db()[mongo.PARSED_DOCS].replace_one({"_id": report_id}, payload, upsert=True)


def move_stuck(report_id: str, expected: str, next_status: str, cutoff: datetime) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = :next, queued_at = :now, updated_at = :now "
                "WHERE report_id = :id AND status = :expected AND updated_at < :cutoff"
            ),
            {
                "id": report_id,
                "expected": expected,
                "next": next_status,
                "cutoff": cutoff,
                "now": now,
            },
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def stuck_reports(cutoff: datetime) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = (
            s.execute(
                text(
                    "SELECT report_id, status FROM reports "
                    "WHERE status IN ('downloading', 'parsing', 'extracting') AND updated_at < :cutoff "
                    "ORDER BY updated_at, report_id"
                ),
                {"cutoff": cutoff},
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def failed_reports() -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = (
            s.execute(
                text(
                    "SELECT report_id, status FROM reports "
                    "WHERE status IN ('download_failed', 'parse_failed', 'extract_failed') "
                    "AND attempts < 3 ORDER BY updated_at, report_id"
                )
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def move_failed(report_id: str, expected: str, next_status: str) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET status = :next, queued_at = :now, updated_at = :now "
                "WHERE report_id = :id AND status = :expected AND attempts < 3"
            ),
            {"id": report_id, "expected": expected, "next": next_status, "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def stable_reports(status: str, cutoff: datetime, limit: int = 200) -> list[str]:
    """Reports in a stable status whose current task was queued before `cutoff` (or never)."""
    with session_scope() as s:
        rows = s.execute(
            text(
                "SELECT report_id FROM reports WHERE status = :status "
                "AND (queued_at IS NULL OR queued_at < :cutoff) "
                "ORDER BY stock_code, report_date, report_id LIMIT :limit"
            ),
            {"status": status, "cutoff": cutoff, "limit": limit},
        ).all()
    return [str(r[0]) for r in rows]


def touch_queued(report_id: str, status: str, cutoff: datetime) -> bool:
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                "UPDATE reports SET queued_at = :now, updated_at = :now "
                "WHERE report_id = :id AND status = :status "
                "AND (queued_at IS NULL OR queued_at < :cutoff)"
            ),
            {"id": report_id, "status": status, "cutoff": cutoff, "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


_DOWNSTREAM_STAGE = {
    "index": ("index_status", "changes_status", ""),
    "changes": ("changes_status", "index_status", "index_status = 'done'"),
    "graph": ("graph_status", "changes_status", "index_status = 'done' AND changes_status = 'done'"),
}


def downstream_reports(stage: str, cutoff: datetime, limit: int = 200) -> list[str]:
    column, _other, prerequisites = _DOWNSTREAM_STAGE[stage]
    where = f"status = 'extracted' AND {column} IN ('pending', 'failed') AND stage_attempts < 3"
    if prerequisites:
        where += f" AND {prerequisites}"
    with session_scope() as s:
        rows = s.execute(
            text(
                f"SELECT report_id FROM reports WHERE {where} AND updated_at < :cutoff "
                "ORDER BY stock_code, report_date, report_id LIMIT :limit"
            ),
            {"cutoff": cutoff, "limit": limit},
        ).all()
    return [str(r[0]) for r in rows]


def touch_downstream(stage: str, report_id: str, cutoff: datetime) -> bool:
    column, _other, prerequisites = _DOWNSTREAM_STAGE[stage]
    where = f"report_id = :id AND status = 'extracted' AND {column} IN ('pending', 'failed')"
    if prerequisites:
        where += f" AND {prerequisites}"
    now = utcnow()
    with session_scope() as s:
        n = s.execute(
            text(
                f"UPDATE reports SET queued_at = :now, updated_at = :now "
                f"WHERE {where} AND stage_attempts < 3 AND updated_at < :cutoff"
            ),
            {"id": report_id, "cutoff": cutoff, "now": now},
        ).rowcount  # type: ignore[attr-defined]
    return _ok(n)


def status_counts() -> dict[str, int]:
    with session_scope() as s:
        rows = s.execute(text("SELECT status, COUNT(*) FROM reports GROUP BY status")).all()
    return {str(r[0]): int(r[1]) for r in rows}


def stage_counts() -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = (
            s.execute(
                text(
                    "SELECT index_status, changes_status, graph_status, COUNT(*) AS n "
                    "FROM reports WHERE status = 'extracted' "
                    "GROUP BY index_status, changes_status, graph_status"
                )
            )
            .mappings()
            .all()
        )
    return [dict(r) for r in rows]


def stale_cutoff(minutes: int) -> datetime:
    return utcnow() - timedelta(minutes=minutes)
