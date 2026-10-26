"""End-to-end smoke test: Eastmoney sample -> published morning brief (T28).

The test drives the real modules through the real HTTP application. Only the outside world is faked:

* the Eastmoney/akshare adapters return the recorded samples in ``tests/fixtures/``;
* ``respx`` serves a tiny PDF for the download stage;
* ``FakeModelClient`` returns the committed MinerU output for the parse stage;
* ``FakeLLM`` returns extraction / brief drafts.

``enqueue`` is replaced by :class:`SyncQueue`, which executes tasks by name through
``celery_app.tasks[name].run(**kwargs)`` from a FIFO queue (tasks appended while draining run after the current
one, so a task never re-enters itself on the stack). Assertions go through the HTTP API so this file only tests
cross-module seams, not module internals.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import yaml
from sqlalchemy import text

from consensus.core import jobs
from consensus.core import tasks as core_tasks
from consensus.core.celery_app import celery_app
from consensus.core.db import session_scope
from consensus.core.timeutil import today_cn
from consensus.core.types import ParsedDocument
from consensus.ingest import akshare_src, eastmoney

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
EASTMONEY_FIXTURES = REPO / "tests" / "fixtures" / "eastmoney"
PARSED_FIXTURES = REPO / "tests" / "fixtures" / "parsed"
CONTRACTS = REPO / "contracts" / "tasks.yaml"

API = "/api/v1"
STOCK = "000333"
REPORT_ID = "AP202609101829204192"
#: The recorded sample stays inside the 365-day parse window no matter when the suite runs; the payload's
#: ``currentYear`` is shifted with it so the fiscal years still line up with today's FY1..FY1+2 window.
REPORT_DATE = today_cn() - timedelta(days=10)
PDF_BYTES = b"%PDF-1.4\n% e2e smoke test fixture, never parsed byte-for-byte\n%%EOF\n"

#: Tasks replayed in the second run to prove each downstream stage is idempotent.
DOWNSTREAM_TASKS = (
    "consensus.pipeline.download_report",
    "consensus.pipeline.parse_report",
    "consensus.extract.extract_report",
    "consensus.index.index_report",
    "consensus.changes.changes_report",
    "consensus.graph.project_report",
)

#: Business tables whose row counts must not grow when the same chain runs again. ``jobs`` is excluded on
#: purpose: every run is a separate job row.
COUNTED_TABLES = (
    "users",
    "stocks",
    "stock_aliases",
    "brokers",
    "analysts",
    "reports",
    "report_analysts",
    "forecasts",
    "consensus_snapshots",
    "revision_events",
    "themes",
    "report_themes",
    "points",
    "mentions",
    "argument_changes",
    "extraction_issues",
    "watchlists",
    "watchlist_items",
    "briefs",
    "brief_audit",
)


@pytest.fixture
def services(mysql: str, mongo_db: Any, minio: dict[str, str], redis: Any, milvus: Any, neo4j: Any) -> None:
    """Start/isolate every dependency the chain touches; the shared conftest fixtures do the cleanup."""
    return None


@dataclass
class SyncQueue:
    """Synchronous ``enqueue`` double: FIFO, no recursive execution, every task name checked."""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    cursor: int = 0
    executed: list[str] = field(default_factory=list)

    def __call__(self, name: str, kwargs: dict[str, Any]) -> str:
        self.calls.append((name, dict(kwargs)))
        return f"sync-{len(self.calls)}"

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def of(self, name: str) -> list[dict[str, Any]]:
        return [kwargs for call_name, kwargs in self.calls if call_name == name]

    def drain(self, max_steps: int = 500) -> list[str]:
        celery_app.loader.import_default_modules()
        while self.cursor < len(self.calls):
            if len(self.executed) >= max_steps:
                raise AssertionError(f"task queue did not settle after {max_steps} steps: {self.names()}")
            name, kwargs = self.calls[self.cursor]
            self.cursor += 1
            if name not in celery_app.tasks:
                raise AssertionError(f"enqueued task {name!r} is not registered in celery_app.tasks")
            celery_app.tasks[name].run(**kwargs)
            self.executed.append(name)
        return self.executed


@pytest.fixture
def sync_queue(fake_queue: Any) -> Iterator[SyncQueue]:
    queue = SyncQueue()
    core_tasks.set_enqueue(queue)
    yield queue
    core_tasks.set_enqueue(None)


@pytest.fixture
def sample_adapters(monkeypatch: pytest.MonkeyPatch) -> list[eastmoney.EmReport]:
    """akshare universe samples + the recorded Eastmoney list row for report AP202609101829204192."""
    names = akshare_src.parse_code_name(
        json.loads((EASTMONEY_FIXTURES / "a_code_name.json").read_text(encoding="utf-8"))["records"]
    )
    members = akshare_src.parse_csi300(
        json.loads((EASTMONEY_FIXTURES / "csi300_cons_weight.json").read_text(encoding="utf-8"))["records"]
    )
    monkeypatch.setattr(akshare_src, "fetch_a_code_name", lambda: names)
    monkeypatch.setattr(akshare_src, "fetch_csi300_members", lambda: members)

    payload = json.loads((EASTMONEY_FIXTURES / "report_list_raw_000333.json").read_text(encoding="utf-8"))
    payload["currentYear"] = REPORT_DATE.year
    _current_year, reports = eastmoney.parse_payload(payload)
    picked = [
        dataclasses.replace(report, report_date=REPORT_DATE)
        for report in reports
        if report.report_id == REPORT_ID
    ]
    assert len(picked) == 1, "the recorded Eastmoney page must contain the parsed-document report"
    monkeypatch.setattr(eastmoney, "fetch_reports", lambda code, start, end: picked if code == STOCK else [])
    return picked


@pytest.fixture
def parsed_document(fake_models: Any) -> ParsedDocument:
    data = json.loads((PARSED_FIXTURES / f"{REPORT_ID}.json").read_text(encoding="utf-8"))
    fake_models.parsed = ParsedDocument.model_validate(data)
    return fake_models.parsed


def _brief_draft(_system: str, user: str) -> dict[str, Any]:
    """Build a verification-safe draft from the event lines the brief prompt contains."""
    pairs = re.findall(r"\[(e\d+)\]\s+[^（\n]+（(\d{6})）", user)
    by_stock: dict[str, list[str]] = {}
    for event_id, stock_code in pairs:
        by_stock.setdefault(stock_code, []).append(event_id)
    if not by_stock:
        return {"summary": "过去一天关注股票无重要变化。", "stocks": []}
    return {
        "summary": "今日关注股票有新的研报更新。",
        "stocks": [
            {
                "stock_code": stock_code,
                "text": "关注要点见 " + "".join(f"[{event_id}]" for event_id in event_ids),
                "event_ids": event_ids,
            }
            for stock_code, event_ids in by_stock.items()
        ],
    }


@pytest.fixture
def llm_stubs(fake_llm: Any) -> Any:
    fake_llm.json_responses["report_extraction"] = {
        "rating_raw": "优于大市",
        "rating_page": 1,
        "target_price": None,
        "target_price_page": None,
        "analysts": [{"name": "陈伟奇", "sac_no": "S0980520110004"}],
        "points": [
            {"kind": "bull", "text": "主业稳健", "quote": "公司家电主业增长稳健", "page": 1},
            {"kind": "bull", "text": "海外增长", "quote": "海外收入增速高于国内", "page": 1},
            {"kind": "risk", "text": "竞争加剧", "quote": "风险提示:行业竞争加剧", "page": 1},
        ],
        "mentions": [],
        "themes": ["home_appliance"],
    }
    fake_llm.json_responses["forecast_fallback"] = {
        "forecasts": [
            {"metric": "eps", "fiscal_year": 2026, "value": "6.18", "unit": "元/股", "page": 1},
            {"metric": "eps", "fiscal_year": 2027, "value": "6.73", "unit": "元/股", "page": 1},
            {"metric": "eps", "fiscal_year": 2028, "value": "7.27", "unit": "元/股", "page": 1},
        ]
    }
    fake_llm.json_responses["argument_judge"] = {"label": "same", "reason": "e2e"}
    fake_llm.json_responses["brief_draft"] = _brief_draft
    return fake_llm


@pytest.fixture
def pdf_route() -> Iterator[Any]:
    """Every PDF URL for the sample report returns a valid tiny PDF."""
    with respx.mock(base_url="https://pdf.dfcfw.com") as mock:
        route = mock.get(f"/pdf/H3_{REPORT_ID}_1.pdf").mock(
            return_value=httpx.Response(200, content=PDF_BYTES, headers={"content-type": "application/pdf"})
        )
        yield route


# ---------------------------------------------------------------- HTTP helpers
def _add_watch(api: Any, headers: dict[str, str]) -> dict[str, Any]:
    watchlist = api.get(f"{API}/watchlists/me", headers=headers)
    assert watchlist.status_code == 200, watchlist.text
    response = api.post(
        f"{API}/watchlists/{watchlist.json()['id']}/items",
        headers=headers,
        json={"stock_code": STOCK},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _pending_briefs(api: Any, headers: dict[str, str]) -> list[dict[str, Any]]:
    response = api.get(f"{API}/briefs", params={"scope": "review"}, headers=headers)
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _approve(api: Any, headers: dict[str, str], brief_id: int) -> dict[str, Any]:
    response = api.post(
        f"{API}/briefs/{brief_id}/review",
        headers=headers,
        json={"action": "approve", "comment": "e2e smoke"},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _run_chain(
    queue: SyncQueue, api: Any, headers: dict[str, str], *, replay: bool = False
) -> list[dict[str, Any]]:
    """Universe + backfill -> watchlist -> pipeline -> brief generation; returns briefs waiting for review."""
    job_id = jobs.create("ingest_backfill", {"stock_codes": [STOCK]})
    core_tasks.enqueue("consensus.ingest.universe_sync")
    core_tasks.enqueue("consensus.ingest.backfill", job_id=job_id, stock_codes=[STOCK])
    queue.drain()

    _add_watch(api, headers)
    core_tasks.enqueue("consensus.pipeline.enqueue_pending")
    if replay:
        for name in DOWNSTREAM_TASKS:
            core_tasks.enqueue(name, report_id=REPORT_ID)
        core_tasks.enqueue("consensus.analytics.recompute_stock", stock_code=STOCK)
    queue.drain()

    core_tasks.enqueue("consensus.brief.generate_all")
    queue.drain()
    return _pending_briefs(api, headers)


def _counts() -> dict[str, int]:
    with session_scope() as session:
        return {
            table: int(session.execute(text(f"SELECT COUNT(*) FROM `{table}`")).scalar_one())
            for table in COUNTED_TABLES
        }


def _assert_pipeline_visible(api: Any, headers: dict[str, str]) -> None:
    """The processed report, its Milvus chunks, graph node and consensus snapshot are all visible over HTTP."""
    status = api.get(f"{API}/pipeline/status", headers=headers)
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["counts"]["extracted"] == 1
    for stage in ("index", "changes", "graph"):
        assert body["stages"][f"{stage}_done"] == 1
        assert body["stages"][f"{stage}_failed"] == 0
    assert body["parse_set"] == [STOCK]

    report = api.get(f"{API}/reports/{REPORT_ID}", headers=headers)
    assert report.status_code == 200, report.text
    detail = report.json()
    assert detail["status"] == "extracted"
    assert detail["report_date"] == REPORT_DATE.isoformat()
    assert (detail["index_status"], detail["changes_status"], detail["graph_status"]) == (
        "done",
        "done",
        "done",
    )
    assert any(point["verified"] for point in detail["points"])
    assert detail["forecasts"]

    search = api.post(
        f"{API}/search",
        headers=headers,
        json={"query": "公司家电主业增长稳健", "mode": "dense", "top_k": 5, "stock_codes": [STOCK]},
    )
    assert search.status_code == 200, search.text
    hits = search.json()
    assert hits, "indexed report must be searchable in Milvus"
    assert hits[0]["report_id"] == REPORT_ID

    graph = api.get(f"{API}/graph/companies/{STOCK}", headers=headers)
    assert graph.status_code == 200, graph.text
    nodes = graph.json()["nodes"]
    assert f"company:{STOCK}" in {node["id"] for node in nodes}
    assert any(node["label"] == "Theme" for node in nodes)

    consensus = api.get(f"{API}/stocks/{STOCK}/consensus", params={"metric": "eps"}, headers=headers)
    assert consensus.status_code == 200, consensus.text
    consensus_body = consensus.json()
    assert consensus_body["stock"]["code"] == STOCK
    assert consensus_body["rows"], "analytics must write a consensus snapshot for today"


# ---------------------------------------------------------------- AC1
def test_ac1_eastmoney_sample_reaches_a_published_brief(
    services: None,
    api_client: Any,
    sample_adapters: list[eastmoney.EmReport],
    parsed_document: ParsedDocument,
    llm_stubs: Any,
    pdf_route: Any,
    sync_queue: SyncQueue,
    make_user: Any,
    auth_headers: Any,
) -> None:
    user = make_user(role="analyst")
    headers = auth_headers(user)

    pending = _run_chain(sync_queue, api_client, headers)
    assert len(pending) == 1
    assert pending[0]["status"] == "pending_review"

    brief = _approve(api_client, headers, int(pending[0]["id"]))
    assert brief["status"] == "published"
    assert brief["final_md"]
    assert brief["reviewed_at"] is not None
    assert brief["reviewer_username"] == user["username"]

    _assert_pipeline_visible(api_client, headers)

    # Every stage of the chain actually ran (not just no-ops).
    assert set(DOWNSTREAM_TASKS) <= set(sync_queue.names())
    assert pdf_route.call_count == 1
    assert sync_queue.of("consensus.ingest.universe_sync")
    assert sync_queue.of("consensus.ingest.backfill")[0]["stock_codes"] == [STOCK]
    assert sync_queue.of("consensus.analytics.recompute_stock")


# ---------------------------------------------------------------- AC2
def test_ac2_running_the_same_chain_again_does_not_double_table_counts(
    services: None,
    api_client: Any,
    sample_adapters: list[eastmoney.EmReport],
    parsed_document: ParsedDocument,
    llm_stubs: Any,
    pdf_route: Any,
    sync_queue: SyncQueue,
    make_user: Any,
    auth_headers: Any,
) -> None:
    user = make_user(role="analyst")
    headers = auth_headers(user)

    pending = _run_chain(sync_queue, api_client, headers)
    assert len(pending) == 1
    assert _approve(api_client, headers, int(pending[0]["id"]))["status"] == "published"
    before = _counts()

    # Same chain again, including an explicit replay of every downstream task. download/parse/extract are
    # already claimed by their predecessors and must skip; index/changes/graph/recompute must replace rows.
    second = _run_chain(sync_queue, api_client, headers, replay=True)
    assert second == []  # generate_all sees today's brief and skips it
    after = _counts()

    assert after == before

    status = api_client.get(f"{API}/pipeline/status", headers=headers).json()
    assert status["counts"]["extracted"] == 1
    for stage in ("index", "changes", "graph"):
        assert status["stages"][f"{stage}_done"] == 1

    # The replayed stages really executed instead of being deduplicated away.
    last_download = (
        len(sync_queue.executed) - 1 - sync_queue.executed[::-1].index("consensus.pipeline.download_report")
    )
    replay_window = sync_queue.executed[last_download:]
    for name in DOWNSTREAM_TASKS[3:]:
        assert name in replay_window
    assert sync_queue.of("consensus.analytics.recompute_stock")[-1] == {"stock_code": STOCK}


# ---------------------------------------------------------------- edge case
def test_edge_every_contract_task_name_is_registered() -> None:
    """Every task name the dispatcher may deliver exists in ``celery_app.tasks`` (contracts/tasks.yaml)."""
    celery_app.loader.import_default_modules()
    contract = yaml.safe_load(CONTRACTS.read_text(encoding="utf-8"))
    expected = set(contract["tasks"])
    assert expected
    missing = sorted(expected - set(celery_app.tasks))
    assert missing == []
