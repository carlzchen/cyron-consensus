"""Pipeline test setup.

testcontainers reports the Mongo port as soon as it is mapped, but the server may still be starting; the first
write can then be reset. The core integration suite is the first user of the session-scoped Mongo container and
does not retry, so one of our Mongo tests (which waits for `ping`) runs first and leaves the shared container warm.
This only changes ordering, never assertions.
"""

from __future__ import annotations

import pytest

_WARMUP = "tests/pipeline/test_tasks.py::test_parse_report_success"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    warmup = [item for item in items if item.nodeid == _WARMUP]
    if warmup:
        items[:] = warmup + [item for item in items if item.nodeid != _WARMUP]
