"""index Celery tasks (names per contracts/tasks.yaml). Register with @celery_app.task(name=...)."""

from consensus.core.celery_app import celery_app
from consensus.index import service


@celery_app.task(name="consensus.index.index_report")
def index_report(report_id: str) -> None:
    service.index_report(report_id)
