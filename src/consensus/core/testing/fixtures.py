"""Shared fixtures (architecture.md §8). Containers start lazily (only when a test requests them) with random
ports, so several worktrees can run `make ci` at once. Integration tests must be marked @pytest.mark.integration.

Function-scoped isolation:
  mysql        -> MySQL 8.4 with all migrations; every table emptied before the test (themes and the team
                  watchlist row are kept, the team watchlist's items are removed)
  mongo_db     -> random database name per test (dropped afterwards)
  minio        -> random bucket prefix per test; reports bucket created
  redis        -> flushdb before the test
  milvus       -> random collection suffix per test; collections created and dropped afterwards
  neo4j        -> all nodes deleted, constraints ensured
Always on (autouse): fake_llm, fake_models, fake_queue.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

os.environ["CC_ENV"] = "test"
os.environ["CC_LLM_FAKE"] = "true"
os.environ["CC_MODELS_FAKE"] = "true"
os.environ.setdefault("CC_JWT_SECRET", "test-secret-test-secret-test-secret-42")


def _refresh() -> None:
    from consensus.core import cache, db, graphdb, mongo, storage, vector
    from consensus.core.config import get_settings

    get_settings.cache_clear()
    db.reset_engines()
    mongo.reset()
    cache.reset()
    graphdb.reset()
    storage._client.cache_clear()
    vector._client.cache_clear()


def _set_env(**kv: str) -> None:
    for k, v in kv.items():
        os.environ[k] = v
    _refresh()


# ---------------------------------------------------------------- fakes (autouse)
@pytest.fixture(autouse=True)
def fake_llm() -> Iterator[Any]:
    from consensus.core import llm

    fake = llm.FakeLLM()
    llm.set_llm(fake)
    yield fake
    llm.set_llm(None)


@pytest.fixture(autouse=True)
def fake_models() -> Iterator[Any]:
    from consensus.core import models

    fake = models.FakeModelClient()
    models.set_model_client(fake)
    yield fake
    models.set_model_client(None)


@dataclass
class FakeQueue:
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def __call__(self, name: str, kwargs: dict[str, Any]) -> str:
        self.calls.append((name, kwargs))
        return f"fake-{len(self.calls)}"

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]

    def of(self, name: str) -> list[dict[str, Any]]:
        return [k for n, k in self.calls if n == name]


@pytest.fixture(autouse=True)
def fake_queue() -> Iterator[FakeQueue]:
    from consensus.core import tasks

    q = FakeQueue()
    tasks.set_enqueue(q)
    yield q
    tasks.set_enqueue(None)


# ---------------------------------------------------------------- MySQL
@pytest.fixture(scope="session")
def mysql_url() -> Iterator[str]:
    from testcontainers.mysql import MySqlContainer

    from consensus.core.db.migrate import apply_all

    with MySqlContainer(
        "mysql:8.4", username="consensus", password="consensus", dbname="consensus", dialect="pymysql"
    ) as c:
        url = c.get_connection_url()
        apply_all(url)
        _set_env(CC_MYSQL_URL=url, CC_MYSQL_OWNER_URL=url)
        yield url


_KEEP = {"schema_migrations", "themes", "watchlists"}


@pytest.fixture
def mysql(mysql_url: str) -> str:
    from sqlalchemy import text

    from consensus.core.db import get_engine

    _set_env(CC_MYSQL_URL=mysql_url, CC_MYSQL_OWNER_URL=mysql_url)
    with get_engine().begin() as c:
        tables = [r[0] for r in c.execute(text("SHOW TABLES"))]
        c.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for t in tables:
            if t not in _KEEP:
                c.execute(text(f"TRUNCATE TABLE `{t}`"))
        c.execute(text("DELETE FROM watchlists WHERE is_team = 0"))
        c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    return mysql_url


# ---------------------------------------------------------------- MongoDB
@pytest.fixture(scope="session")
def _mongo_url() -> Iterator[str]:
    from testcontainers.mongodb import MongoDbContainer

    with MongoDbContainer("mongo:7") as c:
        yield c.get_connection_url()


@pytest.fixture
def mongo_db(_mongo_url: str) -> Iterator[Any]:
    from consensus.core import mongo

    name = f"t_{uuid.uuid4().hex[:10]}"
    _set_env(CC_MONGO_URL=_mongo_url, CC_MONGO_DB=name)
    db = mongo.get_db()
    yield db
    db.client.drop_database(name)


# ---------------------------------------------------------------- MinIO
@pytest.fixture(scope="session")
def _minio_conf() -> Iterator[dict[str, str]]:
    from testcontainers.minio import MinioContainer

    with MinioContainer("pgsty/minio:latest") as c:
        conf = c.get_config()
        yield {
            "endpoint": conf["endpoint"],
            "access_key": conf["access_key"],
            "secret_key": conf["secret_key"],
        }


@pytest.fixture
def minio(_minio_conf: dict[str, str]) -> dict[str, str]:
    from consensus.core import storage

    prefix = f"t{uuid.uuid4().hex[:8]}-"
    _set_env(
        CC_MINIO_ENDPOINT=_minio_conf["endpoint"],
        CC_MINIO_ACCESS_KEY=_minio_conf["access_key"],
        CC_MINIO_SECRET_KEY=_minio_conf["secret_key"],
        CC_MINIO_SECURE="false",
        CC_MINIO_BUCKET_PREFIX=prefix,
    )
    storage.ensure_buckets()
    return {**_minio_conf, "prefix": prefix}


# ---------------------------------------------------------------- Redis
@pytest.fixture(scope="session")
def _redis_url() -> Iterator[str]:
    from testcontainers.redis import RedisContainer

    with RedisContainer("redis:8.2-alpine") as c:
        yield f"redis://{c.get_container_host_ip()}:{c.get_exposed_port(6379)}/0"


@pytest.fixture
def redis(_redis_url: str) -> Any:
    from consensus.core.cache import get_redis

    _set_env(CC_REDIS_URL=_redis_url)
    r = get_redis()
    r.flushdb()
    return r


# ---------------------------------------------------------------- Milvus
@pytest.fixture(scope="session")
def _milvus_uri() -> Iterator[str]:
    from testcontainers.milvus import MilvusContainer

    with MilvusContainer("milvusdb/milvus:v2.5.14") as c:
        yield f"http://{c.get_container_host_ip()}:{c.get_exposed_port(19530)}"


@pytest.fixture
def milvus(_milvus_uri: str) -> Iterator[Any]:
    from consensus.core import vector

    _set_env(CC_MILVUS_URI=_milvus_uri, CC_MILVUS_COLLECTION_SUFFIX=f"_{uuid.uuid4().hex[:8]}")
    vector.ensure_collections()
    yield vector.get_client()
    vector.drop_collections()


# ---------------------------------------------------------------- Neo4j
@pytest.fixture(scope="session")
def _neo4j_conf() -> Iterator[dict[str, str]]:
    from testcontainers.neo4j import Neo4jContainer

    with Neo4jContainer("neo4j:5.26-community", password="consensus-neo4j") as c:
        yield {"uri": c.get_connection_url(), "password": "consensus-neo4j"}


@pytest.fixture
def neo4j(_neo4j_conf: dict[str, str]) -> Any:
    from consensus.core import graphdb

    _set_env(
        CC_NEO4J_URI=_neo4j_conf["uri"], CC_NEO4J_USER="neo4j", CC_NEO4J_PASSWORD=_neo4j_conf["password"]
    )
    drv = graphdb.get_driver()
    with drv.session() as s:
        s.run("MATCH (n) DETACH DELETE n")
    graphdb.ensure_constraints()
    return drv


# ---------------------------------------------------------------- API helpers
@pytest.fixture
def api_client(mysql: str) -> Iterator[Any]:
    from fastapi.testclient import TestClient

    from consensus.api.app import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def make_user(mysql: str) -> Callable[..., dict[str, Any]]:
    """make_user(role="analyst", username=None, password="pass-12345", is_active=True) -> {id, username, password, role}"""
    from sqlalchemy import text

    from consensus.core.auth import hash_password
    from consensus.core.db import session_scope

    hashed = hash_password("pass-12345")

    def _make(
        role: str = "analyst",
        username: str | None = None,
        password: str = "pass-12345",
        is_active: bool = True,
    ) -> dict[str, Any]:
        name = username or f"u{uuid.uuid4().hex[:8]}"
        pw_hash = hashed if password == "pass-12345" else hash_password(password)
        with session_scope() as s:
            r = s.execute(
                text(
                    "INSERT INTO users (username, display_name, password_hash, role, is_active) "
                    "VALUES (:u, :u, :p, :r, :a)"
                ),
                {"u": name, "p": pw_hash, "r": role, "a": int(is_active)},
            )
            uid = int(r.lastrowid)  # type: ignore[attr-defined]
        return {"id": uid, "username": name, "password": password, "role": role}

    return _make


@pytest.fixture
def auth_headers() -> Callable[[dict[str, Any]], dict[str, str]]:
    from consensus.core.auth import create_token

    def _h(user: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": f"Bearer {create_token(int(user['id']), str(user['role']))[0]}"}

    return _h
