"""``consensus.extract.extract_report`` (contracts/tasks.yaml): parsed -> extracting -> extracted.

Pipeline (README §2–4):
1. claim the report with a conditional ``parsed -> extracting`` update (a re-delivered message is a no-op);
2. read ``parsed_docs`` from Mongo;
3. parse the forecast table with ``extract.tables.parse_forecast_tables`` (code); when the table is not found, use the
   LLM fallback and verify every number;
4. run the LLM extraction and verify each quote / number / theme;
5. persist everything in one transaction and enqueue ``recompute_stock`` + ``index_report`` (and ``changes_report``
   for newer reports by the same broker on the same stock).

LLM_UNAVAILABLE releases the report back to ``parsed`` without counting an attempt; every other error marks it
``extract_failed`` (attempts + 1) and is re-raised.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from consensus.core import tasks as core_tasks
from consensus.core.celery_app import celery_app
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.mongo import PARSED_DOCS, get_db
from consensus.core.timeutil import utcnow
from consensus.core.types import ParsedDocument
from consensus.extract import llm_extract
from consensus.extract.llm_extract import ForecastCandidate, Issue
from consensus.extract.persist import persist_extraction


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    return value


def _claim(report_id: str) -> dict[str, Any] | None:
    """Conditionally take parsed -> extracting. Returns the report row, or None if this worker must stop."""
    now = utcnow()
    with session_scope() as session:
        row = (
            session.execute(
                text("SELECT stock_code, broker_id, report_date, status FROM reports WHERE report_id = :r"),
                {"r": report_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None or row["status"] != "parsed":
            return None
        claimed = session.execute(  # type: ignore[attr-defined]
            text(
                "UPDATE reports SET status = 'extracting', updated_at = :now "
                "WHERE report_id = :r AND status = 'parsed'"
            ),
            {"now": now, "r": report_id},
        ).rowcount
        if not claimed:
            return None
        return dict(row)


def _release(report_id: str, error: str) -> None:
    """LLM_UNAVAILABLE: back to parsed, attempts unchanged (it is not this report's fault)."""
    with session_scope() as session:
        session.execute(
            text(
                "UPDATE reports SET status = 'parsed', last_error = :e, updated_at = :now "
                "WHERE report_id = :r AND status = 'extracting'"
            ),
            {"e": error[:1000], "now": utcnow(), "r": report_id},
        )


def _fail(report_id: str, error: str) -> None:
    with session_scope() as session:
        session.execute(
            text(
                "UPDATE reports SET status = 'extract_failed', attempts = attempts + 1, "
                "last_error = :e, updated_at = :now WHERE report_id = :r AND status = 'extracting'"
            ),
            {"e": error[:1000], "now": utcnow(), "r": report_id},
        )


def _load_document(report_id: str) -> ParsedDocument:
    raw = get_db()[PARSED_DOCS].find_one({"_id": report_id})
    if raw is None:
        raise AppError(ErrorCode.UPSTREAM_ERROR, f"parsed_docs missing for {report_id}", 502)
    return ParsedDocument.model_validate(
        {key: raw[key] for key in ("parser", "parser_version", "page_count", "pages", "blocks")}
    )


def _parse_tables(doc: ParsedDocument, report_date: date) -> Any:
    # Imported lazily: T06 owns extract/tables.py, so tests can monkeypatch it without importing the real module.
    from consensus.extract.tables import parse_forecast_tables

    return parse_forecast_tables(doc, report_date)


def _table_forecasts(result: Any) -> list[ForecastCandidate]:
    rows: list[ForecastCandidate] = []
    for forecast in getattr(result, "forecasts", []) or []:
        rows.append(
            ForecastCandidate(
                metric=str(forecast.metric),
                fiscal_year=int(forecast.fiscal_year),
                value=Decimal(str(forecast.value)),
                page=int(forecast.page) if forecast.page is not None else None,
                unit_raw=getattr(forecast, "unit_raw", None),
                method="table",
            )
        )
    return rows


def _table_issues(result: Any) -> list[Issue]:
    issues: list[Issue] = []
    for item in getattr(result, "issues", []) or []:
        if isinstance(item, Issue):
            issues.append(item)
            continue
        field, code, detail = ([*list(item), ""])[:3]
        issues.append(Issue(str(field), str(code), str(detail or "")))
    return issues


@celery_app.task(name="consensus.extract.extract_report")
def extract_report(report_id: str) -> dict[str, Any] | None:
    report = _claim(report_id)
    if report is None:
        return None
    try:
        doc = _load_document(report_id)
        table = _parse_tables(doc, _as_date(report["report_date"]))

        table_forecasts = _table_forecasts(table)
        issues = _table_issues(table)
        if not getattr(table, "table_found", False) or not table_forecasts:
            # the fallback records table_not_found itself; drop T06's copy to avoid a duplicate row
            issues = [issue for issue in issues if issue.issue != "table_not_found"]
            fallback, fallback_issues = llm_extract.extract_forecast_fallback(
                doc, _as_date(report["report_date"])
            )
            forecasts = fallback
            issues.extend(fallback_issues)
        else:
            forecasts = table_forecasts

        extraction = llm_extract.extract(doc)
        extraction.issues = issues + extraction.issues

        result = persist_extraction(
            report_id,
            extraction=extraction,
            forecasts=forecasts,
            table_forecasts=table_forecasts,
        )
    except AppError as exc:
        if exc.code == ErrorCode.LLM_UNAVAILABLE:
            _release(report_id, exc.message)
            return None
        _fail(report_id, exc.message)
        raise
    except Exception as exc:
        _fail(report_id, f"{type(exc).__name__}: {exc}")
        raise

    stock_code = str(report["stock_code"])
    core_tasks.enqueue("consensus.analytics.recompute_stock", stock_code=stock_code)
    core_tasks.enqueue("consensus.index.index_report", report_id=report_id)
    for successor in result.successors:
        core_tasks.enqueue("consensus.changes.changes_report", report_id=successor)

    return {
        "report_id": report_id,
        "points": len(extraction.points),
        "mentions": len(extraction.mentions),
        "forecasts": len(forecasts),
        "successors": result.successors,
    }
