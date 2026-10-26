"""Neo4j projection of MySQL facts (spec §4.11, src/consensus/graph/README.md).

The graph is a derived projection: everything written here can be recomputed from MySQL. All Cypher lives in module
constants; values are always passed as query parameters (never interpolated into a statement).

Entry points:
- ``project_report(report_id)``: incremental projection of one report (idempotent).
- ``rebuild(job_id=None)``: wipe the graph, recreate constraints, then replay every report that project_report accepts
  (extracted + changes done) in report_date order, rebuild the aggregate edges from MySQL and mark those reports
  ``graph_status = 'done'``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from neo4j import Driver, ManagedTransaction
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session
from sqlalchemy.sql import TextClause

from consensus.core import graphdb, jobs
from consensus.core.db import session_scope
from consensus.core.log import logger
from consensus.core.timeutil import utcnow

BATCH_SIZE = 200

# ------------------------------------------------------------------ SQL (MySQL is the source of truth)
_REPORT_SELECT = """
    SELECT r.report_id, r.stock_code, r.title, r.report_date, r.status, r.changes_status,
           s.name AS stock_name, b.name AS broker_name
    FROM reports r
    JOIN stocks s ON s.code = r.stock_code
    JOIN brokers b ON b.id = r.broker_id
"""

_REPORT_SQL = text(_REPORT_SELECT + " WHERE r.report_id = :report_id")

_REPORTS_SQL = text(_REPORT_SELECT + " WHERE r.report_id IN :ids").bindparams(
    bindparam("ids", expanding=True)
)

_MENTIONS_SQL = text(
    """
    SELECT m.report_id, m.stock_code, m.linked_code AS code, s.name AS name, m.relation
    FROM mentions m
    JOIN stocks s ON s.code = m.linked_code
    WHERE m.verified = 1 AND m.linked_code IS NOT NULL AND m.report_id IN :ids
    ORDER BY m.report_id, m.id
    """
).bindparams(bindparam("ids", expanding=True))

_THEMES_SQL = text(
    """
    SELECT rt.report_id, t.code, t.name
    FROM report_themes rt
    JOIN themes t ON t.code = rt.theme_code
    WHERE rt.report_id IN :ids
    ORDER BY rt.report_id, t.code
    """
).bindparams(bindparam("ids", expanding=True))

_ANALYSTS_SQL = text(
    """
    SELECT ra.report_id, a.em_author_id, a.sac_no, a.name, b.name AS broker_name
    FROM report_analysts ra
    JOIN analysts a ON a.id = ra.analyst_id
    JOIN brokers b ON b.id = a.broker_id
    WHERE ra.report_id IN :ids
    ORDER BY ra.report_id, ra.position
    """
).bindparams(bindparam("ids", expanding=True))

_RELATES_SELECT = """
    SELECT m.stock_code, m.linked_code, m.relation,
           COUNT(*) AS evidence_count,
           COUNT(DISTINCT r.broker_id) AS broker_count,
           MIN(r.report_date) AS first_seen,
           MAX(r.report_date) AS last_seen
    FROM mentions m
    JOIN reports r ON r.report_id = m.report_id
    WHERE m.verified = 1 AND m.linked_code IS NOT NULL AND r.status = 'extracted'
"""

_RELATES_SQL = text(
    _RELATES_SELECT
    + """
      AND (m.stock_code, m.linked_code) IN :pairs
    GROUP BY m.stock_code, m.linked_code, m.relation
    ORDER BY m.stock_code, m.linked_code, m.relation
    """
).bindparams(bindparam("pairs", expanding=True))

_ALL_RELATES_SQL = text(
    _RELATES_SELECT
    + """
    GROUP BY m.stock_code, m.linked_code, m.relation
    ORDER BY m.stock_code, m.linked_code, m.relation
    """
)

_IN_THEME_SELECT = """
    SELECT r.stock_code, rt.theme_code, t.name AS theme_name,
           COUNT(DISTINCT r.report_id) AS evidence_count,
           MAX(r.report_date) AS last_seen
    FROM report_themes rt
    JOIN reports r ON r.report_id = rt.report_id
    JOIN themes t ON t.code = rt.theme_code
    WHERE r.status = 'extracted'
"""

_IN_THEME_SQL = text(
    _IN_THEME_SELECT
    + """
      AND r.stock_code IN :codes
    GROUP BY r.stock_code, rt.theme_code, t.name
    ORDER BY r.stock_code, rt.theme_code
    """
).bindparams(bindparam("codes", expanding=True))

_ALL_IN_THEME_SQL = text(
    _IN_THEME_SELECT
    + """
    GROUP BY r.stock_code, rt.theme_code, t.name
    ORDER BY r.stock_code, rt.theme_code
    """
)

_REPLAY_IDS_SQL = text(
    "SELECT report_id FROM reports WHERE status = 'extracted' AND changes_status = 'done' "
    "ORDER BY report_date, report_id"
)

_MARK_GRAPH_DONE_SQL = text(
    "UPDATE reports SET graph_status = 'done', updated_at = :now WHERE report_id IN :ids"
).bindparams(bindparam("ids", expanding=True))

# ------------------------------------------------------------------ Cypher (parameterised only)
_OLD_MENTION_CODES = """
MATCH (r:Report {report_id: $report_id})-[:MENTIONS]->(c:Company)
RETURN c.code AS code
"""

_DELETE_MENTIONS = """
MATCH (r:Report {report_id: $report_id})-[m:MENTIONS]->()
DELETE m
"""

_DELETE_BY = """
MATCH (r:Report {report_id: $report_id})-[b:BY]->()
DELETE b
"""

_CLEAR_GRAPH = """
MATCH (n)
WITH n LIMIT 10000
DETACH DELETE n
RETURN count(*) AS deleted
"""

_WRITE_REPORTS = """
UNWIND $rows AS row
MERGE (r:Report {report_id: row.report_id})
SET r.date = row.date, r.title = row.title
MERGE (c:Company {code: row.stock_code})
SET c.name = row.stock_name
MERGE (r)-[:COVERS]->(c)
MERGE (b:Broker {name: row.broker_name})
"""

_WRITE_ANALYSTS = """
UNWIND $rows AS row
MATCH (r:Report {report_id: row.report_id})
MERGE (a:Analyst {em_author_id: row.em_author_id})
SET a.name = row.name, a.sac_no = row.sac_no
MERGE (r)-[:BY]->(a)
MERGE (b:Broker {name: row.broker_name})
MERGE (a)-[:WORKS_AT]->(b)
"""

_WRITE_THEMES = """
UNWIND $rows AS row
MERGE (t:Theme {code: row.code})
SET t.name = row.name
"""

_WRITE_MENTIONS = """
UNWIND $rows AS row
MATCH (r:Report {report_id: row.report_id})
MERGE (c:Company {code: row.code})
SET c.name = row.name
MERGE (r)-[m:MENTIONS {relation: row.relation}]->(c)
SET m.verified = true
"""

_DELETE_RELATES = """
UNWIND $pairs AS pair
MATCH (a:Company {code: pair.stock_code})-[rel:RELATES]->(b:Company {code: pair.linked_code})
DELETE rel
"""

_WRITE_RELATES = """
UNWIND $rows AS row
MATCH (a:Company {code: row.stock_code})
MATCH (b:Company {code: row.linked_code})
MERGE (a)-[rel:RELATES {relation: row.relation}]->(b)
SET rel.evidence_count = row.evidence_count,
    rel.broker_count = row.broker_count,
    rel.first_seen = row.first_seen,
    rel.last_seen = row.last_seen
"""

_DELETE_IN_THEME = """
UNWIND $codes AS code
MATCH (c:Company {code: code})-[rel:IN_THEME]->()
DELETE rel
"""

_WRITE_IN_THEME = """
UNWIND $rows AS row
MATCH (c:Company {code: row.stock_code})
MERGE (t:Theme {code: row.theme_code})
SET t.name = row.theme_name
MERGE (c)-[rel:IN_THEME]->(t)
SET rel.evidence_count = row.evidence_count, rel.last_seen = row.last_seen
"""


# ------------------------------------------------------------------ helpers
def _iso(value: date | datetime | str | None) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, (date, datetime)) else str(value)


def _query(session: Session, stmt: TextClause, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(row) for row in session.execute(stmt, params).mappings().all()]


def _load_facts(session: Session, report_ids: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """All MySQL facts needed to write nodes / direct edges for the given reports."""
    ids = list(report_ids)
    if not ids:
        return {"reports": [], "mentions": [], "themes": [], "analysts": []}
    return {
        "reports": _query(session, _REPORTS_SQL, {"ids": ids}),
        "mentions": _query(session, _MENTIONS_SQL, {"ids": ids}),
        "themes": _query(session, _THEMES_SQL, {"ids": ids}),
        "analysts": _query(session, _ANALYSTS_SQL, {"ids": ids}),
    }


def _report_rows(facts: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [
        {
            "report_id": row["report_id"],
            "date": _iso(row["report_date"]),
            "title": row["title"],
            "stock_code": row["stock_code"],
            "stock_name": row["stock_name"],
            "broker_name": row["broker_name"],
        }
        for row in facts["reports"]
    ]


def _analyst_rows(facts: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [
        {
            "report_id": row["report_id"],
            "em_author_id": row["em_author_id"],
            "name": row["name"],
            # README: analysts without sac_no use ``em:{em_author_id}`` as the property value; the node key is
            # always em_author_id (review revision).
            "sac_no": row["sac_no"] or f"em:{row['em_author_id']}",
            "broker_name": row["broker_name"],
        }
        for row in facts["analysts"]
    ]


def _mention_rows(facts: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [
        {
            "report_id": row["report_id"],
            "code": row["code"],
            "name": row["name"],
            "relation": row["relation"],
        }
        for row in facts["mentions"]
    ]


def _theme_rows(facts: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    unique: dict[str, str] = {}
    for row in facts["themes"]:
        unique[row["code"]] = row["name"]
    return [{"code": code, "name": name} for code, name in sorted(unique.items())]


def _relates_rows(session: Session, pairs: Sequence[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    if pairs is None:
        rows = _query(session, _ALL_RELATES_SQL, {})
    else:
        if not pairs:
            return []
        rows = _query(session, _RELATES_SQL, {"pairs": list(pairs)})
    return [
        {
            "stock_code": row["stock_code"],
            "linked_code": row["linked_code"],
            "relation": row["relation"],
            "evidence_count": int(row["evidence_count"]),
            "broker_count": int(row["broker_count"]),
            "first_seen": _iso(row["first_seen"]),
            "last_seen": _iso(row["last_seen"]),
        }
        for row in rows
    ]


def _in_theme_rows(session: Session, codes: Sequence[str] | None = None) -> list[dict[str, Any]]:
    if codes is None:
        rows = _query(session, _ALL_IN_THEME_SQL, {})
    else:
        if not codes:
            return []
        rows = _query(session, _IN_THEME_SQL, {"codes": list(codes)})
    return [
        {
            "stock_code": row["stock_code"],
            "theme_code": row["theme_code"],
            "theme_name": row["theme_name"],
            "evidence_count": int(row["evidence_count"]),
            "last_seen": _iso(row["last_seen"]),
        }
        for row in rows
    ]


def _write_facts(
    tx: ManagedTransaction,
    facts: dict[str, list[dict[str, Any]]],
    *,
    reset_edges_for: str | None = None,
) -> None:
    """MERGE nodes and direct edges (COVERS / BY / WORKS_AT / MENTIONS).

    Incremental projection passes ``reset_edges_for``: the report's previous MENTIONS and BY edges are deleted first,
    so re-extraction that drops a mention or changes the analyst list leaves no stale edges.
    """
    if reset_edges_for is not None:
        tx.run(_DELETE_MENTIONS, report_id=reset_edges_for)
        tx.run(_DELETE_BY, report_id=reset_edges_for)
    reports = _report_rows(facts)
    if reports:
        tx.run(_WRITE_REPORTS, rows=reports)
    analysts = _analyst_rows(facts)
    if analysts:
        tx.run(_WRITE_ANALYSTS, rows=analysts)
    themes = _theme_rows(facts)
    if themes:
        tx.run(_WRITE_THEMES, rows=themes)
    mentions = _mention_rows(facts)
    if mentions:
        tx.run(_WRITE_MENTIONS, rows=mentions)


def _write_aggregates(
    tx: ManagedTransaction,
    *,
    pairs: Sequence[dict[str, str]] | None,
    relates: list[dict[str, Any]],
    companies: Sequence[str] | None,
    in_themes: list[dict[str, Any]],
) -> None:
    if pairs is not None:
        if pairs:
            tx.run(_DELETE_RELATES, pairs=list(pairs))
    if relates:
        tx.run(_WRITE_RELATES, rows=relates)
    if companies is not None and companies:
        tx.run(_DELETE_IN_THEME, codes=list(companies))
    if in_themes:
        tx.run(_WRITE_IN_THEME, rows=in_themes)


def _read_old_mention_codes(tx: ManagedTransaction, report_id: str) -> list[str]:
    result = tx.run(_OLD_MENTION_CODES, report_id=report_id)
    return [str(record["code"]) for record in result]


# ------------------------------------------------------------------ status bookkeeping
def _mark_done(report_id: str) -> None:
    with session_scope() as session:
        session.execute(
            text("UPDATE reports SET graph_status = 'done', updated_at = :now WHERE report_id = :report_id"),
            {"now": utcnow(), "report_id": report_id},
        )


def _mark_failed(report_id: str) -> None:
    with session_scope() as session:
        session.execute(
            text(
                "UPDATE reports SET graph_status = 'failed', stage_attempts = stage_attempts + 1, "
                "updated_at = :now WHERE report_id = :report_id"
            ),
            {"now": utcnow(), "report_id": report_id},
        )


# ------------------------------------------------------------------ incremental projection
def project_report(report_id: str) -> bool:
    """Project one report into Neo4j. Returns False when the report is not ready / not extracted.

    Prerequisites (README review revision): status = extracted and changes_status = done; otherwise return without
    touching the graph. MENTIONS edges of this report are deleted first, then the aggregated RELATES edges of every
    company pair touched before or after the rewrite are recomputed from MySQL (deleted when the count is 0) and the
    IN_THEME edges of every company touched by the report are recomputed. On success graph_status = done; on failure
    graph_status = failed and stage_attempts + 1.
    """
    with session_scope() as session:
        rows = _query(session, _REPORT_SQL, {"report_id": report_id})
        if not rows:
            return False
        report = rows[0]
        if report["status"] != "extracted" or report["changes_status"] != "done":
            return False
        facts = _load_facts(session, [report_id])

    try:
        driver = graphdb.get_driver()
        with driver.session() as neo:
            old_codes = neo.execute_read(_read_old_mention_codes, report_id)

        stock_code = str(report["stock_code"])
        companies = sorted({stock_code, *old_codes, *(str(row["code"]) for row in facts["mentions"])})
        pairs = sorted(
            {(stock_code, code) for code in old_codes}
            | {(str(row["stock_code"]), str(row["code"])) for row in facts["mentions"]}
        )

        with session_scope() as session:
            relates = _relates_rows(session, pairs)
            in_themes = _in_theme_rows(session, companies)

        pair_params = [{"stock_code": a, "linked_code": b} for a, b in pairs]

        def _write(tx: ManagedTransaction) -> None:
            _write_facts(tx, facts, reset_edges_for=report_id)
            _write_aggregates(
                tx, pairs=pair_params, relates=relates, companies=companies, in_themes=in_themes
            )

        with driver.session() as neo:
            neo.execute_write(_write)
    except Exception:
        try:
            _mark_failed(report_id)
        except Exception:  # never mask the projection error with a bookkeeping error
            logger.exception("could not record graph projection failure for {}", report_id)
        raise

    _mark_done(report_id)
    return True


# ------------------------------------------------------------------ full rebuild
def _replay_report_ids() -> list[str]:
    with session_scope() as session:
        return [str(row) for row in session.execute(_REPLAY_IDS_SQL).scalars().all()]


def _mark_many_done(report_ids: Sequence[str]) -> None:
    if not report_ids:
        return
    with session_scope() as session:
        session.execute(_MARK_GRAPH_DONE_SQL, {"now": utcnow(), "ids": list(report_ids)})


def _clear_graph(session: Any) -> None:
    """Delete the whole graph in bounded batches so a large graph does not sit in one huge transaction."""
    while session.run(_CLEAR_GRAPH).single()["deleted"]:
        pass


def rebuild(job_id: int | None = None) -> dict[str, Any]:
    """Wipe the graph and replay every report that project_report would accept, then rebuild aggregates.

    The replay set is the same ``status = 'extracted' AND changes_status = 'done'`` predicate as
    :func:`project_report`, so a rebuild equals projecting those reports one by one. Writes happen in batches of
    ``BATCH_SIZE`` reports via UNWIND; aggregated RELATES / IN_THEME edges are computed once from MySQL. Every
    replayed report gets ``graph_status = 'done'``.
    """
    driver: Driver = graphdb.get_driver()
    with driver.session() as neo:
        _clear_graph(neo)
    graphdb.ensure_constraints()

    report_ids = _replay_report_ids()
    total = len(report_ids)
    for offset in range(0, total, BATCH_SIZE):
        batch = report_ids[offset : offset + BATCH_SIZE]
        with session_scope() as session:
            facts = _load_facts(session, batch)

        def _write_batch(
            tx: ManagedTransaction, batch_facts: dict[str, list[dict[str, Any]]] = facts
        ) -> None:
            _write_facts(tx, batch_facts)

        with driver.session() as neo:
            neo.execute_write(_write_batch)
        done = min(offset + BATCH_SIZE, total)
        if job_id is not None:
            jobs.set_progress(job_id, int(90 * done / total) if total else 90, f"projected {done}/{total}")
        jobs.check_cancelled(job_id)

    with session_scope() as session:
        relates = _relates_rows(session)
        in_themes = _in_theme_rows(session)

    def _aggregate(tx: ManagedTransaction) -> None:
        _write_aggregates(tx, pairs=None, relates=relates, companies=None, in_themes=in_themes)

    with driver.session() as neo:
        neo.execute_write(_aggregate)

    if job_id is not None:
        jobs.set_progress(job_id, 95, "aggregated")
    for offset in range(0, total, BATCH_SIZE):
        _mark_many_done(report_ids[offset : offset + BATCH_SIZE])
    return {"reports": total, "relates": len(relates), "in_themes": len(in_themes)}
