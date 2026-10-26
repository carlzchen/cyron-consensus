"""analytics Celery tasks (names per contracts/tasks.yaml). Register with @celery_app.task(name=...)."""

from consensus.core.celery_app import celery_app  # noqa: F401
