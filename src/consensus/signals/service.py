"""Signal-study orchestration (spec §4.7): panels -> pure statistics -> caveats."""

from __future__ import annotations

from datetime import date
from typing import Any

from consensus.signals import compute, data

SIGNAL_KINDS = ("rev_mom_ic", "breadth_ic", "upgrade_event")


def caveats(months: int) -> list[str]:
    """The five fixed limitations shown for every signal run."""
    return [
        f"样本期 {max(0, months)} 个月；样本量有限，统计结论仅供参考",
        "样本仅包含当前沪深300 成分股，存在幸存者偏差",
        "未扣除交易成本",
        "结果仅为统计检验，不是策略业绩，也不构成投资建议",
        "东财预测按当前年份重排，早期 FY1 缺失；每月实际使用的目标财年见 months[].fy",
    ]


def _month_count(days: list[date], date_from: date | None, date_to: date | None) -> int:
    return len(
        {
            (d.year, d.month)
            for d in days
            if (date_from is None or d >= date_from) and (date_to is None or d <= date_to)
        }
    )


def _fy_by_month(panel: Any) -> dict[str, int]:
    """One representative target fiscal year per month (the most frequent one)."""
    if panel is None or len(panel) == 0 or "fy" not in panel.columns:
        return {}
    out: dict[str, int] = {}
    for month, part in panel.groupby("month"):
        counts: dict[int, int] = {}
        for fy in part["fy"]:
            counts[int(fy)] = counts.get(int(fy), 0) + 1
        out[str(month)] = max(counts, key=lambda y: (counts[y], -y))
    return out


def _ic_result(panel: Any, month_count: int) -> dict[str, Any]:
    stats = compute.rank_ic_stats(panel)
    fy_map = _fy_by_month(panel)
    for row in stats["months"]:
        row["fy"] = fy_map.get(row["month"])
    stats["caveats"] = caveats(month_count)
    return stats


def rev_mom_result(date_from: date | None = None, date_to: date | None = None) -> dict[str, Any]:
    panel = data.rev_mom_panel(date_from, date_to)
    months = int(panel["month"].nunique()) if len(panel) else 0
    return _ic_result(panel, months)


def breadth_result(date_from: date | None = None, date_to: date | None = None) -> dict[str, Any]:
    panel = data.breadth_panel(date_from, date_to)
    months = int(panel["month"].nunique()) if len(panel) else 0
    return _ic_result(panel, months)


def upgrade_event_result(date_from: date | None = None, date_to: date | None = None) -> dict[str, Any]:
    days = data.load_calendar()
    events = data.upgrade_events(date_from, date_to)
    codes = sorted({str(c) for c in events["stock_code"]}) if len(events) else []
    prices = data.event_prices(codes, days)
    stats = compute.event_car(events, prices, days)
    stats["caveats"] = caveats(_month_count(days, date_from, date_to))
    return stats


def build_result(kind: str, date_from: date | None = None, date_to: date | None = None) -> dict[str, Any]:
    if kind == "rev_mom_ic":
        return rev_mom_result(date_from, date_to)
    if kind == "breadth_ic":
        return breadth_result(date_from, date_to)
    if kind == "upgrade_event":
        return upgrade_event_result(date_from, date_to)
    raise ValueError(f"unknown signal kind {kind}")
