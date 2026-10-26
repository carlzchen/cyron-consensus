"""accounts HTTP operations (contracts/openapi.yaml x-module: accounts). Mounted under /api/v1."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Path, Request, Response

from consensus.accounts import service
from consensus.core.api_models import (
    LoginRequest,
    Me,
    TokenResponse,
    User,
    UserCreate,
    UserPage,
    UserUpdate,
    Watchlist,
    WatchlistItemAdd,
)
from consensus.core.auth import CurrentUser, current_user, require_role
from consensus.core.pagination import PageParams, page_params

router = APIRouter()


@router.post("/auth/login", response_model=TokenResponse)
def login(body: LoginRequest, request: Request) -> TokenResponse:
    client_ip = request.client.host if request.client is not None else "unknown"
    return service.login(body.username, body.password, client_ip)


@router.get("/me", response_model=Me)
def get_me(user: CurrentUser = Depends(current_user)) -> Me:
    return service.get_me(user)


@router.get("/users", response_model=UserPage)
def list_users(
    page: PageParams = Depends(page_params),
    _: CurrentUser = Depends(require_role("admin")),
) -> UserPage:
    return service.list_users(page)


@router.post("/users", response_model=User, status_code=201)
def create_user(
    body: UserCreate,
    _: CurrentUser = Depends(require_role("admin")),
) -> User:
    return service.create_user(body)


@router.patch("/users/{user_id}", response_model=User)
def update_user(
    user_id: int,
    body: UserUpdate,
    admin: CurrentUser = Depends(require_role("admin")),
) -> User:
    return service.update_user(admin, user_id, body)


@router.get("/watchlists/me", response_model=Watchlist)
def get_my_watchlist(user: CurrentUser = Depends(current_user)) -> Watchlist:
    return service.my_watchlist(user)


@router.get("/watchlists/team", response_model=Watchlist)
def get_team_watchlist(_: CurrentUser = Depends(current_user)) -> Watchlist:
    return service.team_watchlist()


@router.post("/watchlists/{watchlist_id}/items", response_model=Watchlist)
def add_watchlist_item(
    watchlist_id: int,
    body: WatchlistItemAdd,
    user: CurrentUser = Depends(current_user),
) -> Watchlist:
    return service.add_watchlist_item(user, watchlist_id, body.stock_code.root)


@router.delete("/watchlists/{watchlist_id}/items/{stock_code}", status_code=204)
def remove_watchlist_item(
    watchlist_id: int,
    stock_code: str = Path(..., pattern=r"^[0-9]{6}$"),
    user: CurrentUser = Depends(current_user),
) -> Response:
    service.remove_watchlist_item(user, watchlist_id, stock_code)
    return Response(status_code=204)
