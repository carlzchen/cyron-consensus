"""pipeline sweep tests (US-05 AC4, AC8 and the sweep/downstream edges)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
import time_machine
from sqlalchemy import text

from consensus.core import jobs
from consensus.core.db import session_scope
from consensus.core.testing import factories
from consensus.pipeline import tasks

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 26, 4, 0, tzinfo=UTC)
OLD = NOW - timedelta(minutes=31)


def _stock(code: str = "000333") -> str:
    return factories.stock(code)


def _report(report_id: str, status: str, **extra):
    extra.setdefault("updated_at", OLD)
    return factories.report(
        "000333",
        report_id=report_id,
        report_date=date(2026, 10, 1),
        status=status,
        **extra,
    )


# ---------------------------------------------------------------- AC4
@pytest.mark.parametrize(
    ("stuck_status", "fallback_status", "task"),
    [
        ("downloading", "pending", "consensus.pipeline.download_report"),
        ("parsing", "downloaded", "consensus.pipeline.parse_report"),
        ("extracting", "parsed", "consensus.extract.extract_report"),
    ],
)
def test_sweep_falls_back_stuck_stages(mysql, fake_queue, stuck_status, fallback_status, task):
    """AC4 (and the other two stages): stuck >30 min -> previous stable status + retry task."""
    _stock()
    rid = "AP202610010000000201"
    _report(rid, stuck_status)

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    with session_scope() as s:
        got = s.execute(
            text("SELECT status, queued_at FROM reports WHERE report_id = :id"), {"id": rid}
        ).one()
    assert got[0] == fallback_status
    assert got[1] is not None
    assert fake_queue.of(task) == [{"report_id": rid}]


def test_sweep_leaves_young_stuck_report_alone(mysql, fake_queue):
    _stock()
    rid = "AP202610010000000202"
    _report(rid, "parsing", updated_at=NOW - timedelta(minutes=10))
    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()
    assert fake_queue.of("consensus.pipeline.parse_report") == []


# ---------------------------------------------------------------- failed retry / attempts cap
@pytest.mark.parametrize(
    ("failed_status", "fallback_status", "task"),
    [
        ("download_failed", "pending", "consensus.pipeline.download_report"),
        ("parse_failed", "downloaded", "consensus.pipeline.parse_report"),
        ("extract_failed", "parsed", "consensus.extract.extract_report"),
    ],
)
def test_sweep_retries_failed_below_three(mysql, fake_queue, failed_status, fallback_status, task):
    _stock()
    rid = "AP202610010000000210"
    _report(rid, failed_status, attempts=1)

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    with session_scope() as s:
        got = s.execute(text("SELECT status, attempts FROM reports WHERE report_id = :id"), {"id": rid}).one()
    assert got[0] == fallback_status
    assert got[1] == 1
    assert fake_queue.of(task) == [{"report_id": rid}]


@pytest.mark.parametrize("failed_status", ["download_failed", "parse_failed", "extract_failed"])
def test_sweep_does_not_retry_failed_at_three(mysql, fake_queue, failed_status):
    """Edge: attempts >= 3 is not retried automatically."""
    _stock()
    rid = "AP202610010000000220"
    _report(rid, failed_status, attempts=3)

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    with session_scope() as s:
        got = s.execute(text("SELECT status FROM reports WHERE report_id = :id"), {"id": rid}).scalar_one()
    assert got == failed_status
    assert fake_queue.calls == []


# ---------------------------------------------------------------- stable re-enqueue + 24 h
@pytest.mark.parametrize(
    ("status", "task"),
    [
        ("pending", "consensus.pipeline.download_report"),
        ("downloaded", "consensus.pipeline.parse_report"),
        ("parsed", "consensus.extract.extract_report"),
    ],
)
def test_sweep_requeues_stale_stable_reports(mysql, fake_queue, status, task):
    _stock()
    rid = "AP202610010000000230"
    _report(rid, status, queued_at=NOW - timedelta(hours=25))

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    assert fake_queue.of(task) == [{"report_id": rid}]


def test_sweep_skips_pending_queued_less_than_24h_ago(mysql, fake_queue):
    """Edge: pending with queued_at < 24 h is not dispatched again."""
    _stock()
    rid = "AP202610010000000240"
    _report(rid, "pending", queued_at=NOW - timedelta(hours=1))

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    assert fake_queue.of("consensus.pipeline.download_report") == []


def test_sweep_requeues_pending_without_queued_at(mysql, fake_queue):
    _stock()
    rid = "AP202610010000000241"
    _report(rid, "pending")
    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()
    assert fake_queue.of("consensus.pipeline.download_report") == [{"report_id": rid}]


def test_sweep_requeue_caps_each_status_at_200(mysql, fake_queue):
    """README: at most 200 reports per stable status are re-dispatched per sweep."""
    _stock()
    old = NOW - timedelta(hours=25)
    for n in range(201):
        factories.report(
            "000333",
            report_id=f"AP20261001{n:010d}",
            report_date=date(2026, 10, 1),
            status="pending",
            queued_at=old,
            updated_at=OLD,
        )

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    assert len(fake_queue.of("consensus.pipeline.download_report")) == 200


# ---------------------------------------------------------------- AC8 downstream stages
def test_sweep_downstream_index_respects_stage_attempts(mysql, fake_queue):
    """AC8: extracted + index failed + stage_attempts 1 -> index_report; stage_attempts 3 -> not."""
    _stock()
    retry_id = "AP202610010000000250"
    capped_id = "AP202610010000000251"
    _report(
        retry_id,
        "extracted",
        index_status="failed",
        stage_attempts=1,
    )
    _report(
        capped_id,
        "extracted",
        index_status="failed",
        stage_attempts=3,
    )

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    assert fake_queue.of("consensus.index.index_report") == [{"report_id": retry_id}]


@pytest.mark.parametrize(
    ("statuses", "expected_task"),
    [
        (
            {"index_status": "done", "changes_status": "failed", "graph_status": "pending"},
            "consensus.changes.changes_report",
        ),
        (
            {"index_status": "done", "changes_status": "done", "graph_status": "failed"},
            "consensus.graph.project_report",
        ),
        (
            {"index_status": "pending", "changes_status": "pending", "graph_status": "pending"},
            "consensus.index.index_report",
        ),
    ],
)
def test_sweep_downstream_chain_prerequisites(mysql, fake_queue, statuses, expected_task):
    _stock()
    rid = "AP202610010000000260"
    _report(rid, "extracted", stage_attempts=1, **statuses)

    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()

    assert fake_queue.of(expected_task) == [{"report_id": rid}]
    if expected_task != "consensus.changes.changes_report":
        assert fake_queue.of("consensus.changes.changes_report") == []
    if expected_task != "consensus.graph.project_report":
        assert fake_queue.of("consensus.graph.project_report") == []


def test_sweep_downstream_skips_recently_updated(mysql, fake_queue):
    _stock()
    rid = "AP202610010000000270"
    _report(
        rid,
        "extracted",
        updated_at=NOW - timedelta(minutes=5),
        index_status="failed",
        stage_attempts=1,
    )
    with time_machine.travel(NOW, tick=False):
        tasks.sweep.run()
    assert fake_queue.of("consensus.index.index_report") == []


# ---------------------------------------------------------------- job wrapper
def test_sweep_records_job_result(mysql, redis, fake_queue):
    _stock()
    rid = "AP202610010000000280"
    _report(rid, "parsing")
    job_id = jobs.create("pipeline_sweep", {})

    with time_machine.travel(NOW, tick=False):
        result = tasks.sweep.run(job_id=job_id)

    assert result is not None
    job = jobs.get(job_id)
    assert job is not None
    assert job["status"] == "succeeded"
    stored = job["result"]
    if isinstance(stored, str):
        stored = json.loads(stored)
    assert stored["stuck"] == 1
