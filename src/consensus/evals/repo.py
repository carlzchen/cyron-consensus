"""eval_runs storage (SQL via core.db)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from consensus.core.db import session_scope
from consensus.core.serialize import jsonable
from consensus.core.timeutil import utcnow


def _loads(value: Any) -> Any:
    if value is None:
        return {}
    if isinstance(value, str):
        return json.loads(value)
    return value


def _row(row: Any) -> dict[str, Any]:
    out = dict(row)
    out["params"] = _loads(out.get("params"))
    out["metrics"] = _loads(out.get("metrics"))
    return out


def create(
    suite: str,
    params: dict[str, Any],
    metrics: dict[str, Any],
    created_by: int | None = None,
) -> int:
    with session_scope() as s:
        r = s.execute(
            text(
                "INSERT INTO eval_runs (suite, params, metrics, created_by, created_at) "
                "VALUES (:s, :p, :m, :u, :t)"
            ),
            {
                "s": suite,
                "p": json.dumps(jsonable(params), ensure_ascii=False, allow_nan=False),
                "m": json.dumps(jsonable(metrics), ensure_ascii=False, allow_nan=False),
                "u": created_by,
                "t": utcnow(),
            },
        )
        return int(r.lastrowid)  # type: ignore[attr-defined]


def get(run_id: int) -> dict[str, Any] | None:
    with session_scope() as s:
        row = s.execute(text("SELECT * FROM eval_runs WHERE id = :id"), {"id": run_id}).mappings().first()
    return _row(row) if row is not None else None


def list_runs(suite: str | None, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    where = "WHERE suite = :suite" if suite else ""
    params = {"suite": suite, "limit": limit, "offset": offset}
    with session_scope() as s:
        total = int(s.execute(text(f"SELECT COUNT(*) FROM eval_runs {where}"), params).scalar_one())
        rows = (
            s.execute(
                text(
                    f"SELECT * FROM eval_runs {where} ORDER BY created_at DESC, id DESC "
                    "LIMIT :limit OFFSET :offset"
                ),
                params,
            )
            .mappings()
            .all()
        )
    return [_row(r) for r in rows], total
