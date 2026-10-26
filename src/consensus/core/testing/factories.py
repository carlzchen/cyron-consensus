"""Seed helpers for tests (planner-owned). Every helper inserts one row with sensible defaults and returns its key.
Use them instead of hand-written INSERTs so tests follow the schema. Timestamps (created_at) are set from
core.timeutil.utcnow(), so time-machine controls them (never rely on DB DEFAULT CURRENT_TIMESTAMP in time logic).
"""

from __future__ import annotations

import itertools
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from consensus.core.db import session_scope
from consensus.core.timeutil import utcnow

_seq = itertools.count(1)


def _exec(sql: str, params: dict[str, Any]) -> int:
    with session_scope() as s:
        r = s.execute(text(sql), params)
        return int(r.lastrowid or 0)  # type: ignore[attr-defined]


def stock(
    code: str = "000333",
    name: str = "美的集团",
    *,
    in_csi300: bool = True,
    industry: str | None = "白色家电",
    exchange: str | None = None,
) -> str:
    ex = exchange or ("SH" if code[0] in "69" else "BJ" if code[0] in "48" else "SZ")
    _exec(
        "INSERT INTO stocks (code, name, exchange, industry, in_csi300, updated_at) VALUES (:c, :n, :e, :i, :x, :t) "
        "ON DUPLICATE KEY UPDATE name = VALUES(name), in_csi300 = VALUES(in_csi300)",
        {"c": code, "n": name, "e": ex, "i": industry, "x": int(in_csi300), "t": utcnow()},
    )
    return code


def alias(stock_code: str, alias_: str, source: str = "short_name") -> None:
    _exec(
        "INSERT IGNORE INTO stock_aliases (stock_code, alias, source) VALUES (:c, :a, :s)",
        {"c": stock_code, "a": alias_, "s": source},
    )


def broker(name: str = "国信证券") -> int:
    with session_scope() as s:
        s.execute(
            text(
                "INSERT INTO brokers (name, created_at) VALUES (:n, :t) "
                "ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)"
            ),
            {"n": name, "t": utcnow()},
        )
        return int(s.execute(text("SELECT LAST_INSERT_ID()")).scalar_one())


def analyst(
    broker_id: int, name: str = "陈伟奇", em_author_id: str | None = None, sac_no: str | None = None
) -> int:
    return _exec(
        "INSERT INTO analysts (em_author_id, sac_no, name, broker_id, created_at, updated_at) "
        "VALUES (:e, :s, :n, :b, :t, :t)",
        {"e": em_author_id or f"9{next(_seq):010d}", "s": sac_no, "n": name, "b": broker_id, "t": utcnow()},
    )


def report(
    stock_code: str = "000333",
    broker_id: int | None = None,
    *,
    report_id: str | None = None,
    report_date: date = date(2026, 9, 10),
    title: str = "测试报告",
    status: str = "meta_only",
    em_rating_raw: str | None = "买入",
    em_rating_norm: int | None = 5,
    pdf_rating_norm: int | None = None,
    target_price: Decimal | None = None,
    target_price_source: str | None = None,
    pdf_url: str | None = None,
    pdf_object_key: str | None = None,
    **extra: Any,
) -> str:
    rid = report_id or f"AP{next(_seq):018d}"
    bid = broker_id if broker_id is not None else broker()
    cols = {
        "report_id": rid,
        "stock_code": stock_code,
        "broker_id": bid,
        "title": title,
        "report_date": report_date,
        "em_rating_raw": em_rating_raw,
        "em_rating_norm": em_rating_norm,
        "pdf_rating_norm": pdf_rating_norm,
        "target_price": target_price,
        "target_price_source": target_price_source or ("eastmoney" if target_price is not None else None),
        "pdf_url": pdf_url if pdf_url is not None else f"https://pdf.dfcfw.com/pdf/H3_{rid}_1.pdf",
        "pdf_object_key": pdf_object_key,
        "status": status,
        "created_at": utcnow(),
        "updated_at": utcnow(),
        **extra,
    }
    _exec(f"INSERT INTO reports ({', '.join(cols)}) VALUES ({', '.join(':' + k for k in cols)})", cols)
    return rid


def forecast(
    report_id: str,
    metric: str = "eps",
    fiscal_year: int = 2026,
    value: Decimal | str = "6.18",
    *,
    source: str = "eastmoney",
    method: str | None = None,
    page: int | None = None,
) -> int:
    with session_scope() as s:
        r = s.execute(
            text("SELECT stock_code, broker_id, report_date FROM reports WHERE report_id = :r"),
            {"r": report_id},
        ).one()
    return _exec(
        "INSERT INTO forecasts (report_id, stock_code, broker_id, report_date, metric, fiscal_year, value, "
        "source, method, page, created_at) VALUES (:r, :c, :b, :d, :m, :y, :v, :s, :me, :p, :t)",
        {
            "r": report_id,
            "c": r[0],
            "b": r[1],
            "d": r[2],
            "m": metric,
            "y": fiscal_year,
            "v": Decimal(str(value)),
            "s": source,
            "me": method or ("eastmoney" if source == "eastmoney" else "table"),
            "p": page,
            "t": utcnow(),
        },
    )


def point(
    report_id: str,
    idx: int = 0,
    kind: str = "bull",
    text_: str = "海外收入增长",
    quote: str = "海外收入增长",
    page: int = 1,
    verified: bool = True,
) -> str:
    with session_scope() as s:
        r = s.execute(
            text("SELECT stock_code, broker_id, report_date FROM reports WHERE report_id = :r"),
            {"r": report_id},
        ).one()
    pid = f"{report_id}:{idx}"
    _exec(
        "INSERT INTO points (point_id, report_id, stock_code, broker_id, report_date, idx, kind, text, quote, page, "
        "verified, created_at) VALUES (:p, :r, :c, :b, :d, :i, :k, :tx, :q, :pg, :v, :t)",
        {
            "p": pid,
            "r": report_id,
            "c": r[0],
            "b": r[1],
            "d": r[2],
            "i": idx,
            "k": kind,
            "tx": text_,
            "q": quote,
            "pg": page,
            "v": int(verified),
            "t": utcnow(),
        },
    )
    return pid


def mention(
    report_id: str,
    name: str,
    linked_code: str | None,
    relation: str = "supplier",
    quote: str = "供应商",
    page: int = 1,
    verified: bool = True,
) -> int:
    with session_scope() as s:
        code = s.execute(
            text("SELECT stock_code FROM reports WHERE report_id = :r"), {"r": report_id}
        ).scalar_one()
    return _exec(
        "INSERT INTO mentions (report_id, stock_code, name, linked_code, relation, quote, page, verified, "
        "created_at) VALUES (:r, :c, :n, :l, :rel, :q, :p, :v, :t)",
        {
            "r": report_id,
            "c": code,
            "n": name,
            "l": linked_code,
            "rel": relation,
            "q": quote,
            "p": page,
            "v": int(verified),
            "t": utcnow(),
        },
    )


def snapshot(
    stock_code: str,
    asof: date,
    mean: Decimal | str,
    *,
    metric: str = "eps",
    fiscal_year: int = 2026,
    n: int = 3,
    median: Decimal | str | None = None,
    high: Decimal | str | None = None,
    low: Decimal | str | None = None,
    std: Decimal | str | None = None,
) -> int:
    m = Decimal(str(mean))
    return _exec(
        "INSERT INTO consensus_snapshots (stock_code, metric, fiscal_year, asof_date, n_brokers, mean, median, "
        "std, high, low, dispersion, created_at) VALUES (:c, :m, :y, :a, :n, :mean, :med, :std, :hi, :lo, "
        "NULL, :t)",
        {
            "c": stock_code,
            "m": metric,
            "y": fiscal_year,
            "a": asof,
            "n": n,
            "mean": m,
            "med": Decimal(str(median)) if median is not None else m,
            "std": std,
            "hi": Decimal(str(high)) if high is not None else m,
            "lo": Decimal(str(low)) if low is not None else m,
            "t": utcnow(),
        },
    )


def price(code: str, trade_date: date, close: Decimal | str, kind: str = "stock") -> None:
    _exec(
        "INSERT INTO prices (code, kind, trade_date, close_qfq) VALUES (:c, :k, :d, :v) "
        "ON DUPLICATE KEY UPDATE close_qfq = VALUES(close_qfq)",
        {"c": code, "k": kind, "d": trade_date, "v": Decimal(str(close))},
    )


def user(username: str = "alice", role: str = "analyst", password_hash: str = "x") -> int:
    return _exec(
        "INSERT INTO users (username, display_name, password_hash, role, created_at, updated_at) "
        "VALUES (:u, :u, :p, :r, :t, :t)",
        {"u": username, "p": password_hash, "r": role, "t": utcnow()},
    )


def watch(stock_code: str, *, user_id: int | None = None, team: bool = False) -> None:
    """Add a stock to the team list (team=True) or to user_id's personal list (created if missing)."""
    with session_scope() as s:
        if team:
            wid = s.execute(text("SELECT id FROM watchlists WHERE is_team = 1")).scalar_one()
        else:
            s.execute(
                text(
                    "INSERT INTO watchlists (owner_id, is_team, name, created_at, updated_at) "
                    "VALUES (:u, 0, '我的关注', :t, :t) ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)"
                ),
                {"u": user_id, "t": utcnow()},
            )
            wid = s.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
        s.execute(
            text(
                "INSERT IGNORE INTO watchlist_items (watchlist_id, stock_code, added_at) VALUES (:w, :c, :t)"
            ),
            {"w": wid, "c": stock_code, "t": utcnow()},
        )


def revision(
    report_id: str,
    kind: str = "eps_revision",
    *,
    direction: str = "up",
    metric: str = "eps",
    fiscal_year: int = 2026,
    old: Decimal | str | None = "6.0",
    new: Decimal | str | None = "6.3",
    change_pct: Decimal | str | None = "0.05",
    event_date: date | None = None,
    created_at: datetime | None = None,
) -> int:
    with session_scope() as s:
        r = s.execute(
            text("SELECT stock_code, broker_id, report_date FROM reports WHERE report_id = :r"),
            {"r": report_id},
        ).one()
    is_eps = kind == "eps_revision"
    return _exec(
        "INSERT INTO revision_events (report_id, stock_code, broker_id, event_date, kind, metric, fiscal_year, "
        "old_value, new_value, change_pct, direction, created_at) VALUES (:r, :c, :b, :d, :k, :m, :y, :o, :n, "
        ":p, :dir, :t)",
        {
            "r": report_id,
            "c": r[0],
            "b": r[1],
            "d": event_date or r[2],
            "k": kind,
            "m": metric if is_eps else "",
            "y": fiscal_year if is_eps else 0,
            "o": None if old is None else Decimal(str(old)),
            "n": None if new is None else Decimal(str(new)),
            "p": None if change_pct is None else Decimal(str(change_pct)),
            "dir": direction,
            "t": created_at or utcnow(),
        },
    )
