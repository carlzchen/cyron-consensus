"""changes Celery tasks (names per contracts/tasks.yaml)."""

from consensus.changes.service import changes_report as _changes_report
from consensus.core.celery_app import celery_app


@celery_app.task(name="consensus.changes.changes_report")
def changes_report(report_id: str) -> int:
    return _changes_report(report_id)
