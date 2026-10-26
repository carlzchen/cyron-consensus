"""SQL access for the report HTTP operations (contracts/openapi.yaml x-module: extract)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

_REPORT_COLUMNS = """
    r.report_id,
    r.stock_code,
    s.name AS stock_name,
    r.broker_id,
    b.name AS broker_name,
    r.title,
    r.report_date,
    r.em_rating_raw,
    r.em_rating_norm,
    r.broker_rating_raw,
    r.pdf_rating_raw,
    r.pdf_rating_norm,
    r.target_price,
    r.target_price_source,
    r.industry,
    r.pdf_object_key,
    r.status,
    r.parser,
    r.page_count,
    r.index_status,
    r.changes_status,
    r.graph_status
"""


def _rows(session: Session, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(row) for row in session.execute(text(sql), params).mappings().all()]


def _report_filters(
    *,
    stock_code: str | None,
    broker_id: int | None,
    status: str | None,
    date_from: date | None,
    date_to: date | None,
) -> tuple[str, dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if stock_code is not None:
        clauses.append("r.stock_code = :stock_code")
        params["stock_code"] = stock_code
    if broker_id is not None:
        clauses.append("r.broker_id = :broker_id")
        params["broker_id"] = broker_id
    if status is not None:
        clauses.append("r.status = :status")
        params["status"] = status
    if date_from is not None:
        clauses.append("r.report_date >= :date_from")
        params["date_from"] = date_from
    if date_to is not None:
        clauses.append("r.report_date <= :date_to")
        params["date_to"] = date_to
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def list_reports(
    session: Session,
    *,
    stock_code: str | None,
    broker_id: int | None,
    status: str | None,
    date_from: date | None,
    date_to: date | None,
    offset: int,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """Report summaries newest first (report_date desc, report_id desc) plus the filtered total."""
    where, filters = _report_filters(
        stock_code=stock_code,
        broker_id=broker_id,
        status=status,
        date_from=date_from,
        date_to=date_to,
    )
    total = int(session.execute(text(f"SELECT COUNT(*) FROM reports r{where}"), filters).scalar_one())
    rows = _rows(
        session,
        f"""
        SELECT
            r.report_id,
            r.stock_code,
            s.name AS stock_name,
            r.broker_id,
            b.name AS broker_name,
            r.title,
            r.report_date,
            COALESCE(r.pdf_rating_norm, r.em_rating_norm) AS rating_norm,
            COALESCE(r.pdf_rating_raw, r.em_rating_raw) AS rating_raw,
            r.target_price,
            r.status,
            (r.pdf_object_key IS NOT NULL) AS has_pdf
        FROM reports r
        JOIN stocks s ON s.code = r.stock_code
        JOIN brokers b ON b.id = r.broker_id
        {where}
        ORDER BY r.report_date DESC, r.report_id DESC
        LIMIT :limit OFFSET :offset
        """,
        {**filters, "limit": limit, "offset": offset},
    )
    for row in rows:
        row["has_pdf"] = bool(row["has_pdf"])
    return rows, total


def get_report(session: Session, report_id: str) -> dict[str, Any] | None:
    rows = _rows(
        session,
        f"""
        SELECT {_REPORT_COLUMNS}
        FROM reports r
        JOIN stocks s ON s.code = r.stock_code
        JOIN brokers b ON b.id = r.broker_id
        WHERE r.report_id = :report_id
        """,
        {"report_id": report_id},
    )
    if not rows:
        return None
    row = rows[0]
    row["has_pdf"] = row["pdf_object_key"] is not None
    row["rating_norm"] = row["pdf_rating_norm"] or row["em_rating_norm"]
    row["rating_raw"] = row["pdf_rating_raw"] if row["pdf_rating_raw"] is not None else row["em_rating_raw"]
    return row


def get_analysts(session: Session, report_id: str) -> list[dict[str, Any]]:
    return _rows(
        session,
        """
        SELECT a.name, a.em_author_id, a.sac_no
        FROM report_analysts ra
        JOIN analysts a ON a.id = ra.analyst_id
        WHERE ra.report_id = :report_id
        ORDER BY ra.position, a.id
        """,
        {"report_id": report_id},
    )


def get_forecasts(session: Session, report_id: str) -> list[dict[str, Any]]:
    return _rows(
        session,
        """
        SELECT metric, fiscal_year, value, source, method, page
        FROM forecasts
        WHERE report_id = :report_id
        ORDER BY metric, fiscal_year, source
        """,
        {"report_id": report_id},
    )


def em_mismatches(forecasts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """EPS years whose PDF and EastMoney values differ by at least 1% (|pdf/em - 1| >= 0.01)."""
    values: dict[int, dict[str, Decimal]] = {}
    for forecast in forecasts:
        if forecast["metric"] != "eps":
            continue
        year = int(forecast["fiscal_year"])
        values.setdefault(year, {})[str(forecast["source"])] = forecast["value"]

    mismatches: list[dict[str, Any]] = []
    for year in sorted(values):
        pair = values[year]
        em = pair.get("eastmoney")
        pdf = pair.get("pdf")
        if em is None or pdf is None:
            continue
        differs = pdf != 0 if em == 0 else abs(pdf / em - Decimal(1)) >= Decimal("0.01")
        if differs:
            mismatches.append({"fiscal_year": year, "eastmoney": em, "pdf": pdf})
    return mismatches


def get_points(session: Session, report_id: str) -> list[dict[str, Any]]:
    return _rows(
        session,
        """
        SELECT point_id, kind, text, quote, page, verified
        FROM points
        WHERE report_id = :report_id
        ORDER BY idx
        """,
        {"report_id": report_id},
    )


def get_argument_changes(session: Session, report_id: str) -> list[dict[str, Any]]:
    """argument_changes rows; snapshot columns win, with the previous point as a fallback."""
    rows = _rows(
        session,
        """
        SELECT
            ac.change_key,
            ac.point_id,
            ac.prev_point_id,
            ac.prev_report_id,
            ac.prev_kind,
            ac.prev_text,
            ac.prev_quote,
            ac.prev_page,
            ac.label,
            ac.rerank_score,
            ac.is_unique_view,
            ac.baseline,
            pp.report_id AS fallback_prev_report_id,
            pp.kind AS fallback_prev_kind,
            pp.text AS fallback_prev_text,
            pp.quote AS fallback_prev_quote,
            pp.page AS fallback_prev_page
        FROM argument_changes ac
        LEFT JOIN points pp ON pp.point_id = ac.prev_point_id
        WHERE ac.report_id = :report_id
        ORDER BY ac.id
        """,
        {"report_id": report_id},
    )
    for row in rows:
        for column in ("prev_report_id", "prev_kind", "prev_text", "prev_quote", "prev_page"):
            if row[column] is None:
                row[column] = row[f"fallback_{column}"]
            del row[f"fallback_{column}"]
    return rows


def get_mentions(session: Session, report_id: str) -> list[dict[str, Any]]:
    return _rows(
        session,
        """
        SELECT m.name, m.linked_code, s.name AS linked_name, m.relation, m.quote, m.page, m.verified
        FROM mentions m
        LEFT JOIN stocks s ON s.code = m.linked_code
        WHERE m.report_id = :report_id
        ORDER BY m.id
        """,
        {"report_id": report_id},
    )


def get_themes(session: Session, report_id: str) -> list[dict[str, Any]]:
    return _rows(
        session,
        """
        SELECT t.code, t.name
        FROM report_themes rt
        JOIN themes t ON t.code = rt.theme_code
        WHERE rt.report_id = :report_id
        ORDER BY t.code
        """,
        {"report_id": report_id},
    )


def get_issues(session: Session, report_id: str) -> list[dict[str, Any]]:
    return _rows(
        session,
        """
        SELECT field, issue, detail
        FROM extraction_issues
        WHERE report_id = :report_id
        ORDER BY id
        """,
        {"report_id": report_id},
    )
