"""ops business logic (contracts/openapi.yaml x-module: ops, contracts/tasks.yaml job_kinds)."""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from collections.abc import Iterator
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, cast

import yaml
from sqlalchemy import text

from consensus.core import api_models, cache, db, graphdb, jobs, models, mongo, progress, storage, vector
from consensus.core.auth import CurrentUser
from consensus.core.celery_app import celery_app
from consensus.core.config import get_settings
from consensus.core.errors import AppError, ErrorCode
from consensus.core.log import logger
from consensus.core.tasks import enqueue
from consensus.core.timeutil import as_utc
from consensus.ops import repo

TASKS_CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "tasks.yaml"
JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_STOCK_CODE_RE = re.compile(r"[0-9]{6}")


@lru_cache(maxsize=1)
def job_kinds() -> dict[str, dict[str, Any]]:
    data = yaml.safe_load(TASKS_CONTRACT.read_text(encoding="utf-8"))
    return dict(data["job_kinds"])


def _error(code: ErrorCode, message: str, status: int, details: dict[str, Any] | None = None) -> AppError:
    return AppError(code, message, status, details)


def _validation(message: str, **details: Any) -> AppError:
    return _error(ErrorCode.VALIDATION_ERROR, message, 422, details)


def _bad_param(key: str, spec: str) -> AppError:
    return _validation("invalid job params", params={key: f"expected {spec}"})


def _check_param(key: str, spec: str, value: Any) -> None:
    optional = spec.endswith("?")
    base = spec[:-1] if optional else spec
    if value is None:
        if optional:
            return
        raise _bad_param(key, spec)
    if base == "date":
        if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
            raise _bad_param(key, spec)
        try:
            date.fromisoformat(value)
        except ValueError as e:
            raise _bad_param(key, spec) from e
        return
    if base.startswith("list[") and base.endswith("]"):
        if not isinstance(value, list) or any(
            not isinstance(item, str) or not _STOCK_CODE_RE.fullmatch(item) for item in value
        ):
            raise _bad_param(key, spec)
        return
    if base.startswith("int"):
        if isinstance(value, bool) or not isinstance(value, int):
            raise _bad_param(key, spec)
        bounds = re.fullmatch(r"int\s+(\d+)\.\.(\d+)", base)
        if bounds and not (int(bounds.group(1)) <= value <= int(bounds.group(2))):
            raise _bad_param(key, spec)
        return
    if base == "str":
        if not isinstance(value, str):
            raise _bad_param(key, spec)
        return
    raise _error(ErrorCode.INTERNAL_ERROR, f"unsupported param spec {spec}", 500)


def validate_params(kind: str, raw: dict[str, Any] | None) -> dict[str, Any]:
    """Only the keys listed for this job kind in contracts/tasks.yaml are accepted."""
    spec = job_kinds().get(kind)
    if spec is None:
        raise _validation("unknown job kind", kind=kind)
    params = raw or {}
    allowed: dict[str, str] = dict(spec.get("params") or {})
    unknown = sorted(set(params) - set(allowed))
    if unknown:
        raise _validation("invalid job params", params={key: "unknown" for key in unknown})
    for key, value in params.items():
        _check_param(key, allowed[key], value)
    return dict(params)


def _json_value(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, dict | list):
        return value
    if isinstance(value, bytes | bytearray):
        value = value.decode()
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return default


def job_payload(row: dict[str, Any]) -> dict[str, Any]:
    started_at = row.get("started_at")
    finished_at = row.get("finished_at")
    created_by = row.get("created_by")
    return {
        "id": int(row["id"]),
        "kind": str(row["kind"]),
        "params": _json_value(row.get("params"), {}),
        "status": str(row["status"]),
        "progress": int(row.get("progress") or 0),
        "message": row.get("message"),
        "result": _json_value(row.get("result"), None),
        "error": row.get("error"),
        "created_by": int(created_by) if created_by is not None else None,
        "created_at": as_utc(row["created_at"]),
        "started_at": as_utc(started_at) if started_at is not None else None,
        "finished_at": as_utc(finished_at) if finished_at is not None else None,
    }


def _visible(job_id: int, user: CurrentUser) -> dict[str, Any]:
    row = repo.get_job(job_id)
    if row is None or (user.role != "admin" and row.get("created_by") != user.id):
        raise _error(ErrorCode.JOB_NOT_FOUND, "job not found", 404)
    return row


def get_job(job_id: int, user: CurrentUser) -> dict[str, Any]:
    return job_payload(_visible(job_id, user))


def list_jobs(status: str | None, kind: str | None, page: int, size: int) -> dict[str, Any]:
    if status is not None and status not in JOB_STATUSES:
        raise _validation("invalid status", status=status)
    if kind is not None and kind not in jobs.JOB_KINDS:
        raise _validation("invalid kind", kind=kind)
    rows, total = repo.list_jobs(status=status, kind=kind, limit=size, offset=(page - 1) * size)
    return {"items": [job_payload(r) for r in rows], "total": total, "page": page, "size": size}


def create_job(kind: str, raw_params: dict[str, Any] | None, created_by: int | None) -> dict[str, Any]:
    spec = job_kinds().get(kind)
    if spec is None or not bool(spec.get("admin_startable")):
        raise _validation("job kind cannot be started manually", kind=kind)
    params = validate_params(kind, raw_params)
    job_id = jobs.create(kind, params, created_by=created_by)
    celery_task_id = enqueue(str(spec["task"]), job_id=job_id, **params)
    repo.set_celery_task_id(job_id, celery_task_id)
    row = repo.get_job(job_id)
    if row is None:  # pragma: no cover - the row was just inserted
        raise _error(ErrorCode.INTERNAL_ERROR, "job row disappeared", 500)
    return job_payload(row)


def retry_job(job_id: int) -> dict[str, Any]:
    row = repo.get_job(job_id)
    if row is None:
        raise _error(ErrorCode.JOB_NOT_FOUND, "job not found", 404)
    if row.get("status") != "failed":
        raise _error(ErrorCode.JOB_NOT_RETRYABLE, "job is not failed", 409, {"status": row.get("status")})
    spec = job_kinds().get(str(row["kind"]))
    if spec is None:  # pragma: no cover - jobs.kind is constrained by the contract and DB
        raise _validation("unknown job kind", kind=row["kind"])
    params = _json_value(row.get("params"), {})
    params.pop("job_id", None)
    if not repo.prepare_retry(job_id):
        raise _error(ErrorCode.JOB_NOT_RETRYABLE, "job is not failed", 409)
    celery_task_id = enqueue(str(spec["task"]), job_id=job_id, **params)
    repo.set_celery_task_id(job_id, celery_task_id)
    updated = repo.get_job(job_id)
    if updated is None:  # pragma: no cover
        raise _error(ErrorCode.INTERNAL_ERROR, "job row disappeared", 500)
    return job_payload(updated)


def cancel_job(job_id: int) -> dict[str, Any]:
    row = repo.get_job(job_id)
    if row is None:
        raise _error(ErrorCode.JOB_NOT_FOUND, "job not found", 404)
    if row.get("status") not in ("queued", "running"):
        raise _error(
            ErrorCode.JOB_NOT_CANCELLABLE, "job is not cancellable", 409, {"status": row.get("status")}
        )
    if not repo.mark_cancelled(job_id):
        raise _error(ErrorCode.JOB_NOT_CANCELLABLE, "job is not cancellable", 409)
    celery_task_id = row.get("celery_task_id")
    if celery_task_id:
        celery_app.control.revoke(str(celery_task_id), terminate=False)
    updated = repo.get_job(job_id)
    if updated is None:  # pragma: no cover
        raise _error(ErrorCode.INTERNAL_ERROR, "job row disappeared", 500)
    return job_payload(updated)


# ------------------------------------------------------------------ health
def _mysql_check() -> bool:
    with db.session_scope() as s:
        s.execute(text("SELECT 1"))
    return True


def _redis_check() -> bool:
    return bool(cache.get_redis().ping())


def _mongo_check() -> bool:
    mongo.get_db().command("ping")
    return True


def _minio_check() -> bool:
    return bool(storage.get_client().bucket_exists(storage.reports_bucket()))


def _milvus_check() -> bool:
    vector.get_client().list_collections()
    return True


def _neo4j_check() -> bool:
    with graphdb.get_driver().session() as s:
        s.run("RETURN 1").consume()
    return True


def _model_server_check() -> bool:
    return bool(models.get_model_client().health().get("ok", False))


def _llm_check() -> bool:
    return bool(get_settings().llm_api_key)


def _probe(fn: Any) -> tuple[bool, str | None]:
    try:
        result = fn()
    except Exception as e:  # each component is reported independently
        return False, type(e).__name__
    if result is False:
        return False, "false"
    return True, None


def health() -> api_models.Health:
    checks = {
        "mysql": _mysql_check,
        "redis": _redis_check,
        "mongo": _mongo_check,
        "minio": _minio_check,
        "milvus": _milvus_check,
        "neo4j": _neo4j_check,
        "model_server": _model_server_check,
        "llm": _llm_check,
    }
    deadline = time.monotonic() + 2.0
    outcomes: dict[str, tuple[bool, str | None]] = {}

    def run(name: str, fn: Any) -> None:
        outcomes[name] = _probe(fn)

    threads: list[tuple[str, threading.Thread]] = []
    for name, fn in checks.items():
        thread = threading.Thread(target=run, args=(name, fn), daemon=True)
        thread.start()
        threads.append((name, thread))

    results: dict[str, api_models.ComponentHealth] = {}
    for name, thread in threads:
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if thread.is_alive():
            results[name] = api_models.ComponentHealth(ok=False, detail="TimeoutError")
        else:
            ok, detail = outcomes.get(name, (False, "TimeoutError"))
            results[name] = api_models.ComponentHealth(ok=ok, detail=detail)
    components = api_models.HealthComponents(
        mysql=results["mysql"],
        redis=results["redis"],
        mongo=results["mongo"],
        minio=results["minio"],
        milvus=results["milvus"],
        neo4j=results["neo4j"],
        model_server=results["model_server"],
        llm=results["llm"],
    )
    return api_models.Health(ok=components.mysql.ok and components.redis.ok, components=components)


# ------------------------------------------------------------------ storage
def _minio_usage() -> tuple[int, int]:
    objects = storage.get_client().list_objects(storage.reports_bucket(), recursive=True)
    count = 0
    size = 0
    for obj in objects:
        count += 1
        size += int(getattr(obj, "size", 0) or 0)
    return size, count


def _mongo_bytes() -> int:
    stats = mongo.get_db().command("dbStats")
    return int(stats.get("dataSize", 0) or 0)


def _milvus_rows() -> dict[str, int]:
    client = vector.get_client()
    out: dict[str, int] = {}
    for name in (vector.chunks_name(), vector.points_name()):
        try:
            if not client.has_collection(name):
                out[name] = 0
                continue
            out[name] = int(client.get_collection_stats(name).get("row_count", 0) or 0)
        except Exception as e:  # a missing collection should not make the whole endpoint fail
            logger.debug("storage: milvus {} failed: {}", name, type(e).__name__)
            out[name] = 0
    return out


def storage_usage() -> api_models.StorageUsage:
    try:
        minio_bytes, minio_objects = _minio_usage()
    except Exception as e:
        logger.debug("storage: minio failed: {}", type(e).__name__)
        minio_bytes, minio_objects = 0, 0
    try:
        mongo_bytes = _mongo_bytes()
    except Exception as e:
        logger.debug("storage: mongo failed: {}", type(e).__name__)
        mongo_bytes = 0
    try:
        mysql_bytes = repo.mysql_data_bytes()
    except Exception as e:
        logger.debug("storage: mysql failed: {}", type(e).__name__)
        mysql_bytes = 0
    try:
        milvus_rows = _milvus_rows()
    except Exception as e:
        logger.debug("storage: milvus failed: {}", type(e).__name__)
        milvus_rows = {vector.chunks_name(): 0, vector.points_name(): 0}
    # disk_free_bytes is the disk of the container / Docker VM, not the user's host disk.
    return api_models.StorageUsage(
        minio_bytes=minio_bytes,
        minio_objects=minio_objects,
        mongo_bytes=mongo_bytes,
        mysql_bytes=mysql_bytes,
        milvus_rows=milvus_rows,
        disk_free_bytes=int(shutil.disk_usage("/").free),
    )


def unmapped_ratings() -> list[api_models.UnmappedRating]:
    return [
        api_models.UnmappedRating(
            raw=str(row["raw"]),
            source=cast(Literal["eastmoney", "pdf"], str(row["source"])),
            count=int(row["cnt"]),
            example_report_id=str(row["example_report_id"]),
        )
        for row in repo.unmapped_ratings()
    ]


# ------------------------------------------------------------------ SSE
def _progress_payload(job_id: int, pct: Any, message: Any, status: Any) -> dict[str, Any]:
    status_text = str(status or "running")
    if status_text not in JOB_STATUSES:
        status_text = "running"
    return {
        "job_id": int(job_id),
        "progress": max(0, min(100, int(pct or 0))),
        "message": str(message or ""),
        "status": status_text,
    }


def _row_progress(row: dict[str, Any]) -> dict[str, Any]:
    return _progress_payload(int(row["id"]), row.get("progress"), row.get("message"), row.get("status"))


def _sse(event: dict[str, Any]) -> dict[str, str]:
    return {"event": "progress", "data": json.dumps(event, ensure_ascii=False)}


def job_event_stream(job_id: int) -> Iterator[dict[str, str]]:
    """First the current DB state, then Redis progress messages until a terminal status."""
    subscription = progress.subscribe(job_id, timeout_s=1.0)
    try:
        row = repo.get_job(job_id)
        if row is None:  # pragma: no cover - the route checks visibility first
            return
        current = _row_progress(row)
        yield _sse(current)
        if current["status"] in TERMINAL_STATUSES:
            return
        while True:
            event = next(subscription, None)
            if event is None:
                row = repo.get_job(job_id)
                if row is not None:
                    current = _row_progress(row)
                    if current["status"] in TERMINAL_STATUSES:
                        yield _sse(current)
                        return
                continue
            current = _progress_payload(
                job_id, event.get("progress"), event.get("message"), event.get("status")
            )
            yield _sse(current)
            if current["status"] in TERMINAL_STATUSES:
                return
    finally:
        close = getattr(subscription, "close", None)
        if close is not None:
            close()
