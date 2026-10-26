"""signals HTTP operations (contracts/openapi.yaml x-module: signals). Mounted under /api/v1."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query

from consensus.core import jobs, tasks
from consensus.core.api_models import (
    Job,
    SignalMonth,
    SignalResult,
    SignalRun,
    SignalRunCreate,
    SignalRunPage,
)
from consensus.core.auth import CurrentUser, current_user, require_role
from consensus.core.errors import AppError, ErrorCode
from consensus.core.pagination import PageParams, page_params
from consensus.core.serialize import iso
from consensus.signals import repo

router = APIRouter()

SignalKind = Literal["rev_mom_ic", "breadth_ic", "upgrade_event"]


class SignalMonthFy(SignalMonth):
    """Contract SignalMonth (open object) plus the target fiscal year used that month."""

    fy: int | None = None


class SignalResultFy(SignalResult):
    months: list[SignalMonthFy] | None = None  # type: ignore[assignment]


class SignalRunFy(SignalRun):
    result: SignalResultFy


class SignalRunPageFy(SignalRunPage):
    items: list[SignalRunFy]  # type: ignore[assignment]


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
        "kind": str(row["kind"]),
        "params": row.get("params") or {},
        "result": row.get("result") or {"caveats": []},
        "created_at": iso(row.get("created_at")),
    }


@router.get("/signals/runs", response_model=SignalRunPageFy)
def list_signal_runs(
    kind: SignalKind | None = Query(None),
    page: PageParams = Depends(page_params),
    _user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    items, total = repo.list_runs(kind, page.size, page.offset)
    return {
        "items": [_run_out(r) for r in items],
        "total": total,
        "page": page.page,
        "size": page.size,
    }


@router.post("/signals/runs", response_model=Job, status_code=202)
def start_signal_run(
    body: SignalRunCreate,
    user: CurrentUser = Depends(require_role("pm", "admin")),
) -> dict[str, Any]:
    start: date | None = body.date_from
    end: date | None = body.date_to
    if start is not None and end is not None and start > end:
        raise AppError(ErrorCode.INVALID_DATE_RANGE, "date_from must be <= date_to", 422)

    kind = str(body.kind.root)
    date_from = start.isoformat() if start else None
    date_to = end.isoformat() if end else None
    params = {"kind": kind, "date_from": date_from, "date_to": date_to}
    job_id = jobs.create("signal_run", params, created_by=user.id)
    tasks.enqueue(
        "consensus.signals.run",
        job_id=job_id,
        kind=kind,
        date_from=date_from,
        date_to=date_to,
    )
    row = jobs.get(job_id)
    if row is None:  # pragma: no cover - inserted immediately above
        raise AppError(ErrorCode.JOB_NOT_FOUND, "job not found", 404)
    return _job_out(row)


@router.get("/signals/runs/{run_id}", response_model=SignalRunFy)
def get_signal_run(
    run_id: int,
    _user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    row = repo.get(run_id)
    if row is None:
        raise AppError(ErrorCode.SIGNAL_RUN_NOT_FOUND, "signal run not found", 404, {"run_id": run_id})
    return _run_out(row)
