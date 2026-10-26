"""ops progress SSE: initial DB state, Redis updates, terminal end and token auth."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

from consensus.core import jobs
from consensus.core.auth import create_token

pytestmark = pytest.mark.integration


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        event = "message"
        data: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
        if data:
            out.append((event, json.loads("\n".join(data))))
    return out


def test_events_streams_db_state_then_redis_progress_until_succeeded(
    redis, api_client, make_user, auth_headers
) -> None:
    admin = make_user("admin")
    job_id = jobs.create("analytics_recompute", {"start": "2024-10-26"}, created_by=admin["id"])
    assert jobs.start(job_id, "celery-live") is True
    channel = f"progress:{job_id}"
    errors: list[BaseException] = []

    def publish() -> None:
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if redis.pubsub_numsub(channel)[0][1] > 0:
                    break
                time.sleep(0.02)
            jobs.set_progress(job_id, 40, "half")
            jobs.succeed(job_id, {"n": 2})
        except BaseException as e:  # surfaced below so the test cannot pass silently
            errors.append(e)

    thread = threading.Thread(target=publish, daemon=True)
    thread.start()
    try:
        resp = api_client.get(f"/api/v1/jobs/{job_id}/events", headers=auth_headers(admin))
    finally:
        thread.join(timeout=10.0)
    assert not errors
    assert resp.status_code == 200, resp.text
    events = _parse_sse(resp.text)
    assert events
    assert all(event == "progress" for event, _ in events)
    payloads = [data for _, data in events]
    assert payloads[0]["status"] == "running"
    assert payloads[0]["progress"] == 0
    assert any(item["progress"] == 40 for item in payloads)
    assert payloads[-1]["progress"] == 100
    assert payloads[-1]["status"] == "succeeded"
    row = jobs.get(job_id)
    assert row is not None
    assert row["status"] == "succeeded"


def test_events_accepts_access_token_query_param(redis, api_client, make_user) -> None:
    owner = make_user("analyst")
    job_id = jobs.create("signal_run", {"kind": "breadth_ic"}, created_by=owner["id"])
    assert jobs.start(job_id, "celery-token") is True
    jobs.succeed(job_id, {})
    token = create_token(owner["id"], owner["role"])[0]

    resp = api_client.get(f"/api/v1/jobs/{job_id}/events?access_token={token}")
    assert resp.status_code == 200, resp.text
    events = _parse_sse(resp.text)
    assert events
    assert events[-1][1]["status"] == "succeeded"

    # Only SSE routes accept ?access_token=; normal routes still require the Bearer header.
    normal = api_client.get(f"/api/v1/jobs/{job_id}?access_token={token}")
    assert normal.status_code == 401
    assert normal.json()["error"]["code"] == "UNAUTHORIZED"


def test_events_missing_job_not_found(api_client, make_user, auth_headers) -> None:
    resp = api_client.get("/api/v1/jobs/999999/events", headers=auth_headers(make_user("admin")))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "JOB_NOT_FOUND"
