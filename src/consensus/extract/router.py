"""extract HTTP operations (contracts/openapi.yaml x-module: extract). Mounted by consensus.api.app under /api/v1."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from consensus.core import mongo, storage
from consensus.core.api_models import PageText, PdfUrl, ReportDetail, ReportPage
from consensus.core.auth import current_user
from consensus.core.db import db_session
from consensus.core.errors import AppError, ErrorCode
from consensus.core.pagination import PageParams, page_params
from consensus.core.serialize import dec
from consensus.extract import queries

router = APIRouter(dependencies=[Depends(current_user)])

ReportStatusValue = Literal[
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
]

PDF_URL_TTL_SECONDS = 900


def _report_not_found(report_id: str) -> AppError:
    return AppError(ErrorCode.REPORT_NOT_FOUND, "report not found", 404, {"report_id": report_id})


def _page_not_found(report_id: str, page: int) -> AppError:
    return AppError(
        ErrorCode.PAGE_NOT_FOUND,
        "page not found or report not parsed",
        404,
        {"report_id": report_id, "page": page},
    )


def _point_change(change: dict[str, Any]) -> dict[str, Any]:
    return {
        "label": change["label"],
        "prev_report_id": change["prev_report_id"],
        "prev_point_id": change["prev_point_id"],
        "prev_text": change["prev_text"],
        "prev_quote": change["prev_quote"],
        "rerank_score": dec(change["rerank_score"]),
        "is_unique_view": bool(change["is_unique_view"]),
        "baseline": change["baseline"],
    }


def _dropped_point(change: dict[str, Any]) -> dict[str, Any] | None:
    required = (
        change["prev_point_id"],
        change["prev_report_id"],
        change["prev_kind"],
        change["prev_text"],
        change["prev_quote"],
        change["prev_page"],
    )
    if any(value is None for value in required):
        return None
    return {
        "prev_point_id": change["prev_point_id"],
        "prev_report_id": change["prev_report_id"],
        "kind": change["prev_kind"],
        "text": change["prev_text"],
        "quote": change["prev_quote"],
        "page": change["prev_page"],
    }


@router.get("/reports", response_model=ReportPage)
def list_reports(
    stock_code: str | None = Query(None, pattern=r"^[0-9]{6}$"),
    broker_id: int | None = Query(None),
    status: ReportStatusValue | None = Query(None),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    paging: PageParams = Depends(page_params),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    rows, total = queries.list_reports(
        session,
        stock_code=stock_code,
        broker_id=broker_id,
        status=status,
        date_from=date_from,
        date_to=date_to,
        offset=paging.offset,
        limit=paging.size,
    )
    items = [
        {
            "report_id": row["report_id"],
            "stock_code": row["stock_code"],
            "stock_name": row["stock_name"],
            "broker_id": int(row["broker_id"]),
            "broker_name": row["broker_name"],
            "title": row["title"],
            "report_date": row["report_date"],
            "rating_norm": row["rating_norm"],
            "rating_raw": row["rating_raw"],
            "target_price": dec(row["target_price"]),
            "status": row["status"],
            "has_pdf": bool(row["has_pdf"]),
        }
        for row in rows
    ]
    return {"items": items, "total": total, "page": paging.page, "size": paging.size}


@router.get("/reports/{report_id}", response_model=ReportDetail)
def get_report(
    report_id: str = Path(..., max_length=32),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    row = queries.get_report(session, report_id)
    if row is None:
        raise _report_not_found(report_id)

    parsed = mongo.get_db()[mongo.PARSED_DOCS].find_one({"_id": report_id}, {"page_count": 1})
    page_count = row["page_count"]
    if parsed is not None and parsed.get("page_count") is not None:
        page_count = int(parsed["page_count"])

    forecasts = queries.get_forecasts(session, report_id)
    changes = queries.get_argument_changes(session, report_id)
    changes_by_point = {change["point_id"]: change for change in changes if change["point_id"] is not None}

    points = []
    for point in queries.get_points(session, report_id):
        change = changes_by_point.get(point["point_id"])
        points.append(
            {
                "point_id": point["point_id"],
                "kind": point["kind"],
                "text": point["text"],
                "quote": point["quote"],
                "page": int(point["page"]),
                "verified": bool(point["verified"]),
                "change": _point_change(change) if change is not None else None,
            }
        )

    dropped_points = [
        dropped
        for change in changes
        if change["label"] == "dropped" and (dropped := _dropped_point(change)) is not None
    ]

    return {
        "report_id": row["report_id"],
        "stock_code": row["stock_code"],
        "stock_name": row["stock_name"],
        "broker_id": int(row["broker_id"]),
        "broker_name": row["broker_name"],
        "title": row["title"],
        "report_date": row["report_date"],
        "rating_norm": row["rating_norm"],
        "rating_raw": row["rating_raw"],
        "target_price": dec(row["target_price"]),
        "target_price_source": row["target_price_source"],
        "broker_rating_raw": row["broker_rating_raw"],
        "status": row["status"],
        "has_pdf": bool(row["has_pdf"]),
        "industry": row["industry"],
        "em_rating_raw": row["em_rating_raw"],
        "pdf_rating_raw": row["pdf_rating_raw"],
        "parser": row["parser"],
        "page_count": int(page_count) if page_count is not None else None,
        "index_status": row["index_status"],
        "changes_status": row["changes_status"],
        "graph_status": row["graph_status"],
        "analysts": queries.get_analysts(session, report_id),
        "forecasts": [
            {
                "metric": forecast["metric"],
                "fiscal_year": int(forecast["fiscal_year"]),
                "value": dec(forecast["value"]),
                "source": forecast["source"],
                "method": forecast["method"],
                "page": forecast["page"],
            }
            for forecast in forecasts
        ],
        "em_mismatches": [
            {
                "fiscal_year": mismatch["fiscal_year"],
                "eastmoney": dec(mismatch["eastmoney"]),
                "pdf": dec(mismatch["pdf"]),
            }
            for mismatch in queries.em_mismatches(forecasts)
        ],
        "points": points,
        "dropped_points": dropped_points,
        "mentions": [
            {
                "name": mention["name"],
                "linked_code": mention["linked_code"],
                "linked_name": mention["linked_name"],
                "relation": mention["relation"],
                "quote": mention["quote"],
                "page": int(mention["page"]),
                "verified": bool(mention["verified"]),
            }
            for mention in queries.get_mentions(session, report_id)
        ],
        "themes": queries.get_themes(session, report_id),
        "issues": queries.get_issues(session, report_id),
    }


@router.get("/reports/{report_id}/pages/{page}", response_model=PageText)
def get_report_page(
    report_id: str = Path(..., max_length=32),
    page: int = Path(..., ge=1),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    if queries.get_report(session, report_id) is None:
        raise _report_not_found(report_id)

    doc = mongo.get_db()[mongo.PARSED_DOCS].find_one({"_id": report_id}, {"page_count": 1, "pages": 1})
    if doc is None:
        raise _page_not_found(report_id, page)

    pages = doc.get("pages") or []
    page_count = doc.get("page_count")
    page_count = int(page_count) if page_count is not None else len(pages)
    if page > page_count:
        raise _page_not_found(report_id, page)

    content = next((item for item in pages if int(item.get("page", 0)) == page), None)
    text = content.get("text") if content is not None else None
    if not isinstance(text, str):
        raise _page_not_found(report_id, page)
    return {"report_id": report_id, "page": page, "page_count": page_count, "text": text}


@router.get("/reports/{report_id}/pdf-url", response_model=PdfUrl)
def get_report_pdf_url(
    report_id: str = Path(..., max_length=32),
    page: int | None = Query(None, ge=1),
    session: Session = Depends(db_session),
) -> dict[str, Any]:
    row = queries.get_report(session, report_id)
    if row is None:
        raise _report_not_found(report_id)
    object_key = row["pdf_object_key"]
    if not object_key:
        raise AppError(
            ErrorCode.PDF_NOT_AVAILABLE,
            "no PDF stored for this report",
            404,
            {"report_id": report_id},
        )

    url = storage.presigned_url(object_key, minutes=PDF_URL_TTL_SECONDS // 60)
    if page is not None:
        url = f"{url}#page={page}"
    return {"url": url, "expires_in": PDF_URL_TTL_SECONDS}
