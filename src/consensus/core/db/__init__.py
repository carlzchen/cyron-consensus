"""MySQL access: SQLAlchemy Core + text() (architecture A1). Session time zone is UTC."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from consensus.core.config import get_settings


def _make_engine(url: str) -> Engine:
    engine = create_engine(url, pool_pre_ping=True, pool_recycle=1800, future=True)

    @event.listens_for(engine, "connect")
    def _utc(dbapi_conn: Any, _rec: Any) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("SET time_zone = '+00:00'")
        cur.close()

    return engine


_ENGINES: dict[str, Engine] = {}


def _engine_for(url: str) -> Engine:
    if url not in _ENGINES:
        _ENGINES[url] = _make_engine(url)
    return _ENGINES[url]


def get_engine() -> Engine:
    return _engine_for(get_settings().mysql_url)


def reset_engines() -> None:
    """Tests: dispose cached engines after the URL changes."""
    for e in _ENGINES.values():
        e.dispose()
    _ENGINES.clear()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Commit on success, roll back on error."""
    session = sessionmaker(bind=get_engine(), future=True)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def upsert_id(session: Session, sql: str, params: dict[str, Any]) -> int:
    """Run an `INSERT ... ON DUPLICATE KEY UPDATE ..., id = LAST_INSERT_ID(id)` statement and return the row id for
    both the insert and the duplicate case. The SQL must end its UPDATE list with `id = LAST_INSERT_ID(id)`."""
    from sqlalchemy import text

    if "LAST_INSERT_ID(id)" not in sql:
        raise ValueError("upsert_id SQL must contain 'id = LAST_INSERT_ID(id)' in the UPDATE list")
    session.execute(text(sql), params)
    return int(session.execute(text("SELECT LAST_INSERT_ID()")).scalar_one())


def db_session() -> Iterator[Session]:
    """FastAPI dependency."""
    with session_scope() as s:
        yield s
