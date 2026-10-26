"""Job progress over Redis pub/sub channel progress:{job_id}."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from consensus.core.cache import get_redis


def report(job_id: int, pct: int, message: str = "", status: str = "running") -> None:
    payload = {"job_id": job_id, "progress": max(0, min(100, int(pct))), "message": message, "status": status}
    get_redis().publish(f"progress:{job_id}", json.dumps(payload, ensure_ascii=False))


def subscribe(job_id: int, timeout_s: float = 1.0) -> Iterator[dict[str, Any] | None]:
    """Yields progress dicts; yields None on each idle timeout (callers use it for keep-alive)."""
    ps = get_redis().pubsub()
    ps.subscribe(f"progress:{job_id}")
    try:
        while True:
            msg = ps.get_message(ignore_subscribe_messages=True, timeout=timeout_s)
            yield json.loads(msg["data"]) if msg else None
    finally:
        ps.close()
