"""Eval suite tests: synthetic data only (README 评审修订)."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text

from consensus.core import jobs
from consensus.core.db import session_scope
from consensus.core.testing import factories
from consensus.core.timeutil import utcnow
from consensus.core.types import Block, Page, ParsedDocument
from consensus.evals import service


def _hit(report_id: str, page_start: int, page_end: int | None = None) -> dict[str, Any]:
    return {"report_id": report_id, "page_start": page_start, "page_end": page_end or page_start}


# ---------------------------------------------------------------- extraction_eps
@pytest.mark.integration
def test_ac1_extraction_eps_exact_rate_counts_years(mysql: str) -> None:
    factories.stock("000333")
    guosen = factories.broker("国信证券")
    citic = factories.broker("中信证券")
    r1 = factories.report("000333", guosen, report_date=date(2026, 9, 10), status="extracted")
    r2 = factories.report("000333", guosen, report_date=date(2026, 9, 11), status="extracted")
    r3 = factories.report("000333", citic, report_date=date(2026, 9, 12), status="extracted")
    pairs = [(r1, "6.18", "6.1804"), (r2, "7.27", "7.2701"), (r3, "5.50", "5.00")]
    for report_id, em, pdf in pairs:
        factories.forecast(report_id, "eps", 2026, em, source="eastmoney")
        factories.forecast(report_id, "eps", 2026, pdf, source="pdf", method="table", page=1)

    metrics = service.run_extraction_eps()

    assert metrics["n"] == 3
    # PDF values are rounded to the Eastmoney precision first: 6.1804 -> 6.18.
    assert metrics["exact_rate"] == 0.6667
    assert metrics["within_1pct_rate"] == 0.6667
    assert metrics["by_broker"] == [
        {"broker": "中信证券", "n": 1, "exact_rate": 0.0},
        {"broker": "国信证券", "n": 2, "exact_rate": 1.0},
    ]
    assert metrics["worst"][0]["report_id"] == r3
    assert metrics["worst"][0]["fy"] == 2026
    assert metrics["worst"][0]["em"] == "5.5"
    assert metrics["worst"][0]["pdf"] == "5"


@pytest.mark.integration
def test_edge_no_comparable_samples_returns_n_zero_and_null_metrics(mysql: str) -> None:
    factories.stock("000333")
    report_id = factories.report("000333", status="extracted")
    # Only one source: not comparable.
    factories.forecast(report_id, "eps", 2026, "6.18", source="eastmoney")

    metrics = service.run_extraction_eps()

    assert metrics["n"] == 0
    assert metrics["exact_rate"] is None
    assert metrics["within_1pct_rate"] is None
    assert metrics["by_broker"] == []
    assert metrics["worst"] == []


@pytest.mark.integration
def test_rating_norm_confusion_matrix(mysql: str) -> None:
    factories.stock("000333")
    broker = factories.broker()
    factories.report("000333", broker, status="extracted", em_rating_norm=5, pdf_rating_norm=5)
    factories.report("000333", broker, status="extracted", em_rating_norm=4, pdf_rating_norm=4)
    factories.report("000333", broker, status="extracted", em_rating_norm=4, pdf_rating_norm=3)
    factories.report("000333", broker, status="extracted", em_rating_norm=3, pdf_rating_norm=None)

    metrics = service.run_rating_norm()

    assert metrics["n"] == 3
    assert metrics["agree_rate"] == 0.6667
    assert metrics["confusion"] == {"4": {"3": 1, "4": 1}, "5": {"5": 1}}


# ---------------------------------------------------------------- retrieval
def test_ac2_retrieval_hit_and_mrr_for_five_modes(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = [
        {
            "id": "q1",
            "question": "Q1",
            "stock_code": "000333",
            "gold": [{"report_id": "R1", "page": 3}],
            "reviewed": False,
        },
        {
            "id": "q2",
            "question": "Q2",
            "stock_code": "000333",
            "gold": [{"report_id": "R2", "page": 5}],
            "reviewed": False,
        },
    ]
    (tmp_path / service.RETRIEVAL_FILE).write_text(json.dumps(payload), encoding="utf-8")

    results: dict[tuple[str, str], list[dict[str, Any]]] = {
        ("dense", "Q1"): [_hit("R9", 1), _hit("R1", 2, 4)],
        ("dense", "Q2"): [_hit("R2", 5)],
        ("sparse", "Q1"): [],
        ("sparse", "Q2"): [_hit("R8", 1), _hit("R7", 1), _hit("R2", 5, 6)],
        ("bm25", "Q1"): [_hit("R1", 3)],
        ("bm25", "Q2"): [_hit("R2", 5)],
        ("hybrid", "Q1"): [_hit("R9", 1), _hit("R9", 1), _hit("R9", 1), _hit("R9", 1), _hit("R1", 3)],
        ("hybrid", "Q2"): [_hit("R9", 1), _hit("R2", 5)],
        ("hybrid_rerank", "Q1"): [_hit("R1", 3)],
        ("hybrid_rerank", "Q2"): [_hit("R8", 1)],
    }
    calls: list[tuple[str, str, list[str] | None]] = []

    def fake_search(
        query: str,
        *,
        mode: str,
        top_k: int,
        stock_codes: list[str] | None = None,
        **_: Any,
    ) -> list[dict[str, Any]]:
        assert top_k == 5
        calls.append((query, mode, stock_codes))
        return results[(mode, query)]

    monkeypatch.setattr(service, "search", fake_search)

    metrics = service.run_retrieval(data_dir=tmp_path)

    assert metrics["n"] == 2
    assert metrics["modes"] == {
        "dense": {"hit1": 0.5, "hit3": 1.0, "hit5": 1.0, "mrr": 0.75},
        "sparse": {"hit1": 0.0, "hit3": 0.5, "hit5": 0.5, "mrr": 0.1667},
        "bm25": {"hit1": 1.0, "hit3": 1.0, "hit5": 1.0, "mrr": 1.0},
        "hybrid": {"hit1": 0.0, "hit3": 0.5, "hit5": 1.0, "mrr": 0.35},
        "hybrid_rerank": {"hit1": 0.5, "hit3": 0.5, "hit5": 0.5, "mrr": 0.5},
    }
    assert len(calls) == 10
    assert all(stock_codes == ["000333"] for _, _, stock_codes in calls)


def test_edge_retrieval_no_questions_returns_null_metrics(tmp_path: Any) -> None:
    (tmp_path / service.RETRIEVAL_FILE).write_text("[]", encoding="utf-8")

    metrics = service.run_retrieval(data_dir=tmp_path)

    assert metrics["n"] == 0
    for mode in service.MODES:
        assert metrics["modes"][mode] == {"hit1": None, "hit3": None, "hit5": None, "mrr": None}


# ---------------------------------------------------------------- argument_change
def _argument_change(
    report_id: str,
    prev_report_id: str,
    point_id: str,
    prev_point_id: str | None,
    label: str,
) -> None:
    with session_scope() as s:
        s.execute(
            text(
                "INSERT INTO argument_changes (report_id, prev_report_id, change_key, point_id, "
                "prev_point_id, label, is_unique_view, baseline, created_at) "
                "VALUES (:r, :pr, :k, :p, :pp, :l, 0, 'prev', :t)"
            ),
            {
                "r": report_id,
                "pr": prev_report_id,
                "k": point_id,
                "p": point_id,
                "pp": prev_point_id,
                "l": label,
                "t": utcnow(),
            },
        )


@pytest.mark.integration
def test_argument_change_accuracy_and_confusion(mysql: str, tmp_path: Any) -> None:
    factories.stock("000333")
    broker = factories.broker()
    prev = factories.report("000333", broker, status="extracted")
    new = factories.report("000333", broker, status="extracted", report_date=date(2026, 9, 12))
    prev_point = factories.point(prev, 0)
    same_point = factories.point(new, 0)
    changed_point = factories.point(new, 1)
    _argument_change(new, prev, same_point, prev_point, "same")
    _argument_change(new, prev, changed_point, prev_point, "changed")
    pairs = [
        {"new_point_id": same_point, "prev_point_id": prev_point, "gold_label": "same"},
        {"new_point_id": changed_point, "prev_point_id": prev_point, "gold_label": "same"},
    ]
    (tmp_path / service.ARGUMENT_FILE).write_text(json.dumps(pairs), encoding="utf-8")

    metrics = service.run_argument_change(data_dir=tmp_path)

    assert metrics["n"] == 2
    assert metrics["accuracy"] == 0.5
    assert metrics["confusion"] == {"same": {"changed": 1, "same": 1}}


def test_edge_argument_change_no_pairs_returns_null_accuracy(tmp_path: Any) -> None:
    (tmp_path / service.ARGUMENT_FILE).write_text("[]", encoding="utf-8")

    metrics = service.run_argument_change(data_dir=tmp_path)

    assert metrics == {"n": 0, "accuracy": None, "confusion": {}}


# ---------------------------------------------------------------- parser_compare
def _parsed_doc(parser: str, eps: str) -> ParsedDocument:
    return ParsedDocument(
        parser=parser,
        parser_version="test",
        page_count=1,
        pages=[Page(page=1, text="盈利预测")],
        blocks=[
            Block(
                idx=0,
                page=1,
                type="table",
                text="盈利预测 单位：元",
                html=(
                    "<table><tr><th>指标</th><th>2026E</th></tr>"
                    f"<tr><td>每股收益（元）</td><td>{eps}</td></tr></table>"
                ),
            )
        ],
    )


@pytest.mark.integration
def test_parser_compare_rates(mysql: str, monkeypatch: pytest.MonkeyPatch, fake_models: Any) -> None:
    factories.stock("000333")
    report_id = factories.report(
        "000333",
        status="downloaded",
        pdf_object_key="reports/000333/AP1.pdf",
        report_date=date(2026, 9, 10),
    )
    factories.forecast(report_id, "eps", 2026, "6.18", source="eastmoney")
    fake_models.parse_by_prefer = {
        "mineru": _parsed_doc("mineru", "6.18"),
        "docling": _parsed_doc("docling", "6.20"),
    }
    monkeypatch.setattr(service.storage, "get_object", lambda key: b"%PDF-1.4")

    metrics = service.run_parser_compare()

    assert metrics["n"] == 1
    assert metrics["mineru"]["table_found_rate"] == 1.0
    assert metrics["mineru"]["eps_exact_rate"] == 1.0
    assert metrics["docling"]["table_found_rate"] == 1.0
    assert metrics["docling"]["eps_exact_rate"] == 0.0
    assert metrics["mineru"]["avg_seconds"] is not None
    assert metrics["docling"]["avg_seconds"] is not None
    assert metrics["mineru"]["errors"] == 0
    assert metrics["docling"]["errors"] == 0


@pytest.mark.integration
def test_parser_compare_counts_storage_and_parser_errors(
    mysql: str, monkeypatch: pytest.MonkeyPatch, fake_models: Any
) -> None:
    factories.stock("000333")
    factories.report(
        "000333",
        status="downloaded",
        pdf_object_key="reports/000333/missing.pdf",
        report_date=date(2026, 9, 11),
    )
    parsed_ok = factories.report(
        "000333",
        status="downloaded",
        pdf_object_key="reports/000333/ok.pdf",
        report_date=date(2026, 9, 10),
    )
    factories.forecast(parsed_ok, "eps", 2026, "6.18", source="eastmoney")
    fake_models.parse_by_prefer = {
        "mineru": RuntimeError("parser down"),
        "docling": _parsed_doc("docling", "6.18"),
    }

    def fake_get(key: str) -> bytes:
        if key == "reports/000333/missing.pdf":
            raise RuntimeError("object not found")
        return b"%PDF-1.4"

    monkeypatch.setattr(service.storage, "get_object", fake_get)

    metrics = service.run_parser_compare()

    assert metrics["n"] == 2
    # missing.pdf fails for both parsers; ok.pdf fails only for MinerU.
    assert metrics["mineru"]["errors"] == 2
    assert metrics["mineru"]["table_found_rate"] == 0.0
    assert metrics["mineru"]["eps_exact_rate"] is None
    assert metrics["docling"]["errors"] == 1
    assert metrics["docling"]["table_found_rate"] == 0.5
    assert metrics["docling"]["eps_exact_rate"] == 1.0


@pytest.mark.integration
def test_edge_parser_compare_without_downloaded_reports(mysql: str) -> None:
    factories.stock("000333")
    factories.report("000333", status="extracted")

    metrics = service.run_parser_compare()

    assert metrics["n"] == 0
    for parser in ("mineru", "docling"):
        assert metrics[parser] == {
            "table_found_rate": None,
            "eps_exact_rate": None,
            "avg_seconds": None,
            "errors": 0,
        }


# ---------------------------------------------------------------- task failure
@pytest.mark.integration
def test_edge_missing_data_file_fails_job_with_path(
    mysql: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from consensus.evals.tasks import run as eval_run

    monkeypatch.setattr(service, "DATA_DIR", tmp_path)
    monkeypatch.setattr("consensus.core.progress.report", lambda *args, **kwargs: None)
    job_id = jobs.create("eval_run", {"suite": "retrieval"}, created_by=None)

    with pytest.raises(FileNotFoundError) as excinfo:
        eval_run(job_id=job_id, suite="retrieval")

    expected = tmp_path / service.RETRIEVAL_FILE
    assert str(expected) in str(excinfo.value)
    row = jobs.get(job_id)
    assert row is not None
    assert row["status"] == "failed"
    assert str(expected) in str(row["error"])
