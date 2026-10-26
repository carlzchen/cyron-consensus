"""ops jobs API: create/list/retry/cancel, visibility and admin-only access."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from consensus.core import jobs
from consensus.ops import repo, service

pytestmark = pytest.mark.integration


def _code(resp: Any) -> str:
    return str(resp.json()["error"]["code"])


def test_create_job_enqueues_backfill(api_client, make_user, auth_headers, fake_queue) -> None:
    admin = make_user("admin")
    resp = api_client.post(
        "/api/v1/jobs",
        json={"kind": "ingest_backfill", "params": {"start": "2024-10-26"}},
        headers=auth_headers(admin),
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["kind"] == "ingest_backfill"
    assert body["params"] == {"start": "2024-10-26"}
    assert body["status"] == "queued"
    assert body["progress"] == 0
    assert body["created_by"] == admin["id"]
    assert fake_queue.of("consensus.ingest.backfill") == [{"job_id": body["id"], "start": "2024-10-26"}]
    row = jobs.get(body["id"])
    assert row is not None
    assert row["status"] == "queued"
    assert json.loads(row["params"]) == {"start": "2024-10-26"}
    assert row["celery_task_id"] == "fake-1"


def test_create_job_rejects_non_startable_kind(api_client, make_user, auth_headers) -> None:
    resp = api_client.post(
        "/api/v1/jobs", json={"kind": "parse_report"}, headers=auth_headers(make_user("admin"))
    )
    assert resp.status_code == 422
    assert _code(resp) == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "params",
    [
        {"job_id": 5},
        {"foo": 1},
        {"start": "not-a-date"},
        {"start": "2024-13-01"},
        {"stock_codes": ["12345"]},
        {"stock_codes": "000333"},
        {"stock_codes": [333]},
        {"days": 0},
        {"days": 61},
        {"days": "7"},
        {"days": True},
    ],
)
def test_create_job_rejects_invalid_params(
    api_client, make_user, auth_headers, params: dict[str, Any]
) -> None:
    kind = "ingest_incremental" if "days" in params else "ingest_backfill"
    if "stock_codes" in params or "start" in params or "job_id" in params or "foo" in params:
        kind = "ingest_backfill"
    resp = api_client.post(
        "/api/v1/jobs",
        json={"kind": kind, "params": params},
        headers=auth_headers(make_user("admin")),
    )
    assert resp.status_code == 422, resp.text
    assert _code(resp) == "VALIDATION_ERROR"


def test_retry_failed_job_clears_error_and_reenqueues(
    api_client, make_user, auth_headers, fake_queue, redis
) -> None:
    admin = make_user("admin")
    job_id = jobs.create("ingest_backfill", {"start": "2024-10-26"}, created_by=admin["id"])
    assert jobs.start(job_id, "celery-old") is True
    jobs.fail(job_id, "boom")

    resp = api_client.post(f"/api/v1/jobs/{job_id}/retry", headers=auth_headers(admin))
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "queued"
    assert body["error"] is None
    assert body["progress"] == 0
    assert body["started_at"] is None
    assert body["finished_at"] is None
    assert fake_queue.of("consensus.ingest.backfill") == [{"job_id": job_id, "start": "2024-10-26"}]
    row = jobs.get(job_id)
    assert row is not None
    assert row["status"] == "queued"
    assert row["error"] is None
    assert row["started_at"] is None
    assert row["celery_task_id"] == "fake-1"


def test_retry_succeeded_job_conflicts(api_client, make_user, auth_headers, fake_queue, redis) -> None:
    admin = make_user("admin")
    job_id = jobs.create("pipeline_sweep", {}, created_by=admin["id"])
    assert jobs.start(job_id, "celery-ok") is True
    jobs.succeed(job_id, {"n": 1})
    before = len(fake_queue.calls)

    resp = api_client.post(f"/api/v1/jobs/{job_id}/retry", headers=auth_headers(admin))
    assert resp.status_code == 409
    assert _code(resp) == "JOB_NOT_RETRYABLE"
    assert len(fake_queue.calls) == before


def test_retry_missing_job_not_found(api_client, make_user, auth_headers) -> None:
    resp = api_client.post("/api/v1/jobs/999999/retry", headers=auth_headers(make_user("admin")))
    assert resp.status_code == 404
    assert _code(resp) == "JOB_NOT_FOUND"


def test_cancel_queued_job_marks_cancelled_and_revokes(
    api_client, make_user, auth_headers, monkeypatch
) -> None:
    admin = make_user("admin")
    job_id = jobs.create("pipeline_sweep", {}, created_by=admin["id"])
    repo.set_celery_task_id(job_id, "celery-9")
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def revoke(*args: Any, **kwargs: Any) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(service, "celery_app", SimpleNamespace(control=SimpleNamespace(revoke=revoke)))
    resp = api_client.post(f"/api/v1/jobs/{job_id}/cancel", headers=auth_headers(admin))
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "cancelled"
    assert calls == [(("celery-9",), {"terminate": False})]
    row = jobs.get(job_id)
    assert row is not None
    assert row["status"] == "cancelled"


def test_cancel_finished_job_conflicts(api_client, make_user, auth_headers, redis) -> None:
    admin = make_user("admin")
    job_id = jobs.create("pipeline_sweep", {}, created_by=admin["id"])
    assert jobs.start(job_id, "celery-ok") is True
    jobs.succeed(job_id, {})
    resp = api_client.post(f"/api/v1/jobs/{job_id}/cancel", headers=auth_headers(admin))
    assert resp.status_code == 409
    assert _code(resp) == "JOB_NOT_CANCELLABLE"


def test_cancel_missing_job_not_found(api_client, make_user, auth_headers) -> None:
    resp = api_client.post("/api/v1/jobs/999999/cancel", headers=auth_headers(make_user("admin")))
    assert resp.status_code == 404
    assert _code(resp) == "JOB_NOT_FOUND"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/v1/jobs", None),
        ("POST", "/api/v1/jobs", {"kind": "pipeline_sweep"}),
        ("POST", "/api/v1/jobs/1/retry", None),
        ("POST", "/api/v1/jobs/1/cancel", None),
        ("GET", "/api/v1/admin/storage", None),
        ("GET", "/api/v1/admin/unmapped-ratings", None),
    ],
)
def test_analyst_cannot_call_admin_job_and_ops_endpoints(
    api_client, make_user, auth_headers, method: str, path: str, body: Any
) -> None:
    resp = api_client.request(method, path, json=body, headers=auth_headers(make_user("analyst")))
    assert resp.status_code == 403, resp.text
    assert _code(resp) == "FORBIDDEN"


def test_list_jobs_filters_and_orders(api_client, make_user, auth_headers) -> None:
    admin = make_user("admin")
    first = jobs.create("pipeline_sweep", {}, created_by=admin["id"])
    second = jobs.create("graph_rebuild", {}, created_by=admin["id"])

    all_jobs = api_client.get("/api/v1/jobs", headers=auth_headers(admin))
    assert all_jobs.status_code == 200, all_jobs.text
    body = all_jobs.json()
    assert body["total"] == 2
    assert [item["id"] for item in body["items"]] == [second, first]

    filtered = api_client.get("/api/v1/jobs?status=queued&kind=graph_rebuild", headers=auth_headers(admin))
    assert filtered.status_code == 200
    assert [item["id"] for item in filtered.json()["items"]] == [second]

    empty = api_client.get("/api/v1/jobs?kind=parse_report", headers=auth_headers(admin))
    assert empty.status_code == 200
    assert empty.json()["items"] == []

    invalid = api_client.get("/api/v1/jobs?status=bogus", headers=auth_headers(admin))
    assert invalid.status_code == 422
    assert _code(invalid) == "VALIDATION_ERROR"


def test_job_visibility_and_events_admin_or_owner_only(api_client, make_user, auth_headers, redis) -> None:
    owner = make_user("analyst")
    other = make_user("analyst")
    admin = make_user("admin")
    job_id = jobs.create("signal_run", {"kind": "rev_mom_ic"}, created_by=owner["id"])
    assert jobs.start(job_id, "celery-signal") is True
    jobs.succeed(job_id, {"n": 1})

    own = api_client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers(owner))
    assert own.status_code == 200
    assert own.json()["id"] == job_id
    assert api_client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers(admin)).status_code == 200

    hidden = api_client.get(f"/api/v1/jobs/{job_id}", headers=auth_headers(other))
    assert hidden.status_code == 404
    assert _code(hidden) == "JOB_NOT_FOUND"

    own_events = api_client.get(f"/api/v1/jobs/{job_id}/events", headers=auth_headers(owner))
    assert own_events.status_code == 200
    assert "event: progress" in own_events.text
    assert '"status": "succeeded"' in own_events.text

    other_events = api_client.get(f"/api/v1/jobs/{job_id}/events", headers=auth_headers(other))
    assert other_events.status_code == 404
    assert _code(other_events) == "JOB_NOT_FOUND"
