"""accounts business logic: login, /me, user management, watchlists (src/consensus/accounts/README.md)."""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from typing import Any

from sqlalchemy.exc import IntegrityError

from consensus.accounts import repo
from consensus.core import ratelimit
from consensus.core.api_models import (
    Me,
    Role,
    StockCode,
    TokenResponse,
    User,
    UserCreate,
    UserPage,
    UserUpdate,
    Watchlist,
    WatchlistItem,
)
from consensus.core.auth import CurrentUser, create_token, hash_password, verify_password
from consensus.core.config import get_settings
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.pagination import PageParams
from consensus.core.serialize import iso
from consensus.core.tasks import enqueue
from consensus.core.timeutil import as_utc, utcnow

TEAM_WATCHLIST_NAME = "团队关注"
MY_WATCHLIST_NAME = "我的关注"
LOGIN_RATE_LIMIT = 20
LOGIN_RATE_WINDOW_S = 60
ENQUEUE_PENDING = "consensus.pipeline.enqueue_pending"
# bcrypt hashes at most 72 bytes; longer input makes bcrypt raise, which must be a 422, not a 500.
BCRYPT_MAX_PASSWORD_BYTES = 72


# ---------------------------------------------------------------- helpers
@lru_cache(maxsize=1)
def _fake_password_hash() -> str:
    """A real bcrypt hash so unknown-user logins cost the same as wrong-password logins."""
    return hash_password("accounts-dummy-password")


def _invalid_credentials() -> AppError:
    return AppError(ErrorCode.INVALID_CREDENTIALS, "invalid username or password", 401)


def _validate_password_length(password: str) -> None:
    if len(password.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes",
            422,
            {"reason": "password_too_long", "max_bytes": BCRYPT_MAX_PASSWORD_BYTES},
        )


def _user_model(row: dict[str, Any]) -> User:
    return User(
        id=int(row["id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"]),
        role=Role.model_validate(str(row["role"])),
        is_active=bool(row["is_active"]),
        locked_until=as_utc(row["locked_until"]) if row["locked_until"] is not None else None,
        created_at=as_utc(row["created_at"]),
    )


def _me_model(row: dict[str, Any]) -> Me:
    return Me(
        id=int(row["id"]),
        username=str(row["username"]),
        display_name=str(row["display_name"]),
        role=Role.model_validate(str(row["role"])),
    )


def _watchlist_model(s: Any, watchlist: dict[str, Any]) -> Watchlist:
    items = [
        WatchlistItem(
            stock_code=StockCode(str(item["stock_code"])),
            name=str(item["name"]),
            added_at=as_utc(item["added_at"]),
        )
        for item in repo.list_watchlist_items(s, int(watchlist["id"]))
    ]
    return Watchlist(
        id=int(watchlist["id"]),
        name=str(watchlist["name"]),
        is_team=bool(watchlist["is_team"]),
        owner_id=int(watchlist["owner_id"]) if watchlist["owner_id"] is not None else None,
        items=items,
        parse_set_size=repo.count_parse_set(s),
        parse_limit=get_settings().parse_limit,
    )


def _check_watchlist_write(user: CurrentUser, watchlist: dict[str, Any]) -> None:
    if watchlist["is_team"]:
        if user.role not in ("pm", "admin"):
            raise AppError(ErrorCode.FORBIDDEN, "only pm/admin may edit the team watchlist", 403)
        return
    if watchlist["owner_id"] is None or int(watchlist["owner_id"]) != user.id:
        raise AppError(ErrorCode.WATCHLIST_NOT_FOUND, "watchlist not found", 404)


def _load_watchlist(s: Any, watchlist_id: int) -> dict[str, Any]:
    watchlist = repo.get_watchlist(s, watchlist_id)
    if watchlist is None:
        raise AppError(ErrorCode.WATCHLIST_NOT_FOUND, "watchlist not found", 404)
    return watchlist


# ---------------------------------------------------------------- auth
def login(username: str, password: str, client_ip: str) -> TokenResponse:
    """Order per README 「评审修订」: rate limit -> unknown user -> locked -> password -> disabled -> success."""
    if not ratelimit.hit(f"login:{client_ip}", LOGIN_RATE_LIMIT, LOGIN_RATE_WINDOW_S):
        raise AppError(ErrorCode.RATE_LIMITED, "too many login attempts", 429)
    _validate_password_length(password)
    with session_scope() as s:
        row = repo.find_user_by_username(s, username.lower())
    if row is None:
        verify_password(password, _fake_password_hash())
        raise _invalid_credentials()
    now = utcnow()
    locked_until = row["locked_until"]
    if locked_until is not None and as_utc(locked_until) > now:
        raise AppError(
            ErrorCode.ACCOUNT_LOCKED,
            "account locked, try again later",
            423,
            {"locked_until": iso(as_utc(locked_until))},
        )
    if not verify_password(password, str(row["password_hash"])):
        with session_scope() as s:
            repo.bump_failed_login(s, int(row["id"]), now)
        raise _invalid_credentials()
    if not row["is_active"]:
        raise AppError(ErrorCode.ACCOUNT_DISABLED, "account disabled", 403)
    with session_scope() as s:
        repo.reset_login_failures(s, int(row["id"]), now)
    token, expires_in = create_token(int(row["id"]), str(row["role"]))
    return TokenResponse(
        access_token=token,
        token_type="bearer",  # noqa: S106 - protocol literal, not a secret
        expires_in=expires_in,
        user=_me_model(row),
    )


def get_me(user: CurrentUser) -> Me:
    with session_scope() as s:
        row = repo.find_user(s, user.id)
    if row is None:
        raise AppError(ErrorCode.UNAUTHORIZED, "user not found", 401)
    return _me_model(row)


# ---------------------------------------------------------------- users (admin)
def list_users(page: PageParams) -> UserPage:
    with session_scope() as s:
        total = repo.count_users(s)
        rows = repo.page_users(s, limit=page.size, offset=page.offset)
    return UserPage(items=[_user_model(r) for r in rows], total=total, page=page.page, size=page.size)


def create_user(payload: UserCreate) -> User:
    username = payload.username.lower()
    _validate_password_length(payload.password)
    now = utcnow()
    with session_scope() as s:
        try:
            user_id = repo.insert_user(
                s,
                username=username,
                display_name=payload.display_name,
                password_hash=hash_password(payload.password),
                role=payload.role.root,
                now=now,
            )
        except IntegrityError as e:
            raise AppError(ErrorCode.USERNAME_TAKEN, "username already taken", 409) from e
        row = repo.find_user(s, user_id)
    if row is None:  # pragma: no cover - insert succeeded
        raise AppError(ErrorCode.USER_NOT_FOUND, "user not found", 404)
    return _user_model(row)


def update_user(actor: CurrentUser, user_id: int, payload: UserUpdate) -> User:
    if not payload.model_dump(exclude_unset=True):
        raise AppError(ErrorCode.VALIDATION_ERROR, "empty update", 422, {"reason": "empty"})
    values: dict[str, Any] = {}
    if payload.display_name is not None:
        values["display_name"] = payload.display_name
    new_role = payload.role.root if payload.role is not None else None
    if user_id == actor.id:
        if payload.is_active is False or (new_role is not None and new_role != "admin"):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "admin cannot deactivate or demote themselves",
                422,
                {"reason": "self"},
            )
    if new_role is not None:
        values["role"] = new_role
    if payload.is_active is not None:
        values["is_active"] = int(payload.is_active)
    if payload.password is not None:
        _validate_password_length(payload.password)
        values["password_hash"] = hash_password(payload.password)
    if payload.unlock:
        values["failed_logins"] = 0
        values["locked_until"] = None
    now: datetime = utcnow()
    with session_scope() as s:
        if repo.find_user(s, user_id) is None:
            raise AppError(ErrorCode.USER_NOT_FOUND, "user not found", 404)
        repo.update_user(s, user_id, values, now)
        row = repo.find_user(s, user_id)
    if row is None:  # pragma: no cover - exists, just updated
        raise AppError(ErrorCode.USER_NOT_FOUND, "user not found", 404)
    return _user_model(row)


# ---------------------------------------------------------------- watchlists
def my_watchlist(user: CurrentUser) -> Watchlist:
    now = utcnow()
    with session_scope() as s:
        watchlist_id = repo.get_or_create_personal_watchlist(s, user.id, MY_WATCHLIST_NAME, now)
        watchlist = _load_watchlist(s, watchlist_id)
        return _watchlist_model(s, watchlist)


def team_watchlist() -> Watchlist:
    with session_scope() as s:
        watchlist_id = repo.get_team_watchlist_id(s)
        if watchlist_id is None:
            raise AppError(ErrorCode.WATCHLIST_NOT_FOUND, "team watchlist not found", 404)
        watchlist = _load_watchlist(s, watchlist_id)
        return _watchlist_model(s, watchlist)


def add_watchlist_item(user: CurrentUser, watchlist_id: int, stock_code: str) -> Watchlist:
    grew_parse_set = False
    view: Watchlist
    with session_scope() as s:
        # First statement of the transaction: global mutex for the 60-stock parse-set limit.
        repo.lock_team_watchlist(s)
        watchlist = _load_watchlist(s, watchlist_id)
        _check_watchlist_write(user, watchlist)
        if repo.item_exists(s, watchlist_id, stock_code):
            return _watchlist_model(s, watchlist)
        stock = repo.get_stock(s, stock_code)
        if stock is None:
            raise AppError(ErrorCode.STOCK_NOT_FOUND, "stock not found", 404)
        if not stock["in_csi300"]:
            raise AppError(ErrorCode.NOT_IN_UNIVERSE, "stock is not in the CSI 300 universe", 422)
        already_in_parse_set = repo.parse_set_contains(s, stock_code)
        if not already_in_parse_set and repo.count_parse_set_locked(s) >= get_settings().parse_limit:
            raise AppError(
                ErrorCode.WATCHLIST_PARSE_LIMIT,
                "watchlist parse limit reached",
                409,
                {"parse_limit": get_settings().parse_limit},
            )
        repo.insert_watchlist_item(s, watchlist_id, stock_code, utcnow())
        grew_parse_set = not already_in_parse_set
        view = _watchlist_model(s, watchlist)
    if grew_parse_set:
        enqueue(ENQUEUE_PENDING)
    return view


def remove_watchlist_item(user: CurrentUser, watchlist_id: int, stock_code: str) -> None:
    with session_scope() as s:
        watchlist = _load_watchlist(s, watchlist_id)
        _check_watchlist_write(user, watchlist)
        repo.delete_watchlist_item(s, watchlist_id, stock_code)
