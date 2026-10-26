"""POST /search — five retrieval modes, rerank ordering, filters and failure mapping (AC1, AC2)."""

from __future__ import annotations

import inspect
from datetime import date
from typing import Any

import pytest

from consensus.core.errors import AppError, ErrorCode
from consensus.search import repo as search_repo
from consensus.search import service

pytestmark = pytest.mark.integration

CHUNKS = [
    {
        "text": "美的集团海外毛利率提升至 30.5%，同比提升 1.2 个百分点。",
        "stock_code": "000333",
        "report_date": 20260910,
        "page_start": 3,
    },
    {
        "text": "美的集团空调毛利率为 28.1%，海外收入占比 41%。",
        "stock_code": "000333",
        "report_date": 20260912,
        "page_start": 5,
    },
    {
        "text": "格力电器海外收入下降，空调毛利率承压。",
        "stock_code": "000651",
        "report_date": 20260911,
        "page_start": 2,
    },
]


@pytest.fixture
def seeded(api_client: Any, seed_chunks: Any, seed_report: Any) -> dict[str, Any]:
    rid_a, bid_a, broker_a = seed_report(
        stock_code="000333", broker_name="国信证券", title="美的集团深度报告", report_date=date(2026, 9, 10)
    )
    rid_b, bid_b, broker_b = seed_report(
        stock_code="000333", broker_name="中信证券", title="美的集团跟踪报告", report_date=date(2026, 9, 12)
    )
    rid_c, bid_c, broker_c = seed_report(
        stock_code="000651", broker_name="招商证券", title="格力电器跟踪报告", report_date=date(2026, 9, 11)
    )
    seed_chunks(
        [
            {**CHUNKS[0], "report_id": rid_a, "broker_id": bid_a},
            {**CHUNKS[1], "report_id": rid_b, "broker_id": bid_b},
            {**CHUNKS[2], "report_id": rid_c, "broker_id": bid_c},
        ]
    )
    return {
        "reports": [rid_a, rid_b, rid_c],
        "brokers": {bid_a: broker_a, bid_b: broker_b, bid_c: broker_c},
    }


def test_ac1_hybrid_rerank_filters_stock_and_sorts_by_rerank_score(
    api_client: Any,
    seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
    fake_models: Any,
) -> None:
    fake_models.rerank_fn = lambda _query, doc: 0.95 if "海外" in doc else 0.35
    user = make_user()
    response = api_client.post(
        "/api/v1/search",
        headers=auth_headers(user),
        json={
            "query": "美的 海外 毛利率",
            "mode": "hybrid_rerank",
            "top_k": 10,
            "stock_codes": ["000333"],
        },
    )

    assert response.status_code == 200, response.text
    hits = response.json()
    assert len(hits) == 2
    assert {hit["stock_code"] for hit in hits} == {"000333"}
    assert all(hit["report_id"] in seeded["reports"][:2] for hit in hits)
    assert all(hit["broker_name"] == seeded["brokers"][hit["broker_id"]] for hit in hits)
    scores = [hit["rerank_score"] for hit in hits]
    assert scores == sorted(scores, reverse=True)
    assert all(score is not None for score in scores)
    assert "海外" in hits[0]["text"]
    assert all("score" in hit for hit in hits)


@pytest.mark.parametrize("mode", ["dense", "sparse", "bm25", "hybrid"])
def test_ac2_each_mode_returns_hits_with_score(
    mode: str,
    api_client: Any,
    seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
) -> None:
    user = make_user()
    response = api_client.post(
        "/api/v1/search",
        headers=auth_headers(user),
        json={"query": "美的 海外 毛利率", "mode": mode, "top_k": 5, "stock_codes": ["000333"]},
    )

    assert response.status_code == 200, response.text
    hits = response.json()
    assert hits, f"{mode} returned no hits"
    for hit in hits:
        assert hit["stock_code"] == "000333"
        assert isinstance(hit["score"], float)
        assert "rerank_score" in hit
    assert all(hit["rerank_score"] is None for hit in hits)


def test_filter_expression_only_uses_validated_values() -> None:
    expr = service.build_filter_expr(
        stock_codes=["000333", "000651"],
        broker_ids=[3, 7],
        date_from=date(2026, 1, 2),
        date_to=date(2026, 9, 30),
    )
    assert expr == (
        'stock_code in ["000333", "000651"] and broker_id in [3, 7] '
        "and report_date >= 20260102 and report_date <= 20260930"
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"stock_codes": ['000333" or 1 == 1']},
        {"stock_codes": ["00033"]},
        {"broker_ids": ["1"]},
        {"broker_ids": [True]},
        {"broker_ids": [1.5]},
        {"date_from": "2026-13-01"},
    ],
)
def test_filter_values_are_validated_before_milvus(
    kwargs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _explode() -> Any:
        raise AssertionError("Milvus must not be reached when a filter value is invalid")

    monkeypatch.setattr(search_repo, "get_client", _explode)
    with pytest.raises(AppError) as exc:
        service.search("美的", mode="bm25", **kwargs)
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
    assert exc.value.status == 422


def test_milvus_failure_maps_to_503_dependency_unavailable(
    api_client: Any, make_user: Any, auth_headers: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _down() -> Any:
        raise RuntimeError("connection refused")

    monkeypatch.setattr(search_repo, "get_client", _down)
    user = make_user()
    response = api_client.post(
        "/api/v1/search",
        headers=auth_headers(user),
        json={"query": "美的 毛利率", "mode": "bm25"},
    )

    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "DEPENDENCY_UNAVAILABLE"


def test_model_failure_maps_to_503_model_server_unavailable(
    api_client: Any,
    seeded: dict[str, Any],
    make_user: Any,
    auth_headers: Any,
    fake_models: Any,
) -> None:
    def _boom(_query: str, _docs: list[str]) -> list[float]:
        raise AppError(ErrorCode.MODEL_SERVER_UNAVAILABLE, "model server down", 503)

    fake_models.rerank = _boom  # type: ignore[method-assign]
    user = make_user()
    response = api_client.post(
        "/api/v1/search",
        headers=auth_headers(user),
        json={"query": "美的 海外 毛利率", "mode": "hybrid_rerank", "stock_codes": ["000333"]},
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MODEL_SERVER_UNAVAILABLE"


def test_search_keyword_only_signature_is_stable() -> None:
    """evals imports search() in wave 2; every option must stay keyword-only with these defaults."""
    signature = inspect.signature(service.search)
    assert list(signature.parameters) == [
        "query",
        "mode",
        "top_k",
        "stock_codes",
        "broker_ids",
        "date_from",
        "date_to",
    ]
    assert signature.parameters["query"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    for name in ("mode", "top_k", "stock_codes", "broker_ids", "date_from", "date_to"):
        assert signature.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY, name
    assert signature.parameters["mode"].default == "hybrid_rerank"
    assert signature.parameters["top_k"].default == 10
    for name in ("stock_codes", "broker_ids", "date_from", "date_to"):
        assert signature.parameters[name].default is None


def test_rerank_length_mismatch_maps_to_502(
    raw_client: Any,
    fake_models: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {
            "chunk_id": "AP202609101829204192:0",
            "report_id": "AP202609101829204192",
            "stock_code": "000333",
            "broker_id": 1,
            "report_date": 20260910,
            "page_start": 1,
            "page_end": 1,
            "text": "美的海外毛利率提升",
            "score": 0.03,
        },
        {
            "chunk_id": "AP202609101829204192:1",
            "report_id": "AP202609101829204192",
            "stock_code": "000333",
            "broker_id": 1,
            "report_date": 20260910,
            "page_start": 2,
            "page_end": 2,
            "text": "美的空调毛利率",
            "score": 0.02,
        },
    ]
    monkeypatch.setattr(search_repo, "hybrid_search", lambda *args, **kwargs: rows)

    def _short(_query: str, _docs: list[str]) -> list[float]:
        return [0.5]

    fake_models.rerank = _short  # type: ignore[method-assign]
    response = raw_client.post(
        "/api/v1/search",
        json={"query": "美的 海外 毛利率", "mode": "hybrid_rerank", "stock_codes": ["000333"]},
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "UPSTREAM_ERROR"
