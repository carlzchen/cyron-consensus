"""Fixed-window rate limiter on Redis (e.g. login attempts per client IP)."""

from __future__ import annotations

from consensus.core.cache import get_redis


def hit(key: str, limit: int, window_s: int) -> bool:
    """Count one hit; return True if still within `limit` hits per `window_s` seconds."""
    r = get_redis()
    k = f"rl:{key}"
    n = r.incr(k)
    if n == 1:
        r.expire(k, window_s)
    return int(n) <= limit
