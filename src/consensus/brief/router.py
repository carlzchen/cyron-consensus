"""brief HTTP operations (contracts/openapi.yaml x-module: brief). Mounted under /api/v1."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Path, Query, Response

from consensus.brief import service
from consensus.core import api_models
from consensus.core.auth import CurrentUser, current_user, require_role
from consensus.core.pagination import PageParams, page_params

router = APIRouter()

Scope = Literal["me", "team", "review"]
Status = Literal["drafting", "pending_review", "published", "rejected", "failed", "expired"]


@router.get("/briefs", response_model=api_models.BriefPage, operation_id="listBriefs")
def list_briefs(
    scope: Scope = Query("me"),
    status: Status | None = Query(None),
    paging: PageParams = Depends(page_params),
    user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    return service.list_briefs(user, scope, status, paging.page, paging.size)


@router.post(
    "/briefs",
    response_model=api_models.BriefSummary,
    status_code=202,
    operation_id="generateBrief",
)
def generate_brief(user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    return service.summary(service.create_brief(user.id))


@router.get("/briefs/{brief_id}", response_model=api_models.BriefDetail, operation_id="getBrief")
def get_brief(brief_id: int = Path(..., ge=1), user: CurrentUser = Depends(current_user)) -> dict[str, Any]:
    return service.get_brief(brief_id, user)


@router.post(
    "/briefs/{brief_id}/review",
    response_model=api_models.BriefDetail,
    operation_id="reviewBrief",
)
def review_brief(
    brief_id: int = Path(..., ge=1),
    body: api_models.BriefReview = Body(...),
    user: CurrentUser = Depends(require_role("analyst", "pm")),
) -> dict[str, Any]:
    return service.review_brief(brief_id, user, body.action, body.final_md, body.comment)


@router.get(
    "/briefs/{brief_id}/audit",
    response_model=list[api_models.BriefAuditEntry],
    operation_id="getBriefAudit",
)
def get_audit(
    brief_id: int = Path(..., ge=1), user: CurrentUser = Depends(current_user)
) -> list[dict[str, Any]]:
    return service.get_audit(brief_id, user)


@router.get("/briefs/{brief_id}/export.md", operation_id="exportBrief")
def export_brief(brief_id: int = Path(..., ge=1), user: CurrentUser = Depends(current_user)) -> Response:
    markdown = service.export_markdown(brief_id, user)
    return Response(
        content=markdown,
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="brief-{brief_id}.md"'},
    )
