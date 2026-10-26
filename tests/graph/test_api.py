"""Graph HTTP API tests (T13).

The graph is seeded directly with Cypher (MERGE Company/Theme nodes and RELATES/IN_THEME edges), so these tests do
not depend on T12's projection code. MySQL is seeded with `core.testing.factories` for stocks.in_csi300 and the
mentions behind `/graph/evidence`.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest

from consensus.core.testing import factories

pytestmark = pytest.mark.integration

API = "/api/v1/graph"


# ---------------------------------------------------------------- graph seeding helpers
def _companies(driver: Any, codes: dict[str, str]) -> None:
    with driver.session() as s:
        s.run(
            "UNWIND $rows AS row MERGE (c:Company {code: row.code}) SET c.name = row.name",
            rows=[{"code": code, "name": name} for code, name in codes.items()],
        )


def _relates(
    driver: Any,
    source: str,
    target: str,
    *,
    relation: str = "supplier",
    evidence: int = 1,
    brokers: int = 1,
    first_seen: str = "2026-09-01",
    last_seen: str = "2026-09-20",
) -> None:
    with driver.session() as s:
        s.run(
            """
            MATCH (a:Company {code: $source}), (b:Company {code: $target})
            MERGE (a)-[r:RELATES {relation: $relation}]->(b)
            SET r.evidence_count = $evidence, r.broker_count = $brokers,
                r.first_seen = date($first_seen), r.last_seen = date($last_seen)
            """,
            source=source,
            target=target,
            relation=relation,
            evidence=evidence,
            brokers=brokers,
            first_seen=first_seen,
            last_seen=last_seen,
        )


def _theme(driver: Any, code: str, name: str, companies: dict[str, tuple[int, str]]) -> None:
    with driver.session() as s:
        s.run("MERGE (t:Theme {code: $code}) SET t.name = $name", code=code, name=name)
        for company_code, (evidence, last_seen) in companies.items():
            s.run(
                """
                MATCH (c:Company {code: $company}), (t:Theme {code: $theme})
                MERGE (c)-[r:IN_THEME]->(t)
                SET r.evidence_count = $evidence, r.last_seen = date($last_seen)
                """,
                company=company_code,
                theme=code,
                evidence=evidence,
                last_seen=last_seen,
            )


@pytest.fixture
def headers(make_user: Any, auth_headers: Any) -> dict[str, str]:
    return auth_headers(make_user("analyst"))


# ---------------------------------------------------------------- AC1: company subgraph
def test_company_subgraph_one_hop(api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]) -> None:
    factories.stock("000333", "美的集团", in_csi300=True)
    factories.stock("300750", "宁德时代", in_csi300=True)
    factories.stock("002050", "三花智控", in_csi300=False)
    _companies(
        neo4j,
        {"000333": "美的集团", "300750": "宁德时代", "002050": "三花智控", "600519": "贵州茅台"},
    )
    _relates(neo4j, "000333", "300750", relation="supplier", evidence=3, brokers=2)
    _relates(neo4j, "002050", "000333", relation="customer", evidence=2)  # incoming: still a neighbour
    _relates(neo4j, "000333", "600519", relation="peer", evidence=4)
    _theme(neo4j, "ai_compute", "AI 算力", {"000333": (5, "2026-09-15")})
    _theme(neo4j, "robot", "机器人", {"000333": (2, "2026-09-12")})

    resp = api_client.get(f"{API}/companies/000333?hops=1", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["nodes"]) == 6
    assert len(body["edges"]) == 5

    ids = {n["id"] for n in body["nodes"]}
    assert ids == {
        "company:000333",
        "company:300750",
        "company:002050",
        "company:600519",
        "theme:ai_compute",
        "theme:robot",
    }
    assert body["nodes"][0]["id"] == "company:000333"  # the requested company is the anchor

    by_id = {n["id"]: n for n in body["nodes"]}
    assert by_id["company:000333"] == {
        "id": "company:000333",
        "label": "Company",
        "name": "美的集团",
        "code": "000333",
        "in_csi300": True,
    }
    assert by_id["company:300750"]["in_csi300"] is True
    assert by_id["company:002050"]["in_csi300"] is False  # in stocks, outside CSI 300
    assert by_id["company:600519"]["in_csi300"] is None  # graph-only company, no stocks row
    assert by_id["theme:ai_compute"] == {
        "id": "theme:ai_compute",
        "label": "Theme",
        "name": "AI 算力",
        "code": "ai_compute",
        "in_csi300": None,
    }

    edge_keys = {(e["source"], e["target"], e["relation"]) for e in body["edges"]}
    assert edge_keys == {
        ("company:000333", "company:300750", "supplier"),
        ("company:002050", "company:000333", "customer"),  # stored direction is preserved
        ("company:000333", "company:600519", "peer"),
        ("company:000333", "theme:ai_compute", "in_theme"),
        ("company:000333", "theme:robot", "in_theme"),
    }
    supplier = next(e for e in body["edges"] if e["relation"] == "supplier")
    assert supplier == {
        "source": "company:000333",
        "target": "company:300750",
        "relation": "supplier",
        "evidence_count": 3,
        "broker_count": 2,
        "first_seen": "2026-09-01",
        "last_seen": "2026-09-20",
    }
    theme_edge = next(e for e in body["edges"] if e["relation"] == "in_theme")
    assert theme_edge["broker_count"] == 0
    assert theme_edge["first_seen"] is None
    assert theme_edge["last_seen"] == "2026-09-15"

    without_themes = api_client.get(
        f"{API}/companies/000333?hops=1&include_themes=false", headers=headers
    ).json()
    assert len(without_themes["nodes"]) == 4
    assert len(without_themes["edges"]) == 3
    assert not any(n["id"].startswith("theme:") for n in without_themes["nodes"])


def test_company_subgraph_two_hops(api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]) -> None:
    _companies(neo4j, {"000001": "A", "000002": "B", "000003": "C"})
    _relates(neo4j, "000001", "000002", relation="supplier")
    _relates(neo4j, "000002", "000003", relation="customer")

    one = api_client.get(f"{API}/companies/000001?hops=1&include_themes=false", headers=headers).json()
    assert {n["id"] for n in one["nodes"]} == {"company:000001", "company:000002"}
    assert len(one["edges"]) == 1

    two = api_client.get(f"{API}/companies/000001?hops=2&include_themes=false", headers=headers).json()
    assert {n["id"] for n in two["nodes"]} == {"company:000001", "company:000002", "company:000003"}
    assert len(two["edges"]) == 2


# ---------------------------------------------------------------- AC2: filters
def test_subgraph_filters_relations_and_min_evidence(
    api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]
) -> None:
    _companies(
        neo4j,
        {
            "000333": "美的集团",
            "300001": "弱供应商",
            "300002": "中供应商",
            "300003": "强供应商",
            "300004": "客户",
        },
    )
    _relates(neo4j, "000333", "300001", relation="supplier", evidence=1)
    _relates(neo4j, "000333", "300002", relation="supplier", evidence=2)
    _relates(neo4j, "000333", "300003", relation="supplier", evidence=3)
    _relates(neo4j, "000333", "300004", relation="customer", evidence=9)

    body = api_client.get(
        f"{API}/companies/000333?hops=1&relations=supplier&min_evidence=2&include_themes=false",
        headers=headers,
    ).json()
    assert {n["id"] for n in body["nodes"]} == {
        "company:000333",
        "company:300002",
        "company:300003",
    }
    assert len(body["edges"]) == 2
    assert {e["relation"] for e in body["edges"]} == {"supplier"}
    assert {e["evidence_count"] for e in body["edges"]} == {2, 3}

    # style: form, explode: false -> comma separated list of relations
    both = api_client.get(
        f"{API}/companies/000333?relations=supplier,customer&min_evidence=2&include_themes=false",
        headers=headers,
    ).json()
    assert {n["id"] for n in both["nodes"]} == {
        "company:000333",
        "company:300002",
        "company:300003",
        "company:300004",
    }
    assert {e["relation"] for e in both["edges"]} == {"supplier", "customer"}


def test_invalid_query_parameters(api_client: Any, mysql: str, headers: dict[str, str]) -> None:
    assert api_client.get(f"{API}/companies/000333?hops=3", headers=headers).status_code == 422
    assert api_client.get(f"{API}/companies/000333?min_evidence=0", headers=headers).status_code == 422
    bad = api_client.get(f"{API}/companies/000333?relations=friend", headers=headers)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"
    assert api_client.get(f"{API}/path?from=abc&to=000333", headers=headers).status_code == 422


# ---------------------------------------------------------------- AC3: path
def test_shortest_path_chain_and_no_path(
    api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]
) -> None:
    _companies(
        neo4j,
        {
            "000001": "平安银行",
            "000002": "万科A",
            "000003": "国农科技",
            "000005": "世纪星源",
            "000006": "深振业A",
            "000007": "独立公司",
        },
    )
    _relates(neo4j, "000001", "000002", relation="supplier", evidence=1)
    _relates(neo4j, "000002", "000003", relation="customer", evidence=2, brokers=2)
    _relates(neo4j, "000003", "000005", relation="peer", evidence=1)
    _relates(neo4j, "000005", "000006", relation="partner", evidence=1)

    resp = api_client.get(f"{API}/path?from=000001&to=000003", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert [n["id"] for n in body["nodes"]] == [
        "company:000001",
        "company:000002",
        "company:000003",
    ]
    assert len(body["edges"]) == 2
    assert [(e["source"], e["target"]) for e in body["edges"]] == [
        ("company:000001", "company:000002"),
        ("company:000002", "company:000003"),
    ]
    middle = body["edges"][1]
    assert middle["relation"] == "customer"
    assert middle["evidence_count"] == 2
    assert middle["broker_count"] == 2

    # both nodes exist but are not connected
    disconnected = api_client.get(f"{API}/path?from=000001&to=000007", headers=headers)
    assert disconnected.status_code == 200
    assert disconnected.json() == {"nodes": [], "edges": []}

    # 4 hops apart -> beyond the contract's *..3 limit
    too_far = api_client.get(f"{API}/path?from=000001&to=000006", headers=headers)
    assert too_far.status_code == 200
    assert too_far.json() == {"nodes": [], "edges": []}


# ---------------------------------------------------------------- AC4: evidence
def test_evidence_newest_first_capped_at_50(api_client: Any, mysql: str, headers: dict[str, str]) -> None:
    factories.stock("000333", "美的集团")
    factories.stock("300750", "宁德时代")
    broker_id = factories.broker("国信证券")
    base = date(2026, 1, 1)
    for i in range(55):
        report_id = factories.report(
            "000333",
            broker_id,
            report_id=f"AP{i:018d}",
            report_date=base + timedelta(days=i),
            status="extracted",
        )
        factories.mention(
            report_id, "宁德时代", "300750", relation="supplier", quote=f"供应商{i}", page=i + 1
        )

    unverified = factories.report(
        "000333", broker_id, report_id=f"AP{99:018d}", report_date=date(2026, 6, 1), status="extracted"
    )
    factories.mention(unverified, "宁德时代", "300750", relation="supplier", quote="未核实", verified=False)
    customer = factories.report(
        "000333", broker_id, report_id=f"AP{98:018d}", report_date=date(2026, 5, 1), status="extracted"
    )
    factories.mention(customer, "宁德时代", "300750", relation="customer", quote="下游客户")
    unlinked = factories.report(
        "000333", broker_id, report_id=f"AP{97:018d}", report_date=date(2026, 4, 1), status="extracted"
    )
    factories.mention(unlinked, "某公司", None, relation="supplier", quote="未链接")

    resp = api_client.get(f"{API}/evidence?from=000333&to=300750&relation=supplier", headers=headers)
    assert resp.status_code == 200
    rows = resp.json()
    assert len(rows) == 50
    dates = [row["report_date"] for row in rows]
    assert dates == sorted(dates, reverse=True)
    assert dates[0] == "2026-02-24"  # newest of the 55 verified mentions
    assert dates[-1] == "2026-01-06"  # the 5 oldest are dropped
    assert rows[0]["quote"] == "供应商54"
    assert rows[0]["page"] == 55
    assert all(row["broker_name"] == "国信证券" for row in rows)
    assert all(row["relation"] == "supplier" for row in rows)
    quotes = {row["quote"] for row in rows}
    assert "未核实" not in quotes
    assert "下游客户" not in quotes
    assert "未链接" not in quotes

    other = api_client.get(f"{API}/evidence?from=000333&to=300750&relation=customer", headers=headers)
    assert [row["quote"] for row in other.json()] == ["下游客户"]


# ---------------------------------------------------------------- related companies
def test_related_companies_sorted_by_evidence(
    api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]
) -> None:
    factories.stock("000333", "美的集团")
    factories.stock("300750", "宁德时代")
    factories.stock("002050", "三花智控")
    _companies(
        neo4j, {"000333": "美的集团", "300750": "宁德时代", "002050": "三花智控", "000004": "上游公司"}
    )
    _relates(neo4j, "000333", "300750", relation="supplier", evidence=5, brokers=2, last_seen="2026-09-20")
    _relates(neo4j, "000333", "002050", relation="supplier", evidence=2)
    _relates(neo4j, "000333", "000004", relation="customer", evidence=9)
    _relates(neo4j, "000004", "000333", relation="supplier", evidence=9)  # incoming: not "000333's supplier"

    resp = api_client.get(f"{API}/companies/000333/related?relation=supplier", headers=headers)
    assert resp.status_code == 200
    rows = resp.json()
    assert [row["code"] for row in rows] == ["300750", "002050"]
    assert rows[0] == {
        "code": "300750",
        "name": "宁德时代",
        "relation": "supplier",
        "evidence_count": 5,
        "broker_count": 2,
        "last_seen": "2026-09-20",
    }
    stronger = api_client.get(
        f"{API}/companies/000333/related?relation=supplier&min_evidence=3", headers=headers
    ).json()
    assert [row["code"] for row in stronger] == ["300750"]


def test_related_company_missing_from_graph_returns_empty(
    api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]
) -> None:
    factories.stock("000333", "美的集团")
    resp = api_client.get(f"{API}/companies/000333/related?relation=supplier", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == []


# ---------------------------------------------------------------- themes
def test_list_themes_and_theme_detail(
    api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]
) -> None:
    _companies(neo4j, {"000333": "美的集团", "300750": "宁德时代"})
    _theme(neo4j, "ai_compute", "AI 算力", {"000333": (5, "2026-09-15"), "300750": (3, "2026-09-10")})
    _theme(neo4j, "robot", "机器人", {"000333": (1, "2026-08-01")})

    resp = api_client.get(f"{API}/themes", headers=headers)
    assert resp.status_code == 200
    themes = {t["code"]: t for t in resp.json()}
    assert themes["ai_compute"] == {
        "code": "ai_compute",
        "name": "AI 算力",
        "company_count": 2,
        "evidence_count": 8,
    }
    assert themes["robot"] == {"code": "robot", "name": "机器人", "company_count": 1, "evidence_count": 1}

    detail = api_client.get(f"{API}/themes/ai_compute", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["code"] == "ai_compute"
    assert body["name"] == "AI 算力"
    assert [c["code"] for c in body["companies"]] == ["000333", "300750"]
    assert body["companies"][0] == {
        "code": "000333",
        "name": "美的集团",
        "evidence_count": 5,
        "last_seen": "2026-09-15",
    }


# ---------------------------------------------------------------- edge cases: truncation / 404 / auth
def test_subgraph_truncates_to_150_nodes_by_evidence(
    api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]
) -> None:
    codes = {"000333": "美的集团"}
    codes.update({f"{i:06d}": f"公司{i}" for i in range(1, 161)})
    _companies(neo4j, codes)
    rows = [{"code": f"{i:06d}", "evidence": i} for i in range(1, 161)]
    with neo4j.session() as s:
        s.run(
            """
            UNWIND $rows AS row
            MATCH (a:Company {code: $centre}), (b:Company {code: row.code})
            MERGE (a)-[r:RELATES {relation: 'supplier'}]->(b)
            SET r.evidence_count = row.evidence, r.broker_count = 1,
                r.first_seen = date('2026-09-01'), r.last_seen = date('2026-09-01')
            """,
            rows=rows,
            centre="000333",
        )

    body = api_client.get(f"{API}/companies/000333?hops=1&include_themes=false", headers=headers).json()
    assert len(body["nodes"]) == 150
    ids = {n["id"] for n in body["nodes"]}
    assert "company:000333" in ids
    assert "company:000160" in ids  # strongest evidence kept
    assert "company:000012" in ids  # last one inside the 150 node budget
    assert "company:000011" not in ids  # weakest evidence truncated
    assert len(body["edges"]) == 149


def test_graph_node_not_found(api_client: Any, neo4j: Any, mysql: str, headers: dict[str, str]) -> None:
    missing = api_client.get(f"{API}/companies/000333", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "GRAPH_NODE_NOT_FOUND"

    _companies(neo4j, {"000001": "A"})
    path = api_client.get(f"{API}/path?from=000001&to=000333", headers=headers)
    assert path.status_code == 404
    assert path.json()["error"]["code"] == "GRAPH_NODE_NOT_FOUND"

    theme = api_client.get(f"{API}/themes/no_such_theme", headers=headers)
    assert theme.status_code == 404
    assert theme.json()["error"]["code"] == "GRAPH_NODE_NOT_FOUND"

    related = api_client.get(f"{API}/companies/999999/related?relation=supplier", headers=headers)
    assert related.status_code == 404
    assert related.json()["error"]["code"] == "GRAPH_NODE_NOT_FOUND"


def test_requires_authentication(api_client: Any, mysql: str) -> None:
    assert api_client.get(f"{API}/companies/000333").status_code == 401
    assert api_client.get(f"{API}/themes").status_code == 401
    assert api_client.get(f"{API}/path?from=000333&to=300750").status_code == 401
