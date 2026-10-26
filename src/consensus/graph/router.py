"""graph HTTP operations (contracts/openapi.yaml x-module: graph). Mounted by consensus.api.app under /api/v1."""

from __future__ import annotations

from enum import IntEnum
from typing import get_args

from fastapi import APIRouter, Depends, Path, Query

from consensus.core.api_models import Evidence, RelatedCompany, Subgraph, ThemeDetail, ThemeSummary
from consensus.core.auth import CurrentUser, current_user
from consensus.core.errors import AppError, ErrorCode
from consensus.graph import queries


class Hops(IntEnum):
    """`hops` is an enum [1, 2] in the contract; an IntEnum keeps string query values coercible."""

    ONE = 1
    TWO = 2


_STOCK_CODE = r"^[0-9]{6}$"


def _parse_relations(raw: list[str] | None) -> list[str] | None:
    """`relations=supplier,peer` (style: form, explode: false) -> validated list; blank means "no filter"."""
    if not raw:
        return None
    values = list(dict.fromkeys(v.strip() for item in raw for v in item.split(",") if v.strip()))
    invalid = [v for v in values if v not in get_args(queries.RelationName)]
    if invalid or not values:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, "invalid relations filter", 422, {"relations": invalid or raw}
        )
    return values


router = APIRouter()


@router.get("/graph/companies/{stock_code}", response_model=Subgraph)
def get_company_graph(
    stock_code: str = Path(..., pattern=_STOCK_CODE),
    hops: Hops = Query(Hops.ONE),
    relations: list[str] | None = Query(None),
    min_evidence: int = Query(1, ge=1),
    include_themes: bool = Query(True),
    _user: CurrentUser = Depends(current_user),
) -> Subgraph:
    return queries.company_subgraph(
        stock_code,
        hops=int(hops),
        relations=_parse_relations(relations),
        min_evidence=min_evidence,
        include_themes=include_themes,
    )


@router.get("/graph/companies/{stock_code}/related", response_model=list[RelatedCompany])
def get_related_companies(
    stock_code: str = Path(..., pattern=_STOCK_CODE),
    relation: queries.RelationName = Query(...),
    min_evidence: int = Query(1, ge=1),
    _user: CurrentUser = Depends(current_user),
) -> list[RelatedCompany]:
    return queries.related_companies(stock_code, relation, min_evidence=min_evidence)


@router.get("/graph/themes", response_model=list[ThemeSummary])
def list_themes(_user: CurrentUser = Depends(current_user)) -> list[ThemeSummary]:
    return queries.list_themes()


@router.get("/graph/themes/{theme_code}", response_model=ThemeDetail)
def get_theme(
    theme_code: str = Path(..., max_length=32), _user: CurrentUser = Depends(current_user)
) -> ThemeDetail:
    return queries.theme_detail(theme_code)


@router.get("/graph/path", response_model=Subgraph)
def get_graph_path(
    from_: str = Query(..., alias="from", pattern=_STOCK_CODE),
    to: str = Query(..., pattern=_STOCK_CODE),
    _user: CurrentUser = Depends(current_user),
) -> Subgraph:
    return queries.shortest_path(from_, to)


@router.get("/graph/evidence", response_model=list[Evidence])
def get_edge_evidence(
    from_: str = Query(..., alias="from", pattern=_STOCK_CODE),
    to: str = Query(..., pattern=_STOCK_CODE),
    relation: queries.RelationName = Query(...),
    _user: CurrentUser = Depends(current_user),
) -> list[Evidence]:
    return queries.edge_evidence(from_, to, relation)
