"""Neo4j driver (derived projection; spec §4.11)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from neo4j import Driver, GraphDatabase

from consensus.core.config import get_settings

CONSTRAINTS = Path(__file__).resolve().parents[3] / "db" / "neo4j" / "0001_constraints.cypher"


@lru_cache(maxsize=4)
def _driver(uri: str, user: str, password: str) -> Driver:
    return GraphDatabase.driver(uri, auth=(user, password))


def get_driver() -> Driver:
    s = get_settings()
    return _driver(s.neo4j_uri, s.neo4j_user, s.neo4j_password)


def ensure_constraints() -> None:
    with get_driver().session() as s:
        for stmt in CONSTRAINTS.read_text(encoding="utf-8").split(";"):
            if stmt.strip():
                s.run(stmt.strip())


def reset() -> None:
    _driver.cache_clear()
