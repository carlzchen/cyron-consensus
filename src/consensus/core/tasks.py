"""Enqueue Celery tasks by name (contracts/tasks.yaml). Modules never import each other's task functions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_override: Callable[[str, dict[str, Any]], str] | None = None


def set_enqueue(fn: Callable[[str, dict[str, Any]], str] | None) -> None:
    """Tests: route enqueue() to a recorder (see core.testing fake_queue)."""
    global _override
    _override = fn


def enqueue(name: str, **kwargs: Any) -> str:
    if _override is not None:
        return _override(name, kwargs)
    from consensus.core.celery_app import celery_app

    queue = "parse" if name == "consensus.pipeline.parse_report" else "default"
    return str(celery_app.send_task(name, kwargs=kwargs, queue=queue).id)
