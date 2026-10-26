"""Hybrid retrieval (5 modes) and cited QA helpers (US-10).

`search()` is the public entry point used by the HTTP router and by the evals module; its signature is
part of the contract and must not change. Storage access lives in `repo.py`, model access goes through
`core.models`, LLM access through `core.llm`, and number/ref provenance through `core.verify`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from consensus.core import llm, models, verify
from consensus.core.errors import AppError, ErrorCode
from consensus.search import repo

Mode = Literal["dense", "sparse", "bm25", "hybrid", "hybrid_rerank"]

MODES: tuple[Mode, ...] = ("dense", "sparse", "bm25", "hybrid", "hybrid_rerank")
DEFAULT_TOP_K = 10
HYBRID_ROUTE_LIMIT = 30
QA_TOP_K = 8
SNIPPET_CHARS = 400
FALLBACK_TEXT = "无法生成可靠回答，请查看下列证据。"

_CODE = re.compile(r"[0-9]{6}")
_REF = re.compile(r"\[(\d+)\]")
_SENTENCE_SPLIT = re.compile(r"[。！？；\n]+")
_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "qa.v1.md"
_PLACEHOLDER = re.compile(r"\{(question|evidence)\}")
# Delimiters the QA prompt relies on. Anything of these in user/evidence text must be removed before it is
# interpolated, otherwise a snippet can close the evidence block and inject instructions (T29 AC2).
_PROMPT_MARKERS = ("<evidence>", "</evidence>", "<question>", "</question>", "<<<REPORT", "REPORT>>>")
_MARKER_PATTERNS = tuple(re.compile(re.escape(marker), re.IGNORECASE) for marker in _PROMPT_MARKERS)


def sanitize_prompt_text(value: object) -> str:
    """Strip prompt delimiters repeatedly until the text is stable (nested markers re-form a delimiter)."""
    text = str(value)
    changed = True
    while changed:
        changed = False
        for pattern in _MARKER_PATTERNS:
            text, n = pattern.subn("", text)
            changed = changed or n > 0
    return text


# ---------------------------------------------------------------- filters
def _as_code(value: object) -> str:
    """Accept a plain string or a pydantic RootModel (api_models.StockCode)."""
    return str(getattr(value, "root", value))


def _validate_stock_codes(stock_codes: Iterable[object] | None) -> list[str]:
    codes = [_as_code(c) for c in (stock_codes or [])]
    for code in codes:
        if not _CODE.fullmatch(code):
            raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid stock code: {code!r}", 422)
    return codes


def _validate_broker_ids(broker_ids: Iterable[object] | None) -> list[int]:
    ids: list[int] = []
    for raw in broker_ids or []:
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid broker id: {raw!r}", 422)
        ids.append(int(raw))
    return ids


def _as_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as e:
            raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid date: {value!r}", 422) from e
    raise AppError(ErrorCode.VALIDATION_ERROR, f"invalid date: {value!r}", 422)


def _yyyymmdd(value: object) -> int:
    d = _as_date(value)
    return d.year * 10000 + d.month * 100 + d.day


def build_filter_expr(
    *,
    stock_codes: Iterable[object] | None = None,
    broker_ids: Iterable[object] | None = None,
    date_from: object | None = None,
    date_to: object | None = None,
) -> str:
    """Milvus filter expression. Every value is validated before it is concatenated (constitution 15)."""
    parts: list[str] = []
    codes = _validate_stock_codes(stock_codes)
    if codes:
        parts.append("stock_code in [" + ", ".join(f'"{c}"' for c in codes) + "]")
    ids = _validate_broker_ids(broker_ids)
    if ids:
        parts.append("broker_id in [" + ", ".join(str(i) for i in ids) + "]")
    if date_from is not None:
        parts.append(f"report_date >= {_yyyymmdd(date_from)}")
    if date_to is not None:
        parts.append(f"report_date <= {_yyyymmdd(date_to)}")
    if date_from is not None and date_to is not None and _as_date(date_from) > _as_date(date_to):
        raise AppError(ErrorCode.VALIDATION_ERROR, "date_from is after date_to", 422)
    return " and ".join(parts)


# ---------------------------------------------------------------- retrieval
def _hit_date(value: object) -> date:
    if isinstance(value, int):
        return date(value // 10000, value // 100 % 100, value % 100)
    return _as_date(value)


def _normalize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append(
            {
                "chunk_id": str(row["chunk_id"]),
                "report_id": str(row["report_id"]),
                "stock_code": str(row["stock_code"]),
                "broker_id": int(row["broker_id"]),
                "broker_name": "",
                "report_date": _hit_date(row["report_date"]),
                "page_start": int(row["page_start"]),
                "page_end": int(row["page_end"]),
                "text": str(row["text"]),
                "score": float(row["score"]),
                "rerank_score": row.get("rerank_score"),
            }
        )
    return out


def _embed_one(query: str) -> Any:
    return models.get_model_client().embed([query])[0]


def _retrieve(query: str, *, mode: Mode, top_k: int, expr: str) -> list[dict[str, Any]]:
    if mode == "dense":
        emb = _embed_one(query)
        return repo.ann_search("dense", emb.dense, limit=top_k, expr=expr, metric="COSINE")
    if mode == "sparse":
        emb = _embed_one(query)
        return repo.ann_search("sparse", emb.sparse, limit=top_k, expr=expr, metric="IP")
    if mode == "bm25":
        return repo.ann_search("bm25", query, limit=top_k, expr=expr, metric="BM25")

    emb = _embed_one(query)
    limit = HYBRID_ROUTE_LIMIT if mode == "hybrid_rerank" else top_k
    rows = repo.hybrid_search(emb.dense, emb.sparse, query, limit=limit, expr=expr)
    if mode == "hybrid_rerank":
        return _rerank(query, rows, top_k)
    return rows


def _rerank(query: str, rows: list[dict[str, Any]], top_k: int) -> list[dict[str, Any]]:
    if not rows:
        return []
    scores = models.get_model_client().rerank(query, [str(r["text"]) for r in rows])
    if len(scores) != len(rows):
        raise AppError(
            ErrorCode.UPSTREAM_ERROR,
            f"rerank returned {len(scores)} scores for {len(rows)} documents",
            502,
        )
    for row, score in zip(rows, scores, strict=True):
        row["rerank_score"] = float(score)
    rows.sort(key=lambda r: float(r["rerank_score"]), reverse=True)
    return rows[:top_k]


def _fill_broker_names(hits: list[dict[str, Any]]) -> None:
    if not hits:
        return
    names = repo.broker_names({int(h["broker_id"]) for h in hits})
    for hit in hits:
        hit["broker_name"] = names.get(int(hit["broker_id"]), "")


def search(
    query: str,
    *,
    mode: Mode = "hybrid_rerank",
    top_k: int = DEFAULT_TOP_K,
    stock_codes: Iterable[object] | None = None,
    broker_ids: Iterable[object] | None = None,
    date_from: object | None = None,
    date_to: object | None = None,
) -> list[dict[str, Any]]:
    """Return SearchHit dicts (contracts/openapi.yaml#/components/schemas/SearchHit), rerank_score desc."""
    if not isinstance(query, str) or not query.strip():
        raise AppError(ErrorCode.VALIDATION_ERROR, "query is required", 422)
    if mode not in MODES:
        raise AppError(ErrorCode.VALIDATION_ERROR, f"unknown search mode: {mode!r}", 422)
    if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= 50:
        raise AppError(ErrorCode.VALIDATION_ERROR, "top_k must be 1..50", 422)

    expr = build_filter_expr(
        stock_codes=stock_codes,
        broker_ids=broker_ids,
        date_from=date_from,
        date_to=date_to,
    )
    hits = _normalize(_retrieve(query, mode=mode, top_k=top_k, expr=expr))
    if mode != "hybrid_rerank":
        for hit in hits:
            hit["rerank_score"] = None
    _fill_broker_names(hits)
    return hits


# ---------------------------------------------------------------- QA
@lru_cache(maxsize=1)
def _load_qa_prompt() -> tuple[str, str]:
    raw = _PROMPT_PATH.read_text(encoding="utf-8")
    _, rest = raw.split("## System", 1)
    system, user = rest.split("## User", 1)
    return system.strip(), user.strip()


def _evidence_block(citations: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for c in citations:
        blocks.append(
            f"[{c['n']}] 报告 {sanitize_prompt_text(c['report_id'])}"
            f"｜券商 {sanitize_prompt_text(c['broker_name'])}"
            f"｜股票 {sanitize_prompt_text(c['stock_code'])}"
            f"｜日期 {c['report_date']}"
            f"｜标题 {sanitize_prompt_text(c['title'])}"
            f"｜第 {c['page']} 页\n{sanitize_prompt_text(c['snippet'])}"
        )
    return "\n\n".join(blocks)


def build_qa_prompt(question: str, citations: list[dict[str, Any]]) -> tuple[str, str]:
    system, template = _load_qa_prompt()
    # Replace placeholders in the template in a single pass: text inserted for one placeholder is never scanned
    # again, so "{evidence}" inside the question (or "{question}" inside a snippet) stays literal (T29 AC2).
    values = {
        "question": sanitize_prompt_text(question),
        "evidence": _evidence_block(citations),
    }
    user = _PLACEHOLDER.sub(lambda match: values[match.group(1)], template)
    return system, user


def citations_from_hits(
    hits: list[dict[str, Any]], titles: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    if titles is None:
        titles = repo.report_titles({str(h["report_id"]) for h in hits})
    citations: list[dict[str, Any]] = []
    for n, hit in enumerate(hits, start=1):
        citations.append(
            {
                "n": n,
                "report_id": str(hit["report_id"]),
                "page": int(hit["page_start"]),
                "stock_code": str(hit["stock_code"]),
                "broker_name": str(hit["broker_name"]),
                "report_date": hit["report_date"],
                "title": titles.get(str(hit["report_id"]), ""),
                "snippet": str(hit["text"])[:SNIPPET_CHARS],
            }
        )
    return citations


def validate_answer(answer: str, citations: list[dict[str, Any]]) -> list[str]:
    """Sentence-level check (spec §4.12): refs in range, numeric sentences cite, numbers come from cited text."""
    issues: list[str] = []
    max_n = len(citations)
    for raw in _SENTENCE_SPLIT.split(answer or ""):
        sentence = raw.strip()
        if not sentence:
            continue
        refs = [int(x) for x in _REF.findall(sentence)]
        out_of_range = [n for n in refs if n < 1 or n > max_n]
        if out_of_range:
            shown = ", ".join(f"[{n}]" for n in out_of_range)
            issues.append(f"引用超出证据范围：{shown}")
            continue
        if not refs:
            if verify.unverified_numbers(sentence, set()):
                issues.append(f"含数字的句子缺少引用：{sentence[:60]}")
            continue
        cited_texts = [str(citations[n - 1]["snippet"]) for n in refs]
        bad = verify.unverified_numbers(sentence, verify.allowed_from(*cited_texts))
        if bad:
            issues.append(f"数字不在该句引用的证据中：{', '.join(bad)}（{sentence[:60]}）")
    if not (answer or "").strip():
        issues.append("答案为空")
    return issues


def retry_user_message(user: str, answer: str, issues: list[str]) -> str:
    problems = "\n".join(f"- {issue}" for issue in issues)
    return (
        f"{user}\n\n<previous_answer>\n{answer}\n</previous_answer>\n\n"
        f"上一版答案未通过校验：\n{problems}\n"
        "请重写答案：只使用 <evidence> 中的内容，每个句子末尾标注 [n]，"
        "所有数字必须逐字取自该句引用的证据，变化幅度带正负号。"
    )


def fallback_answer(citations: list[dict[str, Any]]) -> str:
    lines = [FALLBACK_TEXT]
    for c in citations:
        lines.append(f"- [{c['n']}] {c['broker_name']}《{c['title']}》 {c['report_date']} 第 {c['page']} 页")
    return "\n".join(lines)


# ---------------------------------------------------------------- SSE payloads
def evidence_event_payload(citations: list[dict[str, Any]]) -> dict[str, Any]:
    from consensus.core.api_models import Citation, QAEvidence

    return QAEvidence(citations=[Citation(**c) for c in citations]).model_dump(mode="json")


def done_event_payload(
    *,
    answer: str,
    citations: list[dict[str, Any]],
    verified: bool,
    issues: list[str],
    fallback: bool,
) -> dict[str, Any]:
    from consensus.core.api_models import Citation, QAResult

    return QAResult(
        answer=answer,
        citations=[Citation(**c) for c in citations],
        verified=verified,
        issues=issues,
        fallback=fallback,
    ).model_dump(mode="json")


def stream_qa(citations: list[dict[str, Any]], system: str, user: str) -> Iterator[dict[str, Any]]:
    """Yield sse-starlette events for one QA request: evidence -> token* -> done (or error)."""

    def event(name: str, payload: dict[str, Any]) -> dict[str, str]:
        return {"event": name, "data": json.dumps(payload, ensure_ascii=False)}

    yield event("evidence", evidence_event_payload(citations))

    if not citations:
        yield event(
            "done",
            done_event_payload(
                answer=FALLBACK_TEXT,
                citations=[],
                verified=False,
                issues=["no evidence"],
                fallback=True,
            ),
        )
        return

    answer = ""
    try:
        for piece in llm.stream_text(system, user):
            answer += piece
            yield event("token", {"text": piece})
    except AppError as e:
        yield event("error", e.body())
        return

    issues = validate_answer(answer, citations)
    if issues:
        # The draft above is unverified; the marker and the rewritten text are streamed for the UI only.
        # done.answer below carries the verified text (or the fallback), never the draft + marker (X16).
        yield event("token", {"text": "\n\n（已修正）\n"})
        try:
            fixed = llm.complete_text(system, retry_user_message(user, answer, issues))
        except AppError as e:
            yield event("error", e.body())
            return
        issues = validate_answer(fixed, citations)
        if issues:
            yield event(
                "done",
                done_event_payload(
                    answer=fallback_answer(citations),
                    citations=citations,
                    verified=False,
                    issues=issues,
                    fallback=True,
                ),
            )
            return
        answer = fixed
        yield event("token", {"text": fixed})

    yield event(
        "done",
        done_event_payload(
            answer=answer,
            citations=citations,
            verified=True,
            issues=[],
            fallback=False,
        ),
    )
