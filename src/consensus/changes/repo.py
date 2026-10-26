"""SQL access for changes: reports, points, argument_changes, brokers (SQLAlchemy Core + text())."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import bindparam, text

from consensus.core.db import session_scope
from consensus.core.timeutil import utcnow

PREV_WINDOW_DAYS = 365

_REPORT_COLS = "report_id, stock_code, broker_id, report_date, status, index_status, changes_status"
_POINT_COLS = "point_id, report_id, stock_code, broker_id, report_date, idx, kind, text, quote, page"


def load_report(report_id: str) -> dict[str, Any] | None:
    with session_scope() as s:
        row = (
            s.execute(
                text(f"SELECT {_REPORT_COLS} FROM reports WHERE report_id = :rid"),
                {"rid": report_id},
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


def previous_report(report: dict[str, Any]) -> dict[str, Any] | None:
    """Nearest earlier extracted+indexed report of the same broker/stock within 365 days."""
    cutoff = report["report_date"] - timedelta(days=PREV_WINDOW_DAYS)
    with session_scope() as s:
        row = (
            s.execute(
                text(
                    f"SELECT {_REPORT_COLS} FROM reports "
                    "WHERE broker_id = :broker AND stock_code = :stock AND report_date < :day "
                    "AND report_date >= :cutoff AND status = 'extracted' AND index_status = 'done' "
                    "ORDER BY report_date DESC, report_id DESC LIMIT 1"
                ),
                {
                    "broker": report["broker_id"],
                    "stock": report["stock_code"],
                    "day": report["report_date"],
                    "cutoff": cutoff,
                },
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


def successor_report(report: dict[str, Any]) -> dict[str, Any] | None:
    """Nearest later extracted+indexed report of the same broker/stock within 365 days."""
    cutoff = report["report_date"] + timedelta(days=PREV_WINDOW_DAYS)
    with session_scope() as s:
        row = (
            s.execute(
                text(
                    f"SELECT {_REPORT_COLS} FROM reports "
                    "WHERE broker_id = :broker AND stock_code = :stock AND report_date > :day "
                    "AND report_date <= :cutoff AND status = 'extracted' AND index_status = 'done' "
                    "ORDER BY report_date ASC, report_id ASC LIMIT 1"
                ),
                {
                    "broker": report["broker_id"],
                    "stock": report["stock_code"],
                    "day": report["report_date"],
                    "cutoff": cutoff,
                },
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


def verified_points(report_id: str) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            text(f"SELECT {_POINT_COLS} FROM points WHERE report_id = :rid AND verified = 1 ORDER BY idx"),
            {"rid": report_id},
        ).mappings()
        return [dict(r) for r in rows]


def points_by_ids(point_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    if not point_ids:
        return {}
    stmt = text(f"SELECT {_POINT_COLS} FROM points WHERE point_id IN :ids").bindparams(
        bindparam("ids", expanding=True)
    )
    with session_scope() as s:
        rows = s.execute(stmt, {"ids": list(point_ids)}).mappings()
        return {str(r["point_id"]): dict(r) for r in rows}


def replace_changes(report_id: str, rows: Sequence[dict[str, Any]]) -> None:
    """Delete this report's old change rows and insert the new ones, then mark changes done (one transaction)."""
    sql = (
        "INSERT INTO argument_changes (report_id, prev_report_id, change_key, point_id, prev_point_id, "
        "prev_kind, prev_text, prev_quote, prev_page, label, rerank_score, is_unique_view, baseline, created_at) "
        "VALUES (:report_id, :prev_report_id, :change_key, :point_id, :prev_point_id, :prev_kind, :prev_text, "
        ":prev_quote, :prev_page, :label, :rerank_score, :is_unique_view, :baseline, :created_at)"
    )
    now = utcnow()
    with session_scope() as s:
        s.execute(text("DELETE FROM argument_changes WHERE report_id = :rid"), {"rid": report_id})
        if rows:
            s.execute(text(sql), list(rows))
        s.execute(
            text("UPDATE reports SET changes_status = 'done', updated_at = :now WHERE report_id = :rid"),
            {"now": now, "rid": report_id},
        )


def mark_failed(report_id: str) -> None:
    with session_scope() as s:
        s.execute(
            text(
                "UPDATE reports SET changes_status = 'failed', stage_attempts = stage_attempts + 1, "
                "updated_at = :now WHERE report_id = :rid"
            ),
            {"now": utcnow(), "rid": report_id},
        )


def mark_pending(report_id: str) -> None:
    now = utcnow()
    with session_scope() as s:
        s.execute(
            text(
                "UPDATE reports SET changes_status = 'pending', queued_at = :now, updated_at = :now "
                "WHERE report_id = :rid"
            ),
            {"now": now, "rid": report_id},
        )


def baseline_is_report(report_id: str, prev_report_id: str) -> bool:
    """True when `report_id`'s stored changes were computed against `prev_report_id`."""
    with session_scope() as s:
        hit = s.execute(
            text(
                "SELECT 1 FROM argument_changes WHERE report_id = :rid AND baseline = 'prev' "
                "AND prev_report_id = :prev LIMIT 1"
            ),
            {"rid": report_id, "prev": prev_report_id},
        ).first()
    return hit is not None


def has_verified_points(report_id: str) -> bool:
    with session_scope() as s:
        hit = s.execute(
            text("SELECT 1 FROM points WHERE report_id = :r AND verified = 1 LIMIT 1"),
            {"r": report_id},
        ).first()
    return hit is not None


def stock_exists(stock_code: str) -> bool:
    with session_scope() as s:
        hit = s.execute(text("SELECT 1 FROM stocks WHERE code = :code"), {"code": stock_code}).first()
    return hit is not None


def unique_views(stock_code: str, since: date, until: date) -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            text(
                "SELECT p.point_id, p.report_id, p.broker_id, b.name AS broker_name, p.report_date, "
                "p.kind, p.text, p.quote, p.page "
                "FROM points p "
                "JOIN argument_changes ac ON ac.point_id = p.point_id "
                "JOIN brokers b ON b.id = p.broker_id "
                "WHERE p.stock_code = :code AND ac.is_unique_view = 1 "
                "AND p.report_date >= :since AND p.report_date <= :until "
                "ORDER BY p.report_date DESC, p.report_id DESC, p.point_id"
            ),
            {"code": stock_code, "since": since, "until": until},
        ).mappings()
        return [dict(r) for r in rows]
