"""POST /qa — cited answer over SSE, sentence-level verification, retry and fallback (AC3-AC6)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest

from consensus.core.errors import AppError, ErrorCode
from consensus.search import repo as search_repo
from consensus.search import service

pytestmark = pytest.mark.integration

CHUNK_PROFIT = "美的集团 2025 年海外毛利率为 28.5%，同比提升 1.2 个百分点。"
CHUNK_REVENUE = "美的集团 2025 年营业收入 4890.77 亿元，同比增长 8.3%。"
GOOD_ANSWER = "海外毛利率为 28.5%，同比提升 1.2 个百分点，营业收入 4890.77 亿元 [1][2]。"
BAD_ANSWER = "海外毛利率为 99.9%，营业收入 12345.67 亿元 [1][2]。"


@pytest.fixture
def qa_seeded(api_client: Any, seed_chunks: Any, seed_report: Any) -> dict[str, Any]:
    rid_a, bid_a, broker_a = seed_report(
        stock_code="000333", broker_name="国信证券", title="美的集团深度报告", report_date=date(2026, 9, 10)
    )
    rid_b, bid_b, broker_b = seed_report(
        stock_code="000333", broker_name="中信证券", title="美的集团跟踪报告", report_date=date(2026, 9, 12)
    )
    seed_chunks(
        [
            {
                "text": CHUNK_PROFIT,
                "report_id": rid_a,
                "broker_id": bid_a,
                "stock_code": "000333",
                "page_start": 3,
            },
            {
                "text": CHUNK_REVENUE,
                "report_id": rid_b,
                "broker_id": bid_b,
                "stock_code": "000333",
                "page_start": 7,
            },
        ]
    )
    return {"reports": [rid_a, rid_b], "brokers": {bid_a: broker_a, bid_b: broker_b}}


def _parse_sse(response: Any) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    name: str | None = None
    data: list[str] = []
    for line in response.iter_lines():
        if line == "":
            if name is not None:
                events.append((name, json.loads("\n".join(data))))
            name, data = None, []
            continue
        if line.startswith("event:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data.append(line.split(":", 1)[1].strip())
    if name is not None:
        events.append((name, json.loads("\n".join(data))))
    return events


def _ask(
    api_client: Any, headers: dict[str, str], payload: dict[str, Any]
) -> list[tuple[str, dict[str, Any]]]:
    with api_client.stream("POST", "/api/v1/qa", headers=headers, json=payload) as response:
        assert response.status_code == 200, response.text
        return _parse_sse(response)


def test_ac3_verified_answer_event_order(
    api_client: Any,
    qa_seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
    fake_llm: Any,
) -> None:
    fake_llm.text_response = GOOD_ANSWER
    events = _ask(
        api_client,
        auth_headers(make_user()),
        {"question": "美的海外毛利率和营收情况如何？", "stock_codes": ["000333"]},
    )

    names = [name for name, _ in events]
    assert names[0] == "evidence"
    assert names[-1] == "done"
    assert set(names[1:-1]) == {"token"}

    evidence = events[0][1]
    assert [c["n"] for c in evidence["citations"]] == [1, 2]
    assert {c["report_id"] for c in evidence["citations"]} == set(qa_seeded["reports"])
    assert all(c["page"] in (3, 7) for c in evidence["citations"])
    assert all(len(c["snippet"]) <= 400 for c in evidence["citations"])

    done = events[-1][1]
    assert done["verified"] is True
    assert done["fallback"] is False
    assert done["issues"] == []
    streamed = "".join(data["text"] for name, data in events[1:-1] if name == "token")
    assert streamed == GOOD_ANSWER
    assert done["answer"] == GOOD_ANSWER


def test_ac4_retry_fixes_unverified_numbers(
    api_client: Any,
    qa_seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
    fake_llm: Any,
) -> None:
    replies = iter([BAD_ANSWER, GOOD_ANSWER])

    def _text(_system: str, _user: str) -> str:
        return next(replies)

    fake_llm.text_response = _text
    events = _ask(
        api_client,
        auth_headers(make_user()),
        {"question": "美的海外毛利率和营收情况如何？", "stock_codes": ["000333"]},
    )

    tokens = [data["text"] for name, data in events if name == "token"]
    assert any("已修正" in token for token in tokens)
    done = events[-1][1]
    assert events[-1][0] == "done"
    assert done["verified"] is True
    assert done["fallback"] is False
    assert done["answer"] == GOOD_ANSWER


def test_ac5_fallback_when_retry_still_fails(
    api_client: Any,
    qa_seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
    fake_llm: Any,
) -> None:
    fake_llm.text_response = BAD_ANSWER
    events = _ask(
        api_client,
        auth_headers(make_user()),
        {"question": "美的海外毛利率和营收情况如何？", "stock_codes": ["000333"]},
    )

    assert events[-1][0] == "done"
    done = events[-1][1]
    assert done["fallback"] is True
    assert done["verified"] is False
    assert done["answer"].startswith(service.FALLBACK_TEXT)
    assert any("99.9" in issue for issue in done["issues"])


def test_ac6_number_must_come_from_the_cited_evidence() -> None:
    hits = [
        {
            "chunk_id": "AP202609101829204192:0",
            "report_id": "AP202609101829204192",
            "stock_code": "000333",
            "broker_id": 1,
            "broker_name": "国信证券",
            "report_date": date(2026, 9, 10),
            "page_start": 1,
            "page_end": 1,
            "text": "美的集团营业收入 4890.77 亿元。",
            "score": 1.0,
            "rerank_score": 0.9,
        },
        {
            "chunk_id": "AP202609111829204193:0",
            "report_id": "AP202609111829204193",
            "stock_code": "000333",
            "broker_id": 2,
            "broker_name": "中信证券",
            "report_date": date(2026, 9, 11),
            "page_start": 2,
            "page_end": 2,
            "text": "美的集团毛利率为 28.5%。",
            "score": 0.8,
            "rerank_score": 0.8,
        },
    ]
    citations = service.citations_from_hits(
        hits,
        titles={
            "AP202609101829204192": "美的集团深度报告",
            "AP202609111829204193": "美的集团跟踪报告",
        },
    )

    issues = service.validate_answer("营业收入 4890.77 亿元 [2]。", citations)
    assert issues
    assert any("4890.77" in issue for issue in issues)
    assert service.validate_answer("营业收入 4890.77 亿元 [1]。", citations) == []


def test_citation_out_of_range_fails_validation() -> None:
    citation = {
        "n": 1,
        "report_id": "AP202609101829204192",
        "page": 1,
        "stock_code": "000333",
        "broker_name": "国信证券",
        "report_date": date(2026, 9, 10),
        "title": "美的集团深度报告",
        "snippet": "海外毛利率为 28.5%。",
    }
    issues = service.validate_answer("海外毛利率为 28.5% [9]。", [citation])
    assert issues
    assert any("超出" in issue for issue in issues)


def test_no_evidence_skips_llm_and_falls_back(
    api_client: Any,
    qa_seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
    fake_llm: Any,
) -> None:
    events = _ask(
        api_client,
        auth_headers(make_user()),
        {"question": "隆基绿能的海外收入占比是多少？", "stock_codes": ["600000"]},
    )

    assert [name for name, _ in events] == ["evidence", "done"]
    assert events[0][1]["citations"] == []
    done = events[1][1]
    assert done["fallback"] is True
    assert done["verified"] is False
    assert done["citations"] == []
    assert fake_llm.calls == []


def test_qa_milvus_failure_maps_to_503_dependency_unavailable(
    api_client: Any, make_user: Any, auth_headers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _down() -> Any:
        raise RuntimeError("connection refused")

    monkeypatch.setattr(search_repo, "get_client", _down)
    response = api_client.post(
        "/api/v1/qa",
        headers=auth_headers(make_user()),
        json={"question": "美的海外毛利率是多少？"},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"


def test_qa_model_failure_maps_to_503_model_server_unavailable(
    api_client: Any,
    qa_seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
    fake_models: Any,
) -> None:
    def _boom(_query: str, _docs: list[str]) -> list[float]:
        raise AppError(ErrorCode.MODEL_SERVER_UNAVAILABLE, "model server down", 503)

    fake_models.rerank = _boom  # type: ignore[method-assign]
    response = api_client.post(
        "/api/v1/qa",
        headers=auth_headers(make_user()),
        json={"question": "美的海外毛利率是多少？", "stock_codes": ["000333"]},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MODEL_SERVER_UNAVAILABLE"
