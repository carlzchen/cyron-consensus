"""Eval HTTP operations (contracts/openapi.yaml x-module: evals). Mounted under /api/v1."""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query

from consensus.core import jobs, tasks
from consensus.core.api_models import EvalRun, EvalRunCreate, EvalRunPage, Job
from consensus.core.auth import CurrentUser, current_user, require_role
from consensus.core.errors import AppError, ErrorCode
from consensus.core.pagination import PageParams, page_params
from consensus.core.serialize import iso
from consensus.evals import repo

router = APIRouter()

SuiteName = Literal[
    "extraction_eps",
    "rating_norm",
    "retrieval",
    "argument_change",
    "parser_compare",
]


def _loads(value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        return json.loads(value)
    return value


def _job_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "kind": str(row["kind"]),
        "params": _loads(row.get("params"), {}),
        "status": str(row["status"]),
        "progress": int(row.get("progress") or 0),
        "message": row.get("message"),
        "result": _loads(row.get("result"), None),
        "error": row.get("error"),
        "created_by": row.get("created_by"),
        "created_at": iso(row.get("created_at")),
        "started_at": iso(row.get("started_at")),
        "finished_at": iso(row.get("finished_at")),
    }


def _run_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "suite": str(row["suite"]),
        "params": row.get("params") or {},
        "metrics": row.get("metrics") or {},
        "created_at": iso(row.get("created_at")),
    }


@router.get("/evals/runs", response_model=EvalRunPage)
def list_eval_runs(
    suite: SuiteName | None = Query(None),
    page: PageParams = Depends(page_params),
    _user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    items, total = repo.list_runs(suite, page.size, page.offset)
    return {
        "items": [_run_out(r) for r in items],
        "total": total,
        "page": page.page,
        "size": page.size,
    }


@router.post("/evals/runs", response_model=Job, status_code=202)
def start_eval_run(
    body: EvalRunCreate,
    user: CurrentUser = Depends(require_role("admin")),
) -> dict[str, Any]:
    suite = str(body.suite.root)
    params = {"suite": suite, "limit": body.limit}
    job_id = jobs.create("eval_run", params, created_by=user.id)
    tasks.enqueue("consensus.evals.run", job_id=job_id, suite=suite, limit=body.limit)
    row = jobs.get(job_id)
    if row is None:  # pragma: no cover - inserted immediately above
        raise AppError(ErrorCode.JOB_NOT_FOUND, "job not found", 404)
    return _job_out(row)


@router.get("/evals/runs/{run_id}", response_model=EvalRun)
def get_eval_run(
    run_id: int,
    _user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    row = repo.get(run_id)
    if row is None:
        raise AppError(ErrorCode.EVAL_RUN_NOT_FOUND, "eval run not found", 404, {"run_id": run_id})
    return _run_out(row)
