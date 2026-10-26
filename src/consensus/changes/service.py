"""观点变化与独家观点（spec §4.10，src/consensus/changes/README.md）。

changes_report(report_id):
  1. r′ = 同 broker + stock、365 天内、report_date 更早的最近一篇 status=extracted 且 index_status=done 的报告。
  2. 对 r 的每个 verified point：Milvus points 集合 dense top-3 → rerank → ≥0.5 交给 LLM judge；否则 new。
  3. r′ 中未匹配的 verified point → dropped。
  4. 与其他券商同股票 90 天内 verified points top-5 rerank 最高分 < 0.3 → is_unique_view。
  5. 先删本报告旧行再插入（一个事务）；完成后 changes_status=done、投递 graph.project_report、做后继重算。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from consensus.changes import repo
from consensus.core import vector
from consensus.core.errors import AppError, ErrorCode
from consensus.core.llm import complete_json
from consensus.core.log import logger
from consensus.core.models import get_model_client
from consensus.core.tasks import enqueue
from consensus.core.timeutil import utcnow

MATCH_THRESHOLD = 0.5
UNIQUE_THRESHOLD = 0.3
MATCH_TOP_K = 3
UNIQUE_TOP_K = 5
UNIQUE_WINDOW_DAYS = 90
_SCORE_QUANT = Decimal("0.000001")

_REPORT_ID = re.compile(r"[A-Z]{2}[0-9]{8,30}")
_STOCK_CODE = re.compile(r"[0-9]{6}")
_KINDS = frozenset({"bull", "bear", "catalyst", "risk"})
_PROMPT_PATH = Path(__file__).with_name("prompts") / "judge.v1.md"

Row = dict[str, Any]


@dataclass(frozen=True)
class _Match:
    prev: Row | None
    score: float | None
    label: str


@lru_cache(maxsize=1)
def _prompt() -> tuple[str, str]:
    """Split the markdown prompt file into (system, user template)."""
    raw = _PROMPT_PATH.read_text(encoding="utf-8")
    head, _, tail = raw.partition("<!-- user -->")
    system = head.replace("<!-- system -->", "").strip()
    return system, tail.strip()


def _judge(new_point: Row, prev_point: Row) -> str:
    system, user_template = _prompt()
    user = user_template.format(
        prev_kind=prev_point["kind"],
        prev_text=prev_point["text"],
        prev_quote=prev_point["quote"],
        new_kind=new_point["kind"],
        new_text=new_point["text"],
        new_quote=new_point["quote"],
    )
    verdict = complete_json("argument_judge", system, user)
    return str(verdict["label"])


def _checked_report_id(report_id: str) -> str:
    if not _REPORT_ID.fullmatch(report_id):
        raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid report_id: {report_id}", 422)
    return report_id


def _checked_stock_code(stock_code: str) -> str:
    if not _STOCK_CODE.fullmatch(stock_code):
        raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid stock_code: {stock_code}", 422)
    return stock_code


def _checked_kind(kind: str) -> str:
    if kind not in _KINDS:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid point kind: {kind}", 422)
    return kind


def _date_key(day: date) -> int:
    return int(day.strftime("%Y%m%d"))


def _search(expression: str, dense: list[float], limit: int) -> list[dict[str, Any]]:
    client = vector.get_client()
    result = client.search(
        collection_name=vector.points_name(),
        data=[dense],
        anns_field="dense",
        filter=expression,
        limit=limit,
        output_fields=["point_id"],
    )
    return list(result[0]) if result else []


def _candidates(expression: str, dense: list[float], limit: int) -> list[Row]:
    """Milvus hit ids in score order, hydrated from MySQL and restricted to still-existing points."""
    hits = _search(expression, dense, limit)
    ids = [str(h.get("point_id") or h.get("id") or "") for h in hits]
    by_id = repo.points_by_ids([i for i in ids if i])
    return [by_id[i] for i in ids if i in by_id]


def _rerank(query: str, candidates: list[Row]) -> list[float]:
    if not candidates:
        return []
    return get_model_client().rerank(query, [str(c["text"]) for c in candidates])


def _match_point(point: Row, prev_report_id: str, dense: list[float]) -> _Match:
    expression = (
        f'report_id == "{_checked_report_id(prev_report_id)}" '
        f'and kind == "{_checked_kind(str(point["kind"]))}" and verified == true'
    )
    candidates = _candidates(expression, dense, MATCH_TOP_K)
    scores = _rerank(str(point["text"]), candidates)
    if not scores:
        return _Match(None, None, "new")
    best = max(range(len(scores)), key=lambda i: scores[i])
    score = float(scores[best])
    if score < MATCH_THRESHOLD:
        return _Match(None, score, "new")
    prev = candidates[best]
    return _Match(prev, score, _judge(point, prev))


def _is_unique(point: Row, report: Row, dense: list[float]) -> bool:
    report_day: date = report["report_date"]
    since = report_day - timedelta(days=UNIQUE_WINDOW_DAYS)
    expression = (
        f'stock_code == "{_checked_stock_code(report["stock_code"])}" '
        f"and broker_id != {int(report['broker_id'])} "
        f"and report_date >= {_date_key(since)} and report_date <= {_date_key(report_day)} "
        "and verified == true"
    )
    candidates = _candidates(expression, dense, UNIQUE_TOP_K)
    scores = _rerank(str(point["text"]), candidates)
    return not scores or max(scores) < UNIQUE_THRESHOLD


def _score(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(_SCORE_QUANT)


def _new_row(
    point: Row,
    report: Row,
    prev: Row | None,
    baseline: str,
    match: _Match,
    unique: bool,
) -> Row:
    return {
        "report_id": report["report_id"],
        "prev_report_id": prev["report_id"] if prev is not None else None,
        "change_key": point["point_id"],
        "point_id": point["point_id"],
        "prev_point_id": match.prev["point_id"] if match.prev is not None else None,
        "prev_kind": match.prev["kind"] if match.prev is not None else None,
        "prev_text": match.prev["text"] if match.prev is not None else None,
        "prev_quote": match.prev["quote"] if match.prev is not None else None,
        "prev_page": match.prev["page"] if match.prev is not None else None,
        "label": match.label,
        "rerank_score": _score(match.score),
        "is_unique_view": int(unique),
        "baseline": baseline,
        "created_at": utcnow(),
    }


def _dropped_row(prev_point: Row, prev_report_id: str) -> Row:
    return {
        "report_id": None,  # filled by caller
        "prev_report_id": prev_report_id,
        "change_key": f"dropped:{prev_point['point_id']}",
        "point_id": None,
        "prev_point_id": prev_point["point_id"],
        "prev_kind": prev_point["kind"],
        "prev_text": prev_point["text"],
        "prev_quote": prev_point["quote"],
        "prev_page": prev_point["page"],
        "label": "dropped",
        "rerank_score": None,
        "is_unique_view": 0,
        "baseline": "prev",
        "created_at": utcnow(),
    }


def _recompute_successor(report: Row) -> None:
    """spec §4.10 后继重算：最近的后一篇若并非以本篇为基准 → pending + 投递。

    判断基准用「后继的结构性上一篇是否就是本篇」+「它的变更行是否真的以本篇为 prev」，而不是只看
    argument_changes 是否有行：没有 verified 论点的后继本来就不会有行，必须在它已经是本篇的后继时跳过，
    否则每次重算都会级联重投。
    """
    successor = repo.successor_report(report)
    if successor is None:
        return
    successor_id = str(successor["report_id"])
    current_id = str(report["report_id"])
    structural_prev = repo.previous_report(successor)
    if structural_prev is None or str(structural_prev["report_id"]) != current_id:
        return
    if not repo.has_verified_points(successor_id):
        return
    if repo.baseline_is_report(successor_id, current_id):
        return
    repo.mark_pending(successor_id)
    enqueue("consensus.changes.changes_report", report_id=successor_id)


def _compute(report: Row) -> int:
    report_id = str(report["report_id"])
    prev = repo.previous_report(report)
    prev_points = repo.verified_points(str(prev["report_id"])) if prev is not None else []
    points = repo.verified_points(report_id)
    baseline = "prev" if prev is not None else "none"

    rows: list[Row] = []
    matched: set[str] = set()
    model = get_model_client()
    for point in points:
        dense = model.embed([str(point["text"])])[0].dense
        match = (
            _match_point(point, str(prev["report_id"]), dense)
            if prev is not None
            else _Match(None, None, "new")
        )
        if match.prev is not None:
            matched.add(str(match.prev["point_id"]))
        rows.append(_new_row(point, report, prev, baseline, match, _is_unique(point, report, dense)))

    if prev is not None:
        prev_report_id = str(prev["report_id"])
        for prev_point in prev_points:
            if str(prev_point["point_id"]) in matched:
                continue
            row = _dropped_row(prev_point, prev_report_id)
            row["report_id"] = report_id
            rows.append(row)

    repo.replace_changes(report_id, rows)
    return len(rows)


def changes_report(report_id: str) -> int:
    """Idempotent entry point used by the Celery task. Returns the number of stored change rows."""
    report = repo.load_report(report_id)
    if report is None:
        logger.warning("changes_report: report {} not found", report_id)
        return 0
    # 依赖自己的索引完成；index_status != done 时直接返回，sweep 之后会再投。
    if report["status"] != "extracted" or report["index_status"] != "done":
        return 0
    try:
        count = _compute(report)
    except Exception:
        # 只有比较/入库本身失败才算这个阶段失败。
        repo.mark_failed(report_id)
        raise
    try:
        enqueue("consensus.graph.project_report", report_id=report_id)
        _recompute_successor(report)
    except Exception:
        # argument_changes 已提交、changes_status 已是 done；投递失败不能让完成的结果回退。
        logger.exception("changes_report: post-commit dispatch failed for {}", report_id)
        raise
    return count
