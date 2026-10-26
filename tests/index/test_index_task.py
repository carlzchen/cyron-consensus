"""consensus.index.index_report: Milvus chunks/points, status transitions and task chaining (module README)."""

import json
import os
import time
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pymongo.errors import AutoReconnect, ServerSelectionTimeoutError
from sqlalchemy import text

from consensus.core import vector
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.mongo import PARSED_DOCS
from consensus.core.testing import factories
from consensus.index import service
from consensus.index.chunking import ReportMeta, chunk_document
from consensus.index.tasks import index_report

pytestmark = pytest.mark.integration

REPORT_ID = "AP202609101829204192"
SECOND_REPORT_ID = "AP202609101829204193"
FAIL_REPORT_ID = "AP202609101829204194"
UNVERIFIED_REPORT_ID = "AP202609101829204195"
STALE_POINTS_REPORT_ID = "AP202609101829204196"
STOCK_CODE = "000333"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "parsed" / f"{REPORT_ID}.json"


@pytest.fixture(scope="module")
def milvus(_milvus_uri: str) -> Iterator[Any]:
    """One collection pair for the whole module.

    Creating BM25 + HNSW collections per test is the heaviest part of these integration tests and destabilises the
    shared Milvus container when several worktrees run `make ci` at once. Tests use different report_ids instead.
    """
    from consensus.core import vector
    from consensus.core.config import get_settings

    old_uri = os.environ.get("CC_MILVUS_URI")
    old_suffix = os.environ.get("CC_MILVUS_COLLECTION_SUFFIX")
    os.environ["CC_MILVUS_URI"] = _milvus_uri
    os.environ["CC_MILVUS_COLLECTION_SUFFIX"] = f"_{uuid.uuid4().hex[:8]}"
    get_settings.cache_clear()
    vector.ensure_collections()
    try:
        yield vector.get_client()
    finally:
        vector.drop_collections()
        for key, old in (("CC_MILVUS_URI", old_uri), ("CC_MILVUS_COLLECTION_SUFFIX", old_suffix)):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        get_settings.cache_clear()


def _parsed_doc() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


_MONGO_WRITE_ATTEMPTS = 20
_MONGO_WRITE_DELAY_S = 0.25


def _put_parsed_doc(mongo_db: Any, rid: str) -> None:
    """Write the parsed doc, tolerating the container's first-connection reset.

    The session Mongo fixture yields as soon as the mapped port accepts connections; under several parallel worktrees
    MongoDB can still be finishing startup, and the first write gets `Connection reset by peer`.
    """
    doc = {"_id": rid, **_parsed_doc()}
    for attempt in range(1, _MONGO_WRITE_ATTEMPTS + 1):
        try:
            mongo_db[PARSED_DOCS].replace_one({"_id": rid}, doc, upsert=True)
            return
        except (AutoReconnect, ServerSelectionTimeoutError):
            if attempt == _MONGO_WRITE_ATTEMPTS:
                raise
            time.sleep(_MONGO_WRITE_DELAY_S)


def _seed(
    mongo_db: Any,
    *,
    report_id: str = REPORT_ID,
    status: str = "extracted",
    verified: bool = True,
) -> str:
    factories.stock(STOCK_CODE)
    broker_id = factories.broker()
    rid = factories.report(
        stock_code=STOCK_CODE,
        broker_id=broker_id,
        report_id=report_id,
        report_date=date(2026, 9, 10),
        status=status,
    )
    _put_parsed_doc(mongo_db, rid)
    factories.point(rid, idx=0, kind="bull", text_="海外收入增长", verified=verified)
    factories.point(rid, idx=1, kind="risk", text_="原材料价格波动", verified=False)
    return rid


def _count(client: Any, collection: str, report_id: str) -> int:
    rows = client.query(collection, filter=f'report_id == "{report_id}"', output_fields=["count(*)"])
    return int(rows[0]["count(*)"])


def _report_row(report_id: str) -> dict[str, Any]:
    with session_scope() as s:
        return dict(
            s.execute(
                text("SELECT index_status, stage_attempts FROM reports WHERE report_id = :r"),
                {"r": report_id},
            )
            .mappings()
            .one()
        )


# ---------------------------------------------------------------- AC2
def test_index_report_writes_all_chunks_verified_points_and_enqueues_changes(
    mysql: str, mongo_db: Any, milvus: Any, fake_queue: Any
) -> None:
    rid = _seed(mongo_db)

    index_report.run(rid)

    with session_scope() as s:
        seeded_broker = int(
            s.execute(text("SELECT broker_id FROM reports WHERE report_id = :r"), {"r": rid}).scalar_one()
        )
    expected = chunk_document(
        ReportMeta(report_id=rid, stock_code=STOCK_CODE, broker_id=seeded_broker, report_date=20260910),
        _parsed_doc()["blocks"],
    )
    assert len(expected) > 0
    assert _count(milvus, vector.chunks_name(), rid) == len(expected)
    rows = milvus.query(
        vector.chunks_name(),
        filter=f'report_id == "{rid}"',
        output_fields=["chunk_id", "text", "report_id", "stock_code", "broker_id", "report_date"],
        limit=100,
    )
    assert {r["chunk_id"] for r in rows} == {c.chunk_id for c in expected}
    for row in rows:
        assert row["text"]
        assert row["report_id"] == rid
        assert row["stock_code"] == STOCK_CODE
        assert row["broker_id"] == seeded_broker
        assert row["report_date"] == 20260910

    # only verified = 1 points are projected
    assert _count(milvus, vector.points_name(), rid) == 1
    points = milvus.query(
        vector.points_name(),
        filter=f'report_id == "{rid}"',
        output_fields=["point_id", "kind", "verified", "report_date"],
    )
    assert points == [{"point_id": f"{rid}:0", "kind": "bull", "verified": True, "report_date": 20260910}]

    assert _report_row(rid) == {"index_status": "done", "stage_attempts": 0}
    assert fake_queue.of("consensus.changes.changes_report") == [{"report_id": rid}]


# ---------------------------------------------------------------- AC3
def test_indexing_the_same_report_twice_does_not_duplicate_chunks(
    mysql: str, mongo_db: Any, milvus: Any, fake_queue: Any
) -> None:
    rid = _seed(mongo_db, report_id=SECOND_REPORT_ID)

    index_report.run(rid)
    first_chunks = _count(milvus, vector.chunks_name(), rid)
    first_points = _count(milvus, vector.points_name(), rid)

    index_report.run(rid)

    assert _count(milvus, vector.chunks_name(), rid) == first_chunks > 0
    assert _count(milvus, vector.points_name(), rid) == first_points == 1


def test_reindexing_after_points_become_unverified_removes_old_vectors(
    mysql: str, mongo_db: Any, milvus: Any, fake_queue: Any
) -> None:
    rid = _seed(mongo_db, report_id=STALE_POINTS_REPORT_ID)

    index_report.run(rid)
    assert _count(milvus, vector.points_name(), rid) == 1

    with session_scope() as s:
        s.execute(text("UPDATE points SET verified = 0 WHERE report_id = :r"), {"r": rid})

    index_report.run(rid)

    assert _count(milvus, vector.points_name(), rid) == 0
    assert _report_row(rid) == {"index_status": "done", "stage_attempts": 0}
    assert fake_queue.of("consensus.changes.changes_report") == [{"report_id": rid}, {"report_id": rid}]


# ---------------------------------------------------------------- AC4
def test_milvus_failure_marks_failed_counts_attempt_and_reraises(
    mysql: str, mongo_db: Any, milvus: Any, fake_queue: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = _seed(mongo_db, report_id=FAIL_REPORT_ID)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("milvus insert failed")

    monkeypatch.setattr(service, "_write_chunks", boom)

    with pytest.raises(RuntimeError, match="milvus insert failed"):
        index_report.run(rid)

    assert _report_row(rid) == {"index_status": "failed", "stage_attempts": 1}
    assert fake_queue.of("consensus.changes.changes_report") == []
    assert _count(milvus, vector.chunks_name(), rid) == 0


# ---------------------------------------------------------------- edge cases
def test_invalid_report_id_is_rejected_before_any_io(fake_queue: Any) -> None:
    with pytest.raises(AppError) as exc:
        index_report.run('AP1"; drop')
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
    assert fake_queue.calls == []


def test_report_not_extracted_is_a_noop(mysql: str, fake_queue: Any) -> None:
    factories.stock(STOCK_CODE)
    rid = factories.report(report_id=REPORT_ID, status="parsed")

    index_report.run(rid)

    assert _report_row(rid) == {"index_status": "pending", "stage_attempts": 0}
    assert fake_queue.calls == []


def test_without_verified_points_points_collection_is_not_written(
    mysql: str, mongo_db: Any, milvus: Any, fake_queue: Any
) -> None:
    rid = _seed(mongo_db, report_id=UNVERIFIED_REPORT_ID, verified=False)

    index_report.run(rid)

    assert _count(milvus, vector.chunks_name(), rid) > 0
    assert _count(milvus, vector.points_name(), rid) == 0
    assert _report_row(rid) == {"index_status": "done", "stage_attempts": 0}
    assert fake_queue.of("consensus.changes.changes_report") == [{"report_id": rid}]
