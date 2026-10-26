from __future__ import annotations

import asyncio
import importlib
import json
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from consensus_model_server.app import create_app, parse_pdf
from consensus_model_server.backend import FakeBackend
from consensus_model_server.config import Settings
from consensus_model_server.schemas import ParsedDocument

TOKEN = "test-token"
HEADERS = {"X-Model-Token": TOKEN}
PARSED_FIXTURE = (
    Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "parsed" / "AP202609101829204192.json"
)
_BOUNDARY = "----T17ModelServerBoundary"


async def _multipart_pdf(size: int, chunk_size: int = 1024 * 1024) -> AsyncIterator[bytes]:
    """Stream a multipart PDF body so the 51 MB test does not allocate 51 MB in memory."""
    yield (
        f"--{_BOUNDARY}\r\n"
        'Content-Disposition: form-data; name="file"; filename="huge.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode()
    chunk = b"\0" * chunk_size
    remaining = size
    while remaining > 0:
        yield chunk[: min(chunk_size, remaining)]
        remaining -= chunk_size
    yield f"\r\n--{_BOUNDARY}--\r\n".encode()


@pytest.fixture
def parsed() -> ParsedDocument:
    return ParsedDocument.model_validate(json.loads(PARSED_FIXTURE.read_text(encoding="utf-8")))


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def client(backend: FakeBackend) -> Iterator[TestClient]:
    app = create_app(settings=Settings(model_server_token=TOKEN), backend=backend)
    with TestClient(app) as test_client:
        yield test_client


def _request(client: TestClient, endpoint: str, headers: dict[str, str]) -> Any:
    if endpoint == "health":
        return client.get("/v1/health", headers=headers)
    if endpoint == "embed":
        return client.post("/v1/embed", headers=headers, json={"texts": ["text"]})
    if endpoint == "rerank":
        return client.post("/v1/rerank", headers=headers, json={"query": "q", "docs": ["d"]})
    return client.post(
        "/v1/parse",
        headers=headers,
        files={"file": ("report.pdf", b"%PDF-1.4", "application/pdf")},
        data={"prefer": "mineru"},
    )


@pytest.mark.parametrize("endpoint", ["health", "embed", "rerank", "parse"])
@pytest.mark.parametrize("headers", [{}, {"X-Model-Token": "wrong"}], ids=["missing", "wrong"])
def test_every_v1_endpoint_rejects_bad_token(
    client: TestClient, endpoint: str, headers: dict[str, str]
) -> None:
    assert _request(client, endpoint, headers).status_code == 401


def test_health(client: TestClient) -> None:
    response = client.get("/v1/health", headers=HEADERS)

    assert response.status_code == 200
    assert response.json() == {"ok": True, "device": "cpu", "loaded": ["fake"]}


def test_embed_rejects_more_than_32_texts(client: TestClient) -> None:
    response = client.post("/v1/embed", headers=HEADERS, json={"texts": ["x"] * 33})

    assert response.status_code == 422


def test_embed_32_texts_returns_1024_dimensional_dense_vectors(client: TestClient) -> None:
    response = client.post("/v1/embed", headers=HEADERS, json={"texts": [f"text {i}" for i in range(32)]})

    assert response.status_code == 200
    embeddings = response.json()["embeddings"]
    assert len(embeddings) == 32
    assert all(len(item["dense"]) == 1024 for item in embeddings)
    assert all(set(item["sparse"]) for item in embeddings)


def test_parse_falls_back_to_docling(
    client: TestClient, backend: FakeBackend, parsed: ParsedDocument
) -> None:
    backend.parse_results = {"mineru": RuntimeError("mineru exploded"), "docling": parsed}

    response = client.post(
        "/v1/parse",
        headers=HEADERS,
        files={"file": ("report.pdf", b"%PDF-1.4", "application/pdf")},
        data={"prefer": "mineru"},
    )

    assert response.status_code == 200
    assert response.json() == parsed.model_dump(mode="json")
    assert backend.calls == [("parse", "mineru"), ("parse", "docling")]


def test_parse_prefers_docling_when_requested(
    client: TestClient, backend: FakeBackend, parsed: ParsedDocument
) -> None:
    backend.parse_results = {"docling": parsed}

    response = client.post(
        "/v1/parse",
        headers=HEADERS,
        files={"file": ("report.pdf", b"%PDF-1.4", "application/pdf")},
        data={"prefer": "docling"},
    )

    assert response.status_code == 200
    assert backend.calls == [("parse", "docling")]


def test_parse_returns_502_when_both_parsers_fail(client: TestClient, backend: FakeBackend) -> None:
    backend.parse_results = {
        "mineru": RuntimeError("mineru exploded"),
        "docling": ValueError("docling exploded"),
    }

    response = client.post(
        "/v1/parse",
        headers=HEADERS,
        files={"file": ("report.pdf", b"%PDF-1.4", "application/pdf")},
        data={"prefer": "mineru"},
    )

    assert response.status_code == 502
    assert "both parsers failed" in response.json()["detail"]


def test_parse_rejects_51_mb_file(backend: FakeBackend) -> None:
    app = create_app(settings=Settings(model_server_token=TOKEN), backend=backend)

    async def post_huge_file() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/v1/parse",
                headers={
                    **HEADERS,
                    "Content-Type": f"multipart/form-data; boundary={_BOUNDARY}",
                },
                content=_multipart_pdf(51 * 1024 * 1024),
            )

    response = asyncio.run(post_huge_file())

    assert response.status_code == 413
    assert backend.calls == []


def test_rerank_rejects_more_than_100_docs(client: TestClient) -> None:
    response = client.post("/v1/rerank", headers=HEADERS, json={"query": "q", "docs": ["doc"] * 101})

    assert response.status_code == 422


def test_rerank_returns_one_score_per_doc(client: TestClient) -> None:
    response = client.post("/v1/rerank", headers=HEADERS, json={"query": "query", "docs": ["a", "b", "c"]})

    assert response.status_code == 200
    assert len(response.json()["scores"]) == 3


def test_default_token_refuses_startup() -> None:
    app = create_app(settings=Settings(model_server_token="change-me"), backend=FakeBackend())

    with pytest.raises(RuntimeError, match="CC_MODEL_SERVER_TOKEN"):
        with TestClient(app) as test_client:
            test_client.get("/v1/health", headers={"X-Model-Token": "change-me"})


def test_settings_read_cc_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CC_MODEL_SERVER_TOKEN", "env-token")
    monkeypatch.setenv("CC_EMBED_MODEL", "local-embed")
    monkeypatch.setenv("CC_RERANK_MODEL", "local-rerank")

    settings = Settings()

    assert settings.model_server_token == "env-token"
    assert settings.embed_model == "local-embed"
    assert settings.rerank_model == "local-rerank"


def test_parse_is_serialized_with_asyncio_lock(parsed: ParsedDocument) -> None:
    backend = FakeBackend(parse_results={"mineru": parsed}, parse_delay=0.05)
    lock = asyncio.Lock()

    async def run_two_parses() -> None:
        await asyncio.gather(
            parse_pdf(backend, b"one", "mineru", lock),
            parse_pdf(backend, b"two", "mineru", lock),
        )

    asyncio.run(run_two_parses())

    assert backend.max_concurrency == 1


def test_model_libraries_are_not_imported_at_module_level() -> None:
    for name in (
        "consensus_model_server.app",
        "consensus_model_server.backend",
        "consensus_model_server.normalize",
    ):
        importlib.import_module(name)

    for module in ("torch", "mineru", "docling", "FlagEmbedding"):
        assert module not in sys.modules
