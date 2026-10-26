"""ingest storage access (planning/data-model.md: stocks, stock_aliases, brokers, analysts, reports,
report_analysts, forecasts, prices). Every write is INSERT ... ON DUPLICATE KEY UPDATE on the documented key.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from consensus.core.db import session_scope, upsert_id
from consensus.core.timeutil import utcnow
from consensus.ingest import service


# ------------------------------------------------------------------ stocks / aliases
def count_stocks() -> int:
    with session_scope() as s:
        return int(s.execute(text("SELECT COUNT(*) FROM stocks")).scalar_one())


def list_csi300_codes() -> list[str]:
    with session_scope() as s:
        rows = s.execute(text("SELECT code FROM stocks WHERE in_csi300 = 1 ORDER BY code")).scalars()
        return [str(code) for code in rows]


def get_stock(code: str) -> dict[str, Any] | None:
    with session_scope() as s:
        return get_stock_in_session(s, code)


def get_stock_in_session(session: Session, code: str) -> dict[str, Any] | None:
    row = (
        session.execute(
            text(
                "SELECT code, name, exchange, industry, in_csi300, csi300_weight FROM stocks WHERE code = :c"
            ),
            {"c": code},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def upsert_stock(session: Session, code: str, name: str, exchange: str, industry: str | None = None) -> None:
    """Insert a stock referenced by a report (spec §4.3a); never touches the CSI 300 flags."""
    session.execute(
        text(
            "INSERT INTO stocks (code, name, exchange, industry, in_csi300, csi300_weight, updated_at) "
            "VALUES (:c, :n, :e, :i, 0, NULL, :now) "
            "ON DUPLICATE KEY UPDATE name = VALUES(name), exchange = VALUES(exchange), "
            "industry = COALESCE(industry, VALUES(industry)), updated_at = VALUES(updated_at)"
        ),
        {"c": code, "n": name, "e": exchange, "i": industry, "now": utcnow()},
    )


def sync_universe(stocks: list[tuple[str, str, bool, Decimal | None]]) -> tuple[int, int]:
    """Upsert every A share, then CSI 300 flags/weights and short/stripped aliases.

    `stocks` rows are (code, name, in_csi300, csi300_weight); non-members get in_csi300 = 0 and NULL weight.
    """
    now = utcnow()
    params = [
        {
            "c": code,
            "n": name,
            "e": service.exchange_for(code),
            "x": int(in_csi300),
            "w": weight,
            "now": now,
        }
        for code, name, in_csi300, weight in stocks
    ]
    alias_params: list[dict[str, Any]] = []
    for code, name, _in_csi, _w in stocks:
        for source, alias in service.alias_rows(name):
            alias_params.append({"c": code, "a": alias, "s": source})
    with session_scope() as s:
        if params:
            # "其余置 0": clear first so stocks that dropped out of the index (or were inserted by reports) reset too
            s.execute(text("UPDATE stocks SET in_csi300 = 0, csi300_weight = NULL"))
            s.execute(
                text(
                    "INSERT INTO stocks (code, name, exchange, industry, in_csi300, csi300_weight, updated_at) "
                    "VALUES (:c, :n, :e, NULL, :x, :w, :now) "
                    "ON DUPLICATE KEY UPDATE name = VALUES(name), exchange = VALUES(exchange), "
                    "in_csi300 = VALUES(in_csi300), csi300_weight = VALUES(csi300_weight), "
                    "updated_at = VALUES(updated_at)"
                ),
                params,
            )
        if alias_params:
            s.execute(
                text("INSERT IGNORE INTO stock_aliases (stock_code, alias, source) VALUES (:c, :a, :s)"),
                alias_params,
            )
    return len(params), len(alias_params)


def list_stocks(
    q: str | None, in_csi300: bool | None, offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    where: list[str] = []
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(code LIKE :prefix OR name LIKE :contains)")
        params["prefix"] = f"{escaped}%"
        params["contains"] = f"%{escaped}%"
    if in_csi300 is not None:
        where.append("in_csi300 = :csi")
        params["csi"] = int(in_csi300)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    with session_scope() as s:
        total = int(s.execute(text(f"SELECT COUNT(*) FROM stocks{clause}"), params).scalar_one())
        rows = (
            s.execute(
                text(
                    "SELECT code, name, exchange, industry, in_csi300, csi300_weight FROM stocks"
                    f"{clause} ORDER BY in_csi300 DESC, code ASC LIMIT :limit OFFSET :offset"
                ),
                params,
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows], total


# ------------------------------------------------------------------ brokers / analysts
def upsert_broker(session: Session, name: str) -> int:
    return upsert_id(
        session,
        "INSERT INTO brokers (name, created_at) VALUES (:n, :now) "
        "ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)",
        {"n": name, "now": utcnow()},
    )


def upsert_analyst(session: Session, em_author_id: str, name: str, broker_id: int) -> int:
    return upsert_id(
        session,
        "INSERT INTO analysts (em_author_id, sac_no, name, broker_id, created_at, updated_at) "
        "VALUES (:e, NULL, :n, :b, :now, :now) "
        "ON DUPLICATE KEY UPDATE name = VALUES(name), broker_id = VALUES(broker_id), "
        "updated_at = VALUES(updated_at), id = LAST_INSERT_ID(id)",
        {"e": em_author_id, "n": name, "b": broker_id, "now": utcnow()},
    )


# ------------------------------------------------------------------ reports / analysts / forecasts
def get_report_mutable(session: Session, report_id: str) -> dict[str, Any] | None:
    row = (
        session.execute(
            text(
                "SELECT title, em_rating_raw, em_rating_norm, broker_rating_raw, target_price, "
                "target_price_source, page_count, industry FROM reports WHERE report_id = :r"
            ),
            {"r": report_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def upsert_report(session: Session, report: service.MappedReport, broker_id: int) -> None:
    """Upsert metadata. status is deliberately not touched; a pdf target price wins over an Eastmoney one."""
    session.execute(
        text(
            "INSERT INTO reports (report_id, stock_code, broker_id, title, report_date, em_rating_raw, "
            "em_rating_norm, broker_rating_raw, target_price, target_price_source, page_count, industry, "
            "pdf_url, status, created_at, updated_at) "
            "VALUES (:rid, :code, :bid, :title, :rdate, :raw, :norm, :braw, :tp, :tps, :pages, :industry, "
            ":pdf_url, 'meta_only', :now, :now) "
            "ON DUPLICATE KEY UPDATE stock_code = VALUES(stock_code), broker_id = VALUES(broker_id), "
            "title = VALUES(title), report_date = VALUES(report_date), "
            "em_rating_raw = VALUES(em_rating_raw), em_rating_norm = VALUES(em_rating_norm), "
            "broker_rating_raw = VALUES(broker_rating_raw), "
            "target_price = IF(target_price_source = 'pdf', target_price, VALUES(target_price)), "
            "target_price_source = IF(target_price_source = 'pdf', target_price_source, "
            "VALUES(target_price_source)), "
            "page_count = VALUES(page_count), industry = VALUES(industry), pdf_url = VALUES(pdf_url), "
            "updated_at = VALUES(updated_at)"
        ),
        {
            "rid": report.report_id,
            "code": report.stock_code,
            "bid": broker_id,
            "title": report.title,
            "rdate": report.report_date,
            "raw": report.em_rating_raw,
            "norm": report.em_rating_norm,
            "braw": report.broker_rating_raw,
            "tp": report.target_price,
            "tps": report.target_price_source,
            "pages": report.page_count,
            "industry": report.industry,
            "pdf_url": report.pdf_url,
            "now": utcnow(),
        },
    )


def upsert_report_analysts(session: Session, report_id: str, analyst_ids: list[int]) -> None:
    if not analyst_ids:
        return
    session.execute(
        text(
            "INSERT INTO report_analysts (report_id, analyst_id, position) VALUES (:r, :a, :p) "
            "ON DUPLICATE KEY UPDATE position = VALUES(position)"
        ),
        [{"r": report_id, "a": analyst_id, "p": position} for position, analyst_id in enumerate(analyst_ids)],
    )


def forecast_map(session: Session, report_id: str) -> dict[tuple[str, int, str], Decimal]:
    rows = session.execute(
        text("SELECT metric, fiscal_year, source, value FROM forecasts WHERE report_id = :r"),
        {"r": report_id},
    ).all()
    return {(str(metric), int(year), str(source)): value for metric, year, source, value in rows}


def upsert_forecast(
    session: Session,
    report: service.MappedReport,
    forecast: service.MappedForecast,
    broker_id: int,
) -> None:
    session.execute(
        text(
            "INSERT INTO forecasts (report_id, stock_code, broker_id, report_date, metric, fiscal_year, "
            "value, source, method, page, created_at) "
            "VALUES (:rid, :code, :bid, :rdate, :metric, :year, :value, :source, :method, NULL, :now) "
            "ON DUPLICATE KEY UPDATE value = VALUES(value), method = VALUES(method), "
            "report_date = VALUES(report_date), stock_code = VALUES(stock_code), "
            "broker_id = VALUES(broker_id)"
        ),
        {
            "rid": report.report_id,
            "code": report.stock_code,
            "bid": broker_id,
            "rdate": report.report_date,
            "metric": forecast.metric,
            "year": forecast.fiscal_year,
            "value": forecast.value,
            "source": forecast.source,
            "method": forecast.method,
            "now": utcnow(),
        },
    )


# ------------------------------------------------------------------ prices
def upsert_prices(rows: list[tuple[str, str, date, Decimal]]) -> int:
    if not rows:
        return 0
    with session_scope() as s:
        s.execute(
            text(
                "INSERT INTO prices (code, kind, trade_date, close_qfq) VALUES (:c, :k, :d, :v) "
                "ON DUPLICATE KEY UPDATE close_qfq = VALUES(close_qfq)"
            ),
            [{"c": code, "k": kind, "d": day, "v": close} for code, kind, day, close in rows],
        )
    return len(rows)
