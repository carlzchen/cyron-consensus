"""ingest HTTP operations (contracts/openapi.yaml x-module: ingest)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path, Query

from consensus.core.api_models import Stock, StockPage
from consensus.core.auth import CurrentUser, current_user
from consensus.core.errors import AppError, ErrorCode
from consensus.core.pagination import PageParams, page_params
from consensus.core.serialize import dec
from consensus.ingest import repo

router = APIRouter()


def _stock_model(row: dict[str, Any]) -> Stock:
    return Stock.model_validate(
        {
            "code": row["code"],
            "name": row["name"],
            "exchange": row["exchange"],
            "industry": row["industry"],
            "in_csi300": bool(row["in_csi300"]),
            "csi300_weight": dec(row["csi300_weight"]),
        }
    )


@router.get("/stocks", response_model=StockPage)
def search_stocks(
    q: str | None = Query(None, max_length=20),
    in_csi300: bool | None = Query(None),
    page: PageParams = Depends(page_params),
    _user: CurrentUser = Depends(current_user),
) -> StockPage:
    rows, total = repo.list_stocks(q.strip() if q else None, in_csi300, page.offset, page.size)
    return StockPage(
        items=[_stock_model(row) for row in rows],
        total=total,
        page=page.page,
        size=page.size,
    )


@router.get("/stocks/{stock_code}", response_model=Stock)
def get_stock(
    stock_code: str = Path(..., pattern=r"^[0-9]{6}$"),
    _user: CurrentUser = Depends(current_user),
) -> Stock:
    row = repo.get_stock(stock_code)
    if row is None:
        raise AppError(ErrorCode.STOCK_NOT_FOUND, f"stock {stock_code} not found", 404)
    return _stock_model(row)
