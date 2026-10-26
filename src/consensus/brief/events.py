"""Brief event collection and ranking (spec §4.13, brief/README.md).

Public functions:

    collect_events(user_id: int, window_start: datetime, window_end: datetime) -> list[dict]
        Read revision_events / consensus_snapshots / argument_changes + points / mentions for the union of the
        user's personal and the team watchlists. The window is on the event row's ``created_at`` (not report_date).
        Returned events have the BriefEvent shape but no ``event_id`` yet.

    rank_events(events: list[dict], max_stocks: int = 15) -> list[dict]
        Score (by kind), group per stock, sort by total score desc, keep at most ``max_stocks`` stocks and number
        the retained events ``e1..eN``.

Thresholds (spec §4.13): target price |change| >= 5%, EPS revision |change| >= 2%, FY1 consensus |change| >= 1%.
``change_pct`` values are fractions (0.052 == 5.2%), stored in facts as Decimal strings.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import bindparam, text

from consensus.core.db import session_scope
from consensus.core.fiscal import fy1
from consensus.core.serialize import dec

KIND_SCORES: dict[str, int] = {
    "rating_change": 5,
    "consensus_change": 4,
    "tp_change": 3,
    "eps_revision": 3,
    "unique_view": 2,
    "point_new": 2,
    "point_dropped": 2,
    "new_relation": 1,
    "new_report": 1,
}

# Deterministic tie-break inside one stock (same spec score).
_KIND_ORDER: dict[str, int] = {kind: i for i, kind in enumerate(KIND_SCORES)}

_TP_MIN = Decimal("0.05")
_EPS_MIN = Decimal("0.02")
_CONSENSUS_MIN = Decimal("0.01")


def _naive_utc(value: datetime) -> datetime:
    """MySQL DATETIME columns are naive UTC; normalize aware test inputs before binding/comparison."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _facts(*items: tuple[str, Any]) -> dict[str, str]:
    """Drop empty values; keep Decimal values as plain strings (contract: facts numbers are strings)."""
    out: dict[str, str] = {}
    for key, value in items:
        if value is None or value == "":
            continue
        if isinstance(value, Decimal):
            out[key] = dec(value) or ""
        elif isinstance(value, date):
            out[key] = value.isoformat()
        else:
            out[key] = str(value)
    return out


def _event(
    *,
    stock_code: str,
    stock_name: str,
    kind: str,
    report_id: str | None,
    page: int | None,
    facts: dict[str, str],
) -> dict[str, Any]:
    return {
        "event_id": "",
        "stock_code": stock_code,
        "stock_name": stock_name,
        "kind": kind,
        "score": KIND_SCORES[kind],
        "report_id": report_id,
        "page": page,
        "facts": facts,
    }


def _watched_codes(session: Any, user_id: int) -> list[str]:
    rows = session.execute(
        text(
            "SELECT DISTINCT wi.stock_code FROM watchlist_items wi "
            "JOIN watchlists w ON w.id = wi.watchlist_id "
            "WHERE w.is_team = 1 OR w.owner_id = :uid "
            "ORDER BY wi.stock_code"
        ),
        {"uid": user_id},
    ).scalars()
    return [str(code) for code in rows]


def _revision_events(session: Any, codes: list[str], ws: datetime, we: datetime) -> list[dict[str, Any]]:
    rows = session.execute(
        text(
            "SELECT rv.report_id, rv.stock_code, s.name AS stock_name, rv.kind, rv.metric, rv.fiscal_year, "
            "rv.old_value, rv.new_value, rv.change_pct, rv.direction, rv.event_date "
            "FROM revision_events rv JOIN stocks s ON s.code = rv.stock_code "
            "WHERE rv.stock_code IN :codes AND rv.created_at >= :ws AND rv.created_at <= :we "
            "ORDER BY rv.created_at, rv.id"
        ).bindparams(bindparam("codes", expanding=True)),
        {"codes": codes, "ws": ws, "we": we},
    ).mappings()

    out: list[dict[str, Any]] = []
    for row in rows:
        kind = str(row["kind"])
        change_pct = row["change_pct"]
        if kind == "rating_change":
            if row["direction"] == "flat" or row["old_value"] == row["new_value"]:
                continue
            event_kind, page = "rating_change", None
        elif kind == "tp_change":
            if change_pct is None or abs(change_pct) < _TP_MIN:
                continue
            event_kind, page = "tp_change", None
        elif kind == "eps_revision":
            if change_pct is None or abs(change_pct) < _EPS_MIN:
                continue
            event_kind, page = "eps_revision", None
        elif kind == "initiate":
            event_kind, page = "new_report", None
        else:
            continue
        facts = _facts(
            ("old", row["old_value"]),
            ("new", row["new_value"]),
            ("change_pct", change_pct),
            ("direction", row["direction"]),
            ("metric", row["metric"]),
            ("fiscal_year", row["fiscal_year"] if row["fiscal_year"] else None),
            ("event_date", row["event_date"]),
        )
        out.append(
            _event(
                stock_code=str(row["stock_code"]),
                stock_name=str(row["stock_name"]),
                kind=event_kind,
                report_id=str(row["report_id"]),
                page=page,
                facts=facts,
            )
        )
    return out


def _consensus_events(session: Any, codes: list[str], ws: datetime, we: datetime) -> list[dict[str, Any]]:
    rows = session.execute(
        text(
            "SELECT cs.stock_code, s.name AS stock_name, cs.metric, cs.fiscal_year, cs.asof_date, cs.mean, "
            "cs.n_brokers "
            "FROM consensus_snapshots cs JOIN stocks s ON s.code = cs.stock_code "
            "WHERE cs.stock_code IN :codes AND cs.created_at >= :ws AND cs.created_at <= :we "
            "ORDER BY cs.stock_code, cs.metric, cs.fiscal_year, cs.asof_date"
        ).bindparams(bindparam("codes", expanding=True)),
        {"codes": codes, "ws": ws, "we": we},
    ).mappings()

    out: list[dict[str, Any]] = []
    for row in rows:
        asof: date = row["asof_date"]
        # Only FY1 EPS consensus is an event source (spec §4.13). Snapshots for FY1+1/FY1+2 are ignored.
        if row["metric"] != "eps" or int(row["fiscal_year"]) != fy1(asof):
            continue
        prev = (
            session.execute(
                text(
                    "SELECT asof_date, mean FROM consensus_snapshots "
                    "WHERE stock_code = :code AND metric = :metric AND fiscal_year = :fy AND asof_date < :asof "
                    "ORDER BY asof_date DESC LIMIT 1"
                ),
                {
                    "code": row["stock_code"],
                    "metric": row["metric"],
                    "fy": row["fiscal_year"],
                    "asof": asof,
                },
            )
            .mappings()
            .first()
        )
        if prev is None:
            continue
        prev_mean = prev["mean"]
        mean = row["mean"]
        if abs(prev_mean) < Decimal("0.01"):
            continue
        change_pct = (mean - prev_mean) / abs(prev_mean)
        if abs(change_pct) < _CONSENSUS_MIN:
            continue
        out.append(
            _event(
                stock_code=str(row["stock_code"]),
                stock_name=str(row["stock_name"]),
                kind="consensus_change",
                report_id=None,
                page=None,
                facts=_facts(
                    ("old", prev_mean),
                    ("new", mean),
                    ("change_pct", change_pct),
                    ("direction", "up" if change_pct > 0 else "down"),
                    ("metric", row["metric"]),
                    ("fiscal_year", row["fiscal_year"]),
                    ("asof_date", asof),
                    ("prev_asof_date", prev["asof_date"]),
                    ("n_brokers", row["n_brokers"]),
                ),
            )
        )
    return out


def _argument_events(session: Any, codes: list[str], ws: datetime, we: datetime) -> list[dict[str, Any]]:
    rows = session.execute(
        text(
            "SELECT ac.report_id, ac.point_id, ac.prev_point_id, ac.prev_kind, ac.prev_page, ac.label, "
            "ac.is_unique_view, r.stock_code, s.name AS stock_name, r.report_date, "
            "p.kind AS point_kind, p.page AS point_page "
            "FROM argument_changes ac "
            "JOIN reports r ON r.report_id = ac.report_id "
            "JOIN stocks s ON s.code = r.stock_code "
            "LEFT JOIN points p ON p.point_id = ac.point_id "
            "WHERE r.stock_code IN :codes AND ac.created_at >= :ws AND ac.created_at <= :we "
            "ORDER BY ac.created_at, ac.id"
        ).bindparams(bindparam("codes", expanding=True)),
        {"codes": codes, "ws": ws, "we": we},
    ).mappings()

    out: list[dict[str, Any]] = []
    for row in rows:
        label = str(row["label"])
        if row["is_unique_view"]:
            kind = "unique_view"
            page = row["point_page"] or row["prev_page"]
            point_kind = row["point_kind"] or row["prev_kind"]
        elif label == "new":
            kind = "point_new"
            page = row["point_page"]
            point_kind = row["point_kind"]
        elif label == "dropped":
            kind = "point_dropped"
            page = row["prev_page"]
            point_kind = row["prev_kind"]
        else:
            continue
        out.append(
            _event(
                stock_code=str(row["stock_code"]),
                stock_name=str(row["stock_name"]),
                kind=kind,
                report_id=str(row["report_id"]),
                page=int(page) if page is not None else None,
                facts=_facts(
                    ("page", page),
                    ("label", label),
                    ("point_kind", point_kind),
                    ("event_date", row["report_date"]),
                ),
            )
        )
    return out


def _mentions_new_relation(
    session: Any, codes: list[str], ws: datetime, we: datetime
) -> list[dict[str, Any]]:
    watched = set(codes)
    rows = session.execute(
        text(
            "SELECT m.report_id, m.stock_code AS covered_code, cs.name AS covered_name, m.linked_code, "
            "ls.name AS linked_name, m.relation, m.page, r.report_date "
            "FROM mentions m "
            "JOIN reports r ON r.report_id = m.report_id "
            "JOIN stocks cs ON cs.code = m.stock_code "
            "LEFT JOIN stocks ls ON ls.code = m.linked_code "
            "WHERE m.verified = 1 AND m.created_at >= :ws AND m.created_at <= :we "
            "AND (m.stock_code IN :codes OR m.linked_code IN :codes) "
            "ORDER BY m.created_at, m.id"
        ).bindparams(bindparam("codes", expanding=True)),
        {"codes": codes, "ws": ws, "we": we},
    ).mappings()

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        covered = str(row["covered_code"])
        linked = str(row["linked_code"]) if row["linked_code"] else None
        candidates: list[tuple[str, str, str]] = []
        if covered in watched and linked is not None:
            candidates.append((covered, linked, str(row["covered_name"])))
        if linked is not None and linked in watched and linked != covered:
            candidates.append((linked, covered, str(row["linked_name"] or linked)))
        for stock_code, other_code, stock_name in candidates:
            key = (stock_code, other_code, str(row["relation"]))
            if key in seen:
                continue
            prior = session.execute(
                text(
                    "SELECT COUNT(*) FROM mentions WHERE verified = 1 AND created_at < :ws "
                    "AND relation = :relation "
                    "AND ((stock_code = :a AND linked_code = :b) OR (stock_code = :b AND linked_code = :a))"
                ),
                {
                    "ws": ws,
                    "relation": row["relation"],
                    "a": stock_code,
                    "b": other_code,
                },
            ).scalar_one()
            if int(prior) > 0:
                continue
            seen.add(key)
            out.append(
                _event(
                    stock_code=stock_code,
                    stock_name=stock_name,
                    kind="new_relation",
                    report_id=str(row["report_id"]),
                    page=int(row["page"]),
                    facts=_facts(
                        ("linked_code", other_code),
                        ("relation", row["relation"]),
                        ("page", row["page"]),
                        ("event_date", row["report_date"]),
                        ("evidence_count", 1),
                    ),
                )
            )
    return out


def collect_events(user_id: int, window_start: datetime, window_end: datetime) -> list[dict[str, Any]]:
    """Collect BriefEvent-shaped events for user_id in [window_start, window_end] by event row created_at."""
    ws = _naive_utc(window_start)
    we = _naive_utc(window_end)
    with session_scope() as session:
        codes = _watched_codes(session, user_id)
        if not codes:
            return []
        events: list[dict[str, Any]] = []
        events.extend(_revision_events(session, codes, ws, we))
        events.extend(_consensus_events(session, codes, ws, we))
        events.extend(_argument_events(session, codes, ws, we))
        events.extend(_mentions_new_relation(session, codes, ws, we))
        return events


def _score(event: dict[str, Any]) -> int:
    raw = event.get("score")
    if raw is not None:
        return int(raw)
    return KIND_SCORES.get(str(event.get("kind")), 0)


def _rank_key(event: dict[str, Any]) -> tuple[int, int, str, int]:
    return (
        -_score(event),
        _KIND_ORDER.get(str(event.get("kind")), len(_KIND_ORDER)),
        str(event.get("report_id") or ""),
        int(event.get("page") or 0),
    )


def rank_events(events: list[dict[str, Any]], max_stocks: int = 15) -> list[dict[str, Any]]:
    """Score events, merge per stock, keep the top max_stocks stocks and number events e1..eN."""
    if not events or max_stocks <= 0:
        return []

    groups: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for event in events:
        groups.setdefault(str(event.get("stock_code")), []).append(event)

    totals = {code: sum(_score(e) for e in group) for code, group in groups.items()}
    kept = sorted(groups, key=lambda code: (-totals[code], code))[:max_stocks]

    ranked: list[dict[str, Any]] = []
    for code in kept:
        for event in sorted(groups[code], key=_rank_key):
            item = dict(event)
            item["score"] = _score(event)
            item["event_id"] = f"e{len(ranked) + 1}"
            ranked.append(item)
    return ranked
