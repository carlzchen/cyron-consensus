"""Rating normalization (spec §4.2) from contracts/rulesets/rating_map.yaml."""

from __future__ import annotations

import unicodedata
from functools import lru_cache
from pathlib import Path

import yaml

RULES = Path(__file__).resolve().parents[3] / "contracts" / "rulesets" / "rating_map.yaml"
RATING_CODES = {5: "strong_buy", 4: "buy", 3: "hold", 2: "sell", 1: "strong_sell"}


def _norm(s: str) -> str:
    return "".join(unicodedata.normalize("NFKC", s).split())


@lru_cache(maxsize=1)
def _table() -> dict[str, int]:
    data = yaml.safe_load(RULES.read_text(encoding="utf-8"))
    out: dict[str, int] = {}
    for level, spec in data["levels"].items():
        for raw in spec["raw"]:
            key = _norm(raw)
            if key in out:
                raise ValueError(f"rating {raw!r} mapped twice")
            out[key] = int(level)
    return out


def normalize_rating(raw: str | None) -> int | None:
    if raw is None:
        return None
    key = _norm(raw)
    return _table().get(key) if key else None
