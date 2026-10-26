"""Brief verification: every number must come from that stock's events' facts, every [eN] must be that stock's event.

Public function (used by the LangGraph flow in T26):

    verify_brief(md: str, events: list[dict], draft: dict | None) -> dict
        BriefVerification shape; ``attempts`` is 0 here and filled in by the caller.

Rules (spec §4.13, brief/README.md):
  * numbers in a stock section (``## 名称（代码）``) may only use facts of events for that stock;
  * the preamble (title + global summary) may use facts of all events;
  * every ``[eN]`` must reference an existing event, and inside a stock section that event must belong to the stock;
  * when a draft is given, its summary / stock texts / event_ids are checked as well (they are also in md when
    rendered, but checking the draft catches callers that pass stale text).
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from consensus.core.verify import unverified_numbers

_CITE = re.compile(r"\[(e\d+)\]")
_EVENT_ID = re.compile(r"e\d+")
_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.M)
_CODE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_CODE_PAREN = re.compile(r"[（(](\d{6})[）)]")


def _event_id(event: dict[str, Any], index: int) -> str:
    raw = event.get("event_id")
    return str(raw) if raw else f"e{index + 1}"


def _event_map(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {_event_id(event, i): event for i, event in enumerate(events)}


def _facts_numbers(facts: Any) -> set[Decimal]:
    """Numeric fact values as Decimals. Prose strings are ignored; numeric strings are used as-is."""
    out: set[Decimal] = set()

    def add(value: Any) -> None:
        if value is None or isinstance(value, bool):
            return
        if isinstance(value, dict):
            for item in value.values():
                add(item)
        elif isinstance(value, list | tuple):
            for item in value:
                add(item)
        elif isinstance(value, int | float | Decimal):
            out.add(Decimal(str(value)))
        elif isinstance(value, str):
            try:
                out.add(Decimal(value.strip()))
            except InvalidOperation:
                pass

    add(facts)
    return out


def _allowed_by_stock(events: list[dict[str, Any]]) -> dict[str, set[Decimal]]:
    allowed: dict[str, set[Decimal]] = {}
    for event in events:
        code = str(event.get("stock_code") or "")
        allowed.setdefault(code, set()).update(_facts_numbers(event.get("facts") or {}))
    return allowed


def _sections(md: str) -> list[tuple[str, str]]:
    """(stock_code or '', text) for the preamble and every ``## ...`` section."""
    matches = list(_HEADING.finditer(md))
    if not matches:
        return [("", md)]
    out: list[tuple[str, str]] = []
    if matches[0].start() > 0:
        out.append(("", md[: matches[0].start()]))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md)
        found = _CODE_PAREN.search(match.group(1)) or _CODE.search(match.group(1))
        out.append((found.group(1) if found else "", md[match.start() : end]))
    return out


def _normalize_event_id(raw: Any) -> str | None:
    found = _EVENT_ID.search(str(raw or ""))
    return found.group(0) if found else None


def verify_brief(md: str, events: list[dict[str, Any]], draft: dict[str, Any] | None) -> dict[str, Any]:
    """Return {'ok', 'unverified_numbers', 'bad_citations', 'attempts'} for md (and draft when supplied)."""
    event_map = _event_map(events)
    allowed_by_stock = _allowed_by_stock(events)
    all_allowed = set().union(*allowed_by_stock.values()) if allowed_by_stock else set()

    unverified: list[str] = []
    bad: list[str] = []

    def note_numbers(text: str, allowed: set[Decimal]) -> None:
        for value in unverified_numbers(text, allowed):
            if value not in unverified:
                unverified.append(value)

    def note_citations(text: str, stock_code: str | None) -> None:
        for match in _CITE.finditer(text):
            _note_citation(match.group(1), stock_code)

    def _note_citation(event_id: str | None, stock_code: str | None) -> None:
        if not event_id:
            return
        event = event_map.get(event_id)
        wrong_owner = stock_code is not None and event is not None and event.get("stock_code") != stock_code
        if (event is None or wrong_owner) and event_id not in bad:
            bad.append(event_id)

    for code, section in _sections(md):
        allowed = allowed_by_stock.get(code, set()) if code else all_allowed
        note_numbers(section, allowed)
        note_citations(section, code or None)

    if draft is not None:
        note_numbers(str(draft.get("summary") or ""), all_allowed)
        note_citations(str(draft.get("summary") or ""), None)
        for entry in draft.get("stocks") or []:
            code = str(entry.get("stock_code") or "")
            allowed = allowed_by_stock.get(code, set())
            text = str(entry.get("text") or "")
            note_numbers(text, allowed)
            note_citations(text, code or None)
            for raw in entry.get("event_ids") or []:
                _note_citation(_normalize_event_id(raw), code or None)

    return {
        "ok": not unverified and not bad,
        "unverified_numbers": unverified,
        "bad_citations": bad,
        "attempts": 0,
    }
