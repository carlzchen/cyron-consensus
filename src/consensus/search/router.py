"""search HTTP operations (contracts/openapi.yaml x-module: search). Mounted by consensus.api.app under /api/v1."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sse_starlette.sse import EventSourceResponse

from consensus.core.api_models import QARequest, SearchHit, SearchRequest
from consensus.core.auth import CurrentUser, current_user
from consensus.search import service

router = APIRouter()


def _codes(values: list[Any] | None) -> list[str] | None:
    return [str(getattr(v, "root", v)) for v in values] if values else None


@router.post("/search", response_model=list[SearchHit])
def search(req: SearchRequest, _user: CurrentUser = Depends(current_user)) -> list[dict[str, Any]]:
    return service.search(
        req.query,
        mode=req.mode or "hybrid_rerank",
        top_k=req.top_k or service.DEFAULT_TOP_K,
        stock_codes=_codes(req.stock_codes),
        broker_ids=req.broker_ids,
        date_from=req.date_from,
        date_to=req.date_to,
    )


@router.post("/qa")
def ask_question(req: QARequest, _user: CurrentUser = Depends(current_user)) -> EventSourceResponse:
    hits = service.search(
        req.question,
        mode="hybrid_rerank",
        top_k=service.QA_TOP_K,
        stock_codes=_codes(req.stock_codes),
        broker_ids=req.broker_ids,
        date_from=req.date_from,
        date_to=req.date_to,
    )
    citations = service.citations_from_hits(hits)
    system, user = service.build_qa_prompt(req.question, citations)
    return EventSourceResponse(service.stream_qa(citations, system, user), sep="\n")
