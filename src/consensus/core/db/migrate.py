"""Plain-SQL migration runner for db/migrations/NNNN_name.{up,down}.sql (tracked in schema_migrations)."""

from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import create_engine, text

MIGRATIONS = Path(__file__).resolve().parents[4] / "db" / "migrations"
_NAME = re.compile(r"^(\d{4})_(.+)\.up\.sql$")


def _statements(sql: str) -> list[str]:
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def _versions() -> list[tuple[int, Path]]:
    out = []
    for p in sorted(MIGRATIONS.glob("*.up.sql")):
        m = _NAME.match(p.name)
        if m:
            out.append((int(m.group(1)), p))
    return out


def apply_all(url: str) -> list[int]:
    engine = create_engine(url, future=True)
    applied: list[int] = []
    with engine.begin() as c:
        c.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INT PRIMARY KEY, "
                "name VARCHAR(200) NOT NULL, applied_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6))"
            )
        )
        done = {r[0] for r in c.execute(text("SELECT version FROM schema_migrations"))}
    for version, path in _versions():
        if version in done:
            continue
        with engine.begin() as c:
            for stmt in _statements(path.read_text(encoding="utf-8")):
                c.exec_driver_sql(stmt)
            c.execute(
                text("INSERT INTO schema_migrations (version, name) VALUES (:v, :n)"),
                {"v": version, "n": path.name},
            )
        applied.append(version)
    engine.dispose()
    return applied


def rollback_all(url: str) -> None:
    engine = create_engine(url, future=True)
    with engine.begin() as c:
        done = sorted((r[0] for r in c.execute(text("SELECT version FROM schema_migrations"))), reverse=True)
    for version in done:
        down = next(MIGRATIONS.glob(f"{version:04d}_*.down.sql"))
        with engine.begin() as c:
            for stmt in _statements(down.read_text(encoding="utf-8")):
                c.exec_driver_sql(stmt)
            c.execute(text("DELETE FROM schema_migrations WHERE version = :v"), {"v": version})
    engine.dispose()
