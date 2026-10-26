"""Redis: cache, locks (progress pub/sub is in core.progress)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, TypeVar

import redis

from consensus.core.config import get_settings

T = TypeVar("T")


@lru_cache(maxsize=4)
def _client(url: str) -> redis.Redis:
    return redis.Redis.from_url(url, decode_responses=True)


def get_redis() -> redis.Redis:
    return _client(get_settings().redis_url)


def reset() -> None:
    _client.cache_clear()


def cached(key: str, ttl: int, fn: Callable[[], Any]) -> Any:
    """JSON cache. fn() must return JSON-serializable data (Decimals already converted to str)."""
    r = get_redis()
    hit = r.get(f"cache:{key}")
    if hit is not None:
        return json.loads(hit)
    value = fn()
    r.set(f"cache:{key}", json.dumps(value, ensure_ascii=False, default=str), ex=ttl)
    return value


def invalidate(prefix: str) -> None:
    r = get_redis()
    for k in r.scan_iter(f"cache:{prefix}*"):
        r.delete(k)


@contextmanager
def lock(name: str, ttl: int = 60) -> Iterator[bool]:
    """Non-blocking lock; yields True if acquired."""
    lk = get_redis().lock(f"lock:{name}", timeout=ttl, blocking=False)
    got = bool(lk.acquire(blocking=False))
    try:
        yield got
    finally:
        if got:
            try:
                lk.release()
            except redis.exceptions.LockError:
                pass
