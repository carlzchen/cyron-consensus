"""signal_runs storage (SQL via core.db)."""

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
    out["result"] = _loads(out.get("result"))
    return out


def create(kind: str, params: dict[str, Any], result: dict[str, Any]) -> int:
    with session_scope() as s:
        r = s.execute(
            text("INSERT INTO signal_runs (kind, params, result, created_at) VALUES (:k, :p, :r, :t)"),
            {
                "k": kind,
                "p": json.dumps(jsonable(params), ensure_ascii=False, allow_nan=False),
                "r": json.dumps(jsonable(result), ensure_ascii=False, allow_nan=False),
                "t": utcnow(),
            },
        )
        return int(r.lastrowid)  # type: ignore[attr-defined]


def get(run_id: int) -> dict[str, Any] | None:
    with session_scope() as s:
        row = s.execute(text("SELECT * FROM signal_runs WHERE id = :id"), {"id": run_id}).mappings().first()
    return _row(row) if row is not None else None


def list_runs(kind: str | None, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
    where = "WHERE kind = :k" if kind else ""
    params = {"k": kind, "limit": limit, "offset": offset}
    with session_scope() as s:
        total = int(s.execute(text(f"SELECT COUNT(*) FROM signal_runs {where}"), params).scalar_one())
        rows = (
            s.execute(
                text(
                    f"SELECT * FROM signal_runs {where} ORDER BY created_at DESC, id DESC "
                    "LIMIT :limit OFFSET :offset"
                ),
                params,
            )
            .mappings()
            .all()
        )
    return [_row(r) for r in rows], total
