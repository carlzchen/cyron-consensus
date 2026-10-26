"""Report HTTP API (T08): list, detail, parsed page text and PDF links."""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from pymongo.errors import PyMongoError
from sqlalchemy import text

from consensus.core import storage
from consensus.core.api_models import ReportDetail
from consensus.core.db import session_scope
from consensus.core.mongo import PARSED_DOCS
from consensus.core.testing import factories
from consensus.core.timeutil import utcnow

pytestmark = pytest.mark.integration


def _wait_for_mongo(db: Any) -> None:
    """Mongo's host port can accept TCP before it serves commands under CI load; retry the transient resets."""
    last: PyMongoError | None = None
    for _ in range(10):
        try:
            db.client.admin.command("ping")
            return
        except PyMongoError as exc:
            last = exc
            time.sleep(0.5)
    raise AssertionError("mongo test container did not become ready") from last


def _exec(sql: str, params: dict[str, Any]) -> None:
    with session_scope() as s:
        s.execute(text(sql), params)


def _add_report_analyst(report_id: str, analyst_id: int, position: int) -> None:
    _exec(
        "INSERT INTO report_analysts (report_id, analyst_id, position) VALUES (:r, :a, :p)",
        {"r": report_id, "a": analyst_id, "p": position},
    )


def _add_change(
    report_id: str,
    change_key: str,
    label: str,
    *,
    point_id: str | None = None,
    prev_point_id: str | None = None,
    prev_report_id: str | None = None,
    prev_kind: str | None = None,
    prev_text: str | None = None,
    prev_quote: str | None = None,
    prev_page: int | None = None,
    rerank_score: str | None = None,
    is_unique_view: bool = False,
    baseline: str = "prev",
) -> None:
    _exec(
        "INSERT INTO argument_changes (report_id, prev_report_id, change_key, point_id, prev_point_id, "
        "prev_kind, prev_text, prev_quote, prev_page, label, rerank_score, is_unique_view, baseline, created_at) "
        "VALUES (:report_id, :prev_report_id, :change_key, :point_id, :prev_point_id, :prev_kind, :prev_text, "
        ":prev_quote, :prev_page, :label, :rerank_score, :is_unique_view, :baseline, :created_at)",
        {
            "report_id": report_id,
            "prev_report_id": prev_report_id,
            "change_key": change_key,
            "point_id": point_id,
            "prev_point_id": prev_point_id,
            "prev_kind": prev_kind,
            "prev_text": prev_text,
            "prev_quote": prev_quote,
            "prev_page": prev_page,
            "label": label,
            "rerank_score": Decimal(rerank_score) if rerank_score is not None else None,
            "is_unique_view": int(is_unique_view),
            "baseline": baseline,
            "created_at": utcnow(),
        },
    )


def _add_theme(report_id: str, theme_code: str) -> None:
    _exec(
        "INSERT INTO report_themes (report_id, theme_code) VALUES (:r, :c)",
        {"r": report_id, "c": theme_code},
    )


def _add_issue(report_id: str, field: str, issue: str, detail: str | None) -> None:
    _exec(
        "INSERT INTO extraction_issues (report_id, field, issue, detail, occurred_at) "
        "VALUES (:r, :f, :i, :d, :t)",
        {"r": report_id, "f": field, "i": issue, "d": detail, "t": utcnow()},
    )


def test_em_mismatches_uses_one_percent_relative_threshold():
    from consensus.extract.queries import em_mismatches

    forecasts = [
        {"metric": "eps", "fiscal_year": 2026, "source": "eastmoney", "value": Decimal("10")},
        {"metric": "eps", "fiscal_year": 2026, "source": "pdf", "value": Decimal("10.10")},
        {"metric": "eps", "fiscal_year": 2027, "source": "eastmoney", "value": Decimal("10")},
        {"metric": "eps", "fiscal_year": 2027, "source": "pdf", "value": Decimal("10.099")},
        {"metric": "revenue", "fiscal_year": 2026, "source": "eastmoney", "value": Decimal("100")},
        {"metric": "revenue", "fiscal_year": 2026, "source": "pdf", "value": Decimal("101")},
        {"metric": "eps", "fiscal_year": 2028, "source": "eastmoney", "value": Decimal("0")},
        {"metric": "eps", "fiscal_year": 2028, "source": "pdf", "value": Decimal("0")},
    ]

    assert [(item["fiscal_year"], item["eastmoney"], item["pdf"]) for item in em_mismatches(forecasts)] == [
        (2026, Decimal("10"), Decimal("10.10"))
    ]


def test_get_report_assembles_every_table(api_client, mongo_db, make_user, auth_headers):
    _wait_for_mongo(mongo_db)
    user = make_user("analyst")
    headers = auth_headers(user)

    factories.stock("000333", "美的集团", industry="白色家电")
    other_stock = factories.stock("000651", "格力电器", industry="白色家电")
    broker_id = factories.broker("国信证券")
    first_analyst = factories.analyst(broker_id, "陈伟奇", em_author_id="11000254035", sac_no="S123456789012")
    second_analyst = factories.analyst(broker_id, "王小明", em_author_id="11000254036")

    previous_report = factories.report(
        stock_code="000333",
        broker_id=broker_id,
        report_id="AP202609010000000001",
        report_date=date(2026, 9, 1),
        title="上一篇报告",
        status="extracted",
    )
    previous_point = factories.point(
        previous_report, idx=0, kind="bull", text_="上一版观点", quote="上一版引用", page=1
    )

    report_id = "AP202609100000000001"
    factories.report(
        stock_code="000333",
        broker_id=broker_id,
        report_id=report_id,
        report_date=date(2026, 9, 10),
        title="美的集团深度报告",
        status="extracted",
        em_rating_raw="买入",
        em_rating_norm=5,
        pdf_rating_raw="优于大市",
        pdf_rating_norm=4,
        target_price=Decimal("88.5"),
        target_price_source="pdf",
        broker_rating_raw="优于大市",
        industry="白色家电",
        parser="mineru",
        page_count=3,
        pdf_object_key=f"reports/000333/{report_id}.pdf",
        index_status="done",
        changes_status="done",
        graph_status="failed",
    )

    _add_report_analyst(report_id, second_analyst, position=1)
    _add_report_analyst(report_id, first_analyst, position=0)

    factories.forecast(report_id, "eps", 2026, "6.00", source="eastmoney")
    factories.forecast(report_id, "eps", 2026, "6.10", source="pdf", method="table", page=2)
    factories.forecast(report_id, "eps", 2027, "6.30", source="eastmoney")
    factories.forecast(report_id, "eps", 2027, "6.304", source="pdf", method="table", page=2)
    factories.forecast(report_id, "eps", 2028, "6.50", source="eastmoney")
    factories.forecast(report_id, "revenue", 2026, "100.0", source="eastmoney")
    factories.forecast(report_id, "revenue", 2026, "101.0", source="pdf", method="table", page=2)

    risk_point = factories.point(
        report_id, idx=2, kind="risk", text_="原材料价格波动", quote="原材料价格波动风险", page=3
    )
    bull_point = factories.point(
        report_id, idx=0, kind="bull", text_="海外收入增长", quote="海外收入同比增长", page=1
    )
    catalyst_point = factories.point(
        report_id, idx=1, kind="catalyst", text_="新品放量", quote="新品即将放量", page=2
    )

    _add_change(
        report_id,
        change_key=bull_point,
        label="strengthened",
        point_id=bull_point,
        prev_point_id=previous_point,
        prev_report_id=previous_report,
        prev_kind="bull",
        prev_text="上一版观点",
        prev_quote="上一版引用",
        prev_page=1,
        rerank_score="0.87",
        is_unique_view=True,
        baseline="prev",
    )
    _add_change(
        report_id,
        change_key=f"dropped:{previous_point}",
        label="dropped",
        prev_point_id=previous_point,
        prev_report_id=previous_report,
        prev_kind="bull",
        prev_text="已删除观点",
        prev_quote="已删除引用",
        prev_page=1,
    )

    factories.mention(report_id, "格力电器", other_stock, relation="competitor", quote="竞争对手格力", page=2)
    factories.mention(report_id, "某供应商", None, relation="supplier", quote="供应商", page=1)
    _add_theme(report_id, "home_appliance")
    _add_theme(report_id, "ai_compute")
    _add_issue(report_id, "target_price", "number_not_found", "目标价未在原文找到")
    _add_issue(report_id, "forecast.eps.2026", "em_mismatch", "pdf=6.10 em=6.00")

    mongo_db[PARSED_DOCS].insert_one(
        {
            "_id": report_id,
            "page_count": 7,
            "pages": [{"page": 1, "text": "第一页"}, {"page": 2, "text": "第二页"}],
        }
    )

    response = api_client.get(f"/api/v1/reports/{report_id}", headers=headers)
    assert response.status_code == 200
    data = response.json()
    detail = ReportDetail.model_validate(data)

    assert detail.report_id == report_id
    assert detail.stock_code.root == "000333"
    assert detail.stock_name == "美的集团"
    assert detail.broker_id == broker_id
    assert detail.broker_name == "国信证券"
    assert detail.title == "美的集团深度报告"
    assert detail.report_date == date(2026, 9, 10)
    assert detail.rating_norm is not None
    assert detail.rating_norm.root == 4
    assert detail.rating_raw == "优于大市"
    assert detail.target_price is not None
    assert detail.target_price.root == "88.5"
    assert detail.target_price_source == "pdf"
    assert detail.broker_rating_raw == "优于大市"
    assert detail.status.root == "extracted"
    assert detail.has_pdf is True
    assert detail.industry == "白色家电"
    assert detail.em_rating_raw == "买入"
    assert detail.pdf_rating_raw == "优于大市"
    assert detail.parser == "mineru"
    assert detail.page_count == 7  # Mongo parsed_docs wins over reports.page_count
    assert detail.index_status == "done"
    assert detail.changes_status == "done"
    assert detail.graph_status == "failed"

    assert [a.name for a in detail.analysts] == ["陈伟奇", "王小明"]
    assert [a.sac_no for a in detail.analysts] == ["S123456789012", None]
    assert [a.em_author_id for a in detail.analysts] == ["11000254035", "11000254036"]

    assert [(f.metric.root, f.fiscal_year, f.source) for f in detail.forecasts] == [
        ("eps", 2026, "eastmoney"),
        ("eps", 2026, "pdf"),
        ("eps", 2027, "eastmoney"),
        ("eps", 2027, "pdf"),
        ("eps", 2028, "eastmoney"),
        ("revenue", 2026, "eastmoney"),
        ("revenue", 2026, "pdf"),
    ]
    assert detail.forecasts[1].value.root == "6.1"
    assert detail.forecasts[1].method == "table"
    assert detail.forecasts[1].page == 2

    assert len(detail.em_mismatches) == 1
    assert detail.em_mismatches[0].fiscal_year == 2026
    assert detail.em_mismatches[0].eastmoney.root == "6"
    assert detail.em_mismatches[0].pdf.root == "6.1"

    assert [p.point_id for p in detail.points] == [bull_point, catalyst_point, risk_point]
    assert detail.points[0].text == "海外收入增长"
    assert detail.points[0].change is not None
    assert detail.points[0].change.label.root == "strengthened"
    assert detail.points[0].change.prev_report_id == previous_report
    assert detail.points[0].change.prev_point_id == previous_point
    assert detail.points[0].change.prev_text == "上一版观点"
    assert detail.points[0].change.prev_quote == "上一版引用"
    assert detail.points[0].change.rerank_score is not None
    assert detail.points[0].change.rerank_score.root == "0.87"
    assert detail.points[0].change.is_unique_view is True
    assert detail.points[0].change.baseline == "prev"
    # this point was never compared by changes_report -> change must be null
    assert detail.points[1].change is None

    assert len(detail.dropped_points) == 1
    assert detail.dropped_points[0].prev_point_id == previous_point
    assert detail.dropped_points[0].prev_report_id == previous_report
    assert detail.dropped_points[0].kind.root == "bull"
    assert detail.dropped_points[0].text == "已删除观点"
    assert detail.dropped_points[0].quote == "已删除引用"
    assert detail.dropped_points[0].page == 1

    assert [(m.name, m.linked_code, m.linked_name) for m in detail.mentions] == [
        ("格力电器", "000651", "格力电器"),
        ("某供应商", None, None),
    ]
    assert detail.mentions[0].relation.root == "competitor"
    assert detail.mentions[1].verified is True

    assert [(t.code, t.name) for t in detail.themes] == [
        ("ai_compute", "AI算力"),
        ("home_appliance", "家电以旧换新"),
    ]
    assert [(i.field, i.issue, i.detail) for i in detail.issues] == [
        ("target_price", "number_not_found", "目标价未在原文找到"),
        ("forecast.eps.2026", "em_mismatch", "pdf=6.10 em=6.00"),
    ]


def test_list_reports_filters_and_paginates_newest_first(api_client, make_user, auth_headers):
    user = make_user("analyst")
    headers = auth_headers(user)
    factories.stock("000333", "美的集团")
    factories.stock("000651", "格力电器")

    factories.report(
        stock_code="000333",
        report_id="AP202608310000000001",
        report_date=date(2026, 8, 31),
        title="八月报告",
    )
    factories.report(
        stock_code="000333",
        report_id="AP202609010000000001",
        report_date=date(2026, 9, 1),
        title="九月一日报告",
    )
    factories.report(
        stock_code="000333",
        report_id="AP202609100000000001",
        report_date=date(2026, 9, 10),
        title="九月十日报告一",
    )
    factories.report(
        stock_code="000333",
        report_id="AP202609100000000002",
        report_date=date(2026, 9, 10),
        title="九月十日报告二",
        em_rating_raw="增持",
        em_rating_norm=4,
        pdf_rating_raw="买入",
        pdf_rating_norm=5,
        pdf_object_key="reports/000333/AP202609100000000002.pdf",
    )
    factories.report(
        stock_code="000651",
        report_id="AP202609250000000001",
        report_date=date(2026, 9, 25),
        title="别的股票",
    )

    first = api_client.get(
        "/api/v1/reports",
        params={
            "stock_code": "000333",
            "date_from": "2026-09-01",
            "page": 1,
            "size": 2,
        },
        headers=headers,
    )
    assert first.status_code == 200
    payload = first.json()
    assert payload["total"] == 3
    assert payload["page"] == 1
    assert payload["size"] == 2
    assert [item["report_date"] for item in payload["items"]] == ["2026-09-10", "2026-09-10"]
    assert [item["report_id"] for item in payload["items"]] == [
        "AP202609100000000002",
        "AP202609100000000001",
    ]
    newest = payload["items"][0]
    assert newest["stock_name"] == "美的集团"
    assert newest["broker_name"] == "国信证券"
    assert newest["rating_norm"] == 5
    assert newest["rating_raw"] == "买入"
    assert newest["has_pdf"] is True
    assert payload["items"][1]["has_pdf"] is False

    second = api_client.get(
        "/api/v1/reports",
        params={"stock_code": "000333", "date_from": "2026-09-01", "page": 2, "size": 2},
        headers=headers,
    )
    assert second.status_code == 200
    assert second.json()["total"] == 3
    assert [item["report_id"] for item in second.json()["items"]] == ["AP202609010000000001"]


def test_get_report_page_returns_page_text(api_client, mongo_db, make_user, auth_headers):
    _wait_for_mongo(mongo_db)
    user = make_user("analyst")
    headers = auth_headers(user)
    factories.stock("000333", "美的集团")
    report_id = factories.report(stock_code="000333", report_id="AP202609100000000001", status="parsed")
    mongo_db[PARSED_DOCS].insert_one(
        {
            "_id": report_id,
            "page_count": 2,
            "pages": [{"page": 1, "text": "第一页文本"}, {"page": 2, "text": "第二页文本"}],
        }
    )

    response = api_client.get(f"/api/v1/reports/{report_id}/pages/2", headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "report_id": report_id,
        "page": 2,
        "page_count": 2,
        "text": "第二页文本",
    }


def test_page_out_of_range_or_unparsed_is_page_not_found(api_client, mongo_db, make_user, auth_headers):
    _wait_for_mongo(mongo_db)
    user = make_user("analyst")
    headers = auth_headers(user)
    factories.stock("000333", "美的集团")
    parsed_report = factories.report(stock_code="000333", report_id="AP202609100000000001", status="parsed")
    unparsed_report = factories.report(
        stock_code="000333", report_id="AP202609100000000002", status="downloaded"
    )
    mongo_db[PARSED_DOCS].insert_one(
        {
            "_id": parsed_report,
            "page_count": 2,
            "pages": [{"page": 1, "text": "第一页"}, {"page": 2, "text": "第二页"}],
        }
    )

    out_of_range = api_client.get(f"/api/v1/reports/{parsed_report}/pages/3", headers=headers)
    assert out_of_range.status_code == 404
    assert out_of_range.json()["error"]["code"] == "PAGE_NOT_FOUND"

    unparsed = api_client.get(f"/api/v1/reports/{unparsed_report}/pages/1", headers=headers)
    assert unparsed.status_code == 404
    assert unparsed.json()["error"]["code"] == "PAGE_NOT_FOUND"


def test_missing_report_is_report_not_found(api_client, make_user, auth_headers):
    user = make_user("analyst")
    headers = auth_headers(user)
    report_id = "AP202609100000000099"

    for path in (
        f"/api/v1/reports/{report_id}",
        f"/api/v1/reports/{report_id}/pages/1",
        f"/api/v1/reports/{report_id}/pdf-url",
    ):
        response = api_client.get(path, headers=headers)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "REPORT_NOT_FOUND"


def test_pdf_url_appends_page_and_uses_15_minutes(api_client, minio, make_user, auth_headers):
    user = make_user("analyst")
    headers = auth_headers(user)
    factories.stock("000333", "美的集团")
    report_id = "AP202609100000000001"
    object_key = storage.report_key("000333", report_id)
    storage.put_pdf(object_key, b"%PDF-1.4 test")
    factories.report(
        stock_code="000333",
        report_id=report_id,
        status="parsed",
        pdf_object_key=object_key,
    )

    response = api_client.get(f"/api/v1/reports/{report_id}/pdf-url", params={"page": 3}, headers=headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["expires_in"] == 900
    assert payload["url"].endswith("#page=3")
    assert object_key in payload["url"]

    without_page = api_client.get(f"/api/v1/reports/{report_id}/pdf-url", headers=headers)
    assert without_page.status_code == 200
    assert "#page=" not in without_page.json()["url"]


def test_pdf_url_without_pdf_is_not_available(api_client, make_user, auth_headers):
    user = make_user("analyst")
    headers = auth_headers(user)
    factories.stock("000333", "美的集团")
    report_id = factories.report(stock_code="000333", report_id="AP202609100000000001", pdf_object_key=None)

    response = api_client.get(f"/api/v1/reports/{report_id}/pdf-url", headers=headers)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "PDF_NOT_AVAILABLE"
