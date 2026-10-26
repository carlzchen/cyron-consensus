"""index business logic: chunk a parsed report and rebuild its Milvus projections (module README)."""

from __future__ import annotations

import re

from pymilvus import MilvusClient

from consensus.core import mongo, vector
from consensus.core.errors import AppError, ErrorCode
from consensus.core.models import get_model_client
from consensus.core.tasks import enqueue
from consensus.core.types import Block
from consensus.index import repo
from consensus.index.chunking import Chunk, ReportMeta, chunk_document, yyyymmdd

# constitution #15: validate before interpolating a report_id into a Milvus filter expression. ASCII only:
# \d matches Unicode digits and a trailing newline is accepted by a `$` anchor, so use fullmatch + [0-9].
REPORT_ID_RE = re.compile(r"[A-Z]{2}[0-9]{8,30}")

CHANGES_TASK = "consensus.changes.changes_report"


def _checked_report_id(report_id: str) -> str:
    if not REPORT_ID_RE.fullmatch(report_id):
        raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid report_id: {report_id}", 400)
    return report_id


def index_report(report_id: str) -> None:
    """Index one extracted report: (re)build its chunks and verified points, then enqueue changes_report.

    Reports not in `extracted` are a no-op. On failure index_status=failed, stage_attempts+1, and the error is
    re-raised so Celery/pipeline.sweep sees it.
    """
    if not REPORT_ID_RE.fullmatch(report_id):
        raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid report_id: {report_id}", 400)

    report = repo.get_report(report_id)
    if report is None:
        raise AppError(ErrorCode.REPORT_NOT_FOUND, f"report {report_id} not found", 404)
    if report.status != "extracted":
        return

    try:
        _rebuild(report)
    except Exception:
        repo.set_index_status(report_id, "failed", count_attempt=True)
        raise

    repo.set_index_status(report_id, "done")
    enqueue(CHANGES_TASK, report_id=report_id)


def _rebuild(report: repo.ReportRow) -> None:
    doc = mongo.get_db()[mongo.PARSED_DOCS].find_one({"_id": report.report_id})
    if doc is None:
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            f"parsed document for {report.report_id} is missing",
            500,
        )

    blocks = [Block.model_validate(b) for b in doc.get("blocks", [])]
    meta = ReportMeta(
        report_id=report.report_id,
        stock_code=report.stock_code,
        broker_id=report.broker_id,
        report_date=yyyymmdd(report.report_date),
    )
    chunks = chunk_document(meta, blocks)

    client = vector.get_client()
    _write_chunks(client, report.report_id, _chunk_rows(chunks))
    _write_points(client, report, repo.verified_points(report.report_id))


def _chunk_rows(chunks: list[Chunk]) -> list[dict[str, object]]:
    embeddings = get_model_client().embed([c.text for c in chunks]) if chunks else []
    return [
        {
            "chunk_id": c.chunk_id,
            "text": c.text,
            "dense": embedding.dense,
            "sparse": embedding.sparse,
            "report_id": c.report_id,
            "stock_code": c.stock_code,
            "broker_id": c.broker_id,
            "report_date": c.report_date,
            "page_start": c.page_start,
            "page_end": c.page_end,
            "block_type": c.block_type,
        }
        for c, embedding in zip(chunks, embeddings, strict=True)
    ]


def _write_chunks(client: MilvusClient, report_id: str, rows: list[dict[str, object]]) -> None:
    """Delete-then-insert keyed by report_id, so indexing the same report twice does not duplicate chunks."""
    name = vector.chunks_name()
    client.delete(name, filter=f'report_id == "{_checked_report_id(report_id)}"')
    if rows:
        client.insert(name, rows)


def _write_points(client: MilvusClient, report: repo.ReportRow, points: list[repo.PointRow]) -> None:
    """Replace the report's points. Delete first, even when there are none: a re-index whose points all became
    unverified must not leave the old verified vectors in Milvus."""
    name = vector.points_name()
    report_id = _checked_report_id(report.report_id)
    client.delete(name, filter=f'report_id == "{report_id}"')
    if not points:
        return
    embeddings = get_model_client().embed([p.text for p in points])
    report_date = yyyymmdd(report.report_date)
    rows = [
        {
            "point_id": p.point_id,
            "dense": embedding.dense,
            "report_id": report.report_id,
            "stock_code": report.stock_code,
            "broker_id": report.broker_id,
            "report_date": report_date,
            "kind": p.kind,
            "verified": True,
        }
        for p, embedding in zip(points, embeddings, strict=True)
    ]
    client.insert(name, rows)
