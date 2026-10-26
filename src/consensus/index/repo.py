"""index storage access (SQL via core.db + text())."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import text

from consensus.core.db import session_scope
from consensus.core.timeutil import utcnow


@dataclass(frozen=True)
class ReportRow:
    report_id: str
    stock_code: str
    broker_id: int
    report_date: date
    status: str
    index_status: str


@dataclass(frozen=True)
class PointRow:
    point_id: str
    kind: str
    text: str


def get_report(report_id: str) -> ReportRow | None:
    with session_scope() as s:
        row = (
            s.execute(
                text(
                    "SELECT report_id, stock_code, broker_id, report_date, status, index_status "
                    "FROM reports WHERE report_id = :rid"
                ),
                {"rid": report_id},
            )
            .mappings()
            .first()
        )
    if row is None:
        return None
    return ReportRow(
        report_id=str(row["report_id"]),
        stock_code=str(row["stock_code"]),
        broker_id=int(row["broker_id"]),
        report_date=row["report_date"],
        status=str(row["status"]),
        index_status=str(row["index_status"]),
    )


def verified_points(report_id: str) -> list[PointRow]:
    """points of this report that passed core.verify (verified = 1), in extraction order."""
    with session_scope() as s:
        rows = (
            s.execute(
                text(
                    "SELECT point_id, kind, text FROM points "
                    "WHERE report_id = :rid AND verified = 1 ORDER BY idx"
                ),
                {"rid": report_id},
            )
            .mappings()
            .all()
        )
    return [PointRow(point_id=str(r["point_id"]), kind=str(r["kind"]), text=str(r["text"])) for r in rows]


def set_index_status(report_id: str, status: str, *, count_attempt: bool = False) -> None:
    """Write index_status (+ updated_at); on failure also bump stage_attempts."""
    sql = "UPDATE reports SET index_status = :status, updated_at = :now"
    if count_attempt:
        sql += ", stage_attempts = stage_attempts + 1"
    sql += " WHERE report_id = :rid"
    with session_scope() as s:
        s.execute(text(sql), {"status": status, "now": utcnow(), "rid": report_id})
