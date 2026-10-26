"""brief storage access (SQL via core.db + text())."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError

from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.serialize import iso, jsonable
from consensus.core.timeutil import as_utc, utcnow

Row = dict[str, Any]

_ACTIVE = ("drafting", "pending_review")


def _watched_codes(session: Any, user_id: int) -> list[str]:
    rows = session.execute(
        text(
            "SELECT DISTINCT wi.stock_code FROM watchlist_items wi "
            "JOIN watchlists w ON w.id = wi.watchlist_id "
            "WHERE w.is_team = 1 OR w.owner_id = :uid ORDER BY wi.stock_code"
        ),
        {"uid": user_id},
    ).scalars()
    return [str(code) for code in rows]


def _json(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        return json.loads(value)
    return value


def _bearer(row: Any) -> Row:
    """Copy a DB row and turn JSON / datetime columns into API-friendly values."""
    out = dict(row)
    for key in ("window_start", "window_end", "created_at", "reviewed_at", "occurred_at"):
        if key in out and out[key] is not None:
            out[key] = iso(as_utc(out[key]))
    for key in ("events_json", "verification_json"):
        if key in out:
            out[key] = _json(out[key])
    if "used_fallback" in out:
        out["used_fallback"] = bool(out["used_fallback"])
    return out


def insert_brief(user_id: int, thread_id: str, window_start: datetime, window_end: datetime) -> int:
    """Insert a drafting brief; a second in-progress brief for the user -> 409 BRIEF_IN_PROGRESS."""
    now = utcnow()
    try:
        with session_scope() as session:
            result = session.execute(
                text(
                    "INSERT INTO briefs (user_id, status, thread_id, window_start, window_end, created_at, "
                    "updated_at) VALUES (:uid, 'drafting', :tid, :ws, :we, :now, :now)"
                ),
                {
                    "uid": user_id,
                    "tid": thread_id,
                    "ws": window_start.replace(tzinfo=None) if window_start.tzinfo else window_start,
                    "we": window_end.replace(tzinfo=None) if window_end.tzinfo else window_end,
                    "now": now.replace(tzinfo=None),
                },
            )
            return int(result.lastrowid)  # type: ignore[attr-defined]
    except IntegrityError as exc:
        raise AppError(
            ErrorCode.BRIEF_IN_PROGRESS, "a brief is already in progress", 409, {"user_id": user_id}
        ) from exc


def previous_published_window_end(user_id: int) -> datetime | None:
    with session_scope() as session:
        value = session.execute(
            text(
                "SELECT window_end FROM briefs WHERE user_id = :uid AND status = 'published' "
                "ORDER BY window_end DESC LIMIT 1"
            ),
            {"uid": user_id},
        ).scalar()
    return as_utc(value) if value is not None else None


def get_brief(brief_id: int) -> Row | None:
    with session_scope() as session:
        row = (
            session.execute(
                text(
                    "SELECT b.*, u.username AS username, rv.username AS reviewer_username "
                    "FROM briefs b JOIN users u ON u.id = b.user_id "
                    "LEFT JOIN users rv ON rv.id = b.reviewer_id WHERE b.id = :id"
                ),
                {"id": brief_id},
            )
            .mappings()
            .first()
        )
    return _bearer(row) if row else None


def list_briefs(
    user_id: int,
    scope: str,
    role: str,
    status: str | None,
    offset: int,
    limit: int,
) -> tuple[list[Row], int]:
    where: list[str] = []
    params: dict[str, Any] = {}
    if scope == "me":
        where.append("b.user_id = :uid")
        params["uid"] = user_id
    elif scope == "team":
        where.append("b.status = 'published'")
    elif scope == "review":
        where.append("b.status = 'pending_review'")
        if role not in ("pm", "admin"):
            where.append("b.user_id = :uid")
            params["uid"] = user_id
    else:  # pragma: no cover - FastAPI validates the enum
        where.append("1 = 0")
    if status is not None:
        where.append("b.status = :status")
        params["status"] = status
    clause = " AND ".join(where) if where else "1 = 1"

    with session_scope() as session:
        total = int(
            session.execute(text(f"SELECT COUNT(*) FROM briefs b WHERE {clause}"), params).scalar_one()
        )
        rows = (
            session.execute(
                text(
                    "SELECT b.*, u.username AS username, rv.username AS reviewer_username "
                    "FROM briefs b JOIN users u ON u.id = b.user_id "
                    "LEFT JOIN users rv ON rv.id = b.reviewer_id "
                    f"WHERE {clause} ORDER BY b.created_at DESC, b.id DESC LIMIT :limit OFFSET :offset"
                ),
                {**params, "limit": limit, "offset": offset},
            )
            .mappings()
            .all()
        )
    return [_bearer(row) for row in rows], total


def update_window_end(brief_id: int, window_end: datetime) -> None:
    with session_scope() as session:
        session.execute(
            text("UPDATE briefs SET window_end = :we, updated_at = :now WHERE id = :id"),
            {"id": brief_id, "we": window_end.replace(tzinfo=None), "now": utcnow().replace(tzinfo=None)},
        )


def mark_pending_review(
    brief_id: int,
    draft_md: str,
    events: list[dict[str, Any]],
    verification: dict[str, Any] | None,
    used_fallback: int,
) -> bool:
    """drafting -> pending_review. False when the brief is no longer drafting (idempotent on node replay)."""
    with session_scope() as session:
        rowcount = session.execute(  # type: ignore[attr-defined]
            text(
                "UPDATE briefs SET status = 'pending_review', draft_md = :md, events_json = :events, "
                "verification_json = :verification, used_fallback = :fallback, error = NULL, updated_at = :now "
                "WHERE id = :id AND status = 'drafting'"
            ),
            {
                "id": brief_id,
                "md": draft_md,
                "events": json.dumps(jsonable(events), ensure_ascii=False),
                "verification": json.dumps(jsonable(verification), ensure_ascii=False)
                if verification is not None
                else None,
                "fallback": int(used_fallback),
                "now": utcnow().replace(tzinfo=None),
            },
        ).rowcount
    return bool(rowcount)


def mark_published(
    brief_id: int, final_md: str, reviewer_id: int, reviewed_at: datetime | None = None
) -> bool:
    with session_scope() as session:
        rowcount = session.execute(  # type: ignore[attr-defined]
            text(
                "UPDATE briefs SET status = 'published', final_md = :md, reviewer_id = :rid, "
                "reviewed_at = :rat, updated_at = :now WHERE id = :id AND status = 'pending_review'"
            ),
            {
                "id": brief_id,
                "md": final_md,
                "rid": reviewer_id,
                "rat": (reviewed_at or utcnow()).replace(tzinfo=None),
                "now": utcnow().replace(tzinfo=None),
            },
        ).rowcount
    return bool(rowcount)


def mark_rejected(brief_id: int, reviewer_id: int, reviewed_at: datetime | None = None) -> bool:
    with session_scope() as session:
        rowcount = session.execute(  # type: ignore[attr-defined]
            text(
                "UPDATE briefs SET status = 'rejected', reviewer_id = :rid, reviewed_at = :rat, "
                "updated_at = :now WHERE id = :id AND status = 'pending_review'"
            ),
            {
                "id": brief_id,
                "rid": reviewer_id,
                "rat": (reviewed_at or utcnow()).replace(tzinfo=None),
                "now": utcnow().replace(tzinfo=None),
            },
        ).rowcount
    return bool(rowcount)


def mark_failed(brief_id: int, error: str, statuses: tuple[str, ...] = _ACTIVE) -> bool:
    placeholders = ", ".join(f":s{i}" for i in range(len(statuses)))
    params: dict[str, Any] = {
        "id": brief_id,
        "error": error[:1000],
        "now": utcnow().replace(tzinfo=None),
    }
    params.update({f"s{i}": status for i, status in enumerate(statuses)})
    with session_scope() as session:
        rowcount = session.execute(  # type: ignore[attr-defined]
            text(
                f"UPDATE briefs SET status = 'failed', error = :error, updated_at = :now "
                f"WHERE id = :id AND status IN ({placeholders})"
            ),
            params,
        ).rowcount
    return bool(rowcount)


def expire_pending_before(cutoff: datetime) -> list[int]:
    """Conditionally expire stale pending reviews; return only ids this caller actually changed."""
    now = utcnow().replace(tzinfo=None)
    changed: list[int] = []
    with session_scope() as session:
        ids = [
            int(value)
            for value in session.execute(
                text(
                    "SELECT id FROM briefs WHERE status = 'pending_review' AND created_at < :cutoff "
                    "ORDER BY id"
                ),
                {"cutoff": cutoff.replace(tzinfo=None)},
            ).scalars()
        ]
        for brief_id in ids:
            rowcount = session.execute(  # type: ignore[attr-defined]
                text(
                    "UPDATE briefs SET status = 'expired', updated_at = :now "
                    "WHERE id = :id AND status = 'pending_review' AND created_at < :cutoff"
                ),
                {"id": brief_id, "cutoff": cutoff.replace(tzinfo=None), "now": now},
            ).rowcount
            if rowcount:
                changed.append(brief_id)
    return changed


def fail_drafting_before(cutoff: datetime) -> list[int]:
    """Conditionally fail stale drafts; return only ids this caller actually changed."""
    now = utcnow().replace(tzinfo=None)
    changed: list[int] = []
    with session_scope() as session:
        ids = [
            int(value)
            for value in session.execute(
                text("SELECT id FROM briefs WHERE status = 'drafting' AND created_at < :cutoff ORDER BY id"),
                {"cutoff": cutoff.replace(tzinfo=None)},
            ).scalars()
        ]
        for brief_id in ids:
            rowcount = session.execute(  # type: ignore[attr-defined]
                text(
                    "UPDATE briefs SET status = 'failed', error = 'drafting timed out', updated_at = :now "
                    "WHERE id = :id AND status = 'drafting' AND created_at < :cutoff"
                ),
                {"id": brief_id, "cutoff": cutoff.replace(tzinfo=None), "now": now},
            ).rowcount
            if rowcount:
                changed.append(brief_id)
    return changed


def add_audit(
    brief_id: int,
    actor_id: int | None,
    action: str,
    *,
    before_md: str | None = None,
    after_md: str | None = None,
    comment: str | None = None,
) -> None:
    with session_scope() as session:
        session.execute(
            text(
                "INSERT INTO brief_audit (brief_id, actor_id, action, before_md, after_md, comment, occurred_at) "
                "VALUES (:bid, :actor, :action, :before, :after, :comment, :now)"
            ),
            {
                "bid": brief_id,
                "actor": actor_id,
                "action": action,
                "before": before_md,
                "after": after_md,
                "comment": comment[:1000] if comment else comment,
                "now": utcnow().replace(tzinfo=None),
            },
        )


def list_audit(brief_id: int) -> list[Row]:
    with session_scope() as session:
        rows = (
            session.execute(
                text(
                    "SELECT a.*, u.username AS actor_username FROM brief_audit a "
                    "LEFT JOIN users u ON u.id = a.actor_id WHERE a.brief_id = :id ORDER BY a.id"
                ),
                {"id": brief_id},
            )
            .mappings()
            .all()
        )
    return [_bearer(row) for row in rows]


def users_with_watchlist() -> list[int]:
    with session_scope() as session:
        return [
            int(value)
            for value in session.execute(
                text(
                    "SELECT DISTINCT u.id FROM users u WHERE u.is_active = 1 AND EXISTS ("
                    "SELECT 1 FROM watchlist_items wi JOIN watchlists w ON w.id = wi.watchlist_id "
                    "WHERE w.is_team = 1 OR w.owner_id = u.id) ORDER BY u.id"
                )
            ).scalars()
        ]


def has_brief_on_day(user_id: int, day_start: datetime, day_end: datetime) -> bool:
    with session_scope() as session:
        found = session.execute(
            text(
                "SELECT 1 FROM briefs WHERE user_id = :uid AND created_at >= :start AND created_at < :end "
                "LIMIT 1"
            ),
            {
                "uid": user_id,
                "start": day_start.replace(tzinfo=None),
                "end": day_end.replace(tzinfo=None),
            },
        ).first()
    return found is not None


def has_active_brief(user_id: int) -> bool:
    with session_scope() as session:
        found = session.execute(
            text(
                "SELECT 1 FROM briefs WHERE user_id = :uid AND status IN ('drafting','pending_review') LIMIT 1"
            ),
            {"uid": user_id},
        ).first()
    return found is not None


def max_event_created_at(user_id: int, window_start: datetime, window_end: datetime) -> datetime | None:
    """Latest created_at among the event rows used by collect_events (None with no watched stock/event)."""
    ws = window_start.replace(tzinfo=None)
    we = window_end.replace(tzinfo=None)
    with session_scope() as session:
        codes = _watched_codes(session, user_id)
        if not codes:
            return None
        queries: list[tuple[str, dict[str, Any]]] = [
            (
                "SELECT MAX(created_at) FROM revision_events "
                "WHERE stock_code IN :codes AND created_at >= :ws AND created_at <= :we",
                {},
            ),
            (
                "SELECT MAX(created_at) FROM consensus_snapshots "
                "WHERE stock_code IN :codes AND created_at >= :ws AND created_at <= :we",
                {},
            ),
            (
                "SELECT MAX(ac.created_at) FROM argument_changes ac JOIN reports r ON r.report_id = ac.report_id "
                "WHERE r.stock_code IN :codes AND ac.created_at >= :ws AND ac.created_at <= :we",
                {},
            ),
            (
                "SELECT MAX(created_at) FROM mentions WHERE verified = 1 AND created_at >= :ws AND created_at <= :we "
                "AND (stock_code IN :codes OR linked_code IN :codes)",
                {},
            ),
        ]
        values: list[datetime] = []
        for sql, extra in queries:
            value = session.execute(
                text(sql).bindparams(bindparam("codes", expanding=True)),
                {"codes": codes, "ws": ws, "we": we, **extra},
            ).scalar()
            if value is not None:
                values.append(as_utc(value))
    return max(values) if values else None
