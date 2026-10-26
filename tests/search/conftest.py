"""Shared helpers for the search module tests (Milvus chunks + MySQL metadata)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest


@pytest.fixture
def raw_client() -> Iterator[Any]:
    """TestClient with an overridden auth dependency: no MySQL/Milvus, for pure SSE/HTTP behaviour."""
    from fastapi.testclient import TestClient

    from consensus.api.app import create_app
    from consensus.core.auth import CurrentUser, current_user

    app = create_app()
    app.dependency_overrides[current_user] = lambda: CurrentUser(id=1, username="tester", role="analyst")
    with TestClient(app) as client:
        yield client


@pytest.fixture
def seed_chunks(milvus: Any) -> Any:
    """Insert chunk rows into the per-test Milvus collection; dense/sparse come from FakeModelClient."""
    from consensus.core import models, vector

    def _seed(items: list[dict[str, Any]]) -> None:
        fake = models.get_model_client()
        embeddings = fake.embed([str(item["text"]) for item in items])
        rows: list[dict[str, Any]] = []
        for n, (item, embedding) in enumerate(zip(items, embeddings, strict=True)):
            report_id = str(item["report_id"])
            page = int(item.get("page_start", 1))
            rows.append(
                {
                    "chunk_id": str(item.get("chunk_id", f"{report_id}:{n}")),
                    "text": str(item["text"]),
                    "dense": embedding.dense,
                    "sparse": embedding.sparse,
                    "report_id": report_id,
                    "stock_code": str(item["stock_code"]),
                    "broker_id": int(item["broker_id"]),
                    "report_date": int(item.get("report_date", 20260910)),
                    "page_start": page,
                    "page_end": int(item.get("page_end", page)),
                    "block_type": str(item.get("block_type", "paragraph")),
                }
            )
        client = vector.get_client()
        client.insert(vector.chunks_name(), rows)
        # Collections are created with consistency_level="Strong", so inserted rows are visible immediately.
        # Do not flush here: flush is a slow RPC and is the main source of flakiness on the shared test container.

    return _seed


@pytest.fixture
def seed_report(mysql: str) -> Any:
    """Create broker + report rows and return (report_id, broker_id, broker_name)."""
    from consensus.core.testing import factories

    def _seed(
        *,
        stock_code: str = "000333",
        broker_name: str = "国信证券",
        title: str = "测试报告",
        report_date: date = date(2026, 9, 10),
    ) -> tuple[str, int, str]:
        broker_id = factories.broker(broker_name)
        factories.stock(code=stock_code)
        report_id = factories.report(
            stock_code=stock_code,
            broker_id=broker_id,
            report_date=report_date,
            title=title,
            status="extracted",
        )
        return report_id, broker_id, broker_name

    return _seed
