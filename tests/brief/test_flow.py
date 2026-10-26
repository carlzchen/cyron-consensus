"""LangGraph brief flow: generation, fallback, checkpoints and failure handling."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import time_machine
from langgraph.checkpoint.redis import RedisSaver

from consensus.brief import flow, repo, service
from consensus.brief.tasks import generate_for_user
from consensus.core.config import get_settings
from consensus.core.testing import factories as f

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
STOCK = "000333"
NAME = "美的集团"


def _watched_user() -> int:
    user_id = f.user("flow-user")
    f.stock(STOCK, name=NAME)
    f.watch(STOCK, user_id=user_id)
    return user_id


def _seed_target_price_event(created_at: datetime | None = None) -> str:
    report = f.report(STOCK, report_date=date(2026, 10, 24), title="目标价上调")
    f.revision(
        report,
        kind="tp_change",
        old="100.00",
        new="106.00",
        change_pct="0.06",
        direction="up",
        created_at=created_at,
    )
    return report


def _valid_draft() -> dict[str, Any]:
    return {
        "summary": "今日关注股票出现目标价上调 [e1]。",
        "stocks": [
            {
                "stock_code": STOCK,
                "text": "目标价由 100 元上调至 106 元，变化 +6.0% [e1]。",
                "event_ids": ["e1"],
            }
        ],
    }


def _bad_draft(number: str) -> dict[str, Any]:
    return {
        "summary": "目标价大幅上调 [e1]。",
        "stocks": [
            {
                "stock_code": STOCK,
                "text": f"目标价将升至 {number} 元 [e1]。",
                "event_ids": ["e1"],
            }
        ],
    }


def test_ac1_generate_for_user_reaches_pending_review(mysql: str, redis: Any, fake_llm: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        _seed_target_price_event()
        brief = service.create_brief(user_id)
        fake_llm.json_responses["brief_draft"] = _valid_draft()

        generate_for_user.run(brief_id=brief["id"])

        row = repo.get_brief(brief["id"])

    assert row is not None
    assert row["status"] == "pending_review"
    assert row["draft_md"].startswith("# 晨报 2026-10-26\n")
    assert f"## {NAME}（{STOCK}）" in row["draft_md"]
    assert "[e1]" in row["draft_md"]
    assert len(row["events_json"]) == 1
    assert row["events_json"][0]["event_id"] == "e1"
    assert row["events_json"][0]["facts"]["change_pct"] == "0.06"
    assert row["verification_json"]["ok"] is True
    assert row["verification_json"]["attempts"] == 1
    assert row["used_fallback"] is False
    assert [entry["action"] for entry in repo.list_audit(brief["id"])] == ["generate"]


def test_ac2_bad_numbers_twice_fall_back_to_template(mysql: str, redis: Any, fake_llm: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        _seed_target_price_event()
        brief = service.create_brief(user_id)
        fake_llm.json_responses["brief_draft"] = [_bad_draft("777"), _bad_draft("888")]

        generate_for_user.run(brief_id=brief["id"])

        row = repo.get_brief(brief["id"])

    assert row is not None
    assert row["status"] == "pending_review"
    assert row["used_fallback"] is True
    assert "777" not in row["draft_md"]
    assert "888" not in row["draft_md"]
    assert "目标价由 100 元调整为 106 元，变化 +6.0% [e1]" in row["draft_md"]
    assert row["verification_json"]["ok"] is True
    assert row["verification_json"]["attempts"] == 2
    assert len(fake_llm.calls) == 2


def test_ac4_checkpoint_thread_survives_a_new_saver(mysql: str, redis: Any, fake_llm: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        _seed_target_price_event()
        brief = service.create_brief(user_id)
        fake_llm.json_responses["brief_draft"] = _valid_draft()
        generate_for_user.run(brief_id=brief["id"])

        config = {"configurable": {"thread_id": brief["thread_id"]}}
        with RedisSaver.from_conn_string(get_settings().redis_url) as saver:
            saver.setup()
            checkpoint = saver.get_tuple(config)

    assert checkpoint is not None
    assert checkpoint.checkpoint["channel_values"]["brief_id"] == brief["id"]
    assert checkpoint.checkpoint["channel_values"]["md"] == repo.get_brief(brief["id"])["draft_md"]


def test_thread_id_format_and_window(mysql: str, redis: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        brief = service.create_brief(user_id)

    assert re.fullmatch(r"brief-[0-9a-f]{32}", brief["thread_id"])
    assert brief["status"] == "drafting"
    start = datetime.fromisoformat(brief["window_start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(brief["window_end"].replace("Z", "+00:00"))
    assert end > start


def test_window_end_uses_latest_event_created_at(mysql: str, redis: Any, fake_llm: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        event_time = NOW - timedelta(hours=3)
        _seed_target_price_event(created_at=event_time)
        brief = service.create_brief(user_id)
        fake_llm.json_responses["brief_draft"] = _valid_draft()
        generate_for_user.run(brief_id=brief["id"])
        row = repo.get_brief(brief["id"])

    assert row is not None
    assert datetime.fromisoformat(row["window_end"].replace("Z", "+00:00")) == event_time


def test_no_events_uses_template_and_still_reviews(mysql: str, redis: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        brief = service.create_brief(user_id)

        generate_for_user.run(brief_id=brief["id"])

        row = repo.get_brief(brief["id"])

    assert row is not None
    assert row["status"] == "pending_review"
    assert row["used_fallback"] is True
    assert "过去一天关注股票无重要变化。" in row["draft_md"]
    assert row["events_json"] == []
    assert row["verification_json"]["ok"] is True


def test_node_exception_marks_failed_and_audits(mysql: str, redis: Any, fake_llm: Any) -> None:
    def boom(_system: str, _user: str) -> dict[str, Any]:
        raise RuntimeError("llm boom")

    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        _seed_target_price_event()
        brief = service.create_brief(user_id)
        fake_llm.json_responses["brief_draft"] = boom

        with pytest.raises(RuntimeError, match="llm boom"):
            generate_for_user.run(brief_id=brief["id"])

        row = repo.get_brief(brief["id"])

    assert row is not None
    assert row["status"] == "failed"
    assert "llm boom" in row["error"]
    assert [entry["action"] for entry in repo.list_audit(brief["id"])] == ["fail"]
    assert repo.list_audit(brief["id"])[0]["comment"].startswith("RuntimeError")


def test_failure_after_checkpoints_writes_exactly_one_fail_audit(
    mysql: str, redis: Any, fake_llm: Any, monkeypatch: Any
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("review store down")

    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        _seed_target_price_event()
        brief = service.create_brief(user_id)
        fake_llm.json_responses["brief_draft"] = _valid_draft()
        monkeypatch.setattr(repo, "mark_pending_review", boom)

        with pytest.raises(RuntimeError, match="review store down"):
            generate_for_user.run(brief_id=brief["id"])

        row = repo.get_brief(brief["id"])
        audit = repo.list_audit(brief["id"])

    assert row is not None
    assert row["status"] == "failed"
    assert [entry["action"] for entry in audit] == ["fail"]


def test_publish_node_rejects_a_bad_direct_resume(mysql: str, redis: Any, fake_llm: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_id = _watched_user()
        _seed_target_price_event()
        brief = service.create_brief(user_id)
        fake_llm.json_responses["brief_draft"] = _valid_draft()
        generate_for_user.run(brief_id=brief["id"])

        # Bypass service.review_brief and resume the graph directly with unsupported numbers.
        flow.resume_brief(
            brief["thread_id"],
            {
                "action": "edit_approve",
                "final_md": "# 晨报 2026-10-26\n\n## 美的集团（000333）\n\n目标价 777 元 [e1]\n",
                "reviewer_id": user_id,
            },
        )
        row = repo.get_brief(brief["id"])
        audit = repo.list_audit(brief["id"])

    assert row is not None
    assert row["status"] == "pending_review"
    assert row["final_md"] is None
    assert [entry["action"] for entry in audit] == ["generate"]
