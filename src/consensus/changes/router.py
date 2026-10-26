"""changes HTTP operations (contracts/openapi.yaml x-module: changes). Mounted under /api/v1."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Path, Query

from consensus.changes import repo
from consensus.core import api_models
from consensus.core.auth import CurrentUser, current_user
from consensus.core.errors import AppError, ErrorCode
from consensus.core.timeutil import today_cn

router = APIRouter()


@router.get(
    "/stocks/{stock_code}/unique-views",
    response_model=list[api_models.UniqueView],
    operation_id="getUniqueViews",
)
def get_unique_views(
    stock_code: str = Path(..., pattern=r"^[0-9]{6}$"),
    days: int = Query(90, ge=1, le=365),
    _user: CurrentUser = Depends(current_user),
) -> list[dict]:
    if not repo.stock_exists(stock_code):
        raise AppError(
            ErrorCode.STOCK_NOT_FOUND, f"stock {stock_code} not found", 404, {"stock_code": stock_code}
        )
    until = today_cn()
    since = until - timedelta(days=days)
    return repo.unique_views(stock_code, since, until)
