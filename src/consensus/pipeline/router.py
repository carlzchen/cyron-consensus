"""pipeline HTTP operations (contracts/openapi.yaml x-module: pipeline). Mounted by consensus.api.app under /api/v1."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from consensus.core.api_models import PipelineStatus
from consensus.core.auth import CurrentUser, current_user
from consensus.pipeline import service

router = APIRouter()


@router.get("/pipeline/status", response_model=PipelineStatus)
def get_pipeline_status(_user: CurrentUser = Depends(current_user)) -> PipelineStatus:
    return service.pipeline_status()
