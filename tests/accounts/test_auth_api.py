"""US-01: POST /auth/login, GET /me (README rules incl. 评审修订)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import time_machine

pytestmark = pytest.mark.integration

API = "/api/v1"


def _login(api, username: str, password: str):
    return api.post(f"{API}/auth/login", json={"username": username, "password": password})


def _error(resp) -> str:
    return resp.json()["error"]["code"]


def test_login_success_and_me(api, make_user):
    user = make_user(role="analyst", username="alice", password="secret-123")
    resp = _login(api, "alice", "secret-123")
    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] > 0
    assert body["access_token"]
    assert body["user"]["role"] == "analyst"
    assert body["user"]["username"] == "alice"
    assert body["user"]["id"] == user["id"]

    me = api.get(f"{API}/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    assert me.json()["role"] == "analyst"
    assert me.json()["id"] == user["id"]
    assert me.json()["display_name"] == "alice"


def test_login_username_is_case_insensitive(api, make_user):
    make_user(role="analyst", username="alice", password="secret-123")
    assert _login(api, "ALICE", "secret-123").status_code == 200


def test_login_unknown_user_401(api):
    resp = _login(api, "nobody", "whatever-123")
    assert resp.status_code == 401
    assert _error(resp) == "INVALID_CREDENTIALS"


def test_login_wrong_password_401(api, make_user):
    make_user(role="analyst", username="alice", password="secret-123")
    resp = _login(api, "alice", "wrong-password")
    assert resp.status_code == 401
    assert _error(resp) == "INVALID_CREDENTIALS"


def test_login_disabled_account_403(api, make_user):
    make_user(role="analyst", username="alice", password="secret-123", is_active=False)
    resp = _login(api, "alice", "secret-123")
    assert resp.status_code == 403
    assert _error(resp) == "ACCOUNT_DISABLED"


def test_five_failures_lock_account_for_15_minutes(api, make_user):
    """AC2: 5x 401, 6th (even with the right password) 423, +16 min -> 200."""
    make_user(role="analyst", username="alice", password="secret-123")
    start = datetime(2026, 11, 1, 3, 0, tzinfo=UTC)
    with time_machine.travel(start, tick=False):
        for _ in range(5):
            resp = _login(api, "alice", "wrong-password")
            assert resp.status_code == 401
            assert _error(resp) == "INVALID_CREDENTIALS"

        locked = _login(api, "alice", "secret-123")
        assert locked.status_code == 423
        assert _error(locked) == "ACCOUNT_LOCKED"
        locked_until = datetime.fromisoformat(
            locked.json()["error"]["details"]["locked_until"].replace("Z", "+00:00")
        )
        assert locked_until == datetime(2026, 11, 1, 3, 15, tzinfo=UTC)

    with time_machine.travel(datetime(2026, 11, 1, 3, 16, tzinfo=UTC), tick=False):
        resp = _login(api, "alice", "secret-123")
    assert resp.status_code == 200


def test_successful_login_resets_failure_counter(api, make_user):
    make_user(role="analyst", username="alice", password="secret-123")
    for _ in range(4):
        assert _login(api, "alice", "wrong-password").status_code == 401
    assert _login(api, "alice", "secret-123").status_code == 200
    # A fresh run of 5 failures is needed to lock again.
    for _ in range(4):
        assert _login(api, "alice", "wrong-password").status_code == 401
    assert _login(api, "alice", "secret-123").status_code == 200


def test_login_rate_limit_checked_before_credentials(api, make_user):
    """评审修订 ①: >20 attempts per 60 s from one IP -> 429 even for an existing account."""
    make_user(role="analyst", username="alice", password="secret-123")
    codes = [_error(_login(api, "alice", "wrong-password")) for _ in range(20)]
    assert set(codes) <= {"INVALID_CREDENTIALS", "ACCOUNT_LOCKED"}
    limited = _login(api, "alice", "secret-123")
    assert limited.status_code == 429
    assert _error(limited) == "RATE_LIMITED"


def test_me_requires_token(api):
    assert api.get(f"{API}/me").status_code == 401


def test_password_longer_than_72_bytes_is_422(api, make_user):
    """bcrypt caps input at 72 bytes; login must reject longer passwords with 422, not 500."""
    make_user(role="analyst", username="alice", password="a" * 72)
    too_long = _login(api, "alice", "a" * 73)
    assert too_long.status_code == 422
    assert _error(too_long) == "VALIDATION_ERROR"

    assert _login(api, "alice", "a" * 72).status_code == 200


def _login_state(user_id: int) -> dict:
    from sqlalchemy import text

    from consensus.core.db import session_scope

    with session_scope() as s:
        row = (
            s.execute(text("SELECT failed_logins, locked_until FROM users WHERE id = :id"), {"id": user_id})
            .mappings()
            .one()
        )
        return dict(row)


def test_disabled_user_wrong_password_increments_counter(api, make_user):
    """Password verification happens before the is_active check, so wrong passwords keep counting."""
    user = make_user(role="analyst", username="alice", password="secret-123", is_active=False)
    for _ in range(3):
        assert _login(api, "alice", "wrong-password").status_code == 401
    state = _login_state(user["id"])
    assert state["failed_logins"] == 3
    # Correct password on a disabled (but not locked) account is still 403.
    assert _login(api, "alice", "secret-123").status_code == 403


def test_locked_account_wrong_password_does_not_increment(api, make_user):
    """While locked, the lock check short-circuits before password verification (no counter growth)."""
    user = make_user(role="analyst", username="alice", password="secret-123")
    for _ in range(5):
        assert _login(api, "alice", "wrong-password").status_code == 401
    assert _login_state(user["id"])["failed_logins"] == 5

    locked = _login(api, "alice", "wrong-password")
    assert locked.status_code == 423
    assert _error(locked) == "ACCOUNT_LOCKED"
    assert _login_state(user["id"])["failed_logins"] == 5
