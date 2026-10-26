"""Local accounts: bcrypt passwords, JWT HS256 (spec §2). Dependencies: current_user, require_role(...)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

import bcrypt
import jwt
from fastapi import Depends, Request
from sqlalchemy import text

from consensus.core.config import get_settings
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.timeutil import utcnow

ROLES = ("analyst", "pm", "admin")


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    role: str


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def create_token(user_id: int, role: str) -> tuple[str, int]:
    """Returns (token, expires_in_seconds)."""
    ttl = get_settings().jwt_ttl_hours * 3600
    now = utcnow()
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, get_settings().jwt_secret, algorithm="HS256"), ttl


def _unauthorized(msg: str = "authentication required") -> AppError:
    return AppError(ErrorCode.UNAUTHORIZED, msg, 401)


def _user_from_token(token: str | None) -> CurrentUser:
    if not token:
        raise _unauthorized()
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
        uid = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as e:
        raise _unauthorized("invalid or expired token") from e
    with session_scope() as s:
        row = (
            s.execute(text("SELECT id, username, role, is_active FROM users WHERE id = :id"), {"id": uid})
            .mappings()
            .first()
        )
    if row is None or not row["is_active"]:
        raise _unauthorized("user not found or disabled")
    return CurrentUser(id=int(row["id"]), username=str(row["username"]), role=str(row["role"]))


def current_user(request: Request) -> CurrentUser:
    """Authorization: Bearer <jwt> only. Re-reads the user so deactivation takes effect immediately."""
    header = request.headers.get("authorization", "")
    return _user_from_token(header[7:] if header.lower().startswith("bearer ") else None)


def current_user_sse(request: Request) -> CurrentUser:
    """GET SSE endpoints only (EventSource cannot send headers): Bearer header or ?access_token=.
    nginx's log format drops query strings, so the token is not written to access logs."""
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else request.query_params.get("access_token")
    return _user_from_token(token)


def require_role(*roles: str) -> Callable[..., CurrentUser]:
    def dep(user: CurrentUser = Depends(current_user)) -> CurrentUser:
        if user.role not in roles:
            raise AppError(ErrorCode.FORBIDDEN, "insufficient role", 403, {"required": list(roles)})
        return user

    return dep
