"""MongoDB access (parsed documents and raw LLM output; planning/data-model.md#mongodb)."""

from __future__ import annotations

from functools import lru_cache

from pymongo import MongoClient
from pymongo.database import Database

from consensus.core.config import get_settings

PARSED_DOCS = "parsed_docs"
EXTRACTION_RAW = "extraction_raw"


@lru_cache(maxsize=4)
def _client(url: str) -> MongoClient:
    return MongoClient(url, tz_aware=True, serverSelectionTimeoutMS=5000)


def get_db() -> Database:
    s = get_settings()
    return _client(s.mongo_url)[s.mongo_db]


def reset() -> None:
    _client.cache_clear()
