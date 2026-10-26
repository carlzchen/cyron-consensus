"""pipeline Celery tasks (names per contracts/tasks.yaml). Register with @celery_app.task(name=...)."""

from __future__ import annotations

from typing import Any

from consensus.core.celery_app import celery_app
from consensus.pipeline import service


@celery_app.task(name="consensus.pipeline.enqueue_pending")
def enqueue_pending() -> int:
    return service.enqueue_pending()


@celery_app.task(name="consensus.pipeline.download_report")
def download_report(report_id: str) -> str:
    return service.download_report(report_id)


@celery_app.task(name="consensus.pipeline.parse_report")
def parse_report(report_id: str) -> str:
    return service.parse_report(report_id)


@celery_app.task(name="consensus.pipeline.sweep")
def sweep(job_id: int | None = None) -> dict[str, Any] | None:
    return service.sweep(job_id)
