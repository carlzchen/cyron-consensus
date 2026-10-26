"""Brief markdown rendering (spec §4.13, brief/README.md).

Public functions:

    render_markdown(day: date, draft: dict, events: list[dict], names: dict[str, str]) -> str
        Render the LLM ``brief_draft`` output: title + global summary + one ``## 名称（代码）`` section per stock.
        Citations such as ``[e3]`` are kept verbatim (the web app turns them into links).

    render_template(day: date, events: list[dict], names: dict[str, str]) -> str
        Deterministic no-LLM fallback. One line per event, grouped under the stock heading; every printed number
        comes from that event's facts, so the output passes checks.verify_brief.

Changes are written with an explicit sign (+5.2% / -3.0%) as required by the prompt/verification rules.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

_DIRECTION = {"up": "上调", "down": "下调", "flat": "维持"}


def _event_id(event: dict[str, Any], index: int) -> str:
    raw = event.get("event_id")
    return str(raw) if raw else f"e{index + 1}"


def _name(code: str, names: dict[str, str], events: list[dict[str, Any]]) -> str:
    if names.get(code):
        return names[code]
    for event in events:
        if str(event.get("stock_code") or "") == code and event.get("stock_name"):
            return str(event["stock_name"])
    return code


def _signed_pct(facts: dict[str, Any]) -> str | None:
    raw = facts.get("change_pct")
    if raw is None or raw == "":
        return None
    try:
        value = Decimal(str(raw)) * 100
    except InvalidOperation:
        return None
    return f"{value:+.1f}%"


def _page_suffix(facts: dict[str, Any]) -> str:
    page = facts.get("page")
    return f"（第 {page} 页）" if page not in (None, "") else ""


def _describe(event: dict[str, Any]) -> str:
    kind = str(event.get("kind") or "")
    facts: dict[str, Any] = event.get("facts") or {}
    old, new = facts.get("old"), facts.get("new")
    pct = _signed_pct(facts)

    if kind == "rating_change":
        direction = _DIRECTION.get(str(facts.get("direction") or ""), "调整")
        if old is not None and new is not None:
            return f"评级{direction}（{old} → {new}）"
        return f"评级{direction}"
    if kind == "consensus_change":
        if old is not None and new is not None:
            base = f"一致预期由 {old} 调整为 {new}"
            return f"{base}，变化 {pct}" if pct else base
        return "一致预期变化"
    if kind == "tp_change":
        if old is not None and new is not None:
            base = f"目标价由 {old} 元调整为 {new} 元"
            return f"{base}，变化 {pct}" if pct else base
        return "目标价变化"
    if kind == "eps_revision":
        if old is not None and new is not None:
            base = f"EPS 预测由 {old} 调整为 {new}"
            return f"{base}，变化 {pct}" if pct else base
        return "EPS 预测修正"
    if kind == "unique_view":
        return f"独家观点{_page_suffix(facts)}"
    if kind == "point_new":
        return f"新增论点{_page_suffix(facts)}"
    if kind == "point_dropped":
        return f"删除论点{_page_suffix(facts)}"
    if kind == "new_relation":
        relation = facts.get("relation")
        return f"新增产业链关系（{relation}）" if relation else "新增产业链关系"
    if kind == "new_report":
        return "新报告"
    return kind or "事件"


def render_markdown(
    day: date, draft: dict[str, Any], events: list[dict[str, Any]], names: dict[str, str]
) -> str:
    """Render a brief_draft: ``# 晨报 YYYY-MM-DD`` + summary + one section per stock with citations kept as-is."""
    lines = [f"# 晨报 {day.isoformat()}", ""]
    summary = str(draft.get("summary") or "").strip()
    if summary:
        lines.extend([summary, ""])
    for entry in draft.get("stocks") or []:
        code = str(entry.get("stock_code") or "")
        lines.extend([f"## {_name(code, names, events)}（{code}）", ""])
        text = str(entry.get("text") or "").strip()
        if text:
            lines.extend([text, ""])
    return "\n".join(lines).rstrip() + "\n"


def render_template(day: date, events: list[dict[str, Any]], names: dict[str, str]) -> str:
    """No-LLM fallback: one line per event, grouped per stock; numbers all come from the event facts."""
    lines = [f"# 晨报 {day.isoformat()}", ""]
    if not events:
        lines.append("过去一天关注股票无重要变化。")
        return "\n".join(lines) + "\n"

    groups: OrderedDict[str, list[tuple[str, dict[str, Any]]]] = OrderedDict()
    for index, event in enumerate(events):
        code = str(event.get("stock_code") or "")
        groups.setdefault(code, []).append((_event_id(event, index), event))

    for code, items in groups.items():
        lines.extend([f"## {_name(code, names, events)}（{code}）", ""])
        for event_id, event in items:
            lines.append(f"- {_describe(event)} [{event_id}]")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
