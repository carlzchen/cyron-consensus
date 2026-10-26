"""accounts tests: HTTP client with an in-process Redis for the per-IP login limiter.

Using fakeredis (a dev dependency) keeps these tests off the shared Redis container: the full suite already
starts enough Docker containers, and the limiter only needs INCR/EXPIRE semantics.
"""

from __future__ import annotations

from typing import Any

import fakeredis
import pytest


@pytest.fixture
def api(api_client: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """TestClient with a fresh fake Redis so the login limiter starts at zero for every test."""
    fake = fakeredis.FakeStrictRedis(decode_responses=True)
    monkeypatch.setattr("consensus.core.ratelimit.get_redis", lambda: fake)
    return api_client
