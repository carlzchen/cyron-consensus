"""Eval Celery task (contracts/tasks.yaml: consensus.evals.run)."""

from __future__ import annotations

from typing import Any

from consensus.core import jobs
from consensus.core.celery_app import celery_app
from consensus.evals import repo, service


def run(
    self: Any,
    job_id: int | None = None,
    suite: str = "extraction_eps",
    limit: int | None = None,
) -> Any:
    """Run one eval suite, persist it to eval_runs; job result = {"eval_run_id": id}."""

    def _progress(pct: int, message: str) -> None:
        if job_id is not None:
            jobs.set_progress(job_id, pct, message)

    def body() -> dict[str, Any]:
        _progress(5, f"running {suite}")
        metrics = service.run_suite(suite, limit)
        jobs.check_cancelled(job_id)
        _progress(90, "writing eval run")
        params = {"suite": suite, "limit": limit}
        run_id = repo.create(suite, params, metrics, created_by=created_by)
        return {"eval_run_id": run_id}

    created_by: int | None = None
    if job_id is not None:
        job = jobs.get(job_id)
        if job is not None:
            created_by = job.get("created_by")
    task_id = getattr(getattr(self, "request", None), "id", None)
    return jobs.run_job(job_id, task_id, body)


run = celery_app.task(bind=True, name="consensus.evals.run")(run)
