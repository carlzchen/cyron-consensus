"""GET /stocks/{code}/unique-views (contracts/openapi.yaml x-module: changes)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from consensus.changes.tasks import changes_report

from . import helpers

pytestmark = pytest.mark.integration

STOCK = "000333"


def _auth(make_user: Any, auth_headers: Any) -> dict[str, str]:
    return auth_headers(make_user("analyst"))


def test_unique_views_end_to_end(
    mysql: str,
    milvus: Any,
    fake_models: Any,
    api_client: Any,
    make_user: Any,
    auth_headers: Any,
    time_machine: Any,
) -> None:
    """AC3: a point with no similar other-broker point is unique and returned by the endpoint."""
    time_machine.move_to("2026-10-26 04:00:00+00:00", tick=False)
    own = helpers.factories.broker("国信证券")
    other = helpers.factories.broker("中信证券")

    other_report = helpers.make_report(STOCK, other, date(2026, 8, 20))
    other_info = {
        "report_id": other_report,
        "stock_code": STOCK,
        "broker_id": other,
        "report_date": date(2026, 8, 20),
    }
    other_point = helpers.seed_point(other_report, 0, "bull", "渠道库存见底", page=1)
    helpers.index_point(milvus, fake_models, other_point, other_info, "bull", "渠道库存见底")

    new_report = helpers.make_report(STOCK, own, date(2026, 9, 10))
    new_info = {
        "report_id": new_report,
        "stock_code": STOCK,
        "broker_id": own,
        "report_date": date(2026, 9, 10),
    }
    unique_point = helpers.seed_point(new_report, 0, "bull", "公司发布新一代产品", page=2)
    helpers.index_point(milvus, fake_models, unique_point, new_info, "bull", "公司发布新一代产品")
    shared_point = helpers.seed_point(new_report, 1, "bull", "渠道库存见底", page=3)
    helpers.index_point(milvus, fake_models, shared_point, new_info, "bull", "渠道库存见底")
    helpers.flush(milvus)

    fake_models.rerank_fn = lambda q, d: 0.95 if q == d else 0.1
    changes_report.run(report_id=new_report)

    headers = _auth(make_user, auth_headers)
    resp = api_client.get("/api/v1/stocks/000333/unique-views", headers=headers)
    assert resp.status_code == 200
    items = resp.json()
    assert [i["point_id"] for i in items] == [unique_point]
    item = items[0]
    assert item["report_id"] == new_report
    assert item["broker_id"] == own
    assert item["broker_name"] == "国信证券"
    assert item["report_date"] == "2026-09-10"
    assert item["kind"] == "bull"
    assert item["text"] == "公司发布新一代产品"
    assert item["quote"] == "公司发布新一代产品"
    assert item["page"] == 2


def test_unique_views_auth_and_unknown_stock(
    mysql: str, api_client: Any, make_user: Any, auth_headers: Any
) -> None:
    unauthenticated = api_client.get("/api/v1/stocks/000333/unique-views")
    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["error"]["code"] == "UNAUTHORIZED"

    headers = _auth(make_user, auth_headers)
    missing = api_client.get("/api/v1/stocks/000001/unique-views", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "STOCK_NOT_FOUND"


def test_unique_views_days_filter_and_desc_order(
    mysql: str, api_client: Any, make_user: Any, auth_headers: Any, time_machine: Any
) -> None:
    time_machine.move_to("2026-10-26 04:00:00+00:00", tick=False)
    helpers.factories.stock(STOCK)
    broker = helpers.factories.broker("国信证券")

    old_report = helpers.make_report(STOCK, broker, date(2026, 5, 1))
    old_point = helpers.seed_point(old_report, 0, "bull", "旧独家观点", page=1)
    helpers.seed_change_row(old_point, old_report, is_unique_view=True)

    recent_report = helpers.make_report(STOCK, broker, date(2026, 9, 10))
    recent_point = helpers.seed_point(recent_report, 0, "catalyst", "新独家观点", page=2)
    helpers.seed_change_row(recent_point, recent_report, is_unique_view=True)

    not_unique_report = helpers.make_report(STOCK, broker, date(2026, 9, 12))
    not_unique_point = helpers.seed_point(not_unique_report, 0, "bull", "普通观点", page=2)
    helpers.seed_change_row(not_unique_point, not_unique_report, is_unique_view=False)

    headers = _auth(make_user, auth_headers)
    default = api_client.get("/api/v1/stocks/000333/unique-views", headers=headers)
    assert default.status_code == 200
    assert [i["point_id"] for i in default.json()] == [recent_point]

    wider = api_client.get("/api/v1/stocks/000333/unique-views?days=365", headers=headers)
    assert wider.status_code == 200
    assert [i["point_id"] for i in wider.json()] == [recent_point, old_point]
