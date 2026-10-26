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
Always on (autouse): fake_llm, fake_models, fake_queue (fake_queue.run_all() executes recorded tasks for chain
tests). Seed helpers: consensus.core.testing.factories.

Shared containers (saves Docker memory when several worktrees test at once; `make test-infra` starts them and prints
the variables): CC_TEST_MYSQL_URL (each pytest session creates and migrates its own database t_<random>),
CC_TEST_MILVUS_URI, CC_TEST_MONGO_URL, CC_TEST_MINIO_ENDPOINT / _ACCESS_KEY / _SECRET_KEY (isolation is already per
test: random collection suffix / database / bucket prefix). CC_TEST_NEO4J_URI / _PASSWORD (tests
serialized across processes by a file lock). Redis stays private per session (tests flush it; it is tiny). Without the variables, private containers are started.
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
os.environ["CC_EASTMONEY_MIN_INTERVAL_S"] = "0"
os.environ["CC_PDF_MIN_INTERVAL_S"] = "0"
os.environ["CC_RETRY_BASE_S"] = "0"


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
    cursor: int = 0

    def __call__(self, name: str, kwargs: dict[str, Any]) -> str:
        self.calls.append((name, kwargs))
        return f"fake-{len(self.calls)}"

    def names(self) -> list[str]:
        return [n for n, _ in self.calls]

    def of(self, name: str) -> list[dict[str, Any]]:
        return [k for n, k in self.calls if n == name]

    def run_all(self, max_steps: int = 500, skip: tuple[str, ...] = ()) -> list[str]:
        """Execute not-yet-run recorded tasks in FIFO order; tasks they enqueue are appended and run as well.
        Returns the names executed. Tasks are called synchronously via celery_app.tasks[name].run(**kwargs)."""
        from consensus.core.celery_app import celery_app

        celery_app.loader.import_default_modules()
        done: list[str] = []
        while self.cursor < len(self.calls) and len(done) < max_steps:
            name, kwargs = self.calls[self.cursor]
            self.cursor += 1
            if name not in skip:
                celery_app.tasks[name].run(**kwargs)
                done.append(name)
        return done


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

    shared = os.environ.get("CC_TEST_MYSQL_URL")
    if shared:
        from sqlalchemy import create_engine, text

        name = f"t_{uuid.uuid4().hex[:12]}"
        root = create_engine(shared.rstrip("/") + "/", future=True)
        with root.begin() as c:
            c.execute(text(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4"))
        url = shared.rstrip("/") + f"/{name}"
        apply_all(url)
        _set_env(CC_MYSQL_URL=url, CC_MYSQL_OWNER_URL=url)
        yield url
        from consensus.core.db import reset_engines

        reset_engines()
        with root.begin() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS `{name}`"))
        root.dispose()
        return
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
        try:
            for t in tables:
                if t not in _KEEP:
                    c.execute(text(f"DELETE FROM `{t}`"))
            c.execute(text("DELETE FROM watchlists WHERE is_team = 0"))
        finally:
            c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    return mysql_url


# ---------------------------------------------------------------- MongoDB
@pytest.fixture(scope="session")
def _mongo_url() -> Iterator[str]:
    if os.environ.get("CC_TEST_MONGO_URL"):
        yield os.environ["CC_TEST_MONGO_URL"]  # shared server; every test uses its own random database
        return
    import time

    from pymongo import MongoClient
    from testcontainers.core.container import DockerContainer

    # Plain mongo without root user: the official image's init step runs a temporary mongod first, which made
    # log-based readiness checks race (connection reset). Wait for a real ping instead.
    with DockerContainer("mongo:7").with_exposed_ports(27017) as c:
        url = f"mongodb://{c.get_container_host_ip()}:{c.get_exposed_port(27017)}"
        deadline = time.time() + 120
        while True:
            try:
                MongoClient(url, serverSelectionTimeoutMS=1000).admin.command("ping")
                break
            except Exception:
                if time.time() > deadline:
                    raise
                time.sleep(1)
        yield url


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

    if os.environ.get("CC_TEST_MINIO_ENDPOINT"):  # shared server; every test uses its own bucket prefix
        yield {
            "endpoint": os.environ["CC_TEST_MINIO_ENDPOINT"],
            "access_key": os.environ["CC_TEST_MINIO_ACCESS_KEY"],
            "secret_key": os.environ["CC_TEST_MINIO_SECRET_KEY"],
        }
        return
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

    if os.environ.get("CC_TEST_MILVUS_URI"):
        yield os.environ["CC_TEST_MILVUS_URI"]
        return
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

    if os.environ.get(
        "CC_TEST_NEO4J_URI"
    ):  # shared server; the `neo4j` fixture serializes tests with a file lock
        yield {
            "uri": os.environ["CC_TEST_NEO4J_URI"],
            "password": os.environ.get("CC_TEST_NEO4J_PASSWORD", ""),
        }
        return

    with Neo4jContainer("neo4j:5.26-community", password="consensus-neo4j") as c:
        yield {"uri": c.get_connection_url(), "password": "consensus-neo4j"}


@pytest.fixture
def neo4j(_neo4j_conf: dict[str, str]) -> Iterator[Any]:
    """Neo4j community has one database and tests wipe it, so on a shared server tests from all worktrees take turns
    (exclusive file lock held for the whole test)."""
    import fcntl

    from consensus.core import graphdb

    _set_env(
        CC_NEO4J_URI=_neo4j_conf["uri"], CC_NEO4J_USER="neo4j", CC_NEO4J_PASSWORD=_neo4j_conf["password"]
    )
    lock_file = None
    if os.environ.get("CC_TEST_NEO4J_URI"):
        lock_file = open(os.environ.get("CC_TEST_NEO4J_LOCK", "/tmp/cc-test-neo4j.lock"), "w")  # noqa: S108
        fcntl.flock(lock_file, fcntl.LOCK_EX)
    try:
        drv = graphdb.get_driver()
        with drv.session() as s:
            s.run("MATCH (n) DETACH DELETE n")
        graphdb.ensure_constraints()
        yield drv
    finally:
        if lock_file is not None:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
            lock_file.close()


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
