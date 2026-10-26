"""Pure tests for brief rendering and verification (no Docker)."""

from __future__ import annotations

from datetime import date
from typing import Any

from consensus.brief.checks import verify_brief
from consensus.brief.events import rank_events
from consensus.brief.render import render_markdown, render_template

DAY = date(2026, 10, 26)


def _event(
    code: str,
    kind: str,
    score: int,
    *,
    name: str | None = None,
    report_id: str | None = None,
    page: int | None = None,
    facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "event_id": "",
        "stock_code": code,
        "stock_name": name or f"股票{code}",
        "kind": kind,
        "score": score,
        "report_id": report_id,
        "page": page,
        "facts": facts or {},
    }


def _brief_events() -> list[dict[str, Any]]:
    return rank_events(
        [
            _event(
                "000333",
                "rating_change",
                5,
                name="美的集团",
                report_id="AP000000000000000001",
                facts={"old": "3", "new": "4", "direction": "up"},
            ),
            _event(
                "000333",
                "eps_revision",
                3,
                name="美的集团",
                report_id="AP000000000000000002",
                facts={"old": "6.00", "new": "6.18", "change_pct": "0.03"},
            ),
            _event(
                "000333",
                "tp_change",
                3,
                name="美的集团",
                report_id="AP000000000000000003",
                facts={"old": "100.00", "new": "106.00", "change_pct": "0.06"},
            ),
            _event(
                "000333",
                "unique_view",
                2,
                name="美的集团",
                report_id="AP000000000000000004",
                page=3,
                facts={"page": "3"},
            ),
            _event(
                "300750",
                "consensus_change",
                4,
                name="宁德时代",
                facts={"old": "10.00", "new": "10.88", "change_pct": "0.088"},
            ),
        ]
    )


def test_render_markdown_structure_and_citations():
    events = _brief_events()
    draft = {
        "summary": "今日关注股票变化 [e1]",
        "stocks": [
            {"stock_code": "000333", "text": "评级上调 [e1]，EPS 上调 +3.0% [e2]", "event_ids": ["e1", "e2"]},
            {"stock_code": "300750", "text": "一致预期上调 +8.8% [e5]", "event_ids": ["e5"]},
        ],
    }
    md = render_markdown(DAY, draft, events, {"000333": "美的集团", "300750": "宁德时代"})

    assert md.startswith("# 晨报 2026-10-26\n")
    assert "今日关注股票变化 [e1]" in md
    assert "## 美的集团（000333）" in md
    assert "## 宁德时代（300750）" in md
    assert "[e2]" in md
    assert "[e5]" in md
    assert verify_brief(md, events, draft)["ok"] is True


def test_render_markdown_keeps_one_section_for_multiple_events():
    events = _brief_events()
    draft = {
        "summary": "",
        "stocks": [{"stock_code": "000333", "text": "多个事件 [e1][e2]", "event_ids": ["e1", "e2"]}],
    }
    md = render_markdown(DAY, draft, events, {"000333": "美的集团"})
    assert md.count("## ") == 1
    assert md.count("## 美的集团（000333）") == 1


def test_render_template_one_line_per_event_and_verifies():
    events = _brief_events()
    md = render_template(DAY, events, {"000333": "美的集团", "300750": "宁德时代"})

    bullets = [line for line in md.splitlines() if line.startswith("- ")]
    assert len(bullets) == len(events)
    for event in events:
        assert any(line.endswith(f"[{event['event_id']}]") for line in bullets)
    # same stock, one section; every printed number comes from that event's facts
    assert md.count("## 美的集团（000333）") == 1
    assert md.count("## ") == 2
    assert verify_brief(md, events, None)["ok"] is True


def test_render_template_does_not_call_llm(fake_llm):
    render_template(DAY, _brief_events(), {})
    assert fake_llm.calls == []


def test_render_template_without_events_says_no_change():
    md = render_template(DAY, [], {})
    assert "无重要变化" in md
    assert verify_brief(md, [], None)["ok"] is True


def test_verify_rejects_number_not_in_facts():
    events = _brief_events()
    draft = {
        "summary": "今日关注股票变化 [e1]",
        "stocks": [{"stock_code": "000333", "text": "EPS 上调 7.77% [e2]", "event_ids": ["e2"]}],
    }
    md = render_markdown(DAY, draft, events, {"000333": "美的集团"})
    result = verify_brief(md, events, draft)
    assert result["ok"] is False
    assert any("7.77" in value for value in result["unverified_numbers"])


def test_verify_rejects_number_from_another_stocks_facts():
    events = _brief_events()
    draft = {
        "summary": "",
        "stocks": [
            {"stock_code": "000333", "text": "目标价上调 +8.8% [e1]", "event_ids": ["e1"]},
            {"stock_code": "300750", "text": "一致预期上调 +8.8% [e5]", "event_ids": ["e5"]},
        ],
    }
    md = render_markdown(DAY, draft, events, {"000333": "美的集团", "300750": "宁德时代"})
    result = verify_brief(md, events, draft)
    assert result["ok"] is False
    assert any("8.8" in value for value in result["unverified_numbers"])


def test_verify_rejects_unknown_citation():
    events = _brief_events()
    draft = {
        "summary": "",
        "stocks": [{"stock_code": "000333", "text": "评级上调 [e9]", "event_ids": ["e9"]}],
    }
    md = render_markdown(DAY, draft, events, {"000333": "美的集团"})
    result = verify_brief(md, events, draft)
    assert result["ok"] is False
    assert result["bad_citations"] == ["e9"]


def test_verify_rejects_citation_to_another_stocks_event():
    events = _brief_events()
    draft = {
        "summary": "",
        "stocks": [{"stock_code": "000333", "text": "评级上调 [e5]", "event_ids": ["e5"]}],
    }
    md = render_markdown(DAY, draft, events, {"000333": "美的集团"})
    result = verify_brief(md, events, draft)
    assert result["ok"] is False
    assert result["bad_citations"] == ["e5"]


def test_verify_accepts_valid_draft_summary_and_sections():
    events = _brief_events()
    draft = {
        "summary": "美的集团评级上调 [e1]，宁德时代一致预期上调 +8.8% [e5]",
        "stocks": [
            {"stock_code": "000333", "text": "EPS 上调 +3.0% [e2]", "event_ids": ["e2"]},
            {"stock_code": "300750", "text": "一致预期 +8.8% [e5]", "event_ids": ["e5"]},
        ],
    }
    md = render_markdown(DAY, draft, events, {"000333": "美的集团", "300750": "宁德时代"})
    assert verify_brief(md, events, draft) == {
        "ok": True,
        "unverified_numbers": [],
        "bad_citations": [],
        "attempts": 0,
    }


def test_verify_requires_attempts_to_be_filled_by_caller():
    # The shape always carries attempts; the flow overwrites it with the real attempt count.
    result = verify_brief("# 晨报 2026-10-26\n", [], None)
    assert set(result) == {"ok", "unverified_numbers", "bad_citations", "attempts"}
