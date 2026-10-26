"""HTTP contract tests for /evals/runs (needs Docker/MySQL)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from consensus.core import jobs
from consensus.evals import repo

pytestmark = pytest.mark.integration


def test_ac3_admin_starts_eval_run_and_analyst_is_forbidden(
    api_client: Any, make_user: Any, auth_headers: Any, fake_queue: Any
) -> None:
    admin = make_user("admin")
    resp = api_client.post(
        "/api/v1/evals/runs",
        headers=auth_headers(admin),
        json={"suite": "retrieval", "limit": 2},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["kind"] == "eval_run"
    assert body["status"] == "queued"
    assert body["params"] == {"suite": "retrieval", "limit": 2}

    calls = fake_queue.of("consensus.evals.run")
    assert len(calls) == 1
    assert calls[0] == {"job_id": body["id"], "suite": "retrieval", "limit": 2}

    analyst = make_user("analyst")
    denied = api_client.post(
        "/api/v1/evals/runs",
        headers=auth_headers(analyst),
        json={"suite": "retrieval"},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"
    assert len(fake_queue.of("consensus.evals.run")) == 1


def test_list_and_get_eval_runs_filter_by_suite(api_client: Any, make_user: Any, auth_headers: Any) -> None:
    retrieval_id = repo.create("retrieval", {"suite": "retrieval"}, {"n": 0, "modes": {}})
    other_id = repo.create("rating_norm", {"suite": "rating_norm"}, {"n": 0, "agree_rate": None})
    user = make_user("pm")

    listed = api_client.get(
        "/api/v1/evals/runs",
        params={"suite": "retrieval", "page": 1, "size": 10},
        headers=auth_headers(user),
    )
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 1
    assert body["page"] == 1
    assert body["size"] == 10
    assert body["items"][0]["id"] == retrieval_id
    assert body["items"][0]["suite"] == "retrieval"
    assert body["items"][0]["metrics"] == {"n": 0, "modes": {}}

    detail = api_client.get(f"/api/v1/evals/runs/{other_id}", headers=auth_headers(user))
    assert detail.status_code == 200
    assert detail.json()["suite"] == "rating_norm"
    assert detail.json()["params"] == {"suite": "rating_norm"}


def test_get_unknown_eval_run_returns_404(api_client: Any, make_user: Any, auth_headers: Any) -> None:
    user = make_user("admin")
    resp = api_client.get("/api/v1/evals/runs/999999", headers=auth_headers(user))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "EVAL_RUN_NOT_FOUND"


def test_invalid_suite_and_limit_are_rejected(api_client: Any, make_user: Any, auth_headers: Any) -> None:
    admin = make_user("admin")
    bad_suite = api_client.post(
        "/api/v1/evals/runs",
        headers=auth_headers(admin),
        json={"suite": "nope"},
    )
    assert bad_suite.status_code == 422
    assert bad_suite.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_limit = api_client.post(
        "/api/v1/evals/runs",
        headers=auth_headers(admin),
        json={"suite": "retrieval", "limit": 0},
    )
    assert bad_limit.status_code == 422
    assert bad_limit.json()["error"]["code"] == "VALIDATION_ERROR"


def test_completed_task_writes_eval_run(
    api_client: Any, make_user: Any, auth_headers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from consensus.evals.tasks import run as eval_run

    monkeypatch.setattr("consensus.core.progress.report", lambda *args, **kwargs: None)
    admin = make_user("admin")
    job_id = jobs.create("eval_run", {"suite": "extraction_eps"}, created_by=int(admin["id"]))

    outcome = eval_run(job_id=job_id, suite="extraction_eps")

    assert outcome is not None
    run_id = int(outcome["eval_run_id"])
    job = jobs.get(job_id)
    assert job is not None
    assert job["status"] == "succeeded"
    assert json.loads(job["result"]) == {"eval_run_id": run_id}

    detail = api_client.get(f"/api/v1/evals/runs/{run_id}", headers=auth_headers(admin))
    assert detail.status_code == 200
    body = detail.json()
    assert body["suite"] == "extraction_eps"
    assert body["metrics"]["n"] == 0
    assert body["metrics"]["exact_rate"] is None
