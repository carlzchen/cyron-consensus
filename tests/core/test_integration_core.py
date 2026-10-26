"""Integration tests for core clients (Docker)."""

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.integration


def test_migrations_seed_and_rollback(mysql_url):
    from consensus.core.db import session_scope
    from consensus.core.db.migrate import apply_all

    assert apply_all(mysql_url) == []  # already applied by the fixture
    with session_scope() as s:
        assert s.execute(text("SELECT COUNT(*) FROM themes")).scalar() == 40
        assert s.execute(text("SELECT COUNT(*) FROM watchlists WHERE is_team = 1")).scalar() == 1
        assert s.execute(text("SELECT @@session.time_zone")).scalar() == "+00:00"


def test_jobs_lifecycle(mysql, redis):
    from consensus.core import jobs

    jid = jobs.create("ingest_backfill", {"start": "2024-10-26"}, idempotency_key="k1")
    assert jobs.create("ingest_backfill", {}, idempotency_key="k1") == jid
    assert jobs.start(jid, "celery-1") is True
    assert jobs.start(jid) is False
    jobs.set_progress(jid, 40, "half")
    jobs.succeed(jid, {"n": 3})
    j = jobs.get(jid)
    assert j["status"] == "succeeded"
    assert j["progress"] == 100


def test_auth_roundtrip(api_client, make_user, auth_headers):
    from fastapi import APIRouter, Depends

    from consensus.core.auth import CurrentUser, current_user, current_user_sse, require_role

    r = APIRouter()

    @r.get("/_probe")
    def probe(u: CurrentUser = Depends(current_user)):
        return {"id": u.id, "role": u.role}

    @r.get("/_sse")
    def sse(u: CurrentUser = Depends(current_user_sse)):
        return {"id": u.id}

    @r.get("/_admin")
    def admin(u: CurrentUser = Depends(require_role("admin"))):
        return {"ok": True}

    api_client.app.include_router(r, prefix="/api/v1")
    user = make_user("analyst")
    assert api_client.get("/api/v1/_probe").status_code == 401
    assert api_client.get("/api/v1/_probe", headers=auth_headers(user)).json() == {
        "id": user["id"],
        "role": "analyst",
    }
    resp = api_client.get("/api/v1/_admin", headers=auth_headers(user))
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "FORBIDDEN"
    tok = auth_headers(user)["Authorization"][7:]
    assert api_client.get(f"/api/v1/_probe?access_token={tok}").status_code == 401
    assert api_client.get(f"/api/v1/_sse?access_token={tok}").status_code == 200


def test_storage_roundtrip(minio):
    from consensus.core import storage

    sha = storage.put_pdf("reports/000333/X.pdf", b"%PDF-1.4 test")
    assert len(sha) == 64
    assert storage.get_object("reports/000333/X.pdf") == b"%PDF-1.4 test"
    assert storage.exists("reports/000333/X.pdf")
    assert not storage.exists("nope")
    assert "X.pdf" in storage.presigned_url("reports/000333/X.pdf")


def test_mongo_and_redis(mongo_db, redis):
    from consensus.core import cache
    from consensus.core.mongo import PARSED_DOCS

    mongo_db[PARSED_DOCS].replace_one({"_id": "R1"}, {"_id": "R1", "page_count": 2}, upsert=True)
    assert mongo_db[PARSED_DOCS].find_one({"_id": "R1"})["page_count"] == 2
    calls = []
    assert cache.cached("k", 60, lambda: calls.append(1) or {"a": "1"}) == {"a": "1"}
    assert cache.cached("k", 60, lambda: calls.append(1) or {"a": "2"}) == {"a": "1"}
    assert len(calls) == 1
    with cache.lock("x") as got1, cache.lock("x") as got2:
        assert got1
        assert not got2


def test_milvus_hybrid(milvus):
    from pymilvus import AnnSearchRequest, RRFRanker

    from consensus.core import vector
    from consensus.core.models import get_model_client

    texts = ["美的集团海外毛利率提升", "招商银行净息差收窄"]
    emb = get_model_client().embed(texts)
    milvus.insert(
        vector.chunks_name(),
        [
            {
                "chunk_id": f"R1:{i}",
                "text": t,
                "dense": e.dense,
                "sparse": e.sparse,
                "report_id": "R1",
                "stock_code": "000333",
                "broker_id": 1,
                "report_date": 20261020,
                "page_start": 1,
                "page_end": 1,
                "block_type": "text",
            }
            for i, (t, e) in enumerate(zip(texts, emb, strict=True))
        ],
    )
    q = get_model_client().embed(["海外毛利率"])[0]
    reqs = [
        AnnSearchRequest(data=[q.dense], anns_field="dense", param={}, limit=2),
        AnnSearchRequest(data=[q.sparse], anns_field="sparse", param={}, limit=2),
        AnnSearchRequest(data=["海外毛利率"], anns_field="bm25", param={}, limit=2),
    ]
    res = milvus.hybrid_search(vector.chunks_name(), reqs, RRFRanker(60), limit=2, output_fields=["text"])
    assert res[0][0]["entity"]["text"] == texts[0]


def test_neo4j(neo4j):
    with neo4j.session() as s:
        s.run("MERGE (c:Company {code: '000333'}) SET c.name = '美的集团'")
        assert s.run("MATCH (c:Company) RETURN count(c) AS n").single()["n"] == 1


def test_langgraph_redis_checkpoint_survives_restart(redis):
    """US-09 AC4 relies on RedisSaver on Redis 8 (JSON + Search modules) resuming an interrupted thread."""
    from typing import TypedDict

    from langgraph.checkpoint.redis import RedisSaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt

    class S(TypedDict):
        draft: str
        decision: str

    g = StateGraph(S)
    g.add_node("write", lambda s: {"draft": "d"})
    g.add_node("review", lambda s: {"decision": interrupt({"draft": s["draft"]})})
    g.add_edge(START, "write")
    g.add_edge("write", "review")
    g.add_edge("review", END)
    from consensus.core.config import get_settings

    _redis_url = get_settings().redis_url
    cfg = {"configurable": {"thread_id": "brief-test"}}
    with RedisSaver.from_conn_string(_redis_url) as cp:
        cp.setup()
        out = g.compile(checkpointer=cp).invoke({"draft": "", "decision": ""}, cfg)
        assert "__interrupt__" in out
    with RedisSaver.from_conn_string(_redis_url) as cp2:
        cp2.setup()  # every new saver instance must call setup() (it creates the key registry; idempotent)
        assert g.compile(checkpointer=cp2).invoke(Command(resume="approve"), cfg)["decision"] == "approve"
