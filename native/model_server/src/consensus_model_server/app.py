"""FastAPI entrypoint: ``uvicorn consensus_model_server.app:app``.

Implements contracts/internal.yaml: /v1/health, /v1/embed, /v1/rerank, /v1/parse.
Every request needs ``X-Model-Token``; parsing is serialized with an asyncio lock.
"""

from __future__ import annotations

import asyncio
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile

from consensus_model_server.backend import Backend, RealBackend
from consensus_model_server.config import DEFAULT_TOKEN, Settings, get_settings
from consensus_model_server.schemas import (
    EmbedRequest,
    EmbedResponse,
    Health,
    ParsedDocument,
    ParserName,
    RerankRequest,
    RerankResponse,
)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
PARSER_BUDGET_SECONDS = 120.0
TOTAL_PARSE_BUDGET_SECONDS = 240.0


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    if hmac.compare_digest(settings.model_server_token, DEFAULT_TOKEN):
        raise RuntimeError("CC_MODEL_SERVER_TOKEN is still the default 'change-me'")
    yield


async def require_model_token(
    request: Request,
    x_model_token: Annotated[str | None, Header(alias="X-Model-Token")] = None,
) -> None:
    expected: str = request.app.state.settings.model_server_token
    if x_model_token is None or not hmac.compare_digest(
        x_model_token.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="invalid X-Model-Token")


async def parse_pdf(
    backend: Backend,
    pdf: bytes,
    prefer: ParserName,
    lock: asyncio.Lock,
) -> ParsedDocument:
    """Try ``prefer`` first, then the other parser. Each parser has 120 s, total 240 s."""
    other: ParserName = "docling" if prefer == "mineru" else "mineru"
    parsers: list[ParserName] = [prefer, other]
    failures: list[str] = []
    async with lock:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + TOTAL_PARSE_BUDGET_SECONDS
        for parser in parsers:
            remaining = min(PARSER_BUDGET_SECONDS, deadline - loop.time())
            if remaining <= 0:
                failures.append(f"{parser}: budget exhausted")
                continue
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(backend.parse, pdf, parser),
                    timeout=remaining,
                )
            except Exception as exc:  # fall back to the other parser
                failures.append(f"{parser}: {type(exc).__name__}: {exc}")
    raise HTTPException(status_code=502, detail="both parsers failed: " + "; ".join(failures))


def create_app(settings: Settings | None = None, backend: Backend | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()
    app = FastAPI(title="Cyron Consensus model server", version="1.0.0", lifespan=_lifespan)
    app.state.settings = resolved_settings
    app.state.backend = backend or RealBackend(resolved_settings)
    app.state.parse_lock = asyncio.Lock()

    @app.get("/v1/health", response_model=Health)
    async def health(
        request: Request,
        _token: Annotated[None, Depends(require_model_token)],
    ) -> Health:
        data = await asyncio.to_thread(request.app.state.backend.health)
        return Health.model_validate(data)

    @app.post("/v1/embed", response_model=EmbedResponse)
    async def embed(
        request: Request,
        payload: EmbedRequest,
        _token: Annotated[None, Depends(require_model_token)],
    ) -> EmbedResponse:
        embeddings = await asyncio.to_thread(request.app.state.backend.embed, payload.texts)
        return EmbedResponse(embeddings=embeddings)

    @app.post("/v1/rerank", response_model=RerankResponse)
    async def rerank(
        request: Request,
        payload: RerankRequest,
        _token: Annotated[None, Depends(require_model_token)],
    ) -> RerankResponse:
        scores = await asyncio.to_thread(request.app.state.backend.rerank, payload.query, payload.docs)
        return RerankResponse(scores=scores)

    @app.post("/v1/parse", response_model=ParsedDocument)
    async def parse_endpoint(
        request: Request,
        file: Annotated[UploadFile, File()],
        _token: Annotated[None, Depends(require_model_token)],
        prefer: Annotated[ParserName, Form()] = "mineru",
    ) -> ParsedDocument:
        if file.size is not None and file.size > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="file too large (max 50 MB)")
        pdf = await file.read()
        if len(pdf) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="file too large (max 50 MB)")
        return await parse_pdf(request.app.state.backend, pdf, prefer, request.app.state.parse_lock)

    return app


app = create_app()
