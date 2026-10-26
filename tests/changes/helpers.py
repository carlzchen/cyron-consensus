"""Test helpers for the changes module: seed MySQL reports/points and the Milvus points collection."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import text

from consensus.core import vector
from consensus.core.db import session_scope
from consensus.core.testing import factories
from consensus.core.timeutil import utcnow


def make_report(
    stock_code: str,
    broker_id: int,
    report_date: date,
    *,
    status: str = "extracted",
    index_status: str = "done",
    changes_status: str = "pending",
) -> str:
    factories.stock(stock_code)
    return factories.report(
        stock_code,
        broker_id,
        report_date=report_date,
        status=status,
        index_status=index_status,
        changes_status=changes_status,
    )


def seed_point(
    report_id: str,
    idx: int,
    kind: str,
    text_: str,
    *,
    quote: str | None = None,
    page: int = 1,
    verified: bool = True,
) -> str:
    """Insert the MySQL points row (facts) and return its point_id."""
    return factories.point(
        report_id,
        idx,
        kind,
        text_,
        quote if quote is not None else text_,
        page,
        verified,
    )


def index_point(
    client: Any,
    fake_models: Any,
    point_id: str,
    report: dict[str, Any],
    kind: str,
    text_: str,
    *,
    verified: bool = True,
) -> None:
    """Insert the dense vector row into Milvus (same shape the index module writes)."""
    dense = fake_models.embed([text_])[0].dense
    client.insert(
        vector.points_name(),
        [
            {
                "point_id": point_id,
                "dense": dense,
                "report_id": report["report_id"],
                "stock_code": report["stock_code"],
                "broker_id": int(report["broker_id"]),
                "report_date": int(report["report_date"].strftime("%Y%m%d")),
                "kind": kind,
                "verified": verified,
            }
        ],
    )


def flush(client: Any) -> None:
    client.flush(vector.points_name())


def report_row(report_id: str) -> dict[str, Any]:
    with session_scope() as s:
        row = (
            s.execute(
                text(
                    "SELECT report_id, status, index_status, changes_status, stage_attempts, queued_at "
                    "FROM reports WHERE report_id = :r"
                ),
                {"r": report_id},
            )
            .mappings()
            .one()
        )
    return dict(row)


def change_rows(report_id: str) -> dict[str, dict[str, Any]]:
    with session_scope() as s:
        rows = s.execute(
            text("SELECT * FROM argument_changes WHERE report_id = :r"), {"r": report_id}
        ).mappings()
        return {str(r["change_key"]): dict(r) for r in rows}


def change_count(report_id: str) -> int:
    with session_scope() as s:
        return int(
            s.execute(
                text("SELECT COUNT(*) FROM argument_changes WHERE report_id = :r"), {"r": report_id}
            ).scalar_one()
        )


def set_index_status(report_id: str, status: str) -> None:
    with session_scope() as s:
        s.execute(
            text("UPDATE reports SET index_status = :st, updated_at = :t WHERE report_id = :r"),
            {"st": status, "t": utcnow(), "r": report_id},
        )


def set_verified(point_id: str, verified: bool) -> None:
    with session_scope() as s:
        s.execute(
            text("UPDATE points SET verified = :v WHERE point_id = :p"),
            {"v": int(verified), "p": point_id},
        )


def seed_change_row(
    point_id: str,
    report_id: str,
    *,
    is_unique_view: bool = True,
    label: str = "new",
) -> None:
    """Insert one argument_changes row directly (API filter tests only; keeps them off Milvus)."""
    with session_scope() as s:
        s.execute(
            text(
                "INSERT INTO argument_changes (report_id, prev_report_id, change_key, point_id, prev_point_id, "
                "prev_kind, prev_text, prev_quote, prev_page, label, rerank_score, is_unique_view, baseline, "
                "created_at) VALUES (:r, NULL, :pid, :pid, NULL, NULL, NULL, NULL, NULL, :label, NULL, "
                ":unique, 'none', :t)"
            ),
            {"r": report_id, "pid": point_id, "label": label, "unique": int(is_unique_view), "t": utcnow()},
        )
