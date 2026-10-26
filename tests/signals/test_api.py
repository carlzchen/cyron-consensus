"""HTTP contract tests for /signals/runs (needs Docker/MySQL)."""

from __future__ import annotations

import pytest

from consensus.core import jobs
from consensus.signals import repo, service

pytestmark = pytest.mark.integration


def test_ac3_pm_starts_signal_run_and_analyst_is_forbidden(
    api_client, make_user, auth_headers, fake_queue
) -> None:
    pm = make_user("pm")
    resp = api_client.post("/api/v1/signals/runs", headers=auth_headers(pm), json={"kind": "rev_mom_ic"})
    assert resp.status_code == 202
    body = resp.json()
    assert body["kind"] == "signal_run"
    assert body["status"] == "queued"

    calls = fake_queue.of("consensus.signals.run")
    assert len(calls) == 1
    assert calls[0]["job_id"] == body["id"]
    assert calls[0]["kind"] == "rev_mom_ic"
    assert calls[0]["date_from"] is None

    analyst = make_user("analyst")
    denied = api_client.post(
        "/api/v1/signals/runs", headers=auth_headers(analyst), json={"kind": "rev_mom_ic"}
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"
    assert len(fake_queue.of("consensus.signals.run")) == 1


def test_ac3_post_accepts_date_range_and_validates_order(
    api_client, make_user, auth_headers, fake_queue
) -> None:
    pm = make_user("pm")
    ok = api_client.post(
        "/api/v1/signals/runs",
        headers=auth_headers(pm),
        json={"kind": "upgrade_event", "date_from": "2025-01-01", "date_to": "2025-03-31"},
    )
    assert ok.status_code == 202
    assert fake_queue.of("consensus.signals.run")[0]["date_from"] == "2025-01-01"

    bad = api_client.post(
        "/api/v1/signals/runs",
        headers=auth_headers(pm),
        json={"kind": "upgrade_event", "date_from": "2025-04-01", "date_to": "2025-01-01"},
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "INVALID_DATE_RANGE"


def test_ac4_completed_run_returns_five_fixed_caveats(
    api_client, make_user, auth_headers, monkeypatch
) -> None:
    from consensus.signals.tasks import run as signals_run

    monkeypatch.setattr("consensus.core.progress.report", lambda *args, **kwargs: None)

    job_id = jobs.create("signal_run", {"kind": "upgrade_event"}, created_by=None)
    outcome = signals_run(job_id=job_id, kind="upgrade_event")
    assert outcome is not None
    run_id = int(outcome["signal_run_id"])

    user = make_user("analyst")
    resp = api_client.get(f"/api/v1/signals/runs/{run_id}", headers=auth_headers(user))
    assert resp.status_code == 200
    result = resp.json()["result"]
    assert result["caveats"] == service.caveats(0)
    assert len(result["caveats"]) == 5
    joined = " ".join(result["caveats"])
    assert "幸存者偏差" in joined
    assert "交易成本" in joined
    assert "不是策略业绩" in joined
    assert "目标财年" in joined

    assert resp.json()["kind"] == "upgrade_event"


def test_edge_unknown_run_returns_404(api_client, make_user, auth_headers) -> None:
    user = make_user("pm")
    resp = api_client.get("/api/v1/signals/runs/999999", headers=auth_headers(user))
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "SIGNAL_RUN_NOT_FOUND"


def test_list_signal_runs_filters_by_kind_and_paginates(api_client, make_user, auth_headers) -> None:
    repo.create("rev_mom_ic", {}, {"caveats": service.caveats(1)})
    repo.create("upgrade_event", {}, {"caveats": service.caveats(1)})

    user = make_user("pm")
    resp = api_client.get("/api/v1/signals/runs", params={"kind": "breadth_ic"}, headers=auth_headers(user))
    assert resp.status_code == 200
    assert resp.json()["items"] == []
    assert resp.json()["total"] == 0

    resp = api_client.get(
        "/api/v1/signals/runs",
        params={"kind": "rev_mom_ic", "page": 1, "size": 10},
        headers=auth_headers(user),
    )
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["kind"] == "rev_mom_ic"
    assert len(body["items"][0]["result"]["caveats"]) == 5


def test_run_months_expose_the_target_fiscal_year(api_client, make_user, auth_headers) -> None:
    run_id = repo.create(
        "rev_mom_ic",
        {"kind": "rev_mom_ic"},
        {
            "months": [{"month": "2024-10", "ic": 1.0, "n": 25, "fy": 2026}],
            "caveats": service.caveats(1),
        },
    )
    user = make_user("pm")
    resp = api_client.get(f"/api/v1/signals/runs/{run_id}", headers=auth_headers(user))
    assert resp.status_code == 200
    assert resp.json()["result"]["months"] == [{"month": "2024-10", "ic": 1.0, "n": 25, "fy": 2026}]
