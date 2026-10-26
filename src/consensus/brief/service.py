"""brief business logic: generation, review and API helpers."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import uuid4

from consensus.brief import flow, repo
from consensus.brief.checks import verify_brief
from consensus.core import cache
from consensus.core.auth import CurrentUser
from consensus.core.errors import AppError, ErrorCode
from consensus.core.log import logger
from consensus.core.tasks import enqueue
from consensus.core.timeutil import CN, to_cn, utcnow

PENDING_TTL = timedelta(hours=20)
DRAFTING_TTL = timedelta(minutes=30)
WATCH_WINDOW = timedelta(hours=24)
REVIEW_LOCK_TTL = 120

_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.M)
_HEADING_CODE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_HEADING_CODE_PAREN = re.compile(r"[（(](\d{6})[）)]")

Row = dict[str, Any]


def _events(row: Row) -> list[dict[str, Any]]:
    value = row.get("events_json")
    if isinstance(value, str):
        value = json.loads(value)
    return list(value or [])


def _not_found(brief_id: int) -> AppError:
    return AppError(ErrorCode.BRIEF_NOT_FOUND, "brief not found", 404, {"brief_id": brief_id})


def _not_pending(brief_id: int) -> AppError:
    return AppError(ErrorCode.BRIEF_NOT_PENDING, "brief is not pending review", 409, {"brief_id": brief_id})


def _can_view(row: Row, user: CurrentUser) -> bool:
    return int(row["user_id"]) == user.id or user.role in ("pm", "admin") or row["status"] == "published"


def _summary(row: Row) -> Row:
    return {
        "id": int(row["id"]),
        "user_id": int(row["user_id"]),
        "username": row["username"],
        "status": row["status"],
        "window_start": row["window_start"],
        "window_end": row["window_end"],
        "created_at": row["created_at"],
        "reviewed_at": row["reviewed_at"],
        "reviewer_username": row["reviewer_username"],
        "used_fallback": bool(row["used_fallback"]),
    }


def _detail(row: Row) -> Row:
    return {
        **_summary(row),
        "draft_md": row["draft_md"],
        "final_md": row["final_md"],
        "events": _events(row),
        "verification": row["verification_json"],
        "error": row["error"],
    }


def summary(row: Row) -> Row:
    """Public BriefSummary payload for a repo row (used by POST /briefs)."""
    return _summary(row)


def create_brief(user_id: int) -> Row:
    """Insert a drafting brief and enqueue the LangGraph task (manual POST /briefs and generate_all share this)."""
    now = utcnow()
    start = repo.previous_published_window_end(user_id) or (now - WATCH_WINDOW)
    if start >= now:
        start = now - timedelta(microseconds=1)
    thread_id = f"brief-{uuid4().hex}"
    brief_id = repo.insert_brief(user_id, thread_id, start, now)
    enqueue("consensus.brief.generate_for_user", brief_id=brief_id)
    row = repo.get_brief(brief_id)
    if row is None:  # pragma: no cover - just inserted
        raise _not_found(brief_id)
    return row


def list_briefs(user: CurrentUser, scope: str, status: str | None, page: int, size: int) -> dict[str, Any]:
    rows, total = repo.list_briefs(user.id, scope, user.role, status, (page - 1) * size, size)
    return {"items": [_summary(row) for row in rows], "total": total, "page": page, "size": size}


def get_brief(brief_id: int, user: CurrentUser) -> Row:
    row = repo.get_brief(brief_id)
    if row is None or not _can_view(row, user):
        raise _not_found(brief_id)
    return _detail(row)


def get_audit(brief_id: int, user: CurrentUser) -> list[Row]:
    row = repo.get_brief(brief_id)
    if row is None or not _can_view(row, user):
        raise _not_found(brief_id)
    return [
        {
            "id": int(entry["id"]),
            "actor_username": entry["actor_username"],
            "action": entry["action"],
            "comment": entry["comment"],
            "occurred_at": entry["occurred_at"],
            "before_md": entry["before_md"],
            "after_md": entry["after_md"],
        }
        for entry in repo.list_audit(brief_id)
    ]


def export_markdown(brief_id: int, user: CurrentUser) -> str:
    row = repo.get_brief(brief_id)
    if row is None or row["status"] != "published" or not _can_view(row, user):
        raise _not_found(brief_id)
    return str(row["final_md"] or "")


def _invalid_headings(markdown: str, events: list[dict[str, Any]]) -> list[str]:
    """``##`` headings without a stock code that belongs to this brief (preamble is the global summary)."""
    allowed = {str(event.get("stock_code")) for event in events}
    bad: list[str] = []
    for match in _HEADING.finditer(markdown):
        title = match.group(1).strip()
        found = _HEADING_CODE_PAREN.search(title) or _HEADING_CODE.search(title)
        if found is None or found.group(1) not in allowed:
            bad.append(title)
    return bad


def _check_edit(final_md: str | None, events: list[dict[str, Any]]) -> str:
    if final_md is None or not final_md.strip():
        raise AppError(ErrorCode.VALIDATION_ERROR, "final_md is required for edit_approve", 422)
    bad_headings = _invalid_headings(final_md, events)
    if bad_headings:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "every ## section must name a stock that has events in this brief",
            422,
            {"headings": bad_headings},
        )
    verification = verify_brief(final_md, events, None)
    if not verification["ok"]:
        raise AppError(
            ErrorCode.BRIEF_NUMBER_MISMATCH,
            "edited markdown contains numbers or citations not supported by the events",
            422,
            {
                "numbers": verification["unverified_numbers"],
                "citations": verification["bad_citations"],
            },
        )
    return final_md


def review_brief(
    brief_id: int, user: CurrentUser, action: str, final_md: str | None, comment: str | None
) -> Row:
    row = repo.get_brief(brief_id)
    if row is None:
        raise _not_found(brief_id)
    if int(row["user_id"]) != user.id and user.role != "pm":
        raise AppError(ErrorCode.FORBIDDEN, "only the owner or a pm may review this brief", 403)
    if row["status"] != "pending_review":
        raise _not_pending(brief_id)

    # Claim the review atomically so two concurrent approvals cannot both write audit rows.
    with cache.lock(f"brief-review:{brief_id}", ttl=REVIEW_LOCK_TTL) as claimed:
        if not claimed:
            raise _not_pending(brief_id)
        row = repo.get_brief(brief_id)
        if row is None:
            raise _not_found(brief_id)
        if row["status"] != "pending_review":
            raise _not_pending(brief_id)
        if action == "edit_approve":
            _check_edit(final_md, _events(row))

        flow.resume_brief(
            str(row["thread_id"]),
            {
                "action": action,
                "final_md": final_md,
                "comment": comment,
                "reviewer_id": user.id,
            },
        )

    updated = repo.get_brief(brief_id)
    if updated is None:  # pragma: no cover - row cannot disappear
        raise _not_found(brief_id)
    return _detail(updated)


def _cn_day_bounds(now: datetime) -> tuple[datetime, datetime]:
    local = to_cn(now)
    start_local = datetime.combine(local.date(), time.min, tzinfo=CN)
    start = start_local.astimezone(UTC)
    return start, start + timedelta(days=1)


def generate_all() -> int:
    """Morning sweep: expire stale reviews, fail stuck drafts, then start today's brief per active user."""
    now = utcnow()
    for brief_id in repo.expire_pending_before(now - PENDING_TTL):
        repo.add_audit(brief_id, None, "fail", comment="expired")
    for brief_id in repo.fail_drafting_before(now - DRAFTING_TTL):
        repo.add_audit(brief_id, None, "fail", comment="timeout")

    day_start, day_end = _cn_day_bounds(now)
    created = 0
    for user_id in repo.users_with_watchlist():
        if repo.has_brief_on_day(user_id, day_start, day_end):
            continue
        if repo.has_active_brief(user_id):
            continue
        try:
            create_brief(user_id)
        except AppError as exc:
            if exc.code == ErrorCode.BRIEF_IN_PROGRESS:
                continue
            raise
        created += 1
    return created


def run_generation(brief_id: int) -> int | None:
    """Celery task body: run the graph up to the review interrupt."""
    row = repo.get_brief(brief_id)
    if row is None or row["status"] != "drafting":
        return None
    try:
        flow.start_brief(brief_id, str(row["thread_id"]))
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        if repo.mark_failed(brief_id, message):
            repo.add_audit(brief_id, None, "fail", comment=message)
        logger.exception("brief {} generation failed", brief_id)
        raise
    return brief_id
