"""Entity linking for report mentions (spec §4.8 step 4, README §3).

Normalize the name (NFKC, drop all whitespace, drop legal-entity suffixes such as 股份有限公司) and match it
exactly against ``stock_aliases.alias`` plus ``stocks.name`` (also normalized). Only a unique stock code is linked;
zero or several matches leave ``linked_code`` empty. A mention of the covered company itself is dropped.
No model is used to decide whether two names are "the same company".
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import replace

from sqlalchemy import text
from sqlalchemy.orm import Session

from consensus.extract.llm_extract import VerifiedMention

# Longest first so that 「股份有限公司」 is removed as a whole before 「有限公司」 / 「公司」.
_SUFFIXES = (
    "集团股份有限公司",
    "股份有限公司",
    "有限责任公司",
    "有限公司",
    "股份公司",
    "公司",
)


def normalize_name(name: str | None) -> str:
    """NFKC, remove all whitespace (including full-width), then strip legal-entity suffixes repeatedly."""
    value = "".join(unicodedata.normalize("NFKC", name or "").split())
    changed = True
    while changed:
        changed = False
        for suffix in _SUFFIXES:
            if value.endswith(suffix) and len(value) > len(suffix):
                value = value[: -len(suffix)]
                changed = True
                break
    return value


def resolve(name: str, alias_map: Mapping[str, set[str]]) -> str | None:
    """Return the stock code when the normalized name maps to exactly one code, else None."""
    key = normalize_name(name)
    if not key:
        return None
    codes = alias_map.get(key) or set()
    return next(iter(codes)) if len(codes) == 1 else None


def load_alias_map(session: Session) -> dict[str, set[str]]:
    """Normalized alias / stock-name -> stock codes (``stock_aliases`` + ``stocks.name``)."""
    alias_map: dict[str, set[str]] = {}
    for code, alias in session.execute(text("SELECT stock_code, alias FROM stock_aliases")).all():
        key = normalize_name(alias)
        if key:
            alias_map.setdefault(key, set()).add(str(code))
    for code, name in session.execute(text("SELECT code, name FROM stocks")).all():
        key = normalize_name(name)
        if key:
            alias_map.setdefault(key, set()).add(str(code))
    return alias_map


def link_mention(session: Session, name: str) -> str | None:
    return resolve(name, load_alias_map(session))


def link_mentions(
    session: Session,
    mentions: Iterable[VerifiedMention],
    own_code: str,
) -> list[VerifiedMention]:
    """Link every mention; drop mentions of the covered company itself."""
    alias_map = load_alias_map(session)
    out: list[VerifiedMention] = []
    for mention in mentions:
        code = resolve(mention.name, alias_map)
        if code is not None and code == own_code:
            continue
        out.append(replace(mention, linked_code=code))
    return out
