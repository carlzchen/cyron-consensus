"""Shared fixtures for ingest tests: recorded Eastmoney/akshare samples, never the network."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "eastmoney"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def em_fixture() -> Callable[[str], dict[str, Any]]:
    return load_fixture
