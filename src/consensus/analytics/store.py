"""SQL access for analytics: read a stock's reports / forecasts and the trading calendar, write the derived
tables (`consensus_snapshots`, `revision_events`).

Rows are the dataclasses of `compute.py`; this module contains no arithmetic. Writes go through the table unique
keys (`uq_snapshot`, `uq_revision`) so a re-run — or a second worker — converges to the same state.

- ``load_reports(stock_code)``: every report of the stock, oldest first, with its **effective** forecasts
  (within one report, pdf beats eastmoney, spec §4.5/§4.6). Two sources for the same
  ``(report_id, metric, fiscal_year)`` become one row.
- ``replace_stock(stock_code, start, snapshots, revisions)``: one transaction that deletes the stock's whole
  revision history and its snapshots with ``asof_date >= start``, then inserts the freshly computed rows
  (spec §4.5/§4.6: derived tables are rebuilt, never patched).
- ``replace_day_snapshots(stock_code, asof, snapshots)``: the daily path — rewrite only that one asof date.
- ``trading_days(start, end)``: the calendar used by the recompute (`core.tradedays`, weekdays when `prices`
  is empty).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from consensus.analytics import compute
from consensus.core.db import session_scope
from consensus.core.timeutil import utcnow
from consensus.core.tradedays import trading_days as _trading_days

#: Rows per multi-row INSERT: 200 * 13 columns stays well below MySQL's placeholder limit.
BATCH_ROWS = 200

_SNAPSHOT_COLUMNS = (
    "stock_code",
    "metric",
    "fiscal_year",
    "asof_date",
    "n_brokers",
    "mean",
    "median",
    "high",
    "low",
    "std",
    "dispersion",
    "created_at",
)
_SNAPSHOT_UPDATES = ("n_brokers", "mean", "median", "high", "low", "std", "dispersion", "created_at")

_REVISION_COLUMNS = (
    "report_id",
    "prev_report_id",
    "stock_code",
    "broker_id",
    "event_date",
    "kind",
    "metric",
    "fiscal_year",
    "old_value",
    "new_value",
    "change_pct",
    "direction",
    "created_at",
)
_REVISION_UPDATES = (
    "prev_report_id",
    "stock_code",
    "broker_id",
    "event_date",
    "old_value",
    "new_value",
    "change_pct",
    "direction",
    "created_at",
)


def _dec(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def load_reports(stock_code: str) -> list[compute.ReportRow]:
    """All reports of `stock_code` (oldest first) with their effective forecasts attached."""
    with session_scope() as s:
        report_rows = (
            s.execute(
                text(
                    "SELECT report_id, stock_code, broker_id, report_date, em_rating_norm, target_price "
                    "FROM reports WHERE stock_code = :code ORDER BY report_date, report_id"
                ),
                {"code": stock_code},
            )
            .mappings()
            .all()
        )
        forecast_rows = (
            s.execute(
                text(
                    "SELECT report_id, stock_code, broker_id, report_date, metric, fiscal_year, value, source "
                    "FROM forecasts WHERE stock_code = :code"
                ),
                {"code": stock_code},
            )
            .mappings()
            .all()
        )

    by_report: dict[str, list[compute.ForecastRow]] = {}
    for f in forecast_rows:
        by_report.setdefault(str(f["report_id"]), []).append(
            compute.ForecastRow(
                report_id=str(f["report_id"]),
                broker_id=int(f["broker_id"]),
                report_date=f["report_date"],
                metric=str(f["metric"]),
                fiscal_year=int(f["fiscal_year"]),
                value=Decimal(str(f["value"])),
                source=str(f["source"]),
                stock_code=str(f["stock_code"]),
            )
        )

    return [
        compute.ReportRow(
            report_id=str(r["report_id"]),
            stock_code=str(r["stock_code"]),
            broker_id=int(r["broker_id"]),
            report_date=r["report_date"],
            em_rating_norm=None if r["em_rating_norm"] is None else int(r["em_rating_norm"]),
            target_price=_dec(r["target_price"]),
            forecasts=tuple(compute.effective_forecasts(by_report.get(str(r["report_id"]), []))),
        )
        for r in report_rows
    ]


def trading_days(start: date, end: date) -> list[date]:
    """Trading calendar for `[start, end]` (`prices` index dates, weekdays when prices are empty)."""
    return _trading_days(start, end)


def csi300_codes() -> list[str]:
    """Current CSI 300 constituents, in code order."""
    with session_scope() as s:
        return [r[0] for r in s.execute(text("SELECT code FROM stocks WHERE in_csi300 = 1 ORDER BY code"))]


def replace_stock(
    stock_code: str,
    start: date,
    snapshots: Sequence[compute.SnapshotRow],
    revisions: Sequence[compute.RevisionRow],
) -> None:
    """Rebuild the stock's derived rows in one transaction: delete, then insert."""
    now = utcnow()
    with session_scope() as s:
        s.execute(text("DELETE FROM revision_events WHERE stock_code = :code"), {"code": stock_code})
        s.execute(
            text("DELETE FROM consensus_snapshots WHERE stock_code = :code AND asof_date >= :start"),
            {"code": stock_code, "start": start},
        )
        _upsert_snapshots(s, snapshots, now)
        _upsert_revisions(s, revisions, now)


def replace_day_snapshots(stock_code: str, asof: date, snapshots: Sequence[compute.SnapshotRow]) -> None:
    """Rewrite the snapshots of one asof date for one stock (daily task; keeps the revision history)."""
    now = utcnow()
    with session_scope() as s:
        s.execute(
            text("DELETE FROM consensus_snapshots WHERE stock_code = :code AND asof_date = :asof"),
            {"code": stock_code, "asof": asof},
        )
        _upsert_snapshots(s, snapshots, now)


def _upsert_snapshots(s: Session, rows: Sequence[compute.SnapshotRow], now: Any) -> None:
    payload = [
        {
            "stock_code": r.stock_code,
            "metric": r.metric,
            "fiscal_year": r.fiscal_year,
            "asof_date": r.asof_date,
            "n_brokers": r.n_brokers,
            "mean": r.mean,
            "median": r.median,
            "high": r.high,
            "low": r.low,
            "std": r.std,
            "dispersion": r.dispersion,
            "created_at": now,
        }
        for r in rows
    ]
    _upsert(s, "consensus_snapshots", _SNAPSHOT_COLUMNS, _SNAPSHOT_UPDATES, payload)


def _upsert_revisions(s: Session, rows: Sequence[compute.RevisionRow], now: Any) -> None:
    payload = [
        {
            "report_id": r.report_id,
            "prev_report_id": r.prev_report_id,
            "stock_code": r.stock_code,
            "broker_id": r.broker_id,
            "event_date": r.event_date,
            "kind": r.kind,
            "metric": r.metric,
            "fiscal_year": r.fiscal_year,
            "old_value": r.old_value,
            "new_value": r.new_value,
            "change_pct": r.change_pct,
            "direction": r.direction,
            "created_at": now,
        }
        for r in rows
    ]
    _upsert(s, "revision_events", _REVISION_COLUMNS, _REVISION_UPDATES, payload)


def _upsert(
    s: Session,
    table: str,
    columns: Sequence[str],
    updates: Sequence[str],
    rows: Sequence[dict[str, Any]],
) -> None:
    """Multi-row ``INSERT ... ON DUPLICATE KEY UPDATE`` in batches (unique keys make it idempotent)."""
    if not rows:
        return
    update_sql = ", ".join(f"{c} = VALUES({c})" for c in updates)
    for offset in range(0, len(rows), BATCH_ROWS):
        chunk = rows[offset : offset + BATCH_ROWS]
        params: dict[str, Any] = {}
        tuples: list[str] = []
        for i, row in enumerate(chunk):
            names = []
            for column in columns:
                name = f"p{i}_{column}"
                names.append(f":{name}")
                params[name] = row[column]
            tuples.append("(" + ", ".join(names) + ")")
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES {', '.join(tuples)} "
            f"ON DUPLICATE KEY UPDATE {update_sql}"
        )
        s.execute(text(sql), params)
