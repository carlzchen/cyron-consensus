"""GET /pipeline/status contract tests (US-05 AC5)."""

from __future__ import annotations

from datetime import date

import pytest

from consensus.core.testing import factories

pytestmark = pytest.mark.integration

STATUSES = [
    "meta_only",
    "pending",
    "downloading",
    "downloaded",
    "parsing",
    "parsed",
    "extracting",
    "extracted",
    "download_failed",
    "parse_failed",
    "extract_failed",
]

STAGE_KEYS = {
    f"{stage}_{state}" for stage in ("index", "changes", "graph") for state in ("pending", "done", "failed")
}


def test_pipeline_status_has_all_status_and_stage_keys(mysql, api_client, make_user, auth_headers):
    """AC5: counts contains all 11 statuses; stage counts cover all 9 keys and only extracted reports."""
    factories.stock("000333")
    factories.watch("000333", team=True)
    for n, status in enumerate(STATUSES):
        factories.report(
            "000333",
            report_id=f"AP2026100100000003{n:02d}",
            report_date=date(2026, 10, 1),
            status=status,
        )
    factories.report(
        "000333",
        report_id="AP202610010000000390",
        report_date=date(2026, 10, 2),
        status="extracted",
        index_status="done",
        changes_status="done",
        graph_status="failed",
        stage_attempts=2,
    )

    user = make_user("analyst")
    resp = api_client.get("/api/v1/pipeline/status", headers=auth_headers(user))
    assert resp.status_code == 200
    body = resp.json()

    assert set(body["counts"]) == set(STATUSES)
    expected = {status: 1 for status in STATUSES}
    expected["extracted"] = 2
    assert body["counts"] == expected

    assert set(body["stages"]) == STAGE_KEYS
    assert body["stages"]["index_pending"] == 1  # the plain extracted report
    assert body["stages"]["changes_pending"] == 1
    assert body["stages"]["graph_pending"] == 1
    assert body["stages"]["index_done"] == 1
    assert body["stages"]["changes_done"] == 1
    assert body["stages"]["graph_failed"] == 1
    assert body["stages"]["index_failed"] == 0

    assert body["parse_set"] == ["000333"]
    assert body["parse_set_size"] == 1
    assert body["parse_limit"] == 60
    assert body["window_days"] == 365


def test_pipeline_status_empty_database(mysql, api_client, make_user, auth_headers):
    user = make_user("analyst")
    body = api_client.get("/api/v1/pipeline/status", headers=auth_headers(user)).json()
    assert body["counts"] == dict.fromkeys(STATUSES, 0)
    assert body["stages"] == dict.fromkeys(STAGE_KEYS, 0)
    assert body["parse_set"] == []
    assert body["parse_set_size"] == 0


def test_pipeline_status_requires_login(mysql, api_client):
    assert api_client.get("/api/v1/pipeline/status").status_code == 401
