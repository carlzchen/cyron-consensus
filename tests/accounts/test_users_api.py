"""US-01: user management under /users (admin only) and account deactivation/unlock."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration

API = "/api/v1"
ADMIN_PASSWORD = "admin-pass-123"
NEW_PASSWORD = "new-pass-12345"


def _login(api, username: str, password: str):
    return api.post(f"{API}/auth/login", json={"username": username, "password": password})


def _admin(api, make_user, auth_headers):
    user = make_user(role="admin", username="admin", password=ADMIN_PASSWORD)
    return user, auth_headers(user)


def _error(resp) -> str:
    return resp.json()["error"]["code"]


def test_list_users_forbidden_for_analyst(api, make_user, auth_headers):
    analyst = make_user(role="analyst")
    resp = api.get(f"{API}/users", headers=auth_headers(analyst))
    assert resp.status_code == 403
    assert _error(resp) == "FORBIDDEN"


def test_list_users_admin_returns_page(api, make_user, auth_headers):
    """AC3: analyst -> 403, admin -> paged result."""
    _, headers = _admin(api, make_user, auth_headers)
    make_user(role="analyst", username="alice")
    make_user(role="pm", username="bob")

    resp = api.get(f"{API}/users", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["page"] == 1
    assert body["size"] == 20
    assert body["total"] >= 3
    assert {"admin", "alice", "bob"} <= {u["username"] for u in body["items"]}
    sample = next(u for u in body["items"] if u["username"] == "alice")
    assert set(sample) == {
        "id",
        "username",
        "display_name",
        "role",
        "is_active",
        "locked_until",
        "created_at",
    }
    assert sample["is_active"] is True
    assert sample["locked_until"] is None
    assert sample["created_at"].endswith("Z")

    page2 = api.get(f"{API}/users?page=2&size=2", headers=headers)
    assert page2.status_code == 200
    assert page2.json()["page"] == 2
    assert page2.json()["size"] == 2
    assert len(page2.json()["items"]) <= 2


def test_create_user_duplicate_username_is_case_insensitive(api, make_user, auth_headers):
    """AC4: existing alice, POST Alice -> 409 USERNAME_TAKEN."""
    _, headers = _admin(api, make_user, auth_headers)
    make_user(role="analyst", username="alice")
    resp = api.post(
        f"{API}/users",
        headers=headers,
        json={
            "username": "Alice",
            "display_name": "Alice",
            "password": "password123",
            "role": "analyst",
        },
    )
    assert resp.status_code == 409
    assert _error(resp) == "USERNAME_TAKEN"


def test_create_user_stores_lowercase_and_can_login(api, make_user, auth_headers):
    _, headers = _admin(api, make_user, auth_headers)
    resp = api.post(
        f"{API}/users",
        headers=headers,
        json={
            "username": "Carol",
            "display_name": "Carol Chen",
            "password": "password123",
            "role": "pm",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["username"] == "carol"
    assert body["display_name"] == "Carol Chen"
    assert body["role"] == "pm"
    assert body["is_active"] is True
    assert body["locked_until"] is None

    login = _login(api, "carol", "password123")
    assert login.status_code == 200
    assert login.json()["user"]["id"] == body["id"]


def test_create_user_validation_error(api, make_user, auth_headers):
    _, headers = _admin(api, make_user, auth_headers)
    resp = api.post(
        f"{API}/users",
        headers=headers,
        json={"username": "x", "display_name": "X", "password": "short", "role": "analyst"},
    )
    assert resp.status_code == 422
    assert _error(resp) == "VALIDATION_ERROR"


def test_create_user_password_limit_is_72_bytes(api, make_user, auth_headers):
    """bcrypt accepts at most 72 bytes: 72 is fine (even in UTF-8), 73 is a 422 not a 500."""
    _, headers = _admin(api, make_user, auth_headers)
    ok = api.post(
        f"{API}/users",
        headers=headers,
        json={
            "username": "bytes72",
            "display_name": "72 bytes",
            "password": "密" * 24,  # 24 * 3 = 72 bytes
            "role": "analyst",
        },
    )
    assert ok.status_code == 201
    assert _login(api, "bytes72", "密" * 24).status_code == 200

    too_long = api.post(
        f"{API}/users",
        headers=headers,
        json={
            "username": "bytes73",
            "display_name": "73 bytes",
            "password": "a" * 73,
            "role": "analyst",
        },
    )
    assert too_long.status_code == 422
    assert _error(too_long) == "VALIDATION_ERROR"

    multibyte = api.post(
        f"{API}/users",
        headers=headers,
        json={
            "username": "bytes75",
            "display_name": "75 bytes",
            "password": "密" * 25,  # 75 bytes but only 25 characters
            "role": "analyst",
        },
    )
    assert multibyte.status_code == 422
    assert _error(multibyte) == "VALIDATION_ERROR"


def test_update_user_password_limit_is_72_bytes(api, make_user, auth_headers):
    _, headers = _admin(api, make_user, auth_headers)
    target = make_user(role="analyst", username="alice", password="secret-123")
    too_long = api.patch(f"{API}/users/{target['id']}", headers=headers, json={"password": "a" * 73})
    assert too_long.status_code == 422
    assert _error(too_long) == "VALIDATION_ERROR"
    # The old password still works.
    assert _login(api, "alice", "secret-123").status_code == 200

    ok = api.patch(f"{API}/users/{target['id']}", headers=headers, json={"password": "a" * 72})
    assert ok.status_code == 200
    assert _login(api, "alice", "a" * 72).status_code == 200


def test_update_user_fields(api, make_user, auth_headers):
    _, headers = _admin(api, make_user, auth_headers)
    target = make_user(role="analyst", username="alice", password="secret-123")
    resp = api.patch(
        f"{API}/users/{target['id']}",
        headers=headers,
        json={"display_name": "Alice A.", "role": "pm", "password": NEW_PASSWORD},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["display_name"] == "Alice A."
    assert body["role"] == "pm"

    assert _login(api, "alice", "secret-123").status_code == 401
    assert _login(api, "alice", NEW_PASSWORD).status_code == 200


def test_update_missing_user_404(api, make_user, auth_headers):
    _, headers = _admin(api, make_user, auth_headers)
    resp = api.patch(f"{API}/users/999999", headers=headers, json={"display_name": "Ghost"})
    assert resp.status_code == 404
    assert _error(resp) == "USER_NOT_FOUND"


def test_update_user_empty_body_422(api, make_user, auth_headers):
    _, headers = _admin(api, make_user, auth_headers)
    target = make_user(role="analyst")
    resp = api.patch(f"{API}/users/{target['id']}", headers=headers, json={})
    assert resp.status_code == 422
    assert _error(resp) == "VALIDATION_ERROR"


def test_admin_cannot_deactivate_or_demote_self(api, make_user, auth_headers):
    admin, headers = _admin(api, make_user, auth_headers)
    deactivate = api.patch(f"{API}/users/{admin['id']}", headers=headers, json={"is_active": False})
    assert deactivate.status_code == 422
    assert _error(deactivate) == "VALIDATION_ERROR"
    assert deactivate.json()["error"]["details"]["reason"] == "self"

    demote = api.patch(f"{API}/users/{admin['id']}", headers=headers, json={"role": "analyst"})
    assert demote.status_code == 422
    assert demote.json()["error"]["details"]["reason"] == "self"

    # Keeping the admin role on yourself is allowed.
    keep = api.patch(f"{API}/users/{admin['id']}", headers=headers, json={"role": "admin"})
    assert keep.status_code == 200


def test_admin_can_deactivate_another_user_and_old_token_is_rejected(api, make_user, auth_headers):
    """Edge: disabled user -> old token on /me is 401."""
    _, headers = _admin(api, make_user, auth_headers)
    target = make_user(role="analyst", username="alice", password="secret-123")
    login = _login(api, "alice", "secret-123")
    token = login.json()["access_token"]

    resp = api.patch(f"{API}/users/{target['id']}", headers=headers, json={"is_active": False})
    assert resp.status_code == 200
    assert resp.json()["is_active"] is False

    me = api.get(f"{API}/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 401
    assert _error(me) == "UNAUTHORIZED"

    assert _login(api, "alice", "secret-123").status_code == 403


def test_unlock_clears_lock(api, make_user, auth_headers):
    """Edge: PATCH unlock=true clears failed_logins and locked_until."""
    _, headers = _admin(api, make_user, auth_headers)
    target = make_user(role="analyst", username="alice", password="secret-123")
    for _ in range(5):
        assert _login(api, "alice", "wrong-password").status_code == 401
    assert _login(api, "alice", "secret-123").status_code == 423

    resp = api.patch(f"{API}/users/{target['id']}", headers=headers, json={"unlock": True})
    assert resp.status_code == 200
    assert resp.json()["locked_until"] is None
    assert _login(api, "alice", "secret-123").status_code == 200


def test_users_endpoints_require_admin(api, make_user, auth_headers):
    pm = make_user(role="pm")
    assert (
        api.post(
            f"{API}/users",
            headers=auth_headers(pm),
            json={"username": "dave", "display_name": "Dave", "password": "password123", "role": "analyst"},
        ).status_code
        == 403
    )
    assert (
        api.patch(f"{API}/users/{pm['id']}", headers=auth_headers(pm), json={"display_name": "x"}).status_code
        == 403
    )
