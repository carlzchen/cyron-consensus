"""accounts tests: HTTP client with a flushed Redis (login rate limiting)."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture
def api(api_client: Any, redis: Any) -> Any:
    """TestClient + fresh Redis so the per-IP login limiter starts at zero for every test."""
    return api_client
