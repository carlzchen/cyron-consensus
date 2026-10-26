"""analytics HTTP operations (contracts/openapi.yaml x-module: analytics). Mounted by consensus.api.app under /api/v1."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Path, Query

from consensus.analytics import queries
from consensus.core import cache
from consensus.core.api_models import (
    ConsensusHistory,
    FirstMover,
    RevisionPage,
    StockConsensus,
)
from consensus.core.auth import CurrentUser, current_user
from consensus.core.errors import AppError, ErrorCode
from consensus.core.pagination import PageParams, page_params
from consensus.core.timeutil import today_cn

router = APIRouter()

MetricName = Literal["eps", "net_profit", "revenue"]
ScopeName = Literal["me", "team", "all"]


def _check_range(date_from: date | None, date_to: date | None) -> None:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise AppError(ErrorCode.INVALID_DATE_RANGE, "date_from must be <= date_to", 422)


@router.get("/stocks/{stock_code}/consensus", response_model=StockConsensus)
def get_consensus(
    stock_code: str = Path(..., pattern=r"^[0-9]{6}$"),
    metric: MetricName = "eps",
    asof: date | None = None,
    _user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    day = asof or today_cn()
    key = f"consensus:{stock_code}:{metric}:{day.isoformat()}"
    return cache.cached(key, 600, lambda: queries.consensus(stock_code, metric, day))


@router.get("/stocks/{stock_code}/consensus/history", response_model=ConsensusHistory)
def get_consensus_history(
    stock_code: str = Path(..., pattern=r"^[0-9]{6}$"),
    metric: MetricName = "eps",
    fiscal_year: int = Query(..., ge=2000, le=2100),
    date_from: date | None = None,
    date_to: date | None = None,
    _user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    _check_range(date_from, date_to)
    return queries.consensus_history(stock_code, metric, fiscal_year, date_from, date_to)


@router.get("/stocks/{stock_code}/first-movers", response_model=list[FirstMover])
def get_first_movers(
    stock_code: str = Path(..., pattern=r"^[0-9]{6}$"),
    date_from: date | None = None,
    date_to: date | None = None,
    _user: CurrentUser = Depends(current_user),
) -> list[dict[str, Any]]:
    end = date_to or today_cn()
    start = date_from or (end - timedelta(days=365))
    _check_range(start, end)
    return queries.first_movers(stock_code, start, end)


@router.get("/revisions", response_model=RevisionPage)
def list_revisions(
    scope: ScopeName = "me",
    stock_code: str | None = Query(None, pattern=r"^[0-9]{6}$"),
    kind: Literal["eps_revision", "rating_change", "tp_change", "initiate"] | None = None,
    direction: Literal["up", "down", "flat"] | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    page: PageParams = Depends(page_params),
    user: CurrentUser = Depends(current_user),
) -> dict[str, Any]:
    _check_range(date_from, date_to)
    return queries.revisions(
        user.id,
        scope,
        stock_code,
        kind,
        direction,
        date_from,
        date_to,
        page.page,
        page.size,
    )
