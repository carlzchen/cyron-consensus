"""brief HTTP contract: list/detail/review/audit/export and the generate_all lifecycle."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import time_machine
from sqlalchemy import text

from consensus.brief import repo, service
from consensus.brief.tasks import generate_all, generate_for_user
from consensus.core.db import session_scope
from consensus.core.testing import factories as f
from consensus.core.timeutil import utcnow

pytestmark = pytest.mark.integration

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
STOCK = "000333"
NAME = "美的集团"


def _watched_user(user_id: int) -> None:
    f.stock(STOCK, name=NAME)
    f.watch(STOCK, user_id=user_id)


def _seed_target_price_event() -> None:
    report = f.report(STOCK, report_date=date(2026, 10, 24), title="目标价上调")
    f.revision(
        report,
        kind="tp_change",
        old="100.00",
        new="106.00",
        change_pct="0.06",
        direction="up",
    )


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


def _make_brief(
    user_id: int,
    *,
    status: str = "pending_review",
    created_at: datetime | None = None,
    draft_md: str = "# 晨报 2026-10-26\n\nold draft\n",
    final_md: str | None = None,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    created = created_at or utcnow()
    brief_id = repo.insert_brief(user_id, f"brief-{uuid4().hex}", created - timedelta(days=1), created)
    with session_scope() as session:
        session.execute(
            text(
                "UPDATE briefs SET status = :status, created_at = :created, updated_at = :created, "
                "draft_md = :draft, final_md = :final, events_json = :events, verification_json = :verification "
                "WHERE id = :id"
            ),
            {
                "id": brief_id,
                "status": status,
                "created": created.replace(tzinfo=None),
                "draft": draft_md,
                "final": final_md,
                "events": json.dumps(events or [], ensure_ascii=False),
                "verification": json.dumps(
                    {"ok": True, "unverified_numbers": [], "bad_citations": [], "attempts": 1}
                ),
            },
        )
    row = repo.get_brief(brief_id)
    assert row is not None
    return row


def _generated_brief(user_id: int, fake_llm: Any) -> dict[str, Any]:
    _watched_user(user_id)
    _seed_target_price_event()
    brief = service.create_brief(user_id)
    fake_llm.json_responses["brief_draft"] = _valid_draft()
    generate_for_user.run(brief_id=brief["id"])
    row = repo.get_brief(brief["id"])
    assert row is not None
    assert row["status"] == "pending_review"
    return row


def test_ac3_approve_publishes_and_audits(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)

        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review", json={"action": "approve"}, headers=headers
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "published"
        assert body["final_md"] == brief["draft_md"]
        assert body["reviewer_username"] == owner["username"]

        detail = api_client.get(f"/api/v1/briefs/{brief['id']}", headers=headers)
        audit = api_client.get(f"/api/v1/briefs/{brief['id']}/audit", headers=headers)

    assert detail.status_code == 200
    assert audit.status_code == 200
    entries = audit.json()
    assert [entry["action"] for entry in entries] == ["generate", "approve"]
    assert entries[1]["actor_username"] == owner["username"]
    assert entries[1]["after_md"] == brief["draft_md"]


def test_ac4_review_resumes_after_a_new_saver(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)

        # Simulate a process restart: a brand-new saver is opened and closed before the review request.
        from langgraph.checkpoint.redis import RedisSaver

        from consensus.core.config import get_settings

        with RedisSaver.from_conn_string(get_settings().redis_url) as saver:
            saver.setup()
            assert saver.get_tuple({"configurable": {"thread_id": brief["thread_id"]}}) is not None

        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "approve"},
            headers=auth_headers(owner),
        )

    assert response.status_code == 200
    assert response.json()["status"] == "published"


def test_ac5_edit_approve_with_unverified_number_is_422_and_keeps_status(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)

        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "edit_approve", "final_md": "# 晨报 2026-10-26\n\n目标价 7.77 元 [e1]\n"},
            headers=headers,
        )
        detail = api_client.get(f"/api/v1/briefs/{brief['id']}", headers=headers)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "BRIEF_NUMBER_MISMATCH"
    assert "7.77" in error["details"]["numbers"]
    assert detail.json()["status"] == "pending_review"
    assert detail.json()["final_md"] is None
    assert [entry["action"] for entry in repo.list_audit(brief["id"])] == ["generate"]


def test_ac5_edit_approve_with_valid_markdown_publishes_and_records_edit(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)
        final_md = "# 晨报 2026-10-26\n\n## 美的集团（000333）\n\n目标价上调至 106 元 [e1]\n"

        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "edit_approve", "final_md": final_md, "comment": "polish"},
            headers=headers,
        )
        audit = api_client.get(f"/api/v1/briefs/{brief['id']}/audit", headers=headers)

    assert response.status_code == 200
    assert response.json()["status"] == "published"
    assert response.json()["final_md"] == final_md
    assert [entry["action"] for entry in audit.json()] == ["generate", "edit", "approve"]
    assert audit.json()[1]["before_md"] == brief["draft_md"]
    assert audit.json()[1]["after_md"] == final_md


def test_ac6_stale_pending_expires_and_a_new_brief_is_queued(
    mysql: str, redis: Any, fake_queue: Any, api_client: Any, make_user: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        user = make_user("analyst")
        _watched_user(user["id"])
        old = _make_brief(user["id"], created_at=NOW - timedelta(hours=21))

        count = generate_all.run()

        old_after = repo.get_brief(old["id"])
        rows, _total = repo.list_briefs(user["id"], "me", "analyst", None, 0, 20)
        queued = fake_queue.of("consensus.brief.generate_for_user")

    assert count == 1
    assert old_after is not None
    assert old_after["status"] == "expired"
    assert [entry["action"] for entry in repo.list_audit(old["id"])] == ["fail"]
    assert repo.list_audit(old["id"])[0]["comment"] == "expired"
    new = [row for row in rows if row["id"] != old["id"]]
    assert len(new) == 1
    assert new[0]["status"] == "drafting"
    assert queued[-1]["brief_id"] == new[0]["id"]


def test_ac7_visibility_and_review_scope(
    mysql: str, redis: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        ana_a = make_user("analyst")
        ana_b = make_user("analyst")
        pm = make_user("pm")
        brief_a = _make_brief(ana_a["id"])
        brief_b = _make_brief(ana_b["id"])

        own_review = api_client.get("/api/v1/briefs?scope=review", headers=auth_headers(ana_a))
        pm_review = api_client.get("/api/v1/briefs?scope=review", headers=auth_headers(pm))
        other_detail = api_client.get(f"/api/v1/briefs/{brief_b['id']}", headers=auth_headers(ana_a))
        other_audit = api_client.get(f"/api/v1/briefs/{brief_b['id']}/audit", headers=auth_headers(ana_a))
        pm_detail = api_client.get(f"/api/v1/briefs/{brief_b['id']}", headers=auth_headers(pm))

    assert own_review.status_code == 200
    assert [item["id"] for item in own_review.json()["items"]] == [brief_a["id"]]
    assert {item["id"] for item in pm_review.json()["items"]} == {brief_a["id"], brief_b["id"]}
    assert other_detail.status_code == 404
    assert other_detail.json()["error"]["code"] == "BRIEF_NOT_FOUND"
    assert other_audit.status_code == 404
    assert pm_detail.status_code == 200


def test_reject_sets_rejected_and_audits(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)

        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "reject", "comment": "不准确"},
            headers=headers,
        )
        audit = api_client.get(f"/api/v1/briefs/{brief['id']}/audit", headers=headers)

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["final_md"] is None
    assert response.json()["reviewer_username"] == owner["username"]
    assert [entry["action"] for entry in audit.json()] == ["generate", "reject"]
    assert audit.json()[1]["comment"] == "不准确"


def test_ac5_edit_approve_requires_nonblank_final_md(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)

        missing = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "edit_approve"},
            headers=headers,
        )
        blank = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "edit_approve", "final_md": "   \n\t "},
            headers=headers,
        )
        detail = api_client.get(f"/api/v1/briefs/{brief['id']}", headers=headers)

    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "VALIDATION_ERROR"
    assert blank.status_code == 422
    assert blank.json()["error"]["code"] == "VALIDATION_ERROR"
    assert detail.json()["status"] == "pending_review"


def test_ac5_edit_approve_rejects_headings_without_known_stock(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)

        no_code = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "edit_approve", "final_md": "# 晨报\n\n## 备注\n\n目标价 777 元 [e1]\n"},
            headers=headers,
        )
        unknown_code = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={
                "action": "edit_approve",
                "final_md": "# 晨报\n\n## 其他（300750）\n\n目标价 777 元 [e1]\n",
            },
            headers=headers,
        )

    assert no_code.status_code == 422
    assert no_code.json()["error"]["code"] == "VALIDATION_ERROR"
    assert no_code.json()["error"]["details"]["headings"] == ["备注"]
    assert unknown_code.status_code == 422
    assert unknown_code.json()["error"]["code"] == "VALIDATION_ERROR"
    assert unknown_code.json()["error"]["details"]["headings"] == ["其他（300750）"]


def test_ac3_double_approve_writes_one_audit_and_second_409(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)

        first = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review", json={"action": "approve"}, headers=headers
        )
        second = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review", json={"action": "approve"}, headers=headers
        )
        audit = api_client.get(f"/api/v1/briefs/{brief['id']}/audit", headers=headers)

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "BRIEF_NOT_PENDING"
    assert [entry["action"] for entry in audit.json()] == ["generate", "approve"]


def test_ac3_approve_then_reject_keeps_one_audit_set(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        headers = auth_headers(owner)

        approved = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review", json={"action": "approve"}, headers=headers
        )
        rejected = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review", json={"action": "reject"}, headers=headers
        )
        audit = api_client.get(f"/api/v1/briefs/{brief['id']}/audit", headers=headers)

    assert approved.status_code == 200
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "BRIEF_NOT_PENDING"
    assert [entry["action"] for entry in audit.json()] == ["generate", "approve"]


def test_review_after_expire_returns_409_without_review_audit(
    mysql: str, redis: Any, fake_llm: Any, fake_queue: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)
        with session_scope() as session:
            session.execute(
                text("UPDATE briefs SET created_at = :old WHERE id = :id"),
                {"old": (NOW - timedelta(hours=21)).replace(tzinfo=None), "id": brief["id"]},
            )

        generate_all.run()
        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "approve"},
            headers=auth_headers(owner),
        )
        audit = api_client.get(f"/api/v1/briefs/{brief['id']}/audit", headers=auth_headers(owner))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "BRIEF_NOT_PENDING"
    assert [entry["action"] for entry in audit.json()] == ["generate", "fail"]
    assert audit.json()[1]["comment"] == "expired"


def test_ac7_pm_can_review_another_users_brief(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        pm = make_user("pm")
        brief = _generated_brief(owner["id"], fake_llm)

        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "approve"},
            headers=auth_headers(pm),
        )

    assert response.status_code == 200
    assert response.json()["status"] == "published"
    assert response.json()["reviewer_username"] == pm["username"]


def test_review_unknown_action_is_422(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        brief = _generated_brief(owner["id"], fake_llm)

        response = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "publish"},
            headers=auth_headers(owner),
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_stale_sweeps_only_report_changed_ids(mysql: str, redis: Any, make_user: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user_a = make_user("analyst")
        user_b = make_user("analyst")
        pending = _make_brief(user_a["id"], created_at=NOW - timedelta(hours=21))
        drafting = _make_brief(user_b["id"], status="drafting", created_at=NOW - timedelta(minutes=31))

        expired = repo.expire_pending_before(NOW - timedelta(hours=20))
        expired_again = repo.expire_pending_before(NOW - timedelta(hours=20))
        failed = repo.fail_drafting_before(NOW - timedelta(minutes=30))
        failed_again = repo.fail_drafting_before(NOW - timedelta(minutes=30))

    assert expired == [pending["id"]]
    assert expired_again == []
    assert failed == [drafting["id"]]
    assert failed_again == []


def test_team_scope_lists_published_briefs(
    mysql: str, redis: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        ana_a = make_user("analyst")
        ana_b = make_user("analyst")
        published = _make_brief(ana_b["id"], status="published", final_md="# published\n")
        _make_brief(ana_a["id"])

        response = api_client.get("/api/v1/briefs?scope=team", headers=auth_headers(ana_a))
        detail = api_client.get(f"/api/v1/briefs/{published['id']}", headers=auth_headers(ana_a))

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [published["id"]]
    assert detail.status_code == 200
    assert detail.json()["status"] == "published"


def test_generate_conflict_returns_409(
    mysql: str, redis: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        user = make_user("analyst")
        existing = _make_brief(user["id"], status="drafting")

        response = api_client.post("/api/v1/briefs", headers=auth_headers(user))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "BRIEF_IN_PROGRESS"
    assert existing["status"] == "drafting"


def test_review_permissions_and_published_state(
    mysql: str, redis: Any, fake_llm: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        other = make_user("analyst")
        brief = _make_brief(owner["id"], status="pending_review")

        forbidden = api_client.post(
            f"/api/v1/briefs/{brief['id']}/review",
            json={"action": "approve"},
            headers=auth_headers(other),
        )

    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"


def test_review_published_brief_returns_409(
    mysql: str, redis: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        published = _make_brief(owner["id"], status="published", final_md="# published\n")

        response = api_client.post(
            f"/api/v1/briefs/{published['id']}/review",
            json={"action": "approve"},
            headers=auth_headers(owner),
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "BRIEF_NOT_PENDING"


def test_unpublished_other_brief_and_export_are_404(
    mysql: str, redis: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        other = make_user("analyst")
        brief = _make_brief(owner["id"], status="pending_review")

        detail = api_client.get(f"/api/v1/briefs/{brief['id']}", headers=auth_headers(other))
        export = api_client.get(f"/api/v1/briefs/{brief['id']}/export.md", headers=auth_headers(other))

    assert detail.status_code == 404
    assert export.status_code == 404


def test_export_published_markdown(
    mysql: str, redis: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        owner = make_user("analyst")
        other = make_user("analyst")
        brief = _make_brief(owner["id"], status="published", final_md="# 晨报 2026-10-26\n\n发布内容\n")

        response = api_client.get(f"/api/v1/briefs/{brief['id']}/export.md", headers=auth_headers(other))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/markdown")
    assert "attachment" in response.headers["content-disposition"]
    assert response.text == "# 晨报 2026-10-26\n\n发布内容\n"


def test_generate_all_skips_today_but_manual_post_is_allowed(
    mysql: str, redis: Any, fake_queue: Any, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    with time_machine.travel(NOW, tick=False):
        user = make_user("analyst")
        _watched_user(user["id"])
        today = _make_brief(user["id"], status="published", created_at=NOW, final_md="# today\n")

        count = generate_all.run()
        manual = api_client.post("/api/v1/briefs", headers=auth_headers(user))

    assert count == 0
    assert manual.status_code == 202
    assert manual.json()["status"] == "drafting"
    assert manual.json()["id"] != today["id"]
    assert fake_queue.of("consensus.brief.generate_for_user")[-1]["brief_id"] == manual.json()["id"]


def test_stale_drafting_is_failed_by_generate_all(mysql: str, redis: Any, make_user: Any) -> None:
    with time_machine.travel(NOW, tick=False):
        user = make_user("analyst")
        _watched_user(user["id"])
        stale = _make_brief(user["id"], status="drafting", created_at=NOW - timedelta(minutes=31))

        generate_all.run()

        row = repo.get_brief(stale["id"])

    assert row is not None
    assert row["status"] == "failed"
    assert row["error"] == "drafting timed out"
    assert [entry["action"] for entry in repo.list_audit(stale["id"])] == ["fail"]
    assert repo.list_audit(stale["id"])[0]["comment"] == "timeout"
