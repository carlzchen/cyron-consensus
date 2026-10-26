"""Tests for brief event collection (SQL) and ranking (pure)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import time_machine
from sqlalchemy import text

from consensus.brief.events import collect_events, rank_events
from consensus.core.db import session_scope
from consensus.core.testing import factories as f

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
WINDOW_START = NOW - timedelta(hours=24)
WINDOW_END = NOW


def _watched_user(code: str = "000333", name: str = "美的集团") -> int:
    user_id = f.user(f"watcher-{code}")
    f.stock(code, name=name)
    f.watch(code, user_id=user_id)
    return user_id


def _event(
    code: str,
    kind: str,
    score: int,
    *,
    facts: dict[str, Any] | None = None,
    event_id: str = "",
) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "stock_code": code,
        "stock_name": f"股票{code}",
        "kind": kind,
        "score": score,
        "report_id": None,
        "page": None,
        "facts": facts or {},
    }


def test_ac1_collect_and_rank_scores_and_numbers(mysql: str):
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        report_date = date(2026, 10, 24)

        rating_report = f.report("000333", report_date=report_date, title="评级上调")
        f.revision(
            rating_report,
            kind="rating_change",
            old="3",
            new="4",
            change_pct=None,
            direction="up",
        )
        eps_report = f.report("000333", report_date=report_date, title="EPS 修正")
        f.revision(
            eps_report,
            kind="eps_revision",
            old="6.00",
            new="6.18",
            change_pct="0.03",
            direction="up",
        )
        tp_report = f.report("000333", report_date=report_date, title="目标价")
        f.revision(
            tp_report,
            kind="tp_change",
            old="100.00",
            new="106.00",
            change_pct="0.06",
            direction="up",
        )
        unique_report = f.report("000333", report_date=report_date, title="独家观点")
        point_id = f.point(unique_report, idx=0, page=3, text_="独家判断", quote="独家判断")
        with session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO argument_changes (report_id, change_key, point_id, label, is_unique_view, "
                    "baseline, created_at) VALUES (:r, :k, :p, 'new', 1, 'none', :t)"
                ),
                {"r": unique_report, "k": f"unique:{point_id}", "p": point_id, "t": NOW.replace(tzinfo=None)},
            )

        events = collect_events(user_id, WINDOW_START, WINDOW_END)
        ranked = rank_events(events)

    assert len(events) == 4
    assert len(ranked) == 4
    assert [event["score"] for event in ranked] == [5, 3, 3, 2]
    assert [event["event_id"] for event in ranked] == ["e1", "e2", "e3", "e4"]
    assert {event["kind"] for event in ranked} == {
        "rating_change",
        "eps_revision",
        "tp_change",
        "unique_view",
    }
    for event in ranked:
        if event["kind"] in {"rating_change", "eps_revision", "tp_change"}:
            assert isinstance(event["facts"]["old"], str)
            assert isinstance(event["facts"]["new"], str)
        if event["kind"] in {"eps_revision", "tp_change"}:
            assert isinstance(event["facts"]["change_pct"], str)


def test_ac2_events_for_non_watched_stock_are_excluded(mysql: str):
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        f.stock("300750", name="宁德时代")
        watched_report = f.report("000333", report_date=date(2026, 10, 24))
        f.revision(watched_report, kind="rating_change", old="3", new="4", direction="up")
        other_report = f.report("300750", report_date=date(2026, 10, 24))
        f.revision(
            other_report,
            kind="tp_change",
            old="100",
            new="110",
            change_pct="0.10",
            direction="up",
        )

        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert {event["stock_code"] for event in events} == {"000333"}
    assert [event["kind"] for event in events] == ["rating_change"]


def test_ac8_window_uses_created_at_not_report_date(mysql: str):
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        # The report (and its event_date) is three days old, but the event row was written inside the window.
        old_report = f.report("000333", report_date=date(2026, 10, 23))
        f.revision(old_report, kind="rating_change", old="3", new="4", direction="up")

        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert len(events) == 1
    assert events[0]["kind"] == "rating_change"
    assert events[0]["facts"]["event_date"] == "2026-10-23"


def test_edge_sub_threshold_changes_are_not_events(mysql: str):
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        report_date = date(2026, 10, 24)
        eps_report = f.report("000333", report_date=report_date)
        f.revision(
            eps_report, kind="eps_revision", old="6.00", new="6.09", change_pct="0.015", direction="up"
        )
        tp_report = f.report("000333", report_date=report_date)
        f.revision(tp_report, kind="tp_change", old="100", new="104", change_pct="0.04", direction="up")

    with time_machine.travel(NOW - timedelta(days=3), tick=False):
        f.snapshot("000333", date(2026, 10, 22), "100.00")
    with time_machine.travel(NOW, tick=False):
        f.snapshot("000333", date(2026, 10, 23), "100.50")
        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert events == []


def test_edge_events_outside_window_are_ignored(mysql: str):
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        report_id = f.report("000333", report_date=date(2026, 10, 24))
        f.revision(
            report_id,
            kind="rating_change",
            old="3",
            new="4",
            direction="up",
            created_at=WINDOW_START - timedelta(hours=1),
        )
        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert events == []


def test_edge_consensus_change_at_threshold_is_event(mysql: str):
    with time_machine.travel(NOW - timedelta(days=3), tick=False):
        user_id = _watched_user()
        f.snapshot("000333", date(2026, 10, 22), "100.00")
    with time_machine.travel(NOW, tick=False):
        f.snapshot("000333", date(2026, 10, 23), "101.20")
        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert len(events) == 1
    assert events[0]["kind"] == "consensus_change"
    assert events[0]["score"] == 4
    assert events[0]["facts"]["change_pct"] == "0.012"


def test_edge_new_relation_when_no_prior_verified_mention(mysql: str):
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        f.stock("300750", name="宁德时代")
        report_id = f.report("000333", report_date=date(2026, 10, 24))
        f.mention(report_id, "宁德时代", linked_code="300750", relation="supplier", verified=True)

        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert len(events) == 1
    event = events[0]
    assert event["kind"] == "new_relation"
    assert event["score"] == 1
    assert event["stock_code"] == "000333"
    assert event["facts"]["linked_code"] == "300750"
    assert event["facts"]["relation"] == "supplier"


def test_edge_existing_verified_mention_is_not_a_new_relation(mysql: str):
    with time_machine.travel(NOW - timedelta(days=2), tick=False):
        user_id = _watched_user()
        f.stock("300750", name="宁德时代")
        old_report = f.report("000333", report_date=date(2026, 10, 20))
        f.mention(old_report, "宁德时代", linked_code="300750", relation="supplier", verified=True)

    with time_machine.travel(NOW, tick=False):
        report_id = f.report("000333", report_date=date(2026, 10, 24))
        f.mention(report_id, "宁德时代", linked_code="300750", relation="supplier", verified=True)
        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert [event for event in events if event["kind"] == "new_relation"] == []


def test_edge_unverified_prior_mention_does_not_block_new_relation(mysql: str):
    with time_machine.travel(NOW - timedelta(days=2), tick=False):
        user_id = _watched_user()
        f.stock("300750", name="宁德时代")
        old_report = f.report("000333", report_date=date(2026, 10, 20))
        f.mention(old_report, "宁德时代", linked_code="300750", relation="customer", verified=False)

    with time_machine.travel(NOW, tick=False):
        report_id = f.report("000333", report_date=date(2026, 10, 24))
        f.mention(report_id, "宁德时代", linked_code="300750", relation="customer", verified=True)
        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    relations = [event for event in events if event["kind"] == "new_relation"]
    assert len(relations) == 1
    assert relations[0]["facts"]["relation"] == "customer"


def test_edge_new_relation_for_watched_company_mentioned_by_another_report(mysql: str):
    # A watched company can also be the mentioned (linked) side of a non-watched company's report.
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user("300750", "宁德时代")
        f.stock("000333", name="美的集团")
        report_id = f.report("000333", report_date=date(2026, 10, 24))
        f.mention(report_id, "宁德时代", linked_code="300750", relation="supplier", verified=True)

        events = collect_events(user_id, WINDOW_START, WINDOW_END)

    assert len(events) == 1
    event = events[0]
    assert event["kind"] == "new_relation"
    assert event["stock_code"] == "300750"
    assert event["stock_name"] == "宁德时代"
    assert event["facts"]["linked_code"] == "000333"


def test_ac3_rank_keeps_top_fifteen_stocks_by_total_score():
    events = [_event(f"{i:06d}", "rating_change", i) for i in range(1, 21)]
    ranked = rank_events(events, max_stocks=15)

    assert len(ranked) == 15
    assert {event["stock_code"] for event in ranked} == {f"{i:06d}" for i in range(6, 21)}
    assert [event["event_id"] for event in ranked] == [f"e{i}" for i in range(1, 16)]
    assert ranked[0]["stock_code"] == "000020"
    assert ranked[-1]["stock_code"] == "000006"


def test_rank_merges_same_stock_and_numbers_after_sorting():
    events = [
        _event("000002", "rating_change", 5),
        _event("000001", "tp_change", 3),
        _event("000001", "unique_view", 2),
        _event("000003", "new_relation", 1),
    ]
    ranked = rank_events(events)

    # 000001 total 5 (tie with 000002, broken by code), both ahead of 000003.
    assert [event["stock_code"] for event in ranked] == ["000001", "000001", "000002", "000003"]
    assert [event["event_id"] for event in ranked] == ["e1", "e2", "e3", "e4"]
    assert [event["score"] for event in ranked] == [3, 2, 5, 1]


def test_rank_without_events_returns_empty():
    assert rank_events([]) == []
