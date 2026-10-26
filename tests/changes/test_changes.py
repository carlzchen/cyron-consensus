"""changes_report: matching, dropped points, unique views, idempotency, successor recompute, edge cases."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from consensus.changes.tasks import changes_report

from . import helpers

pytestmark = pytest.mark.integration

STOCK = "000333"


def similarity(query: str, doc: str) -> float:
    if query == doc:
        return 0.95
    if doc in query or query in doc:
        return 0.8
    return 0.1


def _setup_report(
    broker_id: int,
    report_date: date,
    points: list[tuple[str, str, str, int]],
    *,
    client: Any,
    fake_models: Any,
    status: str = "extracted",
    index_status: str = "done",
) -> tuple[str, list[str]]:
    """points: (idx, kind, text, page). Returns (report_id, point_ids)."""
    report_id = helpers.make_report(STOCK, broker_id, report_date, status=status, index_status=index_status)
    info = {
        "report_id": report_id,
        "stock_code": STOCK,
        "broker_id": broker_id,
        "report_date": report_date,
    }
    point_ids = []
    for idx, kind, text, page in points:
        point_id = helpers.seed_point(report_id, idx, kind, text, page=page)
        helpers.index_point(client, fake_models, point_id, info, kind, text)
        point_ids.append(point_id)
    helpers.flush(client)
    return report_id, point_ids


def test_same_new_dropped_rows_and_snapshots(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any, fake_queue: Any
) -> None:
    """AC1: 2 bull before, 3 after, one almost identical -> same + 2 new + 1 dropped."""
    broker = helpers.factories.broker("国信证券")
    prev, (prev_a, prev_b) = _setup_report(
        broker,
        date(2026, 9, 1),
        [
            (0, "bull", "海外收入增长", 2),
            (1, "bull", "毛利率提升", 3),
        ],
        client=milvus,
        fake_models=fake_models,
    )
    new, (new_a, new_b, new_c) = _setup_report(
        broker,
        date(2026, 9, 10),
        [
            (0, "bull", "海外收入增长持续", 2),
            (1, "bull", "新产品放量", 4),
            (2, "bull", "渠道扩张", 5),
        ],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity
    fake_llm.json_responses["argument_judge"] = {"label": "same", "reason": "同一逻辑，措辞变化"}

    assert changes_report.run(report_id=new) == 4
    rows = helpers.change_rows(new)

    assert set(rows) == {new_a, new_b, new_c, f"dropped:{prev_b}"}
    same = rows[new_a]
    assert same["label"] == "same"
    assert same["prev_point_id"] == prev_a
    assert same["prev_report_id"] == prev
    assert same["prev_kind"] == "bull"
    assert same["prev_text"] == "海外收入增长"
    assert same["prev_quote"] == "海外收入增长"
    assert same["prev_page"] == 2
    assert Decimal(same["rerank_score"]) == Decimal("0.8")
    assert same["baseline"] == "prev"

    for point_id in (new_b, new_c):
        row = rows[point_id]
        assert row["label"] == "new"
        assert row["prev_point_id"] is None
        assert row["prev_text"] is None
        assert Decimal(row["rerank_score"]) == Decimal("0.1")

    dropped = rows[f"dropped:{prev_b}"]
    assert dropped["label"] == "dropped"
    assert dropped["point_id"] is None
    assert dropped["prev_point_id"] == prev_b
    assert dropped["prev_text"] == "毛利率提升"
    assert dropped["prev_quote"] == "毛利率提升"
    assert dropped["prev_page"] == 3
    assert dropped["baseline"] == "prev"

    judged = [c for c in fake_llm.calls if c[1] == "argument_judge"]
    assert len(judged) == 1
    assert helpers.report_row(new)["changes_status"] == "done"
    assert fake_queue.of("consensus.graph.project_report") == [{"report_id": new}]


def test_no_previous_report_is_baseline_none(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any
) -> None:
    """AC2: without a previous report every point is new with baseline=none."""
    broker = helpers.factories.broker("中信证券")
    new, (p0, p1) = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "订单饱满", 2), (1, "risk", "原材料涨价", 4)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity

    assert changes_report.run(report_id=new) == 2
    rows = helpers.change_rows(new)
    for point_id in (p0, p1):
        row = rows[point_id]
        assert row["label"] == "new"
        assert row["baseline"] == "none"
        assert row["prev_report_id"] is None
        assert row["prev_point_id"] is None
        assert row["prev_kind"] is None
        assert row["prev_text"] is None
    assert fake_llm.calls == []


def test_unique_view_flag_against_other_brokers(mysql: str, milvus: Any, fake_models: Any) -> None:
    """AC3: no similar point from another broker in 90 days -> is_unique_view=1."""
    own_broker = helpers.factories.broker("国信证券")
    other_broker = helpers.factories.broker("中信证券")
    _, (other_point,) = _setup_report(
        other_broker,
        date(2026, 8, 20),
        [(0, "bull", "渠道库存见底", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    assert other_point
    new, (unique_point, shared_point) = _setup_report(
        own_broker,
        date(2026, 9, 10),
        [(0, "bull", "公司发布新一代产品", 2), (1, "bull", "渠道库存见底", 3)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity

    changes_report.run(report_id=new)
    rows = helpers.change_rows(new)
    assert rows[unique_point]["is_unique_view"] == 1
    assert rows[shared_point]["is_unique_view"] == 0


def test_repeat_is_idempotent_and_reenqueues_graph(
    mysql: str, milvus: Any, fake_models: Any, fake_queue: Any
) -> None:
    """AC4: running twice leaves the same row count and enqueues graph.project_report each time."""
    broker = helpers.factories.broker("国信证券")
    new, _ = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "订单饱满", 2), (1, "bear", "竞争加剧", 3)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity

    changes_report.run(report_id=new)
    first = helpers.change_count(new)
    changes_report.run(report_id=new)

    assert helpers.change_count(new) == first == 2
    assert helpers.report_row(new)["changes_status"] == "done"
    assert fake_queue.of("consensus.graph.project_report") == [
        {"report_id": new},
        {"report_id": new},
    ]


def test_successor_recompute_when_previous_index_was_pending(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any, fake_queue: Any
) -> None:
    """AC5: baseline=none first; when the previous report finishes changes the successor is re-enqueued."""
    broker = helpers.factories.broker("国信证券")
    prev, _ = _setup_report(
        broker,
        date(2026, 9, 1),
        [(0, "bull", "海外收入增长", 2)],
        client=milvus,
        fake_models=fake_models,
        index_status="pending",
    )
    new, (new_point,) = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "海外收入增长", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity
    fake_llm.json_responses["argument_judge"] = {"label": "same", "reason": "同一逻辑"}

    changes_report.run(report_id=new)
    assert helpers.change_rows(new)[new_point]["baseline"] == "none"

    helpers.set_index_status(prev, "done")
    changes_report.run(report_id=prev)

    assert helpers.report_row(new)["changes_status"] == "pending"
    assert fake_queue.of("consensus.changes.changes_report") == [{"report_id": new}]

    changes_report.run(report_id=new)
    row = helpers.change_rows(new)[new_point]
    assert row["baseline"] == "prev"
    assert row["prev_report_id"] == prev
    assert row["label"] == "same"


def test_rerank_below_threshold_is_new_without_llm(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any
) -> None:
    """edge: best rerank < 0.5 -> new, LLM judge is not called."""
    broker = helpers.factories.broker("国信证券")
    _setup_report(
        broker,
        date(2026, 9, 1),
        [(0, "bull", "旧观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    new, (point_id,) = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "完全不同的观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = lambda _q, _d: 0.49

    changes_report.run(report_id=new)
    row = helpers.change_rows(new)[point_id]
    assert row["label"] == "new"
    assert row["prev_point_id"] is None
    assert Decimal(row["rerank_score"]) == Decimal("0.49")
    assert [c for c in fake_llm.calls if c[1] == "argument_judge"] == []


def test_unverified_points_do_not_participate_or_write_rows(
    mysql: str, milvus: Any, fake_models: Any
) -> None:
    """edge: unverified points are neither candidates, matched nor written."""
    broker = helpers.factories.broker("国信证券")
    _, (prev_ok, prev_bad) = _setup_report(
        broker,
        date(2026, 9, 1),
        [(0, "bull", "已校验旧观点", 1), (1, "bull", "未校验旧观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    new, (new_ok, new_bad) = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "完全不同", 1), (1, "bull", "未校验新观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    # mark the second point of each report unverified in MySQL
    helpers.set_verified(prev_bad, False)
    helpers.set_verified(new_bad, False)
    fake_models.rerank_fn = similarity

    changes_report.run(report_id=new)
    rows = helpers.change_rows(new)
    assert set(rows) == {new_ok, f"dropped:{prev_ok}"}
    assert rows[new_ok]["label"] == "new"
    assert rows[f"dropped:{prev_ok}"]["prev_point_id"] == prev_ok


def test_previous_report_outside_365_days_is_ignored(mysql: str, milvus: Any, fake_models: Any) -> None:
    """edge: a report 366 days earlier is not a baseline; exactly 365 days is."""
    broker = helpers.factories.broker("国信证券")
    _setup_report(
        broker,
        date(2025, 9, 9),  # 366 days before 2026-09-10
        [(0, "bull", "太旧的观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    new, (point_id,) = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "新观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity

    changes_report.run(report_id=new)
    assert helpers.change_rows(new)[point_id]["baseline"] == "none"

    boundary, _ = _setup_report(
        broker,
        date(2025, 9, 10),  # exactly 365 days before
        [(0, "bull", "边界观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    changes_report.run(report_id=new)
    row = helpers.change_rows(new)[point_id]
    assert row["baseline"] == "prev"
    assert row["prev_report_id"] == boundary


def test_previous_report_not_extracted_is_treated_as_absent(
    mysql: str, milvus: Any, fake_models: Any
) -> None:
    """edge: previous report status != extracted -> no baseline."""
    broker = helpers.factories.broker("国信证券")
    _setup_report(
        broker,
        date(2026, 9, 1),
        [(0, "bull", "旧观点", 1)],
        client=milvus,
        fake_models=fake_models,
        status="parsed",
    )
    new, (point_id,) = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "新观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity

    changes_report.run(report_id=new)
    assert helpers.change_rows(new)[point_id]["baseline"] == "none"


def test_new_report_without_index_done_returns_immediately(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any, fake_queue: Any
) -> None:
    """edge: own index_status != done -> return without rows/enqueues, changes_status untouched."""
    broker = helpers.factories.broker("国信证券")
    new, _ = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "新观点", 2)],
        client=milvus,
        fake_models=fake_models,
        index_status="pending",
    )

    assert changes_report.run(report_id=new) == 0
    assert helpers.change_count(new) == 0
    assert helpers.report_row(new)["changes_status"] == "pending"
    assert fake_queue.calls == []
    assert fake_llm.calls == []


def test_comparison_failure_marks_failed_and_counts_attempt(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any
) -> None:
    """MUST-FIX 2: only a failed comparison marks the stage failed and bumps stage_attempts."""
    broker = helpers.factories.broker("国信证券")
    _setup_report(
        broker,
        date(2026, 9, 1),
        [(0, "bull", "旧观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    new, _ = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "旧观点更强化", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity
    # no fake_llm.json_responses["argument_judge"] -> the judge call raises
    with pytest.raises(AssertionError):
        changes_report.run(report_id=new)
    row = helpers.report_row(new)
    assert row["changes_status"] == "failed"
    assert row["stage_attempts"] == 1

    with pytest.raises(AssertionError):
        changes_report.run(report_id=new)
    assert helpers.report_row(new)["stage_attempts"] == 2


def test_post_commit_dispatch_failure_keeps_changes_done(
    mysql: str, milvus: Any, fake_models: Any, monkeypatch: Any
) -> None:
    """MUST-FIX 2: graph enqueue failure after the rows committed must not flip changes_status back."""
    from consensus.changes import service as changes_service

    broker = helpers.factories.broker("国信证券")
    new, _ = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "订单饱满", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity

    def boom(_name: str, **_kwargs: Any) -> str:
        raise RuntimeError("broker down")

    monkeypatch.setattr(changes_service, "enqueue", boom)
    with pytest.raises(RuntimeError):
        changes_report.run(report_id=new)

    assert helpers.report_row(new)["changes_status"] == "done"
    assert helpers.change_count(new) == 1


def test_unique_view_score_boundaries(mysql: str, milvus: Any, fake_models: Any) -> None:
    """MUST-FIX 4: rerank 0.4 is not unique, 0.29 is unique (threshold is < 0.3)."""
    own = helpers.factories.broker("国信证券")
    other = helpers.factories.broker("中信证券")
    _setup_report(
        other,
        date(2026, 8, 20),
        [(0, "bull", "其他券商观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    first, (first_point,) = _setup_report(
        own,
        date(2026, 9, 10),
        [(0, "bull", "第一个观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = lambda _q, _d: 0.4
    changes_report.run(report_id=first)
    assert helpers.change_rows(first)[first_point]["is_unique_view"] == 0

    second, (second_point,) = _setup_report(
        own,
        date(2026, 9, 20),
        [(0, "bull", "第二个观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = lambda _q, _d: 0.29
    changes_report.run(report_id=second)
    assert helpers.change_rows(second)[second_point]["is_unique_view"] == 1


def test_unique_view_90_day_window_boundary(mysql: str, milvus: Any, fake_models: Any) -> None:
    """MUST-FIX 4: only other-broker points within r.report_date - 90 days are compared."""
    own = helpers.factories.broker("国信证券")
    other = helpers.factories.broker("中信证券")
    _setup_report(
        other,
        date(2026, 6, 12),  # exactly 90 days before 2026-09-10
        [(0, "bull", "边界内观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    _setup_report(
        other,
        date(2026, 6, 11),  # 91 days before -> outside the window
        [(0, "bull", "边界外观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    new, (inside_point, outside_point) = _setup_report(
        own,
        date(2026, 9, 10),
        [(0, "bull", "边界内观点", 2), (1, "bull", "边界外观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = lambda q, d: 0.95 if q == d else 0.1

    changes_report.run(report_id=new)
    rows = helpers.change_rows(new)
    assert rows[inside_point]["is_unique_view"] == 0
    assert rows[outside_point]["is_unique_view"] == 1


def test_same_broker_points_excluded_from_unique_check(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any
) -> None:
    """MUST-FIX 4: the same broker's previous point cannot make the new point non-unique."""
    broker = helpers.factories.broker("国信证券")
    _setup_report(
        broker,
        date(2026, 9, 1),
        [(0, "bull", "完全相同的观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    new, (point_id,) = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "完全相同的观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity
    fake_llm.json_responses["argument_judge"] = {"label": "same", "reason": "同一逻辑"}

    changes_report.run(report_id=new)
    row = helpers.change_rows(new)[point_id]
    assert row["label"] == "same"
    assert row["is_unique_view"] == 1


def test_successor_already_based_on_report_is_not_reenqueued(
    mysql: str, milvus: Any, fake_models: Any, fake_llm: Any, fake_queue: Any
) -> None:
    """MUST-FIX 3: successor computed against this report is not re-enqueued."""
    broker = helpers.factories.broker("国信证券")
    first, _ = _setup_report(
        broker,
        date(2026, 9, 1),
        [(0, "bull", "第一篇观点", 1)],
        client=milvus,
        fake_models=fake_models,
    )
    second, _ = _setup_report(
        broker,
        date(2026, 9, 10),
        [(0, "bull", "第二篇观点", 2)],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity
    fake_llm.json_responses["argument_judge"] = {"label": "changed", "reason": "不同逻辑"}

    changes_report.run(report_id=second)
    assert helpers.change_rows(second)
    changes_report.run(report_id=first)
    changes_report.run(report_id=first)

    assert fake_queue.of("consensus.changes.changes_report") == []


def test_successor_with_zero_points_is_not_reenqueued_twice(
    mysql: str, milvus: Any, fake_models: Any, fake_queue: Any
) -> None:
    """MUST-FIX 3: a successor with no verified points has no rows; it must not cascade forever."""
    broker = helpers.factories.broker("国信证券")
    first, _ = _setup_report(
        broker,
        date(2026, 9, 1),
        [],
        client=milvus,
        fake_models=fake_models,
    )
    empty, _ = _setup_report(
        broker,
        date(2026, 9, 10),
        [],
        client=milvus,
        fake_models=fake_models,
    )
    fake_models.rerank_fn = similarity

    assert changes_report.run(report_id=empty) == 0
    assert helpers.change_count(empty) == 0
    changes_report.run(report_id=first)
    changes_report.run(report_id=first)

    assert fake_queue.of("consensus.changes.changes_report") == []
