"""Persist one extraction result (README §4).

Everything in MySQL happens in a single transaction: delete this report's old points / mentions / report_themes /
extraction_issues / source=pdf forecasts, then insert the new rows and update ``reports`` (status = extracted, PDF
rating / target price, and the three downstream stages back to pending). Re-extraction of a report also resets the
``changes_status`` of a newer report by the same broker on the same stock (spec §4.10 后继重算).

The raw LLM output and the code-parsed table result go to Mongo ``extraction_raw``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from consensus.core import mongo
from consensus.core.config import get_settings
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.log import logger
from consensus.core.serialize import dec
from consensus.core.timeutil import utcnow
from consensus.extract.linking import link_mentions, normalize_name
from consensus.extract.llm_extract import (
    ISSUE_CODES,
    PROMPT_VERSION,
    Extraction,
    ForecastCandidate,
    Issue,
)

REPORT_RETENTION_DAYS = 365


@dataclass
class PersistResult:
    successors: list[str]


@dataclass
class _Report:
    stock_code: str
    broker_id: int
    report_date: date


def _issue_row(report_id: str, issue: Issue, now: Any) -> dict[str, Any]:
    code = issue.issue
    if code not in ISSUE_CODES:
        logger.warning(
            "unknown extraction issue code {!r} for report {}; storing schema_invalid",
            issue.issue,
            report_id,
        )
        code = "schema_invalid"
    return {
        "r": report_id,
        "f": str(issue.field)[:40],
        "i": code,
        "d": str(issue.detail or "")[:1000],
        "t": now,
    }


def _backfill_analysts(session: Session, report_id: str, extraction: Extraction, now: Any) -> list[Issue]:
    """Fill analysts.sac_no for authors of this report whose name the LLM returned (README §2)."""
    rows = session.execute(
        text(
            "SELECT a.id, a.name, a.sac_no FROM analysts a "
            "JOIN report_analysts ra ON ra.analyst_id = a.id WHERE ra.report_id = :r"
        ),
        {"r": report_id},
    ).all()
    by_name: dict[str, list[tuple[int, str | None]]] = {}
    for analyst_id, name, sac_no in rows:
        by_name.setdefault(normalize_name(str(name)), []).append((int(analyst_id), sac_no))

    issues: list[Issue] = []
    for analyst in extraction.analysts:
        if not analyst.sac_no:
            continue
        matches = by_name.get(normalize_name(analyst.name), [])
        if len(matches) != 1:
            continue
        analyst_id, current = matches[0]
        field = f"analyst.{analyst.name}.sac_no"
        if current:
            if current != analyst.sac_no:
                issues.append(Issue(field, "schema_invalid", f"existing sac_no {current} differs"))
            continue
        try:
            # A concurrent extraction may have taken the same unique sac_no: roll back only this statement.
            with session.begin_nested():
                session.execute(
                    text(
                        "UPDATE analysts SET sac_no = :s, updated_at = :t WHERE id = :id AND sac_no IS NULL"
                    ),
                    {"s": analyst.sac_no, "t": now, "id": analyst_id},
                )
        except IntegrityError:
            holder = session.execute(
                text("SELECT id FROM analysts WHERE sac_no = :s"), {"s": analyst.sac_no}
            ).scalar()
            issues.append(
                Issue(
                    field,
                    "schema_invalid",
                    f"sac_no {analyst.sac_no} already belongs to analyst {holder}",
                )
            )
    return issues


def _em_mismatches(session: Session, report_id: str, forecasts: list[ForecastCandidate]) -> list[Issue]:
    """pdf eps vs eastmoney eps: relative difference >= 1% is an em_mismatch issue (README §4)."""
    em = {
        int(year): Decimal(str(value))
        for year, value in session.execute(
            text(
                "SELECT fiscal_year, value FROM forecasts "
                "WHERE report_id = :r AND metric = 'eps' AND source = 'eastmoney'"
            ),
            {"r": report_id},
        ).all()
    }
    issues: list[Issue] = []
    for forecast in forecasts:
        if forecast.metric != "eps":
            continue
        old = em.get(forecast.fiscal_year)
        if old is None:
            continue
        if old == 0:
            mismatch = forecast.value != 0
        else:
            mismatch = abs(forecast.value - old) / abs(old) >= Decimal("0.01")
        if mismatch:
            issues.append(
                Issue(
                    f"forecast.eps.{forecast.fiscal_year}",
                    "em_mismatch",
                    f"pdf={forecast.value} eastmoney={old}",
                )
            )
    return issues


def _dedupe_forecasts(forecasts: list[ForecastCandidate]) -> list[ForecastCandidate]:
    seen: set[tuple[str, int]] = set()
    out: list[ForecastCandidate] = []
    for forecast in forecasts:
        key = (forecast.metric, forecast.fiscal_year)
        if key in seen:
            continue
        seen.add(key)
        out.append(forecast)
    return out


def _successors(session: Session, report: _Report) -> list[str]:
    """The immediately following report (same broker + stock, within 365 days) must recompute its changes."""
    limit = report.report_date + timedelta(days=REPORT_RETENTION_DAYS)
    row = session.execute(
        text(
            "SELECT report_id, status FROM reports WHERE broker_id = :b AND stock_code = :c "
            "AND report_date > :d AND report_date <= :lim "
            "ORDER BY report_date, report_id LIMIT 1"
        ),
        {"b": report.broker_id, "c": report.stock_code, "d": report.report_date, "lim": limit},
    ).one_or_none()
    if row is None or row[1] != "extracted":
        return []
    return [str(row[0])]


def save_raw(
    report_id: str,
    extraction: Extraction,
    table_forecasts: list[ForecastCandidate],
) -> None:
    """Upsert Mongo ``extraction_raw`` (data-model.md#extraction_raw). Never fails the extraction."""
    raw = {
        "_id": report_id,
        "model": get_settings().llm_model,
        "prompt_version": PROMPT_VERSION,
        "output": extraction.raw,
        "table_forecasts": [
            {
                "metric": f.metric,
                "fiscal_year": f.fiscal_year,
                "value": dec(f.value),
                "page": f.page,
                "unit_raw": f.unit_raw,
                "method": f.method,
            }
            for f in table_forecasts
        ],
        "created_at": utcnow(),
    }
    try:
        mongo.get_db()[mongo.EXTRACTION_RAW].replace_one({"_id": report_id}, raw, upsert=True)
    except Exception as exc:  # raw output is diagnostic only; the extraction itself already succeeded
        logger.warning("extraction_raw write failed for {}: {}", report_id, type(exc).__name__)


def persist_extraction(
    report_id: str,
    *,
    extraction: Extraction,
    forecasts: list[ForecastCandidate],
    table_forecasts: list[ForecastCandidate],
) -> PersistResult:
    now = utcnow()
    forecasts = _dedupe_forecasts(forecasts)

    with session_scope() as session:
        row = (
            session.execute(
                text("SELECT stock_code, broker_id, report_date FROM reports WHERE report_id = :r"),
                {"r": report_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return PersistResult(successors=[])
        report = _Report(
            stock_code=str(row["stock_code"]),
            broker_id=int(row["broker_id"]),
            report_date=row["report_date"],
        )

        issues = list(extraction.issues)
        issues.extend(_em_mismatches(session, report_id, forecasts))
        issues.extend(_backfill_analysts(session, report_id, extraction, now))

        # ---- delete the previous extraction of this report (same transaction)
        for table in ("points", "mentions", "report_themes", "extraction_issues"):
            session.execute(text(f"DELETE FROM {table} WHERE report_id = :r"), {"r": report_id})
        session.execute(
            text("DELETE FROM forecasts WHERE report_id = :r AND source = 'pdf'"), {"r": report_id}
        )

        # ---- points (unverified ones are kept with verified=0, spec §4.9)
        for idx, point in enumerate(extraction.points[:12]):
            session.execute(
                text(
                    "INSERT INTO points (point_id, report_id, stock_code, broker_id, report_date, idx, kind, "
                    "text, quote, page, verified, created_at) VALUES (:p, :r, :c, :b, :d, :i, :k, :tx, :q, "
                    ":pg, :v, :t)"
                ),
                {
                    "p": f"{report_id}:{idx}",
                    "r": report_id,
                    "c": report.stock_code,
                    "b": report.broker_id,
                    "d": report.report_date,
                    "i": idx,
                    "k": point.kind,
                    "tx": point.text[:500],
                    "q": point.quote[:1000],
                    "pg": point.page,
                    "v": int(point.verified),
                    "t": now,
                },
            )

        # ---- mentions (entity-linked; mentions of the covered company were dropped by link_mentions)
        linked = link_mentions(session, extraction.mentions, report.stock_code)
        for mention in linked:
            session.execute(
                text(
                    "INSERT INTO mentions (report_id, stock_code, name, linked_code, relation, quote, page, "
                    "verified, created_at) VALUES (:r, :c, :n, :l, :rel, :q, :p, :v, :t)"
                ),
                {
                    "r": report_id,
                    "c": report.stock_code,
                    "n": mention.name[:100],
                    "l": mention.linked_code,
                    "rel": mention.relation,
                    "q": mention.quote[:1000],
                    "p": mention.page,
                    "v": int(mention.verified),
                    "t": now,
                },
            )

        # ---- themes (codes must exist in the themes table)
        known = {str(code) for (code,) in session.execute(text("SELECT code FROM themes")).all()}
        for theme_code in extraction.themes:
            if theme_code in known:
                session.execute(
                    text("INSERT INTO report_themes (report_id, theme_code) VALUES (:r, :t)"),
                    {"r": report_id, "t": theme_code},
                )

        # ---- issues
        for issue in issues:
            session.execute(
                text(
                    "INSERT INTO extraction_issues (report_id, field, issue, detail, occurred_at) "
                    "VALUES (:r, :f, :i, :d, :t)"
                ),
                _issue_row(report_id, issue, now),
            )

        # ---- forecasts from the PDF (source = pdf; method = table | llm)
        for forecast in forecasts:
            session.execute(
                text(
                    "INSERT INTO forecasts (report_id, stock_code, broker_id, report_date, metric, fiscal_year, "
                    "value, source, method, page, created_at) VALUES (:r, :c, :b, :d, :m, :y, :v, 'pdf', :me, "
                    ":p, :t)"
                ),
                {
                    "r": report_id,
                    "c": report.stock_code,
                    "b": report.broker_id,
                    "d": report.report_date,
                    "m": forecast.metric,
                    "y": forecast.fiscal_year,
                    "v": forecast.value,
                    "me": forecast.method,
                    "p": forecast.page,
                    "t": now,
                },
            )

        # ---- report row: extracted + downstream stages back to pending
        assignments = [
            "status = 'extracted'",
            "attempts = 0",
            "last_error = NULL",
            "pdf_rating_raw = :rating",
            "pdf_rating_norm = :rating_norm",
            "index_status = 'pending'",
            "changes_status = 'pending'",
            "graph_status = 'pending'",
            "stage_attempts = 0",
            "updated_at = :now",
        ]
        params: dict[str, Any] = {
            "rating": extraction.rating_raw,
            "rating_norm": extraction.rating_norm,
            "now": now,
            "r": report_id,
        }
        if extraction.target_price is not None:
            assignments.append("target_price = :tp")
            assignments.append("target_price_source = 'pdf'")
            params["tp"] = extraction.target_price
        else:
            # a stale PDF target price must not survive a re-extraction that found none; eastmoney is kept
            assignments.append(
                "target_price = CASE WHEN target_price_source = 'pdf' THEN NULL ELSE target_price END"
            )
            assignments.append(
                "target_price_source = CASE WHEN target_price_source = 'pdf' THEN NULL "
                "ELSE target_price_source END"
            )
        updated = session.execute(  # type: ignore[attr-defined]
            text(
                f"UPDATE reports SET {', '.join(assignments)} WHERE report_id = :r AND status = 'extracting'"
            ),
            params,
        ).rowcount
        if updated != 1:
            # Another worker changed the status (sweep / re-delivery): roll the whole transaction back.
            raise AppError(ErrorCode.CONFLICT, f"report {report_id} is no longer extracting", 409)

        # ---- a newer report by the same broker / stock must recompute its changes (spec §4.10)
        successors = _successors(session, report)
        for successor in successors:
            session.execute(
                text("UPDATE reports SET changes_status = 'pending', updated_at = :t WHERE report_id = :r"),
                {"t": now, "r": successor},
            )

    save_raw(report_id, extraction, table_forecasts)
    return PersistResult(successors=successors)
