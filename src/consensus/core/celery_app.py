"""Celery application. Worker: `celery -A consensus.core.celery_app worker`; beat schedule from contracts/tasks.yaml."""

from __future__ import annotations

from celery import Celery
from celery.schedules import crontab

from consensus.core.config import get_settings

MODULES_WITH_TASKS = [
    "consensus.ingest.tasks",
    "consensus.analytics.tasks",
    "consensus.pipeline.tasks",
    "consensus.extract.tasks",
    "consensus.index.tasks",
    "consensus.changes.tasks",
    "consensus.graph.tasks",
    "consensus.brief.tasks",
    "consensus.signals.tasks",
    "consensus.evals.tasks",
    "consensus.ops.tasks",
]

celery_app = Celery(
    "consensus", broker=get_settings().redis_url, backend=get_settings().redis_url, include=MODULES_WITH_TASKS
)
celery_app.conf.update(
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_default_queue="default",
    task_routes={"consensus.pipeline.parse_report": {"queue": "parse"}},
    timezone="Asia/Shanghai",
    enable_utc=True,
    task_serializer="json",
    accept_content=["json"],
    beat_schedule={
        "ingest-morning": {"task": "consensus.ingest.incremental", "schedule": crontab(hour=7, minute=30)},
        "ingest-evening": {"task": "consensus.ingest.incremental", "schedule": crontab(hour=19, minute=30)},
        "brief-morning": {
            "task": "consensus.brief.generate_all",
            "schedule": crontab(hour=7, minute=45, day_of_week="mon-fri"),
        },
        "prices-evening": {"task": "consensus.ingest.prices_sync", "schedule": crontab(hour=19, minute=45)},
        "pipeline-sweep": {"task": "consensus.pipeline.sweep", "schedule": crontab(minute="*/10")},
    },
)
