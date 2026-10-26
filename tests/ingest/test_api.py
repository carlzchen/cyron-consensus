"""GET /stocks and GET /stocks/{code} (contracts/openapi.yaml)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from consensus.core.db import session_scope
from consensus.core.testing import factories

pytestmark = pytest.mark.integration


def _seed() -> None:
    factories.stock("000333", "美的集团", in_csi300=True, industry="白色家电")
    factories.stock("600001", "美的电器", in_csi300=False, industry=None)
    factories.stock("000001", "平安银行", in_csi300=True, industry="银行")
    with session_scope() as s:
        s.execute(text("UPDATE stocks SET csi300_weight = 1.573 WHERE code = '000333'"))
        s.execute(text("UPDATE stocks SET csi300_weight = 0.453 WHERE code = '000001'"))


def _headers(make_user, auth_headers):
    return auth_headers(make_user("analyst"))


def test_ac7_search_by_name_returns_csi300_first(mysql, api_client, make_user, auth_headers):
    _seed()
    response = api_client.get(
        "/api/v1/stocks", params={"q": "美的"}, headers=_headers(make_user, auth_headers)
    )
    assert response.status_code == 200
    body = response.json()
    assert [item["code"] for item in body["items"]] == ["000333", "600001"]
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["size"] == 20
    first = body["items"][0]
    assert first["name"] == "美的集团"
    assert first["exchange"] == "SZ"
    assert first["in_csi300"] is True
    assert first["csi300_weight"] == "1.573"
    assert body["items"][1]["csi300_weight"] is None


def test_search_by_code_prefix(mysql, api_client, make_user, auth_headers):
    _seed()
    response = api_client.get(
        "/api/v1/stocks", params={"q": "0003"}, headers=_headers(make_user, auth_headers)
    )
    assert response.status_code == 200
    assert [item["code"] for item in response.json()["items"]] == ["000333"]


def test_filter_csi300_and_sort_by_code(mysql, api_client, make_user, auth_headers):
    _seed()
    response = api_client.get(
        "/api/v1/stocks", params={"in_csi300": "true"}, headers=_headers(make_user, auth_headers)
    )
    assert response.status_code == 200
    assert [item["code"] for item in response.json()["items"]] == ["000001", "000333"]
    response = api_client.get(
        "/api/v1/stocks", params={"in_csi300": "false"}, headers=_headers(make_user, auth_headers)
    )
    assert [item["code"] for item in response.json()["items"]] == ["600001"]


def test_pagination(mysql, api_client, make_user, auth_headers):
    _seed()
    headers = _headers(make_user, auth_headers)
    page1 = api_client.get("/api/v1/stocks", params={"page": 1, "size": 2}, headers=headers).json()
    page2 = api_client.get("/api/v1/stocks", params={"page": 2, "size": 2}, headers=headers).json()
    assert page1["total"] == 3
    assert [i["code"] for i in page1["items"]] == ["000001", "000333"]
    assert [i["code"] for i in page2["items"]] == ["600001"]
    assert page1["size"] == 2
    assert page2["page"] == 2


def test_get_one_stock(mysql, api_client, make_user, auth_headers):
    _seed()
    response = api_client.get("/api/v1/stocks/000333", headers=_headers(make_user, auth_headers))
    assert response.status_code == 200
    assert response.json() == {
        "code": "000333",
        "name": "美的集团",
        "exchange": "SZ",
        "industry": "白色家电",
        "in_csi300": True,
        "csi300_weight": "1.573",
    }


def test_unknown_stock_is_404(mysql, api_client, make_user, auth_headers):
    """edge: GET /stocks/999999 -> 404 STOCK_NOT_FOUND."""
    _seed()
    response = api_client.get("/api/v1/stocks/999999", headers=_headers(make_user, auth_headers))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "STOCK_NOT_FOUND"


def test_requires_authentication(mysql, api_client):
    _seed()
    response = api_client.get("/api/v1/stocks", params={"q": "美的"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
