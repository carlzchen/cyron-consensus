"""Evaluation suites (US-12).

Five suites compare stored extraction results against labelled data or against
another parser.  The metric shapes are the ones documented in
``src/consensus/evals/README.md``; all rates are rounded to four decimals so
the HTTP JSON stays stable (for example ``2/3 -> 0.6667``).

The module is a test tool: besides the storage clients it may import the search
entry point and the forecast-table parser (the only cross-module imports
allowed by planning/architecture.md §3).
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import bindparam, text

from consensus.core import models, storage
from consensus.core.db import session_scope
from consensus.core.log import logger
from consensus.core.serialize import dec
from consensus.extract import tables as extract_tables
from consensus.extract.tables import TableResult
from consensus.search import service as search_service

SUITES: tuple[str, ...] = (
    "extraction_eps",
    "rating_norm",
    "retrieval",
    "argument_change",
    "parser_compare",
)
MODES: tuple[str, ...] = ("dense", "sparse", "bm25", "hybrid", "hybrid_rerank")

DATA_DIR = Path(__file__).resolve().parent / "data"
RETRIEVAL_FILE = "retrieval_questions.json"
ARGUMENT_FILE = "argument_pairs.json"
DEFAULT_PARSER_LIMIT = 50
RETRIEVAL_TOP_K = 5
RATE_PLACES = 4


# ---------------------------------------------------------------- shared helpers
def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, RATE_PLACES)


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), RATE_PLACES)


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _places(value: Decimal) -> int:
    """Number of decimals in the value as written (``6.180000`` -> 2)."""
    exponent = value.normalize().as_tuple().exponent
    return max(0, -int(exponent))


def _round_like(value: Decimal, reference: Decimal) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-_places(reference)), rounding=ROUND_HALF_UP)


def _relative_error(em: Decimal, pdf: Decimal) -> Decimal:
    if em == 0:
        return Decimal(0) if pdf == 0 else Decimal("Infinity")
    return abs(pdf - em) / abs(em)


def _eps_exact(em_value: Any, pdf_value: Any) -> bool:
    em = _decimal(em_value)
    pdf = _decimal(pdf_value)
    return _round_like(pdf, em) == em


def _data_path(filename: str, data_dir: str | Path | None = None) -> Path:
    return (Path(data_dir) if data_dir is not None else DATA_DIR) / filename


def _load_json(filename: str, data_dir: str | Path | None = None) -> Any:
    path = _data_path(filename, data_dir)
    if not path.is_file():
        raise FileNotFoundError(f"eval data file not found: {path}")
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _as_items(payload: Any, key: str) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        payload = payload.get(key, [])
    if not isinstance(payload, list):
        raise ValueError(f"eval data must be a JSON list or an object with {key!r}")
    return [item for item in payload if isinstance(item, dict)]


# These indirections keep the suites testable while still using the real
# implementations in production (and satisfy the architecture import rule).
def search(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """Call ``consensus.search.service.search`` (monkeypatch either this alias or the service)."""
    return search_service.search(*args, **kwargs)


def parse_forecast_tables(doc: Any, report_date: date) -> TableResult:
    """Call ``consensus.extract.tables.parse_forecast_tables``."""
    return extract_tables.parse_forecast_tables(doc, report_date)


# ---------------------------------------------------------------- extraction_eps
def run_extraction_eps(limit: int | None = None) -> dict[str, Any]:
    sql = (
        "SELECT e.report_id, e.fiscal_year, e.value AS em, p.value AS pdf, "
        "       e.broker_id, b.name AS broker_name "
        "FROM forecasts e "
        "JOIN forecasts p ON p.report_id = e.report_id AND p.metric = e.metric "
        "                AND p.fiscal_year = e.fiscal_year AND p.source = 'pdf' "
        "JOIN brokers b ON b.id = e.broker_id "
        "WHERE e.metric = 'eps' AND e.source = 'eastmoney' "
        "ORDER BY e.report_id, e.fiscal_year"
    )
    params: dict[str, Any] = {}
    if limit is not None:
        sql += " LIMIT :limit"
        params["limit"] = limit
    with session_scope() as s:
        rows = s.execute(text(sql), params).mappings().all()

    exact = 0
    within = 0
    by_broker: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    worst: list[tuple[Decimal, str, int, Decimal, Decimal]] = []
    for row in rows:
        em = _decimal(row["em"])
        pdf = _decimal(row["pdf"])
        is_exact = _round_like(pdf, em) == em
        if is_exact:
            exact += 1
        if is_exact or _relative_error(em, pdf) < Decimal("0.01"):
            within += 1
        name = str(row["broker_name"] or "")
        by_broker[name][0] += 1
        if is_exact:
            by_broker[name][1] += 1
        worst.append((_relative_error(em, pdf), str(row["report_id"]), int(row["fiscal_year"]), em, pdf))

    n = len(rows)
    worst.sort(key=lambda item: (-item[0], item[1], item[2]))
    brokers = [
        {"broker": name, "n": counts[0], "exact_rate": _rate(counts[1], counts[0])}
        for name, counts in sorted(by_broker.items())
    ]
    return {
        "n": n,
        "exact_rate": _rate(exact, n),
        "within_1pct_rate": _rate(within, n),
        "by_broker": brokers,
        "worst": [
            {"report_id": report_id, "fy": fy, "em": dec(em), "pdf": dec(pdf)}
            for _, report_id, fy, em, pdf in worst[:20]
        ],
    }


# ---------------------------------------------------------------- rating_norm
def run_rating_norm(limit: int | None = None) -> dict[str, Any]:
    sql = (
        "SELECT report_id, em_rating_norm, pdf_rating_norm FROM reports "
        "WHERE em_rating_norm IS NOT NULL AND pdf_rating_norm IS NOT NULL "
        "ORDER BY report_date DESC, report_id"
    )
    params: dict[str, Any] = {}
    if limit is not None:
        sql += " LIMIT :limit"
        params["limit"] = limit
    with session_scope() as s:
        rows = s.execute(text(sql), params).mappings().all()

    agree = 0
    confusion: dict[str, dict[str, int]] = {}
    for row in rows:
        em = str(int(row["em_rating_norm"]))
        pdf = str(int(row["pdf_rating_norm"]))
        if em == pdf:
            agree += 1
        bucket = confusion.setdefault(em, {})
        bucket[pdf] = bucket.get(pdf, 0) + 1
    ordered = {
        em: {pdf: counts[pdf] for pdf in sorted(counts, key=int)}
        for em, counts in sorted(confusion.items(), key=lambda item: int(item[0]))
    }
    return {"n": len(rows), "agree_rate": _rate(agree, len(rows)), "confusion": ordered}


# ---------------------------------------------------------------- retrieval
def _load_questions(data_dir: str | Path | None = None) -> list[dict[str, Any]]:
    questions = _as_items(_load_json(RETRIEVAL_FILE, data_dir), "questions")
    out: list[dict[str, Any]] = []
    for item in questions:
        if not item.get("question"):
            continue
        gold = item.get("gold") or []
        out.append(
            {
                "id": str(item.get("id", len(out) + 1)),
                "question": str(item["question"]),
                "stock_code": str(item["stock_code"]) if item.get("stock_code") else None,
                "gold": [g for g in gold if isinstance(g, dict) and g.get("report_id") is not None],
            }
        )
    return out


def _hit_rank(hits: list[dict[str, Any]], gold: list[dict[str, Any]], *, top_k: int) -> int | None:
    for rank, hit in enumerate(hits[:top_k], start=1):
        report_id = str(hit.get("report_id"))
        page_start = int(hit.get("page_start") or hit.get("page") or 0)
        page_end = int(hit.get("page_end") or page_start)
        for target in gold:
            if report_id != str(target.get("report_id")):
                continue
            page = int(target.get("page") or 0)
            if page_start <= page <= page_end:
                return rank
    return None


def run_retrieval(limit: int | None = None, data_dir: str | Path | None = None) -> dict[str, Any]:
    questions = _load_questions(data_dir)
    if limit is not None:
        questions = questions[:limit]
    n = len(questions)
    ranks: dict[str, list[int | None]] = {mode: [] for mode in MODES}
    for item in questions:
        filters: dict[str, Any] = {"stock_codes": [item["stock_code"]]} if item["stock_code"] else {}
        for mode in MODES:
            hits = search(item["question"], mode=mode, top_k=RETRIEVAL_TOP_K, **filters)
            ranks[mode].append(_hit_rank(hits, item["gold"], top_k=RETRIEVAL_TOP_K))

    modes: dict[str, dict[str, Any]] = {}
    for mode in MODES:
        found = ranks[mode]
        modes[mode] = {
            "hit1": _rate(sum(1 for rank in found if rank is not None and rank <= 1), n),
            "hit3": _rate(sum(1 for rank in found if rank is not None and rank <= 3), n),
            "hit5": _rate(sum(1 for rank in found if rank is not None and rank <= 5), n),
            "mrr": _mean([0.0 if rank is None else 1.0 / rank for rank in found]),
        }
    return {"n": n, "modes": modes}


# ---------------------------------------------------------------- argument_change
def _load_pairs(data_dir: str | Path | None = None) -> list[dict[str, Any]]:
    pairs = _as_items(_load_json(ARGUMENT_FILE, data_dir), "pairs")
    out: list[dict[str, Any]] = []
    for item in pairs:
        if item.get("new_point_id") is None or item.get("gold_label") is None:
            continue
        out.append(
            {
                "new_point_id": str(item["new_point_id"]),
                "prev_point_id": (
                    str(item["prev_point_id"]) if item.get("prev_point_id") is not None else None
                ),
                "gold_label": str(item["gold_label"]),
            }
        )
    return out


def run_argument_change(limit: int | None = None, data_dir: str | Path | None = None) -> dict[str, Any]:
    pairs = _load_pairs(data_dir)
    if limit is not None:
        pairs = pairs[:limit]
    point_ids = sorted({pair["new_point_id"] for pair in pairs})
    predicted: dict[str, str] = {}
    if point_ids:
        stmt = text(
            "SELECT point_id, prev_point_id, label FROM argument_changes WHERE point_id IN :ids"
        ).bindparams(bindparam("ids", expanding=True))
        with session_scope() as s:
            rows = s.execute(stmt, {"ids": point_ids}).mappings().all()
        for row in rows:
            predicted[str(row["point_id"])] = str(row["label"])

    correct = 0
    confusion: dict[str, dict[str, int]] = {}
    for pair in pairs:
        gold = pair["gold_label"]
        actual = predicted.get(pair["new_point_id"], "missing")
        if actual == gold:
            correct += 1
        bucket = confusion.setdefault(gold, {})
        bucket[actual] = bucket.get(actual, 0) + 1
    ordered = {
        gold: {actual: counts[actual] for actual in sorted(counts)}
        for gold, counts in sorted(confusion.items())
    }
    return {"n": len(pairs), "accuracy": _rate(correct, len(pairs)), "confusion": ordered}


# ---------------------------------------------------------------- parser_compare
class _ParserStats:
    def __init__(self) -> None:
        self.table_found = 0
        self.compared = 0
        self.exact = 0
        self.errors = 0
        self.seconds = 0.0

    def as_metrics(self, n: int) -> dict[str, Any]:
        return {
            "table_found_rate": _rate(self.table_found, n),
            "eps_exact_rate": _rate(self.exact, self.compared),
            "avg_seconds": _mean([self.seconds / n]) if n else None,
            "errors": self.errors,
        }


def _em_eps_by_report(report_ids: list[str]) -> dict[str, dict[int, Decimal]]:
    if not report_ids:
        return {}
    stmt = text(
        "SELECT report_id, fiscal_year, value FROM forecasts "
        "WHERE metric = 'eps' AND source = 'eastmoney' AND report_id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    with session_scope() as s:
        rows = s.execute(stmt, {"ids": report_ids}).mappings().all()
    out: dict[str, dict[int, Decimal]] = defaultdict(dict)
    for row in rows:
        out[str(row["report_id"])][int(row["fiscal_year"])] = _decimal(row["value"])
    return dict(out)


def _compare_forecasts(result: TableResult | None, em_eps: dict[int, Decimal], stats: _ParserStats) -> None:
    if result is None or not result.table_found:
        return
    stats.table_found += 1
    for forecast in result.forecasts:
        if forecast.metric != "eps":
            continue
        reference = em_eps.get(int(forecast.fiscal_year))
        if reference is None:
            continue
        stats.compared += 1
        if _eps_exact(reference, forecast.value):
            stats.exact += 1


def run_parser_compare(limit: int | None = None) -> dict[str, Any]:
    sample = DEFAULT_PARSER_LIMIT if limit is None else limit
    with session_scope() as s:
        reports = (
            s.execute(
                text(
                    "SELECT report_id, report_date, pdf_object_key FROM reports "
                    "WHERE pdf_object_key IS NOT NULL AND pdf_object_key <> '' "
                    "ORDER BY report_date DESC, report_id LIMIT :limit"
                ),
                {"limit": sample},
            )
            .mappings()
            .all()
        )
    report_ids = [str(row["report_id"]) for row in reports]
    em_eps = _em_eps_by_report(report_ids)
    stats = {prefer: _ParserStats() for prefer in ("mineru", "docling")}
    client = models.get_model_client()
    for row in reports:
        report_id = str(row["report_id"])
        storage_error: Exception | None = None
        try:
            pdf = storage.get_object(str(row["pdf_object_key"]))
        except Exception as exc:
            pdf = None
            storage_error = exc
        for prefer in ("mineru", "docling"):
            started = time.perf_counter()
            result: TableResult | None = None
            if storage_error is not None:
                stats[prefer].errors += 1
                logger.warning(
                    "parser_compare: report {} {} could not load pdf: {}", report_id, prefer, storage_error
                )
            elif pdf is not None:
                try:
                    doc = client.parse(pdf, prefer=prefer)
                    result = parse_forecast_tables(doc, row["report_date"])
                except Exception as exc:
                    stats[prefer].errors += 1
                    logger.warning("parser_compare: report {} {} failed: {}", report_id, prefer, exc)
                    result = None
            stats[prefer].seconds += time.perf_counter() - started
            _compare_forecasts(result, em_eps.get(report_id, {}), stats[prefer])

    n = len(reports)
    return {
        "n": n,
        "mineru": stats["mineru"].as_metrics(n),
        "docling": stats["docling"].as_metrics(n),
    }


# ---------------------------------------------------------------- dispatcher
def run_suite(suite: str, limit: int | None = None, data_dir: str | Path | None = None) -> dict[str, Any]:
    """Run one suite and return its ``metrics`` object."""
    if suite == "extraction_eps":
        return run_extraction_eps(limit)
    if suite == "rating_norm":
        return run_rating_norm(limit)
    if suite == "retrieval":
        return run_retrieval(limit, data_dir)
    if suite == "argument_change":
        return run_argument_change(limit, data_dir)
    if suite == "parser_compare":
        return run_parser_compare(limit)
    raise ValueError(f"unknown eval suite: {suite}")
