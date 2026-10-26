"""US-02: personal/team watchlists, universe checks, 60-stock parse set."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from consensus.accounts import service
from consensus.core.auth import CurrentUser
from consensus.core.db import session_scope
from consensus.core.errors import AppError
from consensus.core.testing import factories
from consensus.core.watch import parse_set, team_set

pytestmark = pytest.mark.integration

API = "/api/v1"
ENQUEUE_PENDING = "consensus.pipeline.enqueue_pending"


def _error(resp) -> str:
    return resp.json()["error"]["code"]


def _personal(api, headers) -> dict:
    resp = api.get(f"{API}/watchlists/me", headers=headers)
    assert resp.status_code == 200
    return resp.json()


def _team(api, headers) -> dict:
    resp = api.get(f"{API}/watchlists/team", headers=headers)
    assert resp.status_code == 200
    return resp.json()


def test_my_watchlist_is_created_on_first_access(api, make_user, auth_headers):
    """AC5: first GET creates the personal list (is_team=false, empty items)."""
    user = make_user(role="analyst")
    body = _personal(api, auth_headers(user))
    assert body["name"] == "我的关注"
    assert body["is_team"] is False
    assert body["owner_id"] == user["id"]
    assert body["items"] == []
    assert body["parse_set_size"] == 0
    assert body["parse_limit"] == 60

    again = _personal(api, auth_headers(user))
    assert again["id"] == body["id"]


def test_team_watchlist_is_seeded(api, make_user, auth_headers):
    user = make_user(role="analyst")
    body = _team(api, auth_headers(user))
    assert body["name"] == "团队关注"
    assert body["is_team"] is True
    assert body["owner_id"] is None
    assert body["items"] == []
    assert body["parse_limit"] == 60


def test_add_item_to_my_watchlist_and_enqueue(api, make_user, auth_headers, fake_queue):
    """AC6: add a CSI 300 stock -> 200, item listed, enqueue_pending recorded."""
    user = make_user(role="analyst")
    headers = auth_headers(user)
    factories.stock("000333", "美的集团", in_csi300=True)
    watchlist = _personal(api, headers)

    resp = api.post(
        f"{API}/watchlists/{watchlist['id']}/items", headers=headers, json={"stock_code": "000333"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert [item["stock_code"] for item in body["items"]] == ["000333"]
    assert body["items"][0]["name"] == "美的集团"
    assert body["items"][0]["added_at"].endswith("Z")
    assert body["parse_set_size"] == 1
    assert fake_queue.names() == [ENQUEUE_PENDING]

    after = _personal(api, headers)
    assert [item["stock_code"] for item in after["items"]] == ["000333"]


def test_duplicate_add_is_noop_and_delete_is_idempotent(api, make_user, auth_headers, fake_queue):
    user = make_user(role="analyst")
    headers = auth_headers(user)
    factories.stock("000333", in_csi300=True)
    watchlist = _personal(api, headers)

    assert (
        api.post(
            f"{API}/watchlists/{watchlist['id']}/items", headers=headers, json={"stock_code": "000333"}
        ).status_code
        == 200
    )
    second = api.post(
        f"{API}/watchlists/{watchlist['id']}/items", headers=headers, json={"stock_code": "000333"}
    )
    assert second.status_code == 200
    assert len(second.json()["items"]) == 1
    # Only the first add grew the parse set.
    assert fake_queue.names() == [ENQUEUE_PENDING]

    removed = api.delete(f"{API}/watchlists/{watchlist['id']}/items/000333", headers=headers)
    assert removed.status_code == 204
    assert _personal(api, headers)["items"] == []
    # Removing a code that is not in the list is still 204.
    assert api.delete(f"{API}/watchlists/{watchlist['id']}/items/000333", headers=headers).status_code == 204


def test_add_item_rejects_unknown_and_non_universe_stocks(api, make_user, auth_headers):
    user = make_user(role="analyst")
    headers = auth_headers(user)
    factories.stock("600001", "未入选", in_csi300=False)
    watchlist = _personal(api, headers)

    missing = api.post(
        f"{API}/watchlists/{watchlist['id']}/items", headers=headers, json={"stock_code": "999999"}
    )
    assert missing.status_code == 404
    assert _error(missing) == "STOCK_NOT_FOUND"

    outside = api.post(
        f"{API}/watchlists/{watchlist['id']}/items", headers=headers, json={"stock_code": "600001"}
    )
    assert outside.status_code == 422
    assert _error(outside) == "NOT_IN_UNIVERSE"


def test_team_watchlist_requires_pm_or_admin(api, make_user, auth_headers):
    """AC7: analyst -> 403, pm -> 200."""
    analyst = make_user(role="analyst", username="alice")
    pm = make_user(role="pm", username="bob")
    factories.stock("000333", in_csi300=True)
    team = _team(api, auth_headers(analyst))

    denied = api.post(
        f"{API}/watchlists/{team['id']}/items",
        headers=auth_headers(analyst),
        json={"stock_code": "000333"},
    )
    assert denied.status_code == 403
    assert _error(denied) == "FORBIDDEN"
    assert (
        api.delete(f"{API}/watchlists/{team['id']}/items/000333", headers=auth_headers(analyst)).status_code
        == 403
    )

    allowed = api.post(
        f"{API}/watchlists/{team['id']}/items", headers=auth_headers(pm), json={"stock_code": "000333"}
    )
    assert allowed.status_code == 200
    assert [item["stock_code"] for item in allowed.json()["items"]] == ["000333"]

    assert (
        api.delete(f"{API}/watchlists/{team['id']}/items/000333", headers=auth_headers(pm)).status_code == 204
    )


def test_parse_set_limit_and_existing_stock(api, make_user, auth_headers):
    """AC8: 60 stocks already in the parse set -> 61st is 409; a stock already in the set is fine."""
    analyst = make_user(role="analyst", username="alice")
    headers = auth_headers(analyst)
    for i in range(1, 61):
        code = f"{i:06d}"
        factories.stock(code, f"股票{i}", in_csi300=True)
        factories.watch(code, team=True)
    factories.stock("000061", "第61只", in_csi300=True)
    assert len(parse_set()) == 60

    personal = _personal(api, headers)
    over_limit = api.post(
        f"{API}/watchlists/{personal['id']}/items", headers=headers, json={"stock_code": "000061"}
    )
    assert over_limit.status_code == 409
    assert _error(over_limit) == "WATCHLIST_PARSE_LIMIT"

    existing = api.post(
        f"{API}/watchlists/{personal['id']}/items", headers=headers, json={"stock_code": "000001"}
    )
    assert existing.status_code == 200
    assert existing.json()["parse_set_size"] == 60
    assert "000001" in [item["stock_code"] for item in existing.json()["items"]]


def test_cannot_touch_someone_elses_personal_watchlist(api, make_user, auth_headers):
    """Edge: other users' personal lists -> 404 for both add and delete (even for admin)."""
    alice = make_user(role="analyst", username="alice")
    bob = make_user(role="pm", username="bob")
    admin = make_user(role="admin", username="root")
    factories.stock("000333", in_csi300=True)
    alice_list = _personal(api, auth_headers(alice))
    assert (
        api.post(
            f"{API}/watchlists/{alice_list['id']}/items",
            headers=auth_headers(alice),
            json={"stock_code": "000333"},
        ).status_code
        == 200
    )

    for other in (bob, admin):
        add = api.post(
            f"{API}/watchlists/{alice_list['id']}/items",
            headers=auth_headers(other),
            json={"stock_code": "000333"},
        )
        assert add.status_code == 404
        assert _error(add) == "WATCHLIST_NOT_FOUND"
        delete = api.delete(f"{API}/watchlists/{alice_list['id']}/items/000333", headers=auth_headers(other))
        assert delete.status_code == 404
        assert _error(delete) == "WATCHLIST_NOT_FOUND"


def test_unknown_watchlist_is_404(api, make_user, auth_headers):
    user = make_user(role="admin")
    headers = auth_headers(user)
    assert (
        api.post(f"{API}/watchlists/999999/items", headers=headers, json={"stock_code": "000333"}).status_code
        == 404
    )
    assert api.delete(f"{API}/watchlists/999999/items/000333", headers=headers).status_code == 404


def test_missing_team_watchlist_row_fails_loudly(api, make_user, auth_headers):
    """The add transaction needs the team row as its global mutex; missing seed row must not be silent."""
    user = make_user(role="pm", username="bob")
    headers = auth_headers(user)
    personal = _personal(api, headers)
    factories.stock("000333", in_csi300=True)
    try:
        with session_scope() as s:
            s.execute(text("DELETE FROM watchlists WHERE is_team = 1"))

        resp = api.post(
            f"{API}/watchlists/{personal['id']}/items", headers=headers, json={"stock_code": "000333"}
        )
        assert resp.status_code == 500
        assert _error(resp) == "INTERNAL_ERROR"
    finally:
        # The shared mysql fixture keeps the seeded team list between tests; restore it.
        with session_scope() as s:
            s.execute(
                text("INSERT IGNORE INTO watchlists (owner_id, is_team, name) VALUES (NULL, 1, '团队关注')")
            )


def test_concurrent_adds_at_the_limit_only_one_succeeds(api, make_user, auth_headers):
    """Edge: two threads add the 60th and 61st distinct stocks -> exactly one succeeds."""
    pm = make_user(role="pm", username="bob")
    for i in range(1, 60):
        code = f"{i:06d}"
        factories.stock(code, f"股票{i}", in_csi300=True)
        factories.watch(code, team=True)
    factories.stock("000060", "第60只", in_csi300=True)
    factories.stock("000061", "第61只", in_csi300=True)
    assert len(parse_set()) == 59
    team = _team(api, auth_headers(pm))
    actor = CurrentUser(id=pm["id"], username=pm["username"], role="pm")

    barrier = threading.Barrier(2)

    def add(code: str) -> str:
        barrier.wait()
        try:
            service.add_watchlist_item(actor, team["id"], code)
            return "ok"
        except AppError as e:
            return str(e.code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result() for f in [pool.submit(add, "000060"), pool.submit(add, "000061")]]

    assert sorted(results) == ["WATCHLIST_PARSE_LIMIT", "ok"]
    assert len(parse_set()) == 60
    assert len(team_set()) == 60
