"""analytics read queries (SQL via core.db + text()).

Owned by T04: the aggregates themselves are written by the analytics compute task
(consensus_snapshots / revision_events). These functions only read them and the
source tables (stocks, brokers, reports, forecasts) to serve the HTTP endpoints.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from consensus.core import fiscal, tradedays, watch
from consensus.core.db import session_scope
from consensus.core.errors import AppError, ErrorCode
from consensus.core.serialize import dec

ZERO_01 = Decimal("0.01")
THRESHOLD_3PCT = Decimal("0.03")
SIX_PLACES = Decimal("0.000001")


def _stock_or_404(s: Session, stock_code: str) -> Any:
    row = (
        s.execute(
            text(
                "SELECT code, name, exchange, industry, in_csi300, csi300_weight FROM stocks WHERE code = :c"
            ),
            {"c": stock_code},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise AppError(ErrorCode.STOCK_NOT_FOUND, "stock not found", 404, {"stock_code": stock_code})
    return row


def _stock_payload(row: Any) -> dict[str, Any]:
    return {
        "code": row["code"],
        "name": row["name"],
        "exchange": row["exchange"],
        "industry": row["industry"],
        "in_csi300": bool(row["in_csi300"]),
        "csi300_weight": dec(row["csi300_weight"]),
    }


def _snapshot_row(row: Any, with_std: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "fiscal_year": int(row["fiscal_year"]),
        "n_brokers": int(row["n_brokers"]),
        "mean": dec(row["mean"]),
        "median": dec(row["median"]),
        "high": dec(row["high"]),
        "low": dec(row["low"]),
        "dispersion": dec(row["dispersion"]),
        "asof_date": row["asof_date"].isoformat(),
    }
    if with_std:
        out["std"] = dec(row["std"])
    return out


def _point_row(row: Any) -> dict[str, Any]:
    return {
        "asof_date": row["asof_date"].isoformat(),
        "n_brokers": int(row["n_brokers"]),
        "mean": dec(row["mean"]),
        "median": dec(row["median"]),
        "high": dec(row["high"]),
        "low": dec(row["low"]),
        "dispersion": dec(row["dispersion"]),
    }


def consensus(stock_code: str, metric: str, asof: date) -> dict[str, Any]:
    """StockConsensus payload for the latest snapshot per FY1..FY1+2 plus broker latest reports.

    Window for brokers: asof - 90 days < report_date <= asof (spec §4.5). The cache wrapper
    lives in router.py; this function always reads MySQL.
    """
    fy1 = fiscal.fy1(asof)
    years = [fy1, fy1 + 1, fy1 + 2]
    window_start = asof - timedelta(days=90)
    with session_scope() as s:
        stock = _stock_or_404(s, stock_code)
        rows: list[dict[str, Any]] = []
        for year in years:
            row = (
                s.execute(
                    text(
                        "SELECT fiscal_year, n_brokers, mean, median, std, high, low, dispersion, asof_date "
                        "FROM consensus_snapshots "
                        "WHERE stock_code = :c AND metric = :m AND fiscal_year = :y AND asof_date <= :a "
                        "ORDER BY asof_date DESC LIMIT 1"
                    ),
                    {"c": stock_code, "m": metric, "y": year, "a": asof},
                )
                .mappings()
                .first()
            )
            if row is not None:
                rows.append(_snapshot_row(row, with_std=True))

        broker_rows = (
            s.execute(
                text(
                    "SELECT report_id, broker_id, broker_name, report_date, title, rating_norm, "
                    "rating_raw, target_price FROM ("
                    "  SELECT r.report_id, r.broker_id, b.name AS broker_name, r.report_date, r.title, "
                    "         COALESCE(r.pdf_rating_norm, r.em_rating_norm) AS rating_norm, "
                    "         COALESCE(r.pdf_rating_raw, r.em_rating_raw) AS rating_raw, r.target_price, "
                    "         ROW_NUMBER() OVER (PARTITION BY r.broker_id "
                    "                            ORDER BY r.report_date DESC, r.report_id DESC) AS rn "
                    "  FROM reports r JOIN brokers b ON b.id = r.broker_id "
                    "  WHERE r.stock_code = :c AND r.report_date > :lo AND r.report_date <= :a"
                    ") latest WHERE latest.rn = 1 "
                    "ORDER BY latest.report_date DESC, latest.report_id DESC, latest.broker_id"
                ),
                {"c": stock_code, "lo": window_start, "a": asof},
            )
            .mappings()
            .all()
        )

        report_ids = [r["report_id"] for r in broker_rows]
        forecasts: dict[str, dict[int, dict[str, Any]]] = {}
        if report_ids:
            fc_rows = (
                s.execute(
                    text(
                        "SELECT report_id, fiscal_year, value, source FROM forecasts "
                        "WHERE report_id IN :rids AND metric = :m AND fiscal_year BETWEEN :y0 AND :y2 "
                        "ORDER BY report_id, fiscal_year"
                    ).bindparams(bindparam("rids", expanding=True)),
                    {"rids": report_ids, "m": metric, "y0": fy1, "y2": fy1 + 2},
                )
                .mappings()
                .all()
            )
            for fc in fc_rows:
                by_year = forecasts.setdefault(fc["report_id"], {})
                year = int(fc["fiscal_year"])
                existing = by_year.get(year)
                # Same report / year: pdf wins over eastmoney (README / spec §4.5).
                if existing is None or fc["source"] == "pdf":
                    by_year[year] = {
                        "fiscal_year": year,
                        "value": dec(fc["value"]),
                        "source": fc["source"],
                    }

        brokers: list[dict[str, Any]] = []
        for r in broker_rows:
            by_year = forecasts.get(r["report_id"], {})
            brokers.append(
                {
                    "broker_id": int(r["broker_id"]),
                    "broker_name": r["broker_name"],
                    "report_id": r["report_id"],
                    "report_date": r["report_date"].isoformat(),
                    "title": r["title"],
                    "rating_norm": None if r["rating_norm"] is None else int(r["rating_norm"]),
                    "rating_raw": r["rating_raw"],
                    "target_price": dec(r["target_price"]),
                    "forecasts": [by_year[y] for y in sorted(by_year)],
                }
            )

    return {
        "stock": _stock_payload(stock),
        "metric": metric,
        "asof_date": asof.isoformat(),
        "fy1": fy1,
        "rows": rows,
        "brokers": brokers,
    }


def consensus_history(
    stock_code: str,
    metric: str,
    fiscal_year: int,
    date_from: date | None,
    date_to: date | None,
) -> dict[str, Any]:
    sql = (
        "SELECT fiscal_year, n_brokers, mean, median, high, low, dispersion, asof_date "
        "FROM consensus_snapshots WHERE stock_code = :c AND metric = :m AND fiscal_year = :y"
    )
    params: dict[str, Any] = {"c": stock_code, "m": metric, "y": fiscal_year}
    if date_from is not None:
        sql += " AND asof_date >= :df"
        params["df"] = date_from
    if date_to is not None:
        sql += " AND asof_date <= :dt"
        params["dt"] = date_to
    sql += " ORDER BY asof_date ASC"

    with session_scope() as s:
        _stock_or_404(s, stock_code)
        rows = s.execute(text(sql), params).mappings().all()

    return {
        "stock_code": stock_code,
        "metric": metric,
        "fiscal_year": fiscal_year,
        "points": [_point_row(r) for r in rows],
    }


@dataclass
class _Episode:
    start: date
    end: date
    direction: str
    change: Decimal


def first_movers(stock_code: str, date_from: date, date_to: date) -> list[dict[str, Any]]:
    """spec §4.6 "首个变动券商" for the FY1 eps of the window start.

    Episodes are runs of trading days t whose FY1 eps consensus mean moved more than 3%
    versus t-10 trading days. Overlapping intervals (same direction) are merged; inside an
    episode the first broker revising that fiscal year in the same direction is returned.
    Direction and consensus_change_pct come from the t vs t-10 candidate that opened the
    episode (merged endpoints may oscillate and are only used for the window bounds).
    """
    fy = fiscal.fy1(date_from)
    # 10 trading days back from date_from never spans more than ~3 calendar weeks.
    days = tradedays.trading_days(date_from - timedelta(days=45), date_to)

    with session_scope() as s:
        _stock_or_404(s, stock_code)

        snap_rows = (
            s.execute(
                text(
                    "SELECT asof_date, mean FROM consensus_snapshots "
                    "WHERE stock_code = :c AND metric = 'eps' AND fiscal_year = :y "
                    "AND asof_date BETWEEN :a AND :b"
                ),
                {"c": stock_code, "y": fy, "a": days[0] if days else date_from, "b": date_to},
            )
            .mappings()
            .all()
        )
        means: dict[date, Decimal] = {r["asof_date"]: r["mean"] for r in snap_rows}

        candidates: list[tuple[date, date, Decimal, str]] = []
        for i in range(10, len(days)):
            t = days[i]
            if t < date_from or t > date_to:
                continue
            prev = days[i - 10]
            cur_mean, prev_mean = means.get(t), means.get(prev)
            if cur_mean is None or prev_mean is None or abs(prev_mean) < ZERO_01:
                continue
            change = (cur_mean - prev_mean) / abs(prev_mean)
            if abs(change) > THRESHOLD_3PCT:
                candidates.append((prev, t, change, "up" if change > 0 else "down"))

        episodes: list[_Episode] = []
        for prev, t, change, direction in candidates:
            current = episodes[-1] if episodes else None
            if current is not None and current.direction == direction and prev <= current.end:
                current.end = t
            else:
                episodes.append(
                    _Episode(
                        start=prev,
                        end=t,
                        direction=direction,
                        change=change.quantize(SIX_PLACES),
                    )
                )

        out: list[dict[str, Any]] = []
        for ep in episodes:
            direction = ep.direction
            revision = (
                s.execute(
                    text(
                        "SELECT rv.report_id, rv.broker_id, b.name AS broker_name, rv.event_date "
                        "FROM revision_events rv JOIN brokers b ON b.id = rv.broker_id "
                        "WHERE rv.stock_code = :c AND rv.kind = 'eps_revision' AND rv.metric = 'eps' "
                        "AND rv.fiscal_year = :y AND rv.direction = :dir "
                        "AND rv.event_date BETWEEN :ws AND :we "
                        "ORDER BY rv.event_date ASC, rv.id ASC LIMIT 1"
                    ),
                    {
                        "c": stock_code,
                        "y": fy,
                        "dir": direction,
                        "ws": ep.start,
                        "we": ep.end,
                    },
                )
                .mappings()
                .first()
            )
            if revision is None:
                continue
            out.append(
                {
                    "stock_code": stock_code,
                    "fiscal_year": fy,
                    "window_start": ep.start.isoformat(),
                    "window_end": ep.end.isoformat(),
                    "consensus_change_pct": dec(ep.change),
                    "direction": ep.direction,
                    "broker_id": int(revision["broker_id"]),
                    "broker_name": revision["broker_name"],
                    "report_id": revision["report_id"],
                    "event_date": revision["event_date"].isoformat(),
                }
            )

    out.sort(key=lambda x: (x["window_start"], x["window_end"]))
    return out


def _scope_codes(user_id: int, scope: str) -> list[str] | None:
    """None means "no stock filter" (scope=all, handled with a subquery)."""
    if scope == "me":
        return watch.user_set(user_id)
    if scope == "team":
        return watch.team_set()
    return None


def revisions(
    user_id: int,
    scope: str,
    stock_code: str | None,
    kind: str | None,
    direction: str | None,
    date_from: date | None,
    date_to: date | None,
    page: int,
    size: int,
) -> dict[str, Any]:
    where: list[str] = []
    params: dict[str, Any] = {}
    codes: list[str] | None = None

    if stock_code is not None:
        # stock_code overrides scope (contracts/openapi.yaml /revisions).
        where.append("rv.stock_code = :stock_code")
        params["stock_code"] = stock_code
    else:
        codes = _scope_codes(user_id, scope)
        if codes is not None:
            if not codes:
                return {"items": [], "total": 0, "page": page, "size": size}
            where.append("rv.stock_code IN :codes")
            params["codes"] = codes
        else:
            where.append("rv.stock_code IN (SELECT code FROM stocks WHERE in_csi300 = 1)")

    if kind is not None:
        where.append("rv.kind = :kind")
        params["kind"] = kind
    if direction is not None:
        where.append("rv.direction = :direction")
        params["direction"] = direction
    if date_from is not None:
        where.append("rv.event_date >= :date_from")
        params["date_from"] = date_from
    if date_to is not None:
        where.append("rv.event_date <= :date_to")
        params["date_to"] = date_to

    clause = (" WHERE " + " AND ".join(where)) if where else ""
    count_sql = text(f"SELECT COUNT(*) FROM revision_events rv{clause}")
    items_sql = text(
        "SELECT rv.id, rv.report_id, rv.prev_report_id, rv.stock_code, st.name AS stock_name, "
        "rv.broker_id, b.name AS broker_name, rv.event_date, rv.kind, rv.metric, rv.fiscal_year, "
        "rv.old_value, rv.new_value, rv.change_pct, rv.direction, r.title "
        "FROM revision_events rv "
        "JOIN stocks st ON st.code = rv.stock_code "
        "JOIN brokers b ON b.id = rv.broker_id "
        "JOIN reports r ON r.report_id = rv.report_id"
        f"{clause} ORDER BY rv.event_date DESC, rv.id DESC LIMIT :limit OFFSET :offset"
    )
    if codes is not None:
        count_sql = count_sql.bindparams(bindparam("codes", expanding=True))
        items_sql = items_sql.bindparams(bindparam("codes", expanding=True))

    with session_scope() as s:
        total = int(s.execute(count_sql, params).scalar_one())
        rows = (
            s.execute(
                items_sql,
                {**params, "limit": size, "offset": (page - 1) * size},
            )
            .mappings()
            .all()
        )

    items = [
        {
            "id": int(r["id"]),
            "report_id": r["report_id"],
            "prev_report_id": r["prev_report_id"],
            "stock_code": r["stock_code"],
            "stock_name": r["stock_name"],
            "broker_id": int(r["broker_id"]),
            "broker_name": r["broker_name"],
            "event_date": r["event_date"].isoformat(),
            "kind": r["kind"],
            "metric": r["metric"],
            "fiscal_year": int(r["fiscal_year"]),
            "old_value": dec(r["old_value"]),
            "new_value": dec(r["new_value"]),
            "change_pct": dec(r["change_pct"]),
            "direction": r["direction"],
            "title": r["title"],
        }
        for r in rows
    ]
    return {"items": items, "total": total, "page": page, "size": size}
