"""accounts storage access: SQL via core.db + text().

Every function takes the caller's Session so a service can run several statements in one transaction.
Rows come back as plain dicts (safe to use after the session closes).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from consensus.core.db import upsert_id
from consensus.core.errors import AppError, ErrorCode

_AUTH_COLUMNS = (
    "id, username, display_name, password_hash, role, is_active, failed_logins, locked_until, created_at"
)
_PUBLIC_COLUMNS = "id, username, display_name, role, is_active, failed_logins, locked_until, created_at"


def _one(s: Session, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
    row = s.execute(text(sql), params).mappings().first()
    return dict(row) if row is not None else None


def _all(s: Session, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(r) for r in s.execute(text(sql), params).mappings().all()]


# ---------------------------------------------------------------- users
def find_user_by_username(s: Session, username: str) -> dict[str, Any] | None:
    return _one(s, f"SELECT {_AUTH_COLUMNS} FROM users WHERE username = :u", {"u": username})


def find_user(s: Session, user_id: int) -> dict[str, Any] | None:
    return _one(s, f"SELECT {_PUBLIC_COLUMNS} FROM users WHERE id = :id", {"id": user_id})


def bump_failed_login(s: Session, user_id: int, now: datetime) -> None:
    """Atomic counter; the 5th failure locks the account for 15 minutes (data-model.md#users)."""
    s.execute(
        text(
            "UPDATE users SET failed_logins = failed_logins + 1, "
            "locked_until = IF(failed_logins >= 5, :now + INTERVAL 15 MINUTE, locked_until), "
            "updated_at = :now WHERE id = :id"
        ),
        {"now": now, "id": user_id},
    )


def reset_login_failures(s: Session, user_id: int, now: datetime) -> None:
    s.execute(
        text("UPDATE users SET failed_logins = 0, locked_until = NULL, updated_at = :now WHERE id = :id"),
        {"now": now, "id": user_id},
    )


def count_users(s: Session) -> int:
    return int(s.execute(text("SELECT COUNT(*) FROM users")).scalar_one())


def page_users(s: Session, limit: int, offset: int) -> list[dict[str, Any]]:
    return _all(
        s,
        f"SELECT {_PUBLIC_COLUMNS} FROM users ORDER BY id LIMIT :limit OFFSET :offset",
        {"limit": limit, "offset": offset},
    )


def insert_user(
    s: Session,
    *,
    username: str,
    display_name: str,
    password_hash: str,
    role: str,
    now: datetime,
) -> int:
    r = s.execute(
        text(
            "INSERT INTO users (username, display_name, password_hash, role, is_active, failed_logins, "
            "created_at, updated_at) VALUES (:u, :d, :p, :r, 1, 0, :t, :t)"
        ),
        {"u": username, "d": display_name, "p": password_hash, "r": role, "t": now},
    )
    return int(r.lastrowid or 0)  # type: ignore[attr-defined]


def update_user(s: Session, user_id: int, values: dict[str, Any], now: datetime) -> None:
    allowed = ("display_name", "role", "is_active", "password_hash", "failed_logins", "locked_until")
    cols = [c for c in allowed if c in values]
    sets = ", ".join(f"{c} = :{c}" for c in [*cols, "updated_at"])
    s.execute(
        text(f"UPDATE users SET {sets} WHERE id = :id"),
        {**{c: values[c] for c in cols}, "updated_at": now, "id": user_id},
    )


# ---------------------------------------------------------------- watchlists
def get_watchlist(s: Session, watchlist_id: int) -> dict[str, Any] | None:
    return _one(
        s,
        "SELECT id, owner_id, is_team, name FROM watchlists WHERE id = :id",
        {"id": watchlist_id},
    )


def lock_team_watchlist(s: Session) -> int:
    """Global mutex for watchlist writes; must be the first statement of the add transaction.

    Missing team row means the seed migration did not run; without the lock the 60-stock limit races, so fail
    loudly instead of silently continuing.
    """
    row = s.execute(text("SELECT id FROM watchlists WHERE is_team = 1 FOR UPDATE")).scalar_one_or_none()
    if row is None:
        raise AppError(ErrorCode.INTERNAL_ERROR, "team watchlist row is missing", 500)
    return int(row)


def get_team_watchlist_id(s: Session) -> int | None:
    row = s.execute(text("SELECT id FROM watchlists WHERE is_team = 1")).scalar_one_or_none()
    return int(row) if row is not None else None


def get_or_create_personal_watchlist(s: Session, owner_id: int, name: str, now: datetime) -> int:
    return upsert_id(
        s,
        "INSERT INTO watchlists (owner_id, is_team, name, created_at, updated_at) "
        "VALUES (:owner, 0, :name, :now, :now) "
        "ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)",
        {"owner": owner_id, "name": name, "now": now},
    )


def list_watchlist_items(s: Session, watchlist_id: int) -> list[dict[str, Any]]:
    return _all(
        s,
        "SELECT i.stock_code, st.name, i.added_at FROM watchlist_items i "
        "JOIN stocks st ON st.code = i.stock_code "
        "WHERE i.watchlist_id = :w ORDER BY i.added_at, i.stock_code",
        {"w": watchlist_id},
    )


def count_parse_set(s: Session) -> int:
    return int(s.execute(text("SELECT COUNT(DISTINCT stock_code) FROM watchlist_items")).scalar_one())


def count_parse_set_locked(s: Session) -> int:
    return int(
        s.execute(text("SELECT COUNT(DISTINCT stock_code) FROM watchlist_items FOR SHARE")).scalar_one()
    )


def parse_set_contains(s: Session, stock_code: str) -> bool:
    row = s.execute(
        text("SELECT 1 FROM watchlist_items WHERE stock_code = :c LIMIT 1"), {"c": stock_code}
    ).first()
    return row is not None


def item_exists(s: Session, watchlist_id: int, stock_code: str) -> bool:
    row = s.execute(
        text("SELECT 1 FROM watchlist_items WHERE watchlist_id = :w AND stock_code = :c"),
        {"w": watchlist_id, "c": stock_code},
    ).first()
    return row is not None


def get_stock(s: Session, stock_code: str) -> dict[str, Any] | None:
    return _one(s, "SELECT code, name, in_csi300 FROM stocks WHERE code = :c", {"c": stock_code})


def insert_watchlist_item(s: Session, watchlist_id: int, stock_code: str, added_at: datetime) -> None:
    s.execute(
        text("INSERT INTO watchlist_items (watchlist_id, stock_code, added_at) VALUES (:w, :c, :t)"),
        {"w": watchlist_id, "c": stock_code, "t": added_at},
    )


def delete_watchlist_item(s: Session, watchlist_id: int, stock_code: str) -> None:
    s.execute(
        text("DELETE FROM watchlist_items WHERE watchlist_id = :w AND stock_code = :c"),
        {"w": watchlist_id, "c": stock_code},
    )
