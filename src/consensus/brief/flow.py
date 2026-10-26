"""LangGraph flow for the morning brief (spec §4.13, brief/README.md).

Nodes: collect -> rank -> draft -> verify -> (draft again once) -> template -> review(interrupt) -> publish|reject.
Checkpoints live in Redis (``RedisSaver``); every saver instance calls ``setup()`` before use. The review endpoint
resumes the same thread with ``Command(resume=...)`` after validating an edited markdown first.

Side effects before ``interrupt()`` are written conditionally (``status = 'drafting'``) because LangGraph re-runs the
interrupted node from the start on resume.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.redis import RedisSaver
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from consensus.brief import repo
from consensus.brief.checks import verify_brief
from consensus.brief.events import collect_events, rank_events
from consensus.brief.render import render_markdown, render_template
from consensus.core.config import get_settings
from consensus.core.llm import complete_json
from consensus.core.log import logger
from consensus.core.timeutil import as_utc, today_cn, utcnow

_PROMPT_PATH = Path(__file__).with_name("prompts") / "draft.v1.md"


class BriefState(TypedDict, total=False):
    brief_id: int
    events: list[dict[str, Any]]
    draft: dict[str, Any]
    md: str
    verification: dict[str, Any]
    attempts: int
    used_fallback: int
    decision: dict[str, Any]


@lru_cache(maxsize=1)
def _prompt() -> tuple[str, str]:
    raw = _PROMPT_PATH.read_text(encoding="utf-8")
    head, _, tail = raw.partition("<!-- user -->")
    return head.replace("<!-- system -->", "").strip(), tail.strip()


def _names(events: list[dict[str, Any]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for event in events:
        code = str(event.get("stock_code") or "")
        if code and event.get("stock_name"):
            out[code] = str(event["stock_name"])
    return out


def _event_lines(events: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for event in events:
        lines.append(
            "- [{eid}] {name}（{code}），类型 {kind}，得分 {score}，facts={facts}".format(
                eid=event.get("event_id") or "",
                name=event.get("stock_name") or "",
                code=event.get("stock_code") or "",
                kind=event.get("kind") or "",
                score=event.get("score") or 0,
                facts=json.dumps(event.get("facts") or {}, ensure_ascii=False, sort_keys=True),
            )
        )
    return "\n".join(lines)


def _draft_user(events: list[dict[str, Any]], feedback: str = "") -> str:
    _, template = _prompt()
    user = template.format(events=_event_lines(events))
    if feedback:
        user = f"{user}\n\n上一版未通过校验：{feedback}\n请修正后重新输出。"
    return user


@contextmanager
def _saver() -> Iterator[RedisSaver]:
    with RedisSaver.from_conn_string(get_settings().redis_url) as saver:
        saver.setup()
        yield saver


def _config(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}}


def _as_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return as_utc(value)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _fail(state: BriefState, exc: BaseException) -> None:
    message = f"{type(exc).__name__}: {exc}"
    try:
        if repo.mark_failed(int(state.get("brief_id") or 0), message):
            repo.add_audit(int(state["brief_id"]), None, "fail", comment=message)
    except Exception:  # pragma: no cover - failure bookkeeping must not mask the original error
        logger.exception("could not mark brief {} failed", state.get("brief_id"))


def _guarded(fn: Any) -> Any:
    """Mark the brief failed on node errors, but let LangGraph's interrupt bubble up untouched."""

    def wrapper(state: BriefState) -> dict[str, Any]:
        try:
            return fn(state)
        except GraphInterrupt:
            raise
        except Exception as exc:
            _fail(state, exc)
            raise

    return wrapper


def _collect(state: BriefState) -> dict[str, Any]:
    brief = repo.get_brief(int(state["brief_id"]))
    if brief is None:
        raise ValueError(f"brief {state['brief_id']} not found")
    start = _as_dt(brief["window_start"])
    end = _as_dt(brief["window_end"])
    events = collect_events(int(brief["user_id"]), start, end)
    latest = repo.max_event_created_at(int(brief["user_id"]), start, end) if events else None
    window_end = latest or end
    if window_end <= start:
        window_end = start + timedelta(microseconds=1)
    repo.update_window_end(int(state["brief_id"]), window_end)
    return {"events": events, "attempts": 0, "used_fallback": 0}


def _rank(state: BriefState) -> dict[str, Any]:
    return {"events": rank_events(state.get("events") or [])}


def _draft(state: BriefState) -> dict[str, Any]:
    events = state.get("events") or []
    system, _ = _prompt()
    feedback = ""
    previous = state.get("verification")
    if previous and not previous.get("ok", True):
        parts = [
            "无依据数字: " + ", ".join(previous.get("unverified_numbers") or []),
            "错误引用: " + ", ".join(previous.get("bad_citations") or []),
        ]
        feedback = "；".join(p for p in parts if not p.endswith(": "))
    draft = complete_json("brief_draft", system, _draft_user(events, feedback))
    attempts = int(state.get("attempts") or 0) + 1
    md = render_markdown(today_cn(), draft, events, _names(events))
    return {"draft": draft, "md": md, "attempts": attempts, "used_fallback": 0}


def _verify(state: BriefState) -> dict[str, Any]:
    events = state.get("events") or []
    verification = verify_brief(state.get("md") or "", events, state.get("draft"))
    verification["attempts"] = int(state.get("attempts") or 0)
    return {"verification": verification}


def _template(state: BriefState) -> dict[str, Any]:
    events = state.get("events") or []
    md = render_template(today_cn(), events, _names(events))
    verification = verify_brief(md, events, None)
    verification["attempts"] = int(state.get("attempts") or 0)
    return {"md": md, "used_fallback": 1, "verification": verification}


def _review(state: BriefState) -> dict[str, Any]:
    brief_id = int(state["brief_id"])
    md = state.get("md") or ""
    events = state.get("events") or []
    verification = state.get("verification")
    if repo.mark_pending_review(brief_id, md, events, verification, int(state.get("used_fallback") or 0)):
        repo.add_audit(brief_id, None, "generate", after_md=md)
    decision = interrupt(
        {
            "brief_id": brief_id,
            "draft_md": md,
            "used_fallback": int(state.get("used_fallback") or 0),
            "verification": verification,
        }
    )
    return {"decision": dict(decision or {})}


def _publish(state: BriefState) -> dict[str, Any]:
    brief_id = int(state["brief_id"])
    decision = state.get("decision") or {}
    action = str(decision.get("action") or "")
    reviewer_id = int(decision.get("reviewer_id") or 0)
    draft_md = state.get("md") or ""
    final_md = str(decision.get("final_md") or draft_md)
    comment = decision.get("comment")
    events = state.get("events") or []
    if action == "edit_approve":
        verification = verify_brief(final_md, events, None)
        if not verification["ok"]:
            # The service validates before resuming; this guards direct graph resumption too.
            logger.warning("refusing to publish brief {}: edited markdown failed verification", brief_id)
            return {}
    if not repo.mark_published(brief_id, final_md, reviewer_id, utcnow()):
        logger.warning("brief {} was no longer pending review; no publish audit written", brief_id)
        return {}
    if action == "edit_approve":
        repo.add_audit(brief_id, reviewer_id, "edit", before_md=draft_md, after_md=final_md, comment=comment)
    repo.add_audit(brief_id, reviewer_id, "approve", after_md=final_md, comment=comment)
    return {}


def _reject(state: BriefState) -> dict[str, Any]:
    brief_id = int(state["brief_id"])
    decision = state.get("decision") or {}
    reviewer_id = int(decision.get("reviewer_id") or 0)
    comment = decision.get("comment")
    if not repo.mark_rejected(brief_id, reviewer_id, utcnow()):
        logger.warning("brief {} was no longer pending review; no reject audit written", brief_id)
        return {}
    repo.add_audit(brief_id, reviewer_id, "reject", comment=comment)
    return {}


def _after_rank(state: BriefState) -> str:
    return "draft" if state.get("events") else "template"


def _after_verify(state: BriefState) -> str:
    verification = state.get("verification") or {}
    if verification.get("ok"):
        return "review"
    if int(state.get("attempts") or 0) < 2:
        return "draft"
    return "template"


def _after_review(state: BriefState) -> str:
    action = str((state.get("decision") or {}).get("action") or "")
    if action == "reject":
        return "reject"
    if action in ("approve", "edit_approve"):
        return "publish"
    raise ValueError(f"unknown review action: {action!r}")


def build_graph() -> StateGraph[BriefState]:
    graph: StateGraph[BriefState] = StateGraph(BriefState)
    graph.add_node("collect", _guarded(_collect))
    graph.add_node("rank", _guarded(_rank))
    graph.add_node("draft", _guarded(_draft))
    graph.add_node("verify", _guarded(_verify))
    graph.add_node("template", _guarded(_template))
    graph.add_node("review", _guarded(_review))
    graph.add_node("publish", _guarded(_publish))
    graph.add_node("reject", _guarded(_reject))

    graph.add_edge(START, "collect")
    graph.add_edge("collect", "rank")
    graph.add_conditional_edges("rank", _after_rank, {"draft": "draft", "template": "template"})
    graph.add_edge("draft", "verify")
    graph.add_conditional_edges(
        "verify", _after_verify, {"review": "review", "draft": "draft", "template": "template"}
    )
    graph.add_edge("template", "review")
    graph.add_conditional_edges("review", _after_review, {"publish": "publish", "reject": "reject"})
    graph.add_edge("publish", END)
    graph.add_edge("reject", END)
    return graph


def start_brief(brief_id: int, thread_id: str) -> dict[str, Any]:
    """Run the graph until the review interrupt. A brief that is no longer drafting is left untouched."""
    brief = repo.get_brief(brief_id)
    if brief is None or brief["status"] != "drafting":
        return {}
    with _saver() as saver:
        graph = build_graph().compile(checkpointer=saver)
        state: BriefState = {"brief_id": brief_id}
        return cast(dict[str, Any], graph.invoke(state, _config(thread_id)))


def resume_brief(thread_id: str, decision: dict[str, Any]) -> dict[str, Any]:
    """Resume the interrupted review node on the same thread (new saver instance, e.g. after a restart)."""
    with _saver() as saver:
        graph = build_graph().compile(checkpointer=saver)
        command = cast(Command[Any], Command(resume=decision))
        return cast(dict[str, Any], graph.invoke(command, _config(thread_id)))
