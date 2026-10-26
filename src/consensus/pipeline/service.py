"""pipeline business logic: enqueue, download, parse and sweep (US-05)."""

from __future__ import annotations

import re
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from consensus.core import cache, storage
from consensus.core.api_models import PipelineStatus, StockCode
from consensus.core.config import get_settings
from consensus.core.errors import AppError, ErrorCode
from consensus.core.log import logger
from consensus.core.models import get_model_client
from consensus.core.tasks import enqueue
from consensus.core.timeutil import today_cn, utcnow
from consensus.core.watch import parse_set
from consensus.pipeline import repo

REPORT_ID_RE = re.compile(r"[A-Z]{2}[0-9]{8,30}")
STOCK_CODE_RE = re.compile(r"[0-9]{6}")
PDF_HOST = "pdf.dfcfw.com"
MAX_PDF_BYTES = 50 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 60.0
STUCK_AFTER = timedelta(minutes=30)
REQUEUE_AFTER = timedelta(hours=24)
RATE_LIMIT_KEY = "pipeline:last_pdf"


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:1000]


def _validated_report_key(stock_code: str, report_id: str) -> str:
    """Build the MinIO key only for validated identities (constitution 15).

    `core.storage.report_key` concatenates both parts into an object key; a newline or Unicode digit that slipped
    past a `$`-anchored `\\d` pattern would create a different/stray key, so fullmatch both segments first.
    """
    if not STOCK_CODE_RE.fullmatch(stock_code):
        raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid stock code: {stock_code!r}", 400)
    if not REPORT_ID_RE.fullmatch(report_id):
        raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid report_id: {report_id!r}", 400)
    return storage.report_key(stock_code, report_id)


def _allowed_pdf_url(url: str | None) -> bool:
    if not url:
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").lower() == PDF_HOST


def _throttle() -> None:
    """Keep at least pdf_min_interval_s between downloads, using the shared Redis timestamp."""
    interval = float(get_settings().pdf_min_interval_s)
    if interval <= 0:
        return
    try:
        redis = cache.get_redis()
        last = redis.get(RATE_LIMIT_KEY)
        if last is not None:
            wait = interval - (time.time() - float(last))
            if wait > 0:
                time.sleep(wait)
        redis.set(RATE_LIMIT_KEY, str(time.time()))
    except Exception as exc:  # Redis down must not stop the pipeline; fail open and log
        logger.warning("pdf throttle unavailable: {}", type(exc).__name__)


def enqueue_pending() -> int:
    """meta_only -> pending for watched stocks inside the parse window, oldest report first."""
    window_days = get_settings().parse_window_days
    cutoff = today_cn() - timedelta(days=window_days)
    queued = 0
    for row in repo.meta_only_candidates(cutoff):
        report_id = str(row["report_id"])
        if repo.mark_pending(report_id):
            enqueue("consensus.pipeline.download_report", report_id=report_id)
            queued += 1
    logger.info("pipeline enqueue_pending queued={} cutoff={}", queued, cutoff)
    return queued


def download_report(report_id: str) -> str:
    """pending -> downloading -> downloaded (+MinIO) and enqueue parse_report, or download_failed."""
    if not REPORT_ID_RE.fullmatch(report_id):
        logger.warning("download_report ignored invalid report_id={}", report_id)
        return "skipped"
    if not repo.claim(report_id, "pending", "downloading"):
        return "skipped"

    row = repo.get_report(report_id)
    if row is None:
        return "skipped"

    url = str(row.get("pdf_url") or "")
    try:
        if not _allowed_pdf_url(url):
            raise ValueError(f"pdf host not allowed: {url.split('?', 1)[0][:200]}")
        _throttle()
        with httpx.stream("GET", url, timeout=DOWNLOAD_TIMEOUT_S, follow_redirects=False) as response:
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            declared = response.headers.get("content-length")
            if declared is not None:
                try:
                    declared_size = int(declared)
                except ValueError:
                    declared_size = None
                if declared_size is not None and declared_size > MAX_PDF_BYTES:
                    raise ValueError(f"pdf too large (content-length {declared_size})")
            buffer = bytearray()
            for chunk in response.iter_bytes():
                buffer.extend(chunk)
                if len(buffer) > MAX_PDF_BYTES:
                    raise ValueError(f"pdf too large: more than {MAX_PDF_BYTES} bytes")
            content = bytes(buffer)
        if not content.startswith(b"%PDF"):
            raise ValueError("response is not a PDF")
    except Exception as exc:
        repo.mark_download_failed(report_id, _error_text(exc))
        logger.warning("download failed report_id={} error={}", report_id, _error_text(exc))
        return "download_failed"

    key = _validated_report_key(str(row["stock_code"]), report_id)
    try:
        sha256 = storage.put_pdf(key, content)
    except Exception as exc:
        repo.mark_download_failed(report_id, _error_text(exc))
        logger.warning("pdf upload failed report_id={} error={}", report_id, _error_text(exc))
        return "download_failed"

    if repo.mark_downloaded(report_id, sha256, len(content), key):
        enqueue("consensus.pipeline.parse_report", report_id=report_id)
    return "downloaded"


def _copy_duplicate(report_id: str, sha256: str) -> dict[str, Any] | None:
    for source_id in repo.find_duplicate(report_id, sha256):
        doc = repo.find_parsed_doc(source_id)
        if doc is not None:
            return doc
    return None


def parse_report(report_id: str) -> str:
    """downloaded -> parsing -> parsed (Mongo parsed_docs) and enqueue extract_report."""
    if not REPORT_ID_RE.fullmatch(report_id):
        logger.warning("parse_report ignored invalid report_id={}", report_id)
        return "skipped"
    if not repo.claim(report_id, "downloaded", "parsing"):
        return "skipped"

    row = repo.get_report(report_id)
    if row is None:
        return "skipped"

    sha256 = row.get("pdf_sha256")
    if sha256:
        duplicate = _copy_duplicate(report_id, str(sha256))
        if duplicate is not None:
            try:
                parser = str(duplicate.get("parser") or "mineru")
                page_count = int(duplicate.get("page_count") or len(duplicate.get("pages") or []))
                repo.replace_parsed_doc(report_id, duplicate)
            except Exception as exc:
                repo.mark_parse_failed(report_id, _error_text(exc))
                logger.warning("duplicate parsed_doc copy failed report_id={} error={}", report_id, exc)
                return "parse_failed"
            if repo.mark_parsed(report_id, parser, page_count):
                enqueue("consensus.extract.extract_report", report_id=report_id)
            return "parsed"

    key = str(row.get("pdf_object_key") or _validated_report_key(str(row["stock_code"]), report_id))
    try:
        pdf = storage.get_object(key)
    except Exception as exc:
        repo.mark_parse_failed(report_id, _error_text(exc))
        logger.warning("pdf read failed report_id={} error={}", report_id, exc)
        return "parse_failed"

    try:
        parsed = get_model_client().parse(pdf)
    except AppError as exc:
        if exc.code == ErrorCode.MODEL_SERVER_UNAVAILABLE:
            repo.mark_parse_unavailable(report_id, _error_text(exc))
            logger.info("model server unavailable, retry later report_id={}", report_id)
            return "retry"
        repo.mark_parse_failed(report_id, _error_text(exc))
        logger.warning("parse failed report_id={} error={}", report_id, exc)
        return "parse_failed"
    except Exception as exc:
        repo.mark_parse_failed(report_id, _error_text(exc))
        logger.warning("parse failed report_id={} error={}", report_id, exc)
        return "parse_failed"

    try:
        repo.replace_parsed_doc(report_id, parsed.model_dump())
    except Exception as exc:
        repo.mark_parse_failed(report_id, _error_text(exc))
        logger.warning("parsed_doc write failed report_id={} error={}", report_id, exc)
        return "parse_failed"

    if repo.mark_parsed(report_id, str(parsed.parser), int(parsed.page_count)):
        enqueue("consensus.extract.extract_report", report_id=report_id)
    return "parsed"


def _sweep_body(job_id: int | None = None) -> dict[str, Any]:
    now = utcnow()
    stuck_cutoff = now - STUCK_AFTER
    queue_cutoff = now - REQUEUE_AFTER
    stats: dict[str, Any] = {
        "stuck": 0,
        "failed": 0,
        "requeued": {"pending": 0, "downloaded": 0, "parsed": 0},
        "downstream": {"index": 0, "changes": 0, "graph": 0},
    }

    for row in repo.stuck_reports(stuck_cutoff):
        report_id = str(row["report_id"])
        status = str(row["status"])
        target, task = repo.STUCK_FALLBACK[status]
        if repo.move_stuck(report_id, status, target, stuck_cutoff):
            enqueue(task, report_id=report_id)
            stats["stuck"] += 1

    for row in repo.failed_reports():
        report_id = str(row["report_id"])
        status = str(row["status"])
        target, task = repo.FAILED_FALLBACK[status]
        if repo.move_failed(report_id, status, target):
            enqueue(task, report_id=report_id)
            stats["failed"] += 1

    for status, task in repo.STABLE_TASKS.items():
        for report_id in repo.stable_reports(status, queue_cutoff):
            if repo.touch_queued(report_id, status, queue_cutoff):
                enqueue(task, report_id=report_id)
                stats["requeued"][status] += 1

    downstream = (
        ("index", "consensus.index.index_report"),
        ("changes", "consensus.changes.changes_report"),
        ("graph", "consensus.graph.project_report"),
    )
    for stage, task in downstream:
        for report_id in repo.downstream_reports(stage, stuck_cutoff):
            if repo.touch_downstream(stage, report_id, stuck_cutoff):
                enqueue(task, report_id=report_id)
                stats["downstream"][stage] += 1

    logger.info("pipeline sweep finished: {}", stats)
    return stats


def sweep(job_id: int | None = None) -> dict[str, Any] | None:
    from consensus.core import jobs

    return jobs.run_job(job_id, None, lambda: _sweep_body(job_id))


def pipeline_status() -> PipelineStatus:
    counts = dict.fromkeys(repo.STATUSES, 0)
    counts.update(repo.status_counts())

    stages = {f"{stage}_{state}": 0 for stage in repo.STAGES for state in repo.STAGE_STATES}
    for row in repo.stage_counts():
        n = int(row["n"])
        stages[f"index_{row['index_status']}"] += n
        stages[f"changes_{row['changes_status']}"] += n
        stages[f"graph_{row['graph_status']}"] += n

    stocks = parse_set()
    settings = get_settings()
    return PipelineStatus(
        counts=counts,
        stages=stages,
        parse_set=[StockCode(root=code) for code in stocks],
        parse_set_size=len(stocks),
        parse_limit=settings.parse_limit,
        window_days=settings.parse_window_days,
    )
