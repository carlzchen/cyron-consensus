"""Watchlist sets used by several modules (pipeline, analytics scope=me/team, brief)."""

from __future__ import annotations

from sqlalchemy import text

from consensus.core.db import session_scope


def parse_set() -> list[str]:
    """Distinct stocks over all watchlists (the 'parse set', spec §2)."""
    with session_scope() as s:
        return [
            r[0]
            for r in s.execute(text("SELECT DISTINCT stock_code FROM watchlist_items ORDER BY stock_code"))
        ]


def team_set() -> list[str]:
    with session_scope() as s:
        return [
            r[0]
            for r in s.execute(
                text(
                    "SELECT i.stock_code FROM watchlist_items i JOIN watchlists w ON w.id = i.watchlist_id "
                    "WHERE w.is_team = 1 ORDER BY i.stock_code"
                )
            )
        ]


def user_set(user_id: int) -> list[str]:
    """The user's personal list ∪ the team list (scope=me)."""
    with session_scope() as s:
        return [
            r[0]
            for r in s.execute(
                text(
                    "SELECT DISTINCT i.stock_code FROM watchlist_items i JOIN watchlists w ON w.id = i.watchlist_id "
                    "WHERE w.is_team = 1 OR w.owner_id = :u ORDER BY i.stock_code"
                ),
                {"u": user_id},
            )
        ]
