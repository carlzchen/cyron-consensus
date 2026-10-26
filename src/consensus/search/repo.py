"""Milvus chunks search + MySQL metadata lookups for the search module."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pymilvus import AnnSearchRequest, RRFRanker
from sqlalchemy import bindparam, text

from consensus.core import vector
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode

OUTPUT_FIELDS = [
    "chunk_id",
    "report_id",
    "stock_code",
    "broker_id",
    "report_date",
    "page_start",
    "page_end",
    "text",
]
RRF_K = 60


def get_client() -> Any:
    return vector.get_client()


def _dependency_error(exc: Exception) -> AppError:
    return AppError(ErrorCode.DEPENDENCY_UNAVAILABLE, f"Milvus unavailable: {type(exc).__name__}", 503)


def _rows(result: Iterable[Iterable[dict[str, Any]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for group in result:
        for hit in group:
            entity = hit.get("entity") or {}
            row: dict[str, Any] = {field: entity.get(field) for field in OUTPUT_FIELDS}
            row["score"] = float(hit.get("distance", 0.0))
            out.append(row)
    return out


def ann_search(anns_field: str, data: Any, *, limit: int, expr: str, metric: str) -> list[dict[str, Any]]:
    try:
        result = get_client().search(
            vector.chunks_name(),
            data=[data],
            anns_field=anns_field,
            search_params={"metric_type": metric},
            limit=limit,
            filter=expr,
            output_fields=OUTPUT_FIELDS,
        )
    except Exception as e:  # every Milvus failure is a dependency failure
        raise _dependency_error(e) from e
    return _rows(result)


def hybrid_search(dense: Any, sparse: Any, query: str, *, limit: int, expr: str) -> list[dict[str, Any]]:
    requests = [
        AnnSearchRequest(
            data=[dense], anns_field="dense", param={"metric_type": "COSINE"}, limit=30, expr=expr or None
        ),
        AnnSearchRequest(
            data=[sparse], anns_field="sparse", param={"metric_type": "IP"}, limit=30, expr=expr or None
        ),
        AnnSearchRequest(
            data=[query], anns_field="bm25", param={"metric_type": "BM25"}, limit=30, expr=expr or None
        ),
    ]
    try:
        result = get_client().hybrid_search(
            vector.chunks_name(),
            requests,
            RRFRanker(RRF_K),
            limit=limit,
            output_fields=OUTPUT_FIELDS,
        )
    except Exception as e:
        raise _dependency_error(e) from e
    return _rows(result)


def broker_names(broker_ids: Iterable[int]) -> dict[int, str]:
    ids = sorted({int(i) for i in broker_ids})
    if not ids:
        return {}
    stmt = text("SELECT id, name FROM brokers WHERE id IN :ids").bindparams(bindparam("ids", expanding=True))
    with session_scope() as session:
        rows = session.execute(stmt, {"ids": ids}).mappings().all()
    return {int(row["id"]): str(row["name"]) for row in rows}


def report_titles(report_ids: Iterable[str]) -> dict[str, str]:
    ids = sorted({str(i) for i in report_ids})
    if not ids:
        return {}
    stmt = text("SELECT report_id, title FROM reports WHERE report_id IN :ids").bindparams(
        bindparam("ids", expanding=True)
    )
    with session_scope() as session:
        rows = session.execute(stmt, {"ids": ids}).mappings().all()
    return {str(row["report_id"]): str(row["title"]) for row in rows}
