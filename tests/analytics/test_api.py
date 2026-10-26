"""T04: analytics HTTP API (consensus, history, first movers, revision feed).

These tests talk to MySQL + Redis (testcontainers / shared server), so they are integration
tests. Data is inserted directly with consensus.core.testing.factories.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
import time_machine

from consensus.core.testing import factories

pytestmark = pytest.mark.integration

TODAY = "2026-10-26"


def _weekdays(start: date, count: int) -> list[date]:
    out: list[date] = []
    d = start
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _seed_three_brokers() -> dict[str, str]:
    """000333 with FY2026-2028 eps snapshots and three reports inside the 90-day window."""
    factories.stock("000333", "美的集团")
    names = ["国信证券", "中信证券", "招商证券"]
    report_ids = ["AP000000000000000001", "AP000000000000000002", "AP000000000000000003"]
    report_dates = [date(2026, 10, 20), date(2026, 10, 10), date(2026, 9, 30)]
    values = [("6.0", "7.0", "8.0"), ("6.2", "7.2", "8.2"), ("6.4", "7.4", "8.4")]
    for name, rid, rdate, vals in zip(names, report_ids, report_dates, values, strict=True):
        broker_id = factories.broker(name)
        factories.report(
            "000333",
            broker_id,
            report_id=rid,
            report_date=rdate,
            title=f"{name}美的集团点评",
            target_price=Decimal("75.5"),
        )
        for fy, value in zip((2026, 2027, 2028), vals, strict=True):
            factories.forecast(rid, fiscal_year=fy, value=value)
    for fy, mean in zip((2026, 2027, 2028), ("6.2", "7.2", "8.2"), strict=True):
        factories.snapshot("000333", date(2026, 10, 24), mean, fiscal_year=fy)
    return {"report_ids": report_ids}


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_consensus_rows_and_brokers(mysql, redis, api_client, make_user, auth_headers):
    """AC1: 3 rows FY2026-2028, 3 brokers sorted by report_date desc, Decimals as strings."""
    seeds = _seed_three_brokers()
    user = make_user("analyst")
    resp = api_client.get("/api/v1/stocks/000333/consensus", headers=auth_headers(user))
    assert resp.status_code == 200
    body = resp.json()

    assert body["stock"]["code"] == "000333"
    assert body["stock"]["name"] == "美的集团"
    assert body["metric"] == "eps"
    assert body["asof_date"] == TODAY
    assert body["fy1"] == 2026

    assert [r["fiscal_year"] for r in body["rows"]] == [2026, 2027, 2028]
    assert all(isinstance(r["mean"], str) for r in body["rows"])
    assert body["rows"][0]["mean"] == "6.2"
    assert body["rows"][0]["asof_date"] == "2026-10-24"

    assert [b["report_id"] for b in body["brokers"]] == seeds["report_ids"]
    report_dates = [b["report_date"] for b in body["brokers"]]
    assert report_dates == sorted(report_dates, reverse=True)
    first = body["brokers"][0]
    assert first["broker_name"] == "国信证券"
    assert first["target_price"] == "75.5"
    assert [(f["fiscal_year"], Decimal(f["value"])) for f in first["forecasts"]] == [
        (2026, Decimal("6")),
        (2027, Decimal("7")),
        (2028, Decimal("8")),
    ]
    assert all(isinstance(f["value"], str) for f in first["forecasts"])


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_consensus_prefers_pdf_forecast(mysql, redis, api_client, make_user, auth_headers):
    """Same report / fiscal year: source=pdf wins over eastmoney."""
    factories.stock("000333")
    broker_id = factories.broker("国信证券")
    rid = factories.report("000333", broker_id, report_id="AP000000000000000010")
    factories.forecast(rid, fiscal_year=2026, value="6.0", source="eastmoney")
    factories.forecast(rid, fiscal_year=2026, value="6.1", source="pdf")
    factories.snapshot("000333", date(2026, 10, 26), "6.1", fiscal_year=2026)
    user = make_user()

    body = api_client.get("/api/v1/stocks/000333/consensus", headers=auth_headers(user)).json()
    assert body["brokers"][0]["forecasts"] == [{"fiscal_year": 2026, "value": "6.1", "source": "pdf"}]


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_consensus_broker_window_boundary_and_same_day_latest(
    mysql, redis, api_client, make_user, auth_headers
):
    """Report exactly 90 days back is excluded; same broker + same day keeps the larger report_id."""
    factories.stock("000333")
    outside = factories.broker("边界外证券")
    factories.report("000333", outside, report_id="AP000000000000000301", report_date=date(2026, 7, 28))
    inside = factories.broker("边界内证券")
    factories.report("000333", inside, report_id="AP000000000000000302", report_date=date(2026, 7, 29))
    same_day = factories.broker("同日证券")
    factories.report("000333", same_day, report_id="AP000000000000000303", report_date=date(2026, 10, 16))
    factories.report("000333", same_day, report_id="AP000000000000000304", report_date=date(2026, 10, 16))
    user = make_user()

    body = api_client.get("/api/v1/stocks/000333/consensus", headers=auth_headers(user)).json()
    assert [b["broker_name"] for b in body["brokers"]] == ["同日证券", "边界内证券"]
    assert body["brokers"][0]["report_id"] == "AP000000000000000304"


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_consensus_second_request_is_cached(mysql, redis, api_client, make_user, auth_headers, monkeypatch):
    """AC2: the second request is served from Redis (the DB loader runs once)."""
    from consensus.analytics import queries

    _seed_three_brokers()
    user = make_user()
    calls: list[tuple[str, str, date]] = []
    original = queries.consensus

    def counting(stock_code: str, metric: str, asof: date):
        calls.append((stock_code, metric, asof))
        return original(stock_code, metric, asof)

    monkeypatch.setattr(queries, "consensus", counting)

    headers = auth_headers(user)
    first = api_client.get("/api/v1/stocks/000333/consensus", headers=headers)
    second = api_client.get("/api/v1/stocks/000333/consensus", headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(calls) == 1


def test_consensus_history_ascending_points(mysql, api_client, make_user, auth_headers):
    """AC3: history points are ascending and respect the date filters."""
    factories.stock("000333")
    for day, mean in [
        (date(2026, 10, 1), "6.0"),
        (date(2026, 10, 2), "6.1"),
        (date(2026, 10, 3), "6.2"),
        (date(2026, 10, 10), "6.5"),
    ]:
        factories.snapshot("000333", day, mean, fiscal_year=2026)
    user = make_user()

    resp = api_client.get(
        "/api/v1/stocks/000333/consensus/history",
        params={
            "fiscal_year": 2026,
            "date_from": "2026-10-01",
            "date_to": "2026-10-03",
        },
        headers=auth_headers(user),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["stock_code"] == "000333"
    assert body["metric"] == "eps"
    assert body["fiscal_year"] == 2026
    assert [p["asof_date"] for p in body["points"]] == [
        "2026-10-01",
        "2026-10-02",
        "2026-10-03",
    ]
    assert [p["mean"] for p in body["points"]] == ["6", "6.1", "6.2"]
    assert all(isinstance(p["mean"], str) for p in body["points"])


def _seed_revision(stock_code: str, name: str, event_date: date, broker_name: str):
    factories.stock(stock_code, name, in_csi300=stock_code in {"000333", "000001"})
    broker_id = factories.broker(broker_name)
    rid = factories.report(
        stock_code,
        broker_id,
        report_id=f"AP{stock_code}{event_date:%Y%m%d}",
        report_date=event_date,
        title=f"{name}评级/盈利预测调整",
    )
    factories.revision(
        rid,
        kind="eps_revision",
        direction="up",
        metric="eps",
        fiscal_year=2026,
        old="6.0",
        new="6.3",
        change_pct="0.05",
        event_date=event_date,
    )
    return rid


def test_revisions_scope_and_pagination(mysql, api_client, make_user, auth_headers):
    """AC4: me = personal ∪ team, team = team, all = CSI 300; newest first; paged."""
    user = make_user("analyst")
    _seed_revision("000333", "美的集团", date(2026, 10, 20), "国信证券")
    _seed_revision("600519", "贵州茅台", date(2026, 10, 22), "中信证券")
    _seed_revision("000001", "平安银行", date(2026, 10, 24), "招商证券")
    _seed_revision("000002", "万科A", date(2026, 10, 21), "海通证券")
    factories.watch("000333", team=True)
    factories.watch("600519", user_id=user["id"])
    headers = auth_headers(user)

    me = api_client.get("/api/v1/revisions", params={"scope": "me"}, headers=headers)
    assert me.status_code == 200
    me_body = me.json()
    assert me_body["total"] == 2
    assert [i["stock_code"] for i in me_body["items"]] == ["600519", "000333"]
    assert me_body["page"] == 1
    assert me_body["size"] == 20
    item = me_body["items"][0]
    assert item["stock_code"] == "600519"
    assert item["stock_name"] == "贵州茅台"
    assert item["broker_name"] == "中信证券"
    assert item["title"] == "贵州茅台评级/盈利预测调整"
    assert item["change_pct"] == "0.05"
    assert item["metric"] == "eps"
    assert item["fiscal_year"] == 2026

    team = api_client.get("/api/v1/revisions", params={"scope": "team"}, headers=headers)
    assert [i["stock_code"] for i in team.json()["items"]] == ["000333"]
    assert team.json()["total"] == 1

    all_scope = api_client.get("/api/v1/revisions", params={"scope": "all"}, headers=headers)
    assert [i["stock_code"] for i in all_scope.json()["items"]] == ["000001", "000333"]
    assert all_scope.json()["total"] == 2

    page2 = api_client.get(
        "/api/v1/revisions",
        params={"scope": "all", "page": 2, "size": 1},
        headers=headers,
    )
    assert page2.json()["total"] == 2
    assert page2.json()["page"] == 2
    assert page2.json()["size"] == 1
    assert [i["stock_code"] for i in page2.json()["items"]] == ["000333"]


def test_revisions_stock_code_overrides_scope(mysql, api_client, make_user, auth_headers):
    """A stock outside the caller's watchlists is returned when stock_code is given."""
    user = make_user("analyst")
    _seed_revision("000333", "美的集团", date(2026, 10, 20), "国信证券")
    _seed_revision("000002", "万科A", date(2026, 10, 21), "海通证券")
    factories.watch("000333", team=True)
    headers = auth_headers(user)

    resp = api_client.get(
        "/api/v1/revisions",
        params={"scope": "me", "stock_code": "000002"},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["total"] == 1
    assert [i["stock_code"] for i in resp.json()["items"]] == ["000002"]


def test_revisions_filters(mysql, api_client, make_user, auth_headers):
    factories.stock("000333", in_csi300=True)
    broker_id = factories.broker("国信证券")
    rid_up = factories.report("000333", broker_id, report_id="AP000000000000000101")
    rid_down = factories.report("000333", broker_id, report_id="AP000000000000000102")
    factories.revision(rid_up, direction="up", event_date=date(2026, 10, 20))
    factories.revision(rid_down, direction="down", event_date=date(2026, 10, 22), change_pct="-0.04")
    user = make_user()
    headers = auth_headers(user)

    resp = api_client.get(
        "/api/v1/revisions",
        params={
            "scope": "all",
            "kind": "eps_revision",
            "direction": "down",
            "date_from": "2026-10-21",
            "date_to": "2026-10-23",
        },
        headers=headers,
    )
    assert resp.status_code == 200
    assert [i["direction"] for i in resp.json()["items"]] == ["down"]


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_first_movers_episode(mysql, api_client, make_user, auth_headers):
    """AC5: FY2026 consensus 6.0 -> 6.3 within 10 trading days; broker A revised first."""
    factories.stock("000333")
    days = _weekdays(date(2026, 9, 1), 11)  # day 0 .. day 10 (trading days)
    for d in days:
        factories.price("000300", d, "1", kind="index")
    factories.snapshot("000333", days[0], "6.0", fiscal_year=2026)
    factories.snapshot("000333", days[10], "6.3", fiscal_year=2026)

    broker_a = factories.broker("国信证券")
    broker_b = factories.broker("中信证券")
    report_a = factories.report("000333", broker_a, report_id="AP000000000000000201", report_date=days[9])
    report_b = factories.report("000333", broker_b, report_id="AP000000000000000202", report_date=days[10])
    factories.revision(
        report_a,
        kind="eps_revision",
        direction="up",
        fiscal_year=2026,
        old="6.0",
        new="6.3",
        change_pct="0.05",
        event_date=days[9],
    )
    factories.revision(
        report_b,
        kind="eps_revision",
        direction="up",
        fiscal_year=2026,
        old="6.1",
        new="6.3",
        change_pct="0.032787",
        event_date=days[10],
    )

    user = make_user()
    resp = api_client.get(
        "/api/v1/stocks/000333/first-movers",
        params={"date_from": days[0].isoformat(), "date_to": days[10].isoformat()},
        headers=auth_headers(user),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    episode = body[0]
    assert episode["stock_code"] == "000333"
    assert episode["fiscal_year"] == 2026
    assert episode["window_start"] == days[0].isoformat()
    assert episode["window_end"] == days[10].isoformat()
    assert episode["direction"] == "up"
    assert Decimal(episode["consensus_change_pct"]) == Decimal("0.05")
    assert episode["broker_name"] == "国信证券"
    assert episode["broker_id"] == broker_a
    assert episode["report_id"] == report_a
    assert episode["event_date"] == days[9].isoformat()


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_first_movers_down_direction_picks_same_direction_broker(mysql, api_client, make_user, auth_headers):
    """A down episode only considers brokers that revised down (an up revision is ignored)."""
    factories.stock("000333")
    days = _weekdays(date(2026, 9, 1), 11)
    for d in days:
        factories.price("000300", d, "1", kind="index")
    factories.snapshot("000333", days[0], "6.3", fiscal_year=2026)
    factories.snapshot("000333", days[10], "6.0", fiscal_year=2026)

    down_broker = factories.broker("国信证券")
    up_broker = factories.broker("中信证券")
    down_report = factories.report(
        "000333", down_broker, report_id="AP000000000000000401", report_date=days[9]
    )
    up_report = factories.report("000333", up_broker, report_id="AP000000000000000402", report_date=days[9])
    factories.revision(
        down_report,
        kind="eps_revision",
        direction="down",
        fiscal_year=2026,
        old="6.3",
        new="6.0",
        change_pct="-0.047619",
        event_date=days[9],
    )
    factories.revision(
        up_report,
        kind="eps_revision",
        direction="up",
        fiscal_year=2026,
        old="6.0",
        new="6.1",
        change_pct="0.016667",
        event_date=days[9],
    )

    user = make_user()
    body = api_client.get(
        "/api/v1/stocks/000333/first-movers",
        params={"date_from": days[0].isoformat(), "date_to": days[10].isoformat()},
        headers=auth_headers(user),
    ).json()
    assert len(body) == 1
    assert body[0]["direction"] == "down"
    assert body[0]["broker_id"] == down_broker
    assert Decimal(body[0]["consensus_change_pct"]) == Decimal("-0.047619")


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_first_movers_requires_more_than_three_percent(mysql, api_client, make_user, auth_headers):
    """Exactly 3% is not an episode (|change| > 3% is strict)."""
    factories.stock("000333")
    days = _weekdays(date(2026, 9, 1), 11)
    for d in days:
        factories.price("000300", d, "1", kind="index")
    factories.snapshot("000333", days[0], "6.0", fiscal_year=2026)
    factories.snapshot("000333", days[10], "6.18", fiscal_year=2026)
    user = make_user()

    body = api_client.get(
        "/api/v1/stocks/000333/first-movers",
        params={"date_from": days[0].isoformat(), "date_to": days[10].isoformat()},
        headers=auth_headers(user),
    ).json()
    assert body == []


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_first_movers_direction_comes_from_opening_candidate(mysql, api_client, make_user, auth_headers):
    """Merged endpoints may oscillate; direction/pct stay those of the opening t vs t-10 move."""
    factories.stock("000333")
    days = _weekdays(date(2026, 9, 1), 16)
    for d in days:
        factories.price("000300", d, "1", kind="index")
    # t=10: +4% vs t-10 (opens the up episode). t=15: +3.75% vs t-10; the two
    # intervals overlap, but the merged endpoints (100 -> 83) would point down.
    factories.snapshot("000333", days[0], "100", fiscal_year=2026)
    factories.snapshot("000333", days[5], "80", fiscal_year=2026)
    factories.snapshot("000333", days[10], "104", fiscal_year=2026)
    factories.snapshot("000333", days[15], "83", fiscal_year=2026)

    broker_id = factories.broker("国信证券")
    report_id = factories.report("000333", broker_id, report_id="AP000000000000000501", report_date=days[14])
    factories.revision(
        report_id,
        kind="eps_revision",
        direction="up",
        fiscal_year=2026,
        old="100",
        new="104",
        change_pct="0.04",
        event_date=days[14],
    )

    user = make_user()
    body = api_client.get(
        "/api/v1/stocks/000333/first-movers",
        params={"date_from": days[0].isoformat(), "date_to": days[15].isoformat()},
        headers=auth_headers(user),
    ).json()
    assert len(body) == 1
    assert body[0]["window_start"] == days[0].isoformat()
    assert body[0]["window_end"] == days[15].isoformat()
    assert body[0]["direction"] == "up"
    assert Decimal(body[0]["consensus_change_pct"]) == Decimal("0.04")
    assert body[0]["broker_id"] == broker_id


def test_history_invalid_date_range(mysql, api_client, make_user, auth_headers):
    factories.stock("000333")
    user = make_user()
    resp = api_client.get(
        "/api/v1/stocks/000333/consensus/history",
        params={
            "fiscal_year": 2026,
            "date_from": "2026-10-10",
            "date_to": "2026-10-01",
        },
        headers=auth_headers(user),
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_DATE_RANGE"


def test_revisions_invalid_date_range(mysql, api_client, make_user, auth_headers):
    user = make_user()
    resp = api_client.get(
        "/api/v1/revisions",
        params={"date_from": "2026-10-10", "date_to": "2026-10-01"},
        headers=auth_headers(user),
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "INVALID_DATE_RANGE"


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_unknown_stock_returns_404(mysql, redis, api_client, make_user, auth_headers):
    user = make_user()
    headers = auth_headers(user)
    for url in [
        "/api/v1/stocks/999999/consensus",
        "/api/v1/stocks/999999/consensus/history?fiscal_year=2026",
        "/api/v1/stocks/999999/first-movers",
    ]:
        resp = api_client.get(url, headers=headers)
        assert resp.status_code == 404, url
        assert resp.json()["error"]["code"] == "STOCK_NOT_FOUND"


@time_machine.travel("2026-10-26 10:00:00+08:00", tick=False)
def test_no_snapshots_returns_empty_lists(mysql, redis, api_client, make_user, auth_headers):
    factories.stock("000333")
    user = make_user()
    resp = api_client.get("/api/v1/stocks/000333/consensus", headers=auth_headers(user))
    assert resp.status_code == 200
    body = resp.json()
    assert body["rows"] == []
    assert body["brokers"] == []
    assert body["fy1"] == 2026
