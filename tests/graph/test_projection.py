"""T12: Neo4j graph projection (MySQL is the source of truth; README graph §任务 + 评审修订)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from sqlalchemy import text

from consensus.core import jobs
from consensus.core.db import session_scope
from consensus.core.testing import factories
from consensus.graph import projection
from consensus.graph import tasks as graph_tasks

pytestmark = pytest.mark.integration


# ------------------------------------------------------------------ helpers
def _project(report_id: str) -> bool:
    """Run the registered Celery task body (no broker needed)."""
    return bool(graph_tasks.project_report.run(report_id))


def _report_row(report_id: str) -> dict[str, Any]:
    with session_scope() as session:
        return dict(
            session.execute(
                text("SELECT graph_status, stage_attempts FROM reports WHERE report_id = :r"),
                {"r": report_id},
            )
            .mappings()
            .one()
        )


def _theme(report_id: str, code: str = "ai_compute") -> None:
    with session_scope() as session:
        session.execute(
            text("INSERT INTO report_themes (report_id, theme_code) VALUES (:r, :c)"),
            {"r": report_id, "c": code},
        )


def _analyst_on_report(report_id: str, analyst_id: int, position: int = 0) -> None:
    with session_scope() as session:
        session.execute(
            text("INSERT INTO report_analysts (report_id, analyst_id, position) VALUES (:r, :a, :p)"),
            {"r": report_id, "a": analyst_id, "p": position},
        )


def _count(driver: Any, cypher: str, **params: Any) -> int:
    with driver.session() as session:
        return int(session.run(cypher, **params).single()[0])


def _relates(
    driver: Any, source: str = "000333", target: str = "300750", relation: str = "supplier"
) -> dict[str, Any] | None:
    with driver.session() as session:
        record = session.run(
            "MATCH (a:Company {code: $source})-[rel:RELATES {relation: $relation}]->"
            "(b:Company {code: $target}) "
            "RETURN rel.evidence_count AS evidence_count, rel.broker_count AS broker_count, "
            "rel.first_seen AS first_seen, rel.last_seen AS last_seen",
            source=source,
            target=target,
            relation=relation,
        ).single()
    return dict(record) if record else None


def _in_theme(driver: Any, company: str = "000333", theme: str = "ai_compute") -> dict[str, Any] | None:
    with driver.session() as session:
        record = session.run(
            "MATCH (c:Company {code: $company})-[rel:IN_THEME]->(t:Theme {code: $theme}) "
            "RETURN rel.evidence_count AS evidence_count, rel.last_seen AS last_seen, t.name AS name",
            company=company,
            theme=theme,
        ).single()
    return dict(record) if record else None


def _snapshot(driver: Any) -> tuple[list[str], list[str]]:
    with driver.session() as session:
        nodes = session.run("MATCH (n) RETURN labels(n) AS labels, properties(n) AS props").data()
        edges = session.run(
            "MATCH (a)-[r]->(b) RETURN labels(a) AS al, properties(a) AS ap, type(r) AS type, "
            "properties(r) AS rp, labels(b) AS bl, properties(b) AS bp"
        ).data()
    return sorted(repr(n) for n in nodes), sorted(repr(e) for e in edges)


def _clear_graph(driver: Any) -> None:
    with driver.session() as session:
        session.run("MATCH (n) DETACH DELETE n").consume()


def _seed_supplier_reports(*, stock: str = "000333", supplier: str = "300750") -> tuple[str, str, int, int]:
    factories.stock(stock, "美的集团")
    factories.stock(supplier, "宁德时代")
    b1 = factories.broker("国信证券")
    b2 = factories.broker("中信证券")
    r1 = factories.report(
        stock,
        b1,
        report_date=date(2026, 9, 1),
        status="extracted",
        changes_status="done",
    )
    r2 = factories.report(
        stock,
        b2,
        report_date=date(2026, 9, 20),
        status="extracted",
        changes_status="done",
    )
    factories.mention(r1, "宁德时代", supplier, relation="supplier")
    factories.mention(r2, "宁德时代", supplier, relation="supplier")
    return r1, r2, b1, b2


# ------------------------------------------------------------------ AC1
def test_ac1_relates_aggregates_two_brokers(mysql: str, neo4j: Any) -> None:
    r1, r2, *_ = _seed_supplier_reports()

    assert _project(r1) is True
    assert _project(r2) is True

    rel = _relates(neo4j)
    assert rel is not None
    assert rel["evidence_count"] == 2
    assert rel["broker_count"] == 2
    assert rel["first_seen"] == "2026-09-01"
    assert rel["last_seen"] == "2026-09-20"

    # direct projection edges / nodes exist as well
    assert _count(neo4j, "MATCH (r:Report) RETURN count(r)") == 2
    assert (
        _count(
            neo4j,
            "MATCH (:Report {report_id: $r})-[:COVERS]->(:Company {code: '000333'}) RETURN count(*)",
            r=r1,
        )
        == 1
    )
    assert _count(neo4j, "MATCH (:Report)-[m:MENTIONS]->(:Company {code: '300750'}) RETURN count(m)") == 2
    assert _count(neo4j, "MATCH (b:Broker) RETURN count(b)") == 2
    assert _report_row(r1)["graph_status"] == "done"


# ------------------------------------------------------------------ AC2
def test_ac2_projection_is_idempotent(mysql: str, neo4j: Any) -> None:
    factories.stock("000333", "美的集团")
    factories.stock("300750", "宁德时代")
    broker_id = factories.broker("国信证券")
    r1 = factories.report(
        "000333", broker_id, report_date=date(2026, 9, 1), status="extracted", changes_status="done"
    )
    factories.mention(r1, "宁德时代", "300750", relation="supplier")
    _theme(r1)

    assert _project(r1) is True
    first = _snapshot(neo4j)
    assert _relates(neo4j)["evidence_count"] == 1
    assert _in_theme(neo4j)["evidence_count"] == 1

    assert _project(r1) is True
    assert _snapshot(neo4j) == first
    assert _relates(neo4j)["evidence_count"] == 1
    assert _count(neo4j, "MATCH ()-[m:MENTIONS]->() RETURN count(m)") == 1
    assert _report_row(r1)["graph_status"] == "done"


# ------------------------------------------------------------------ AC3
def test_ac3_rebuild_matches_incremental_projection(
    mysql: str, neo4j: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # job progress only goes to Redis pub/sub, which is irrelevant here; keep the test on MySQL + Neo4j
    monkeypatch.setattr(jobs.progress, "report", lambda *args, **kwargs: None)

    r1, r2, *_ = _seed_supplier_reports()
    factories.stock("300059", "东方财富")
    factories.mention(r1, "东方财富", "300059", relation="peer")
    factories.mention(r2, "东方财富", "300059", relation="competitor")
    _theme(r1)
    _theme(r2, "home_appliance")

    # existing graph: project one by one
    assert projection.project_report(r1) is True
    assert projection.project_report(r2) is True
    before = _snapshot(neo4j)

    # stale stage markers must be repaired by the rebuild itself
    with session_scope() as session:
        session.execute(
            text("UPDATE reports SET graph_status = 'pending' WHERE report_id IN (:a, :b)"),
            {"a": r1, "b": r2},
        )

    job_id = jobs.create("graph_rebuild", {})
    result = graph_tasks.rebuild.run(job_id)

    assert result == {"reports": 2, "relates": 3, "in_themes": 2}
    job = jobs.get(job_id)
    assert job is not None
    assert job["status"] == "succeeded"
    assert job["progress"] == 100
    assert _snapshot(neo4j) == before
    assert _report_row(r1)["graph_status"] == "done"
    assert _report_row(r2)["graph_status"] == "done"

    # and the rebuilt aggregate edges are correct
    assert _relates(neo4j)["evidence_count"] == 2
    assert _relates(neo4j, target="300059", relation="peer")["evidence_count"] == 1
    assert _relates(neo4j, target="300059", relation="competitor")["evidence_count"] == 1


def test_rebuild_clears_stale_nodes_and_edges_before_reprojecting(
    mysql: str, neo4j: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1 (T30): a rebuild starts from an empty graph, so data no report explains must disappear."""
    monkeypatch.setattr(jobs.progress, "report", lambda *args, **kwargs: None)

    r1, r2, *_ = _seed_supplier_reports()
    factories.stock("300059", "东方财富")
    factories.mention(r1, "东方财富", "300059", relation="peer")
    _theme(r1)

    # graph built the incremental way: this is what a correct rebuild must reproduce
    assert projection.project_report(r1) is True
    assert projection.project_report(r2) is True
    expected = _snapshot(neo4j)

    with neo4j.session() as session:
        # a Company node that exists in no report
        session.run(
            "MERGE (c:Company {code: $code}) SET c.name = $name",
            code="999999",
            name="陈旧公司",
        ).consume()
        # a RELATES edge between two real companies that MySQL does not yield (the report only says supplier)
        session.run(
            "MATCH (a:Company {code: '000333'}), (b:Company {code: '300750'}) "
            "CREATE (a)-[rel:RELATES {relation: 'competitor'}]->(b) "
            "SET rel.evidence_count = 5, rel.broker_count = 5, "
            "rel.first_seen = '2026-01-01', rel.last_seen = '2026-01-01'"
        ).consume()
        # an edge hanging off the stale node
        session.run(
            "MATCH (stale:Company {code: '999999'}), (c:Company {code: '300750'}) "
            "CREATE (stale)-[rel:RELATES {relation: 'supplier'}]->(c) "
            "SET rel.evidence_count = 1, rel.broker_count = 1"
        ).consume()

    assert _count(neo4j, "MATCH (c:Company {code: '999999'}) RETURN count(c)") == 1
    assert _relates(neo4j, relation="competitor") is not None

    job_id = jobs.create("graph_rebuild", {})
    result = graph_tasks.rebuild.run(job_id)

    assert result == {"reports": 2, "relates": 2, "in_themes": 1}
    assert _count(neo4j, "MATCH (c:Company {code: '999999'}) RETURN count(c)") == 0
    assert _count(neo4j, "MATCH (n) WHERE n.name = '陈旧公司' RETURN count(n)") == 0
    assert _relates(neo4j, relation="competitor") is None
    assert _count(neo4j, "MATCH ()-[r:RELATES]->() RETURN count(r)") == 2
    # identical to projecting each report one by one, with nothing left over
    assert _snapshot(neo4j) == expected


# ------------------------------------------------------------------ rebuild selection
def test_rebuild_only_projects_reports_with_done_changes(
    mysql: str, neo4j: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs.progress, "report", lambda *args, **kwargs: None)
    factories.stock("000333", "美的集团")
    factories.stock("300750", "宁德时代")
    broker_id = factories.broker("国信证券")
    done_id = factories.report(
        "000333",
        broker_id,
        report_date=date(2026, 9, 1),
        status="extracted",
        changes_status="done",
        graph_status="failed",
    )
    pending_id = factories.report(
        "000333",
        broker_id,
        report_date=date(2026, 9, 2),
        status="extracted",
        changes_status="pending",
    )
    factories.mention(done_id, "宁德时代", "300750", relation="supplier")

    job_id = jobs.create("graph_rebuild", {})
    result = graph_tasks.rebuild.run(job_id)

    assert result == {"reports": 1, "relates": 1, "in_themes": 0}
    assert _count(neo4j, "MATCH (r:Report {report_id: $r}) RETURN count(r)", r=done_id) == 1
    assert _count(neo4j, "MATCH (r:Report {report_id: $r}) RETURN count(r)", r=pending_id) == 0
    assert _report_row(done_id)["graph_status"] == "done"
    assert _report_row(pending_id)["graph_status"] == "pending"


# ------------------------------------------------------------------ AC4
def test_ac4_analyst_keyed_by_em_author_id_across_sac_backfill(mysql: str, neo4j: Any) -> None:
    factories.stock("000333", "美的集团")
    broker_id = factories.broker("国信证券")
    analyst_id = factories.analyst(broker_id, name="陈伟奇", em_author_id="11000254035")
    r1 = factories.report(
        "000333", broker_id, report_date=date(2026, 9, 1), status="extracted", changes_status="done"
    )
    r2 = factories.report(
        "000333", broker_id, report_date=date(2026, 9, 2), status="extracted", changes_status="done"
    )
    _analyst_on_report(r1, analyst_id)
    _analyst_on_report(r2, analyst_id)

    assert _project(r1) is True
    analysts = _analyst_nodes(neo4j)
    assert len(analysts) == 1
    assert analysts[0]["em_author_id"] == "11000254035"
    assert analysts[0]["sac_no"] == "em:11000254035"

    # PDF extraction backfills the SAC number later
    with session_scope() as session:
        session.execute(
            text("UPDATE analysts SET sac_no = 'S1234567890123' WHERE id = :id"), {"id": analyst_id}
        )

    assert _project(r2) is True
    analysts = _analyst_nodes(neo4j)
    assert len(analysts) == 1
    assert analysts[0]["em_author_id"] == "11000254035"
    assert analysts[0]["sac_no"] == "S1234567890123"
    assert _count(neo4j, "MATCH (:Analyst)-[:WORKS_AT]->(b:Broker {name: '国信证券'}) RETURN count(*)") == 1
    assert _count(neo4j, "MATCH (:Report)-[:BY]->(:Analyst) RETURN count(*)") == 2


def _analyst_nodes(driver: Any) -> list[dict[str, Any]]:
    with driver.session() as session:
        return session.run(
            "MATCH (a:Analyst) RETURN a.em_author_id AS em_author_id, a.sac_no AS sac_no, a.name AS name"
        ).data()


def test_reprojection_replaces_analyst_edges(mysql: str, neo4j: Any) -> None:
    factories.stock("000333", "美的集团")
    b1 = factories.broker("国信证券")
    b2 = factories.broker("中信证券")
    a1 = factories.analyst(b1, name="甲", em_author_id="11000000001")
    a2 = factories.analyst(b2, name="乙", em_author_id="11000000002")
    report_id = factories.report(
        "000333", b1, report_date=date(2026, 9, 1), status="extracted", changes_status="done"
    )
    _analyst_on_report(report_id, a1)

    assert _project(report_id) is True
    assert (
        _count(
            neo4j,
            "MATCH (:Report {report_id: $r})-[:BY]->(:Analyst {em_author_id: $em}) RETURN count(*)",
            r=report_id,
            em="11000000001",
        )
        == 1
    )

    # re-extraction discovers a different analyst list: the old BY edge must not survive
    with session_scope() as session:
        session.execute(text("DELETE FROM report_analysts WHERE report_id = :r"), {"r": report_id})
    _analyst_on_report(report_id, a2)

    assert _project(report_id) is True
    assert (
        _count(
            neo4j,
            "MATCH (:Report {report_id: $r})-[:BY]->(:Analyst {em_author_id: $em}) RETURN count(*)",
            r=report_id,
            em="11000000001",
        )
        == 0
    )
    assert (
        _count(
            neo4j,
            "MATCH (:Report {report_id: $r})-[:BY]->(:Analyst {em_author_id: $em}) RETURN count(*)",
            r=report_id,
            em="11000000002",
        )
        == 1
    )
    assert _count(neo4j, "MATCH (:Report {report_id: $r})-[:BY]->() RETURN count(*)", r=report_id) == 1


# ------------------------------------------------------------------ AC5
def test_ac5_removed_mention_shrinks_then_deletes_relates(mysql: str, neo4j: Any) -> None:
    r1, r2, *_ = _seed_supplier_reports()

    def mention_id(report_id: str) -> int:
        with session_scope() as session:
            return int(
                session.execute(
                    text("SELECT id FROM mentions WHERE report_id = :r"), {"r": report_id}
                ).scalar_one()
            )

    m1 = mention_id(r1)
    m2 = mention_id(r2)

    assert _project(r1) is True
    assert _project(r2) is True
    assert _relates(neo4j)["evidence_count"] == 2

    # re-extraction of r1 drops its mention
    with session_scope() as session:
        session.execute(text("DELETE FROM mentions WHERE id = :id"), {"id": m1})

    assert _project(r1) is True
    rel = _relates(neo4j)
    assert rel is not None
    assert rel["evidence_count"] == 1
    assert rel["broker_count"] == 1
    assert _report_row(r1)["graph_status"] == "done"

    with session_scope() as session:
        session.execute(text("DELETE FROM mentions WHERE id = :id"), {"id": m2})

    assert _project(r2) is True
    assert _relates(neo4j) is None
    assert _count(neo4j, "MATCH (:Company {code: '000333'})-[:RELATES]->() RETURN count(*)") == 0
    assert _report_row(r2)["graph_status"] == "done"


# ------------------------------------------------------------------ themes
def test_in_theme_aggregates_and_removes_stale_edges(mysql: str, neo4j: Any) -> None:
    r1, r2, *_ = _seed_supplier_reports()
    _theme(r1, "ai_compute")
    _theme(r2, "ai_compute")

    assert _project(r1) is True
    assert _project(r2) is True

    edge = _in_theme(neo4j)
    assert edge is not None
    assert edge["evidence_count"] == 2
    assert edge["last_seen"] == "2026-09-20"
    assert edge["name"] == "AI算力"

    with session_scope() as session:
        session.execute(
            text("DELETE FROM report_themes WHERE report_id = :r AND theme_code = 'ai_compute'"), {"r": r2}
        )

    assert _project(r2) is True
    edge = _in_theme(neo4j)
    assert edge is not None
    assert edge["evidence_count"] == 1
    assert edge["last_seen"] == "2026-09-01"


# ------------------------------------------------------------------ failure bookkeeping
def test_failure_marks_graph_failed_and_bumps_attempts(mysql: str, monkeypatch: pytest.MonkeyPatch) -> None:
    factories.stock("000333", "美的集团")
    broker_id = factories.broker("国信证券")
    report_id = factories.report(
        "000333", broker_id, report_date=date(2026, 9, 1), status="extracted", changes_status="done"
    )

    def _boom() -> None:
        raise RuntimeError("neo4j down")

    monkeypatch.setattr(projection.graphdb, "get_driver", _boom)

    with pytest.raises(RuntimeError):
        _project(report_id)

    row = _report_row(report_id)
    assert row["graph_status"] == "failed"
    assert row["stage_attempts"] == 1


# ------------------------------------------------------------------ edge cases
def test_unverified_and_unlinked_mentions_create_no_edges(mysql: str, neo4j: Any) -> None:
    factories.stock("000333", "美的集团")
    factories.stock("300750", "宁德时代")
    broker_id = factories.broker("国信证券")
    report_id = factories.report(
        "000333",
        broker_id,
        report_date=date(2026, 9, 1),
        status="extracted",
        changes_status="done",
    )
    factories.mention(report_id, "宁德时代", "300750", relation="supplier", verified=False)
    factories.mention(report_id, "未链接公司", None, relation="customer", verified=True)

    assert _project(report_id) is True
    assert _count(neo4j, "MATCH (:Report)-[m:MENTIONS]->() RETURN count(m)") == 0
    assert _count(neo4j, "MATCH ()-[r:RELATES]->() RETURN count(r)") == 0
    assert _count(neo4j, "MATCH (c:Company {code: '300750'}) RETURN count(c)") == 0
    assert _count(neo4j, "MATCH (r:Report {report_id: $r}) RETURN count(r)", r=report_id) == 1
    assert _report_row(report_id)["graph_status"] == "done"


def test_report_not_extracted_returns_without_projecting(mysql: str, neo4j: Any) -> None:
    factories.stock("000333", "美的集团")
    factories.stock("300750", "宁德时代")
    broker_id = factories.broker("国信证券")
    report_id = factories.report(
        "000333",
        broker_id,
        report_date=date(2026, 9, 1),
        status="meta_only",
        changes_status="done",
    )
    factories.mention(report_id, "宁德时代", "300750")

    assert _project(report_id) is False
    assert _count(neo4j, "MATCH (n) RETURN count(n)") == 0
    row = _report_row(report_id)
    assert row["graph_status"] == "pending"
    assert row["stage_attempts"] == 0


def test_report_without_done_changes_returns_without_projecting(mysql: str, neo4j: Any) -> None:
    factories.stock("000333", "美的集团")
    factories.stock("300750", "宁德时代")
    broker_id = factories.broker("国信证券")
    report_id = factories.report(
        "000333",
        broker_id,
        report_date=date(2026, 9, 1),
        status="extracted",
        changes_status="pending",
    )
    factories.mention(report_id, "宁德时代", "300750")

    assert _project(report_id) is False
    assert _count(neo4j, "MATCH (n) RETURN count(n)") == 0
    assert _report_row(report_id)["graph_status"] == "pending"
