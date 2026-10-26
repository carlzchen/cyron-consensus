"""pipeline task tests: enqueue/download/parse (US-05 acceptance AC1-AC3, AC6, AC7, AC9 and edges)."""

from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
import time_machine
from pymongo.errors import PyMongoError
from sqlalchemy import text

from consensus.core import storage
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.testing import factories
from consensus.core.timeutil import as_utc, utcnow
from consensus.core.types import ParsedDocument
from consensus.pipeline import service, tasks

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "parsed" / "AP202609101829204192.json"
PDF = b"%PDF-1.4\n% fake report for pipeline tests\n%%EOF"
NOW = datetime(2026, 10, 26, 4, 0, tzinfo=UTC)


def _parsed_fixture() -> ParsedDocument:
    return ParsedDocument.model_validate(json.loads(FIXTURE.read_text(encoding="utf-8")))


def _row(report_id: str) -> dict:
    with session_scope() as s:
        row = (
            s.execute(text("SELECT * FROM reports WHERE report_id = :id"), {"id": report_id}).mappings().one()
        )
    return dict(row)


def _stock(code: str = "000333") -> str:
    return factories.stock(code)


def _wait_mongo(db, timeout_s: float = 30.0) -> None:
    """testcontainers returns once the port is open; Mongo may still be coming up for the first connection."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            db.command("ping")
            return
        except PyMongoError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


# ---------------------------------------------------------------- AC1
def test_enqueue_pending_window_and_parse_set(mysql, fake_queue):
    """AC1: watched stock, 3 reports in the window -> 3 pending + 3 download tasks (oldest first)."""
    _stock()
    factories.watch("000333", team=True)
    ids = {
        "old_in_window": "AP202608010000000001",
        "middle": "AP202609010000000002",
        "newest": "AP202610010000000003",
        "too_old": "AP202509200000000004",
    }
    with time_machine.travel(NOW, tick=False):
        factories.report(
            "000333",
            report_id=ids["newest"],
            report_date=date(2026, 10, 1),
            status="meta_only",
        )
        factories.report(
            "000333",
            report_id=ids["middle"],
            report_date=date(2026, 9, 1),
            status="meta_only",
        )
        factories.report(
            "000333",
            report_id=ids["old_in_window"],
            report_date=date(2026, 8, 1),
            status="meta_only",
        )
        factories.report(
            "000333",
            report_id=ids["too_old"],
            report_date=date(2025, 9, 20),
            status="meta_only",
        )

        assert tasks.enqueue_pending.run() == 3

    for key in ("old_in_window", "middle", "newest"):
        row = _row(ids[key])
        assert row["status"] == "pending"
        assert row["queued_at"] is not None
    assert _row(ids["too_old"])["status"] == "meta_only"

    dispatched = fake_queue.of("consensus.pipeline.download_report")
    assert [d["report_id"] for d in dispatched] == [ids["old_in_window"], ids["middle"], ids["newest"]]


def test_enqueue_pending_skips_empty_pdf_url(mysql, fake_queue):
    """Edge: a report without pdf_url never enters the queue."""
    _stock()
    factories.watch("000333", team=True)
    rid = factories.report(
        "000333", report_id="AP202610010000000010", report_date=date(2026, 10, 1), pdf_url=""
    )
    with time_machine.travel(NOW, tick=False):
        tasks.enqueue_pending.run()
    assert _row(rid)["status"] == "meta_only"
    assert fake_queue.of("consensus.pipeline.download_report") == []


# ---------------------------------------------------------------- AC3
# The Mongo-backed tests run first inside this file so the function-scoped MinIO container (started by the
# download tests) cannot push Docker over its memory limit before Mongo starts.
def test_parse_report_success(mysql, mongo_db, minio, fake_models, fake_queue):
    """AC3: model parse -> Mongo parsed_docs + parser/page_count + parsed; extract_report dispatched."""
    _wait_mongo(mongo_db)
    _stock()
    rid = "AP202610010000000080"
    key = storage.report_key("000333", rid)
    sha = storage.put_pdf(key, PDF)
    factories.report(
        "000333",
        report_id=rid,
        report_date=date(2026, 10, 1),
        status="downloaded",
        pdf_object_key=key,
        pdf_sha256=sha,
    )
    fake_models.parsed = _parsed_fixture()

    assert tasks.parse_report.run(rid) == "parsed"

    row = _row(rid)
    assert row["status"] == "parsed"
    assert row["parser"] == "mineru"
    assert row["page_count"] == 6

    doc = mongo_db["parsed_docs"].find_one({"_id": rid})
    assert doc is not None
    assert doc["parser"] == "mineru"
    assert doc["page_count"] == 6
    assert len(doc["pages"]) == 6
    assert doc["blocks"]
    assert doc["created_at"] is not None
    assert fake_queue.of("consensus.extract.extract_report") == [{"report_id": rid}]


# ---------------------------------------------------------------- AC7
def test_enqueue_pending_ignores_stock_removed_from_all_watchlists(mysql, minio, fake_queue):
    """AC7: after the last watchlist entry is removed no new report is dispatched; pending work still completes."""
    _stock()
    factories.watch("000333", team=True)
    meta_id = "AP202610010000000020"
    pending_id = "AP202610010000000021"
    with time_machine.travel(NOW, tick=False):
        factories.report("000333", report_id=meta_id, report_date=date(2026, 10, 1), status="meta_only")
        factories.report("000333", report_id=pending_id, report_date=date(2026, 10, 2), status="pending")
        with session_scope() as s:
            s.execute(text("DELETE FROM watchlist_items WHERE stock_code = '000333'"))

        tasks.enqueue_pending.run()

    assert _row(meta_id)["status"] == "meta_only"
    assert fake_queue.of("consensus.pipeline.download_report") == []

    url = _row(pending_id)["pdf_url"]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url).mock(return_value=httpx.Response(200, content=PDF))
        assert tasks.download_report.run(pending_id) == "downloaded"
    assert _row(pending_id)["status"] == "downloaded"


# ---------------------------------------------------------------- AC2
def test_download_report_success(mysql, minio, fake_queue):
    """AC2: PDF -> MinIO; sha256/size/key written; downloaded; parse_report dispatched."""
    _stock()
    rid = "AP202610010000000030"
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending")
    url = _row(rid)["pdf_url"]
    key = storage.report_key("000333", rid)

    with respx.mock(assert_all_called=False) as mock:
        mock.get(url).mock(return_value=httpx.Response(200, content=PDF))
        assert tasks.download_report.run(rid) == "downloaded"

    row = _row(rid)
    assert row["status"] == "downloaded"
    assert row["pdf_sha256"] == hashlib.sha256(PDF).hexdigest()
    assert row["pdf_size"] == len(PDF)
    assert row["pdf_object_key"] == key
    assert storage.exists(key)
    assert storage.get_object(key) == PDF
    assert fake_queue.of("consensus.pipeline.parse_report") == [{"report_id": rid}]


# ---------------------------------------------------------------- AC6 / concurrency edge
def test_download_report_concurrent_calls_download_once(mysql, minio, fake_queue):
    """AC6: two threads claim the same pending report -> one HTTP call / one MinIO put; late call is a no-op."""
    _stock()
    rid = "AP202610010000000040"
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending")
    url = _row(rid)["pdf_url"]

    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url).mock(return_value=httpx.Response(200, content=PDF))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: tasks.download_report.run(rid), range(2)))
        assert sorted(results) == ["downloaded", "skipped"]
        assert route.call_count == 1

        assert tasks.download_report.run(rid) == "skipped"
        assert route.call_count == 1

    assert _row(rid)["status"] == "downloaded"
    assert storage.exists(storage.report_key("000333", rid))


@pytest.mark.parametrize("case", ["not_pdf", "too_large", "http_404"])
def test_download_report_validation_failures(mysql, minio, fake_queue, case, monkeypatch):
    """Edge: non-PDF / >50 MB / HTTP 404 -> download_failed, attempts + 1, nothing enqueued."""
    _stock()
    rid = {
        "not_pdf": "AP202610010000000051",
        "too_large": "AP202610010000000052",
        "http_404": "AP202610010000000053",
    }[case]
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending")
    url = _row(rid)["pdf_url"]
    if case == "not_pdf":
        response = httpx.Response(200, content=b"<html>not a pdf</html>")
    elif case == "too_large":
        # keep the test payload small while still exercising the "> MAX_PDF_BYTES" branch
        monkeypatch.setattr(service, "MAX_PDF_BYTES", 1024)
        response = httpx.Response(200, content=b"%PDF" + b"0" * 1025)
    else:
        response = httpx.Response(404)

    with respx.mock(assert_all_called=False) as mock:
        mock.get(url).mock(return_value=response)
        assert tasks.download_report.run(rid) == "download_failed"

    row = _row(rid)
    assert row["status"] == "download_failed"
    assert row["attempts"] == 1
    assert row["last_error"]
    assert not storage.exists(storage.report_key("000333", rid))
    assert fake_queue.of("consensus.pipeline.parse_report") == []


def test_download_pdf_limit_is_50mb():
    assert service.MAX_PDF_BYTES == 50 * 1024 * 1024


def test_download_rejects_declared_oversize_content_length(mysql, minio):
    """A Content-Length above the limit aborts before the body is read."""
    _stock()
    rid = "AP202610010000000054"
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending")
    url = _row(rid)["pdf_url"]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url).mock(
            return_value=httpx.Response(200, headers={"content-length": str(service.MAX_PDF_BYTES + 1)})
        )
        assert tasks.download_report.run(rid) == "download_failed"
    row = _row(rid)
    assert row["status"] == "download_failed"
    assert row["attempts"] == 1
    assert not storage.exists(storage.report_key("000333", rid))


def test_download_report_redirect_is_failure_without_following(mysql, minio):
    """Edge: 302 is a failure and the redirect target is never fetched (follow_redirects=False)."""
    _stock()
    rid = "AP202610010000000060"
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending")
    url = _row(rid)["pdf_url"]
    target = "https://pdf.dfcfw.com/pdf/moved.pdf"

    with respx.mock(assert_all_called=False) as mock:
        first = mock.get(url).mock(return_value=httpx.Response(302, headers={"Location": target}))
        second = mock.get(target).mock(return_value=httpx.Response(200, content=PDF))
        assert tasks.download_report.run(rid) == "download_failed"
        assert first.call_count == 1
        assert second.call_count == 0

    row = _row(rid)
    assert row["status"] == "download_failed"
    assert row["attempts"] == 1


def test_download_report_rejects_non_dfcfw_host_without_request(mysql, minio):
    """Edge: only https://pdf.dfcfw.com/ is allowed; other URLs fail without any request."""
    _stock()
    rid = "AP202610010000000070"
    factories.report(
        "000333",
        report_id=rid,
        report_date=date(2026, 10, 1),
        status="pending",
        pdf_url="https://example.invalid/report.pdf",
    )

    with respx.mock(assert_all_called=False) as mock:
        route = mock.get("https://example.invalid/report.pdf")
        assert tasks.download_report.run(rid) == "download_failed"
        assert route.call_count == 0

    row = _row(rid)
    assert row["status"] == "download_failed"
    assert row["attempts"] == 1


# ---------------------------------------------------------------- AC3
def test_parse_report_model_unavailable_returns_to_downloaded(mysql, mongo_db, minio, fake_models):
    """Edge: MODEL_SERVER_UNAVAILABLE -> downloaded again, attempts unchanged, no extract task."""
    _wait_mongo(mongo_db)
    _stock()
    rid = "AP202610010000000090"
    key = storage.report_key("000333", rid)
    storage.put_pdf(key, PDF)
    factories.report(
        "000333",
        report_id=rid,
        report_date=date(2026, 10, 1),
        status="downloaded",
        pdf_object_key=key,
        queued_at=utcnow(),
    )
    fake_models.parse_error = AppError(ErrorCode.MODEL_SERVER_UNAVAILABLE, "down", 503)

    assert tasks.parse_report.run(rid) == "retry"

    row = _row(rid)
    assert row["status"] == "downloaded"
    assert row["attempts"] == 0
    assert row["queued_at"] is None
    assert mongo_db["parsed_docs"].find_one({"_id": rid}) is None


def test_parse_report_upstream_error_counts_failure(mysql, minio, fake_models, fake_queue):
    """Edge: UPSTREAM_ERROR (413/422/502) is a real failure for this input -> parse_failed, attempts + 1."""
    _stock()
    rid = "AP202610010000000100"
    key = storage.report_key("000333", rid)
    storage.put_pdf(key, PDF)
    factories.report(
        "000333",
        report_id=rid,
        report_date=date(2026, 10, 1),
        status="downloaded",
        pdf_object_key=key,
    )
    fake_models.parse_error = AppError(ErrorCode.UPSTREAM_ERROR, "bad pdf", 502)

    assert tasks.parse_report.run(rid) == "parse_failed"

    row = _row(rid)
    assert row["status"] == "parse_failed"
    assert row["attempts"] == 1
    assert row["last_error"]
    assert fake_queue.of("consensus.extract.extract_report") == []


def test_parse_report_unexpected_error_counts_failure(mysql, minio, fake_models):
    _stock()
    rid = "AP202610010000000101"
    key = storage.report_key("000333", rid)
    storage.put_pdf(key, PDF)
    factories.report(
        "000333",
        report_id=rid,
        report_date=date(2026, 10, 1),
        status="downloaded",
        pdf_object_key=key,
    )
    fake_models.parse_error = RuntimeError("mineru crashed")

    assert tasks.parse_report.run(rid) == "parse_failed"
    row = _row(rid)
    assert row["status"] == "parse_failed"
    assert row["attempts"] == 1


# ---------------------------------------------------------------- AC9
def test_parse_report_copies_parsed_doc_for_same_sha(mysql, mongo_db, minio, fake_models, fake_queue):
    """AC9: same sha256 already parsed -> copy parsed_docs, do not call the model, status parsed."""
    _wait_mongo(mongo_db)
    _stock()
    source_id = "AP202610010000000110"
    duplicate_id = "AP202610010000000111"
    source_key = storage.report_key("000333", source_id)
    sha = storage.put_pdf(source_key, PDF)
    source_report = factories.report(
        "000333",
        report_id=source_id,
        report_date=date(2026, 9, 1),
        status="extracted",
        pdf_object_key=source_key,
        pdf_sha256=sha,
        parser="mineru",
    )
    assert source_report == source_id

    source_doc = _parsed_fixture().model_dump()
    source_doc.update({"_id": source_id, "created_at": utcnow()})
    mongo_db["parsed_docs"].replace_one({"_id": source_id}, source_doc, upsert=True)

    duplicate_key = storage.report_key("000333", duplicate_id)
    assert storage.put_pdf(duplicate_key, PDF) == sha
    factories.report(
        "000333",
        report_id=duplicate_id,
        report_date=date(2026, 10, 1),
        status="downloaded",
        pdf_object_key=duplicate_key,
        pdf_sha256=sha,
    )
    fake_models.parse_error = AssertionError("duplicate PDF must not hit the model server")

    assert tasks.parse_report.run(duplicate_id) == "parsed"

    assert fake_models.calls == []
    row = _row(duplicate_id)
    assert row["status"] == "parsed"
    assert row["parser"] == "mineru"
    assert row["page_count"] == 6
    copied = mongo_db["parsed_docs"].find_one({"_id": duplicate_id})
    assert copied is not None
    assert copied["pages"] == source_doc["pages"]
    assert copied["created_at"] != source_doc["created_at"]
    assert fake_queue.of("consensus.extract.extract_report") == [{"report_id": duplicate_id}]


def test_download_failure_does_not_retry_after_success(mysql, minio, fake_queue):
    """A report that already finished downloading is never downloaded twice."""
    _stock()
    rid = "AP202610010000000120"
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending")
    url = _row(rid)["pdf_url"]
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url).mock(return_value=httpx.Response(200, content=PDF))
        assert service.download_report(rid) == "downloaded"
        assert service.download_report(rid) == "skipped"
        assert route.call_count == 1
    assert len(fake_queue.of("consensus.pipeline.parse_report")) == 1


def test_download_report_invalid_or_missing_id_is_noop(mysql):
    _stock()
    assert service.download_report("not-a-report-id") == "skipped"
    # valid format but no row is a quiet no-op (idempotence)
    assert service.download_report("AP202610010000000130") == "skipped"


def test_parse_report_missing_pdf_marks_failed(mysql, minio, fake_models):
    _stock()
    rid = "AP202610010000000140"
    factories.report(
        "000333",
        report_id=rid,
        report_date=date(2026, 10, 1),
        status="downloaded",
        pdf_object_key=storage.report_key("000333", rid),
    )
    fake_models.parsed = _parsed_fixture()
    assert tasks.parse_report.run(rid) == "parse_failed"
    assert _row(rid)["status"] == "parse_failed"
    assert _row(rid)["attempts"] == 1


def test_download_report_http_500_is_failure(mysql, minio):
    _stock()
    rid = "AP202610010000000150"
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending")
    url = _row(rid)["pdf_url"]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url).mock(return_value=httpx.Response(500))
        assert service.download_report(rid) == "download_failed"
    assert _row(rid)["status"] == "download_failed"
    assert _row(rid)["attempts"] == 1


def test_download_report_rate_limit_uses_redis(mysql, minio, monkeypatch):
    """pdf_min_interval_s > 0 waits between downloads using pipeline:last_pdf."""

    class FakeRedis:
        def __init__(self) -> None:
            self.values: dict[str, str] = {}

        def get(self, key: str) -> str | None:
            return self.values.get(key)

        def set(self, key: str, value: str) -> None:
            self.values[key] = value

    from consensus.core.config import get_settings

    fake = FakeRedis()
    monkeypatch.setattr(service.cache, "get_redis", lambda: fake)
    with monkeypatch.context() as m:
        m.setenv("CC_PDF_MIN_INTERVAL_S", "0.2")
        get_settings.cache_clear()
        _stock()
        first = "AP202610010000000160"
        second = "AP202610010000000161"
        factories.report("000333", report_id=first, report_date=date(2026, 10, 1), status="pending")
        factories.report("000333", report_id=second, report_date=date(2026, 10, 2), status="pending")
        with respx.mock(assert_all_called=False) as mock:
            mock.get(url__regex=r"https://pdf\.dfcfw\.com/.*").mock(
                return_value=httpx.Response(200, content=PDF)
            )
            assert service.download_report(first) == "downloaded"
            assert fake.values.get("pipeline:last_pdf") is not None
            assert service.download_report(second) == "downloaded"
    get_settings.cache_clear()


def test_queued_at_advances_on_download(mysql, minio):
    _stock()
    rid = "AP202610010000000170"
    old = utcnow() - timedelta(days=2)
    factories.report("000333", report_id=rid, report_date=date(2026, 10, 1), status="pending", queued_at=old)
    url = _row(rid)["pdf_url"]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url).mock(return_value=httpx.Response(200, content=PDF))
        service.download_report(rid)
    row = _row(rid)
    assert row["queued_at"] is not None
    assert as_utc(row["queued_at"]) > old
