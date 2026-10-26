"""ops health, storage and unmapped-rating endpoints."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from consensus.core import cache, graphdb, mongo, storage, vector
from consensus.core.testing import factories

pytestmark = pytest.mark.integration


class _FakeSession:
    def __enter__(self) -> _FakeSession:
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False

    def run(self, _query: str) -> _FakeSession:
        return self

    def consume(self) -> None:
        return None


class _FakeDriver:
    def session(self) -> _FakeSession:
        return _FakeSession()


def _patch_non_core_components(monkeypatch: pytest.MonkeyPatch, *, milvus_ok: bool) -> None:
    monkeypatch.setattr(mongo, "get_db", lambda: SimpleNamespace(command=lambda *a, **k: {"ok": 1}))
    monkeypatch.setattr(storage, "get_client", lambda: SimpleNamespace(bucket_exists=lambda _name: True))
    monkeypatch.setattr(graphdb, "get_driver", lambda: _FakeDriver())
    if milvus_ok:
        monkeypatch.setattr(vector, "get_client", lambda: SimpleNamespace(list_collections=lambda: []))
    else:

        def _boom() -> Any:
            raise RuntimeError("milvus down")

        monkeypatch.setattr(vector, "get_client", _boom)


def test_healthz_returns_200_when_only_milvus_is_down(redis, api_client, monkeypatch) -> None:
    _patch_non_core_components(monkeypatch, milvus_ok=False)
    resp = api_client.get("/api/v1/healthz")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["components"]["mysql"]["ok"] is True
    assert body["components"]["redis"]["ok"] is True
    assert body["components"]["milvus"] == {"ok": False, "detail": "RuntimeError"}
    for name in ("mongo", "minio", "neo4j", "model_server"):
        assert body["components"][name]["ok"] is True, name


def test_healthz_returns_503_when_redis_is_down(api_client, monkeypatch) -> None:
    _patch_non_core_components(monkeypatch, milvus_ok=True)

    def _redis_down() -> Any:
        raise ConnectionError("redis down")

    monkeypatch.setattr(cache, "get_redis", _redis_down)
    resp = api_client.get("/api/v1/healthz")
    assert resp.status_code == 503, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["components"]["mysql"]["ok"] is True
    assert body["components"]["redis"] == {"ok": False, "detail": "ConnectionError"}


def test_unmapped_ratings_counts_raw_values(api_client, make_user, auth_headers) -> None:
    factories.stock("000333")
    for _ in range(3):
        factories.report("000333", em_rating_raw="跑赢", em_rating_norm=None)
    factories.report("000333", em_rating_raw="买入", em_rating_norm=5)
    factories.report(
        "000333",
        em_rating_raw=None,
        em_rating_norm=None,
        pdf_rating_raw="优于大市",
        pdf_rating_norm=None,
    )

    resp = api_client.get("/api/v1/admin/unmapped-ratings", headers=auth_headers(make_user("admin")))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body[0]["raw"] == "跑赢"
    assert body[0]["source"] == "eastmoney"
    assert body[0]["count"] == 3
    assert body[0]["example_report_id"]
    by_key = {(item["raw"], item["source"]): item for item in body}
    assert by_key[("跑赢", "eastmoney")]["count"] == 3
    assert by_key[("优于大市", "pdf")]["count"] == 1
    assert ("买入", "eastmoney") not in by_key


class _FakeMilvusClient:
    def has_collection(self, _name: str) -> bool:
        return True

    def get_collection_stats(self, _name: str) -> dict[str, int]:
        return {"row_count": 7}


class _FakeMongoDB:
    def command(self, name: str) -> dict[str, int]:
        assert name == "dbStats"
        return {"dataSize": 12345}


def test_storage_usage_reports_all_stores(minio, api_client, make_user, auth_headers, monkeypatch) -> None:
    first = b"%PDF-1.4 first"
    second = b"%PDF-1.4 second"
    storage.put_pdf("reports/000333/A.pdf", first)
    storage.put_pdf("reports/000333/B.pdf", second)
    monkeypatch.setattr(mongo, "get_db", lambda: _FakeMongoDB())
    monkeypatch.setattr(vector, "get_client", lambda: _FakeMilvusClient())

    resp = api_client.get("/api/v1/admin/storage", headers=auth_headers(make_user("admin")))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["minio_objects"] == 2
    assert body["minio_bytes"] == len(first) + len(second)
    assert body["mongo_bytes"] == 12345
    assert body["mysql_bytes"] > 0
    assert body["milvus_rows"] == {vector.chunks_name(): 7, vector.points_name(): 7}
    assert body["disk_free_bytes"] > 0
