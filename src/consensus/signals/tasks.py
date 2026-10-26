"""Signal-study Celery task (contracts/tasks.yaml: consensus.signals.run)."""

from __future__ import annotations

from datetime import date
from typing import Any

from consensus.core import jobs
from consensus.core.celery_app import celery_app
from consensus.signals import repo, service


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    return date.fromisoformat(str(value)[:10])


def run(
    self: Any,
    job_id: int | None = None,
    kind: str = "rev_mom_ic",
    date_from: str | None = None,
    date_to: str | None = None,
) -> Any:
    """Compute one signal study and persist it to signal_runs; job result = {"signal_run_id": id}."""

    def _progress(pct: int, message: str) -> None:
        if job_id is not None:
            jobs.set_progress(job_id, pct, message)

    def body() -> dict[str, Any]:
        _progress(5, "loading panel")
        start = _parse_date(date_from)
        end = _parse_date(date_to)
        if start is not None and end is not None and start > end:
            raise ValueError("date_from must be <= date_to")
        result = service.build_result(kind, start, end)
        jobs.check_cancelled(job_id)
        _progress(90, "writing signal run")
        params = {
            "kind": kind,
            "date_from": start.isoformat() if start else None,
            "date_to": end.isoformat() if end else None,
        }
        run_id = repo.create(kind, params, result)
        return {"signal_run_id": run_id}

    task_id = getattr(getattr(self, "request", None), "id", None)
    return jobs.run_job(job_id, task_id, body)


run = celery_app.task(bind=True, name="consensus.signals.run")(run)
