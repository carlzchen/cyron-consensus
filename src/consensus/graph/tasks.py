"""graph Celery tasks (names per contracts/tasks.yaml). Register with @celery_app.task(name=...)."""

from __future__ import annotations

from typing import Any

from consensus.core import jobs
from consensus.core.celery_app import celery_app
from consensus.graph import projection


@celery_app.task(name="consensus.graph.project_report")
def project_report(report_id: str) -> bool:
    """Incremental projection of one report (no job row)."""
    return projection.project_report(report_id)


@celery_app.task(name="consensus.graph.rebuild")
def rebuild(job_id: int) -> dict[str, Any] | None:
    """Full graph rebuild; the job row (kind graph_rebuild) drives progress / result."""
    return jobs.run_job(job_id, None, lambda: projection.rebuild(job_id))
