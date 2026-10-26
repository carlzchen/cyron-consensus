"""Read queries behind the graph HTTP operations (contracts/openapi.yaml x-module: graph, spec §4.11).

Neo4j is the derived projection: `Company` / `Theme` nodes, `RELATES` and `IN_THEME` edges. MySQL is read only for
facts that are not projected (``stocks.in_csi300`` used to decorate company nodes) and for the verified mentions
behind a `RELATES` edge (`/graph/evidence`).

Design notes:
- Company graphs are company-centred: the requested company is always kept, then the remaining nodes are ordered by
  evidence_count desc and truncated to 150 (contract: "at most 150 nodes (highest evidence first)").
- `hops` walks `RELATES` in both directions (a report may mention either company), while `/related` only follows the
  outgoing edge, matching "X 的供应商" = `(X)-[:RELATES {relation:'supplier'}]->(Y)` (spec §4.11).
- All Cypher is parameterised (constitution #15).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Literal

from neo4j import Session
from sqlalchemy import bindparam, text

from consensus.core import graphdb
from consensus.core.api_models import (
    Evidence,
    GraphEdge,
    GraphNode,
    RelatedCompany,
    Relation,
    StockCode,
    Subgraph,
    ThemeCompany,
    ThemeDetail,
    ThemeSummary,
)
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode

NODE_LIMIT = 150
EVIDENCE_LIMIT = 50

RelationName = Literal["customer", "supplier", "competitor", "peer", "partner"]

_CYPHER_NEIGHBOURS = """
MATCH (a:Company)-[r:RELATES]->(b:Company)
WHERE (a.code IN $codes OR b.code IN $codes)
  AND r.evidence_count >= $min_evidence
  AND ($relations IS NULL OR r.relation IN $relations)
RETURN a.code AS source, b.code AS target
"""

_CYPHER_INDUCED_RELATES = """
MATCH (a:Company)-[r:RELATES]->(b:Company)
WHERE a.code IN $codes AND b.code IN $codes
  AND r.evidence_count >= $min_evidence
  AND ($relations IS NULL OR r.relation IN $relations)
RETURN a.code AS source, b.code AS target, r.relation AS relation,
       r.evidence_count AS evidence_count, r.broker_count AS broker_count,
       r.first_seen AS first_seen, r.last_seen AS last_seen
"""

_CYPHER_COMPANIES = """
MATCH (c:Company)
WHERE c.code IN $codes
RETURN c.code AS code, c.name AS name
"""

_CYPHER_COMPANY_THEMES = """
MATCH (c:Company)-[r:IN_THEME]->(t:Theme)
WHERE c.code IN $codes
RETURN c.code AS company, t.code AS code, t.name AS name,
       r.evidence_count AS evidence_count, r.last_seen AS last_seen
"""

_CYPHER_RELATED = """
MATCH (c:Company {code: $code})-[r:RELATES]->(n:Company)
WHERE r.relation = $relation AND r.evidence_count >= $min_evidence
RETURN n.code AS code, n.name AS name, r.evidence_count AS evidence_count,
       r.broker_count AS broker_count, r.first_seen AS first_seen, r.last_seen AS last_seen
ORDER BY r.evidence_count DESC, n.code ASC
"""

_CYPHER_THEMES = """
MATCH (t:Theme)
OPTIONAL MATCH (c:Company)-[r:IN_THEME]->(t)
RETURN t.code AS code, t.name AS name, count(DISTINCT c) AS company_count,
       coalesce(sum(r.evidence_count), 0) AS evidence_count
ORDER BY evidence_count DESC, code ASC
"""

_CYPHER_THEME = """
MATCH (t:Theme {code: $code})
OPTIONAL MATCH (c:Company)-[r:IN_THEME]->(t)
RETURN t.name AS name,
       collect(CASE WHEN c IS NULL THEN null ELSE {code: c.code, name: c.name,
              evidence_count: r.evidence_count, last_seen: r.last_seen} END) AS companies
"""

_CYPHER_PATH = """
MATCH (a:Company {code: $from_code}), (b:Company {code: $to_code})
MATCH p = shortestPath((a)-[:RELATES*..3]-(b))
RETURN [n IN nodes(p) | n.code] AS codes,
       [r IN relationships(p) | {source: startNode(r).code, target: endNode(r).code,
        relation: r.relation, evidence_count: r.evidence_count, broker_count: r.broker_count,
        first_seen: r.first_seen, last_seen: r.last_seen}] AS edges
"""

_SQL_EVIDENCE = """
SELECT m.report_id, rp.report_date, b.name AS broker_name, m.relation, m.quote, m.page
FROM mentions m
JOIN reports rp ON rp.report_id = m.report_id
JOIN brokers b ON b.id = rp.broker_id
WHERE m.stock_code = :from_code AND m.linked_code = :to_code AND m.relation = :relation
  AND m.verified = 1
ORDER BY rp.report_date DESC, m.id DESC
LIMIT :limit
"""


def _graph_node_not_found(kind: str, code: str) -> AppError:
    return AppError(ErrorCode.GRAPH_NODE_NOT_FOUND, f"{kind} {code} is not in the graph", 404)


def _execute(session: Session, cypher: str, **params: Any) -> list[dict[str, Any]]:
    return [record.data() for record in session.run(cypher, **params)]


def _as_date(value: Any) -> date | None:
    """Neo4j temporal values (Date/DateTime), ISO strings and datetime.date are all accepted."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    to_native = getattr(value, "to_native", None)
    if callable(to_native):
        native = to_native()
        if isinstance(native, datetime):
            return native.date()
        if isinstance(native, date):
            return native
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    raise TypeError(f"unsupported date value: {type(value)!r}")


def _company_code(value: Any) -> str:
    return str(value)


def _company_node_id(code: str) -> str:
    return f"company:{code}"


def _theme_node_id(code: str) -> str:
    return f"theme:{code}"


def _csi300(codes: Sequence[str]) -> dict[str, bool]:
    if not codes:
        return {}
    stmt = text("SELECT code, in_csi300 FROM stocks WHERE code IN :codes").bindparams(
        bindparam("codes", expanding=True)
    )
    with session_scope() as s:
        rows = s.execute(stmt, {"codes": list(codes)}).all()
    return {str(row[0]): bool(row[1]) for row in rows}


def _stock_exists(code: str) -> bool:
    with session_scope() as s:
        return s.execute(text("SELECT 1 FROM stocks WHERE code = :code"), {"code": code}).first() is not None


def _company_nodes(rows: Sequence[dict[str, Any]], in_csi300: dict[str, bool]) -> dict[str, GraphNode]:
    nodes: dict[str, GraphNode] = {}
    for row in rows:
        code = _company_code(row["code"])
        nodes[_company_node_id(code)] = GraphNode(
            id=_company_node_id(code),
            label="Company",
            name=str(row["name"] or code),
            code=code,
            in_csi300=in_csi300.get(code),
        )
    return nodes


def _relates_edge(row: dict[str, Any]) -> GraphEdge:
    return GraphEdge(
        source=_company_node_id(_company_code(row["source"])),
        target=_company_node_id(_company_code(row["target"])),
        relation=row["relation"],
        evidence_count=int(row["evidence_count"] or 0),
        broker_count=int(row["broker_count"] or 0),
        first_seen=_as_date(row["first_seen"]),
        last_seen=_as_date(row["last_seen"]),
    )


def _theme_edges(rows: Sequence[dict[str, Any]]) -> list[GraphEdge]:
    edges: list[GraphEdge] = []
    for row in rows:
        edges.append(
            GraphEdge(
                source=_company_node_id(_company_code(row["company"])),
                target=_theme_node_id(str(row["code"])),
                relation="in_theme",
                evidence_count=int(row["evidence_count"] or 0),
                broker_count=0,
                first_seen=None,
                last_seen=_as_date(row["last_seen"]),
            )
        )
    return edges


def company_subgraph(
    stock_code: str,
    *,
    hops: int = 1,
    relations: Sequence[str] | None = None,
    min_evidence: int = 1,
    include_themes: bool = True,
) -> Subgraph:
    """Company-centred subgraph of `RELATES` neighbours up to `hops` (1 or 2) plus their `IN_THEME` themes."""
    relation_filter = sorted(set(relations)) if relations else None
    with graphdb.get_driver().session() as session:
        if not _execute(session, _CYPHER_COMPANIES, codes=[stock_code]):
            raise _graph_node_not_found("company", stock_code)

        codes = {stock_code}
        frontier = {stock_code}
        for _ in range(max(1, hops)):
            rows = _execute(
                session,
                _CYPHER_NEIGHBOURS,
                codes=sorted(frontier),
                min_evidence=min_evidence,
                relations=relation_filter,
            )
            reached = {_company_code(r["source"]) for r in rows} | {_company_code(r["target"]) for r in rows}
            frontier = reached - codes
            if not frontier:
                break
            codes |= frontier

        code_list = sorted(codes)
        relate_rows = _execute(
            session,
            _CYPHER_INDUCED_RELATES,
            codes=code_list,
            min_evidence=min_evidence,
            relations=relation_filter,
        )
        theme_rows = _execute(session, _CYPHER_COMPANY_THEMES, codes=code_list) if include_themes else []
        company_rows = _execute(session, _CYPHER_COMPANIES, codes=code_list)

    weights: dict[str, int] = {}
    for row in relate_rows:
        evidence = int(row["evidence_count"] or 0)
        for node_id in (
            _company_node_id(_company_code(row["source"])),
            _company_node_id(_company_code(row["target"])),
        ):
            weights[node_id] = weights.get(node_id, 0) + evidence

    theme_names: dict[str, str] = {}
    for row in theme_rows:
        theme_id = _theme_node_id(str(row["code"]))
        theme_names.setdefault(theme_id, str(row["name"] or row["code"]))
        weights[theme_id] = weights.get(theme_id, 0) + int(row["evidence_count"] or 0)

    nodes = _company_nodes(company_rows, _csi300(code_list))
    for theme_id, name in theme_names.items():
        nodes[theme_id] = GraphNode(
            id=theme_id, label="Theme", name=name, code=theme_id.removeprefix("theme:"), in_csi300=None
        )

    centre_id = _company_node_id(stock_code)
    ordered = sorted(nodes.values(), key=lambda n: (-weights.get(n.id, 0), n.id))
    # The requested company is the anchor of the subgraph; only the other nodes compete for the remaining budget.
    if centre_id in nodes:
        ordered = [nodes[centre_id]] + [n for n in ordered if n.id != centre_id]
    kept = ordered[:NODE_LIMIT]
    kept_ids = {n.id for n in kept}

    edges = [
        _relates_edge(row)
        for row in relate_rows
        if _company_node_id(_company_code(row["source"])) in kept_ids
        and _company_node_id(_company_code(row["target"])) in kept_ids
    ]
    edges.extend(e for e in _theme_edges(theme_rows) if e.source in kept_ids and e.target in kept_ids)
    edges.sort(key=lambda e: (e.relation, e.source, e.target))
    return Subgraph(nodes=kept, edges=edges)


def related_companies(
    stock_code: str, relation: RelationName, *, min_evidence: int = 1
) -> list[RelatedCompany]:
    """Outgoing `RELATES` neighbours of one company, strongest evidence first (`/graph/companies/{code}/related`).

    A company that exists in `stocks` but has no projected node (or no such edge) yields an empty list; an unknown
    stock code is a 404 like the other company-centred endpoints.
    """
    if not _stock_exists(stock_code):
        raise _graph_node_not_found("company", stock_code)
    with graphdb.get_driver().session() as session:
        rows = _execute(
            session, _CYPHER_RELATED, code=stock_code, relation=relation, min_evidence=min_evidence
        )

    result: list[RelatedCompany] = []
    for row in rows:
        last_seen = _as_date(row["last_seen"]) or _as_date(row["first_seen"])
        if last_seen is None:  # a projected edge always carries report dates; never emit an invalid payload
            continue
        code = _company_code(row["code"])
        result.append(
            RelatedCompany(
                code=StockCode(code),
                name=str(row["name"] or code),
                relation=Relation(relation),
                evidence_count=int(row["evidence_count"] or 0),
                broker_count=int(row["broker_count"] or 0),
                last_seen=last_seen,
            )
        )
    return result


def list_themes() -> list[ThemeSummary]:
    with graphdb.get_driver().session() as session:
        rows = _execute(session, _CYPHER_THEMES)
    return [
        ThemeSummary(
            code=str(row["code"]),
            name=str(row["name"] or row["code"]),
            company_count=int(row["company_count"] or 0),
            evidence_count=int(row["evidence_count"] or 0),
        )
        for row in rows
    ]


def theme_detail(theme_code: str) -> ThemeDetail:
    with graphdb.get_driver().session() as session:
        rows = _execute(session, _CYPHER_THEME, code=theme_code)
    if not rows:
        raise _graph_node_not_found("theme", theme_code)
    companies: list[ThemeCompany] = []
    for item in rows[0]["companies"] or []:
        last_seen = _as_date(item.get("last_seen"))
        if last_seen is None:
            continue
        companies.append(
            ThemeCompany(
                code=StockCode(_company_code(item["code"])),
                name=str(item["name"] or item["code"]),
                evidence_count=int(item["evidence_count"] or 0),
                last_seen=last_seen,
            )
        )
    companies.sort(key=lambda c: (-c.evidence_count, c.code))
    return ThemeDetail(code=theme_code, name=str(rows[0]["name"] or theme_code), companies=companies)


def shortest_path(from_code: str, to_code: str) -> Subgraph:
    """Shortest undirected `RELATES` path (≤ 3 hops); no path -> empty Subgraph, missing endpoint -> 404."""
    with graphdb.get_driver().session() as session:
        present = {
            _company_code(row["code"])
            for row in _execute(session, _CYPHER_COMPANIES, codes=sorted({from_code, to_code}))
        }
        for code in (from_code, to_code):
            if code not in present:
                raise _graph_node_not_found("company", code)
        rows = _execute(session, _CYPHER_PATH, from_code=from_code, to_code=to_code)
        if not rows:
            return Subgraph(nodes=[], edges=[])
        codes = [_company_code(code) for code in rows[0]["codes"]]
        edge_rows = list(rows[0]["edges"] or [])
        company_rows = _execute(session, _CYPHER_COMPANIES, codes=sorted(set(codes)))

    by_code = {_company_code(row["code"]): row for row in company_rows}
    csi = _csi300(sorted(set(codes)))
    nodes: list[GraphNode] = []
    for code in codes:
        row = by_code.get(code, {"code": code, "name": code})
        nodes.append(
            GraphNode(
                id=_company_node_id(code),
                label="Company",
                name=str(row["name"] or code),
                code=code,
                in_csi300=csi.get(code),
            )
        )
    return Subgraph(nodes=nodes, edges=[_relates_edge(row) for row in edge_rows])


def edge_evidence(from_code: str, to_code: str, relation: RelationName) -> list[Evidence]:
    """Verified mentions behind `(from)-[:RELATES {relation}]->(to)`, newest report first, max 50."""
    with session_scope() as s:
        rows = (
            s.execute(
                text(_SQL_EVIDENCE),
                {
                    "from_code": from_code,
                    "to_code": to_code,
                    "relation": relation,
                    "limit": EVIDENCE_LIMIT,
                },
            )
            .mappings()
            .all()
        )
    return [
        Evidence(
            report_id=str(row["report_id"]),
            report_date=row["report_date"],
            broker_name=str(row["broker_name"]),
            relation=row["relation"],
            quote=str(row["quote"]),
            page=int(row["page"]),
        )
        for row in rows
    ]
