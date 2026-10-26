"""Chunk parsed report blocks for the Milvus `chunks` collection (src/consensus/index/README.md).

Pure functions only: no I/O, no settings. `chunk_document` mirrors the module README, including the 2026-10-26
review revision: table chunks are truncated to 3000 characters (Milvus `text` is VARCHAR(16384) bytes).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from consensus.core.types import Block

# README 「评审修订」: 3000 chars (not the 4000 of the earlier section: UTF-8 Chinese would exceed 16384 bytes).
MAX_TABLE_CHARS = 3000
# No chunk may exceed this either: a single long text block is split into several chunks.
MAX_TEXT_CHARS = 3000
# A merged text chunk is cut once its accumulated length reaches this many characters.
MIN_TEXT_CHARS = 500

# A title containing any of these starts the legal boilerplate: nothing from it onwards is indexed.
LEGAL_MARKERS = ("免责声明", "分析师声明", "评级说明", "投资评级标准")

_SKIPPED_TYPES = frozenset({"header", "footer"})


@dataclass(frozen=True)
class ReportMeta:
    """Milvus metadata copied onto every chunk of a report (data-model.md#milvus-25)."""

    report_id: str
    stock_code: str
    broker_id: int
    report_date: int  # yyyymmdd, e.g. 20260910


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    text: str
    report_id: str
    stock_code: str
    broker_id: int
    report_date: int
    page_start: int
    page_end: int
    block_type: str


def yyyymmdd(value: date | datetime | int | str) -> int:
    """Normalise a report date to the INT64 yyyymmdd shape used by Milvus."""
    if isinstance(value, datetime):
        return int(value.strftime("%Y%m%d"))
    if isinstance(value, date):
        return int(value.strftime("%Y%m%d"))
    if isinstance(value, int):
        return value
    return int(value.replace("-", "").strip())


def _coerce_meta(report_meta: ReportMeta | Mapping[str, Any]) -> ReportMeta:
    if isinstance(report_meta, ReportMeta):
        return report_meta
    return ReportMeta(
        report_id=str(report_meta["report_id"]),
        stock_code=str(report_meta["stock_code"]),
        broker_id=int(report_meta["broker_id"]),
        report_date=yyyymmdd(report_meta["report_date"]),
    )


def _is_legal_title(text: str) -> bool:
    compact = "".join(text.split())
    return any(marker in compact for marker in LEGAL_MARKERS)


def _split_text(text: str, limit: int) -> list[str]:
    """Split one block's text so every piece fits the chunk limit (long blocks become several chunks)."""
    return [text[i : i + limit] for i in range(0, len(text), limit)]


def _joined_len(parts: list[str]) -> int:
    return sum(len(part) for part in parts) + max(0, len(parts) - 1)


def chunk_document(
    report_meta: ReportMeta | Mapping[str, Any],
    blocks: Iterable[Block | Mapping[str, Any]],
) -> list[Chunk]:
    """Turn a parsed document's blocks into chunks.

    - header / footer / empty-text blocks are skipped;
    - a title block starts a new section (text chunks never cross a title);
    - each table block becomes its own chunk, prefixed with the nearest title;
    - other blocks are merged in reading order until >= MIN_TEXT_CHARS, then cut; a block longer than
      MAX_TEXT_CHARS is split so no chunk exceeds that limit;
    - once a title names the legal boilerplate, the rest of the document is dropped.
    """
    meta = _coerce_meta(report_meta)
    chunks: list[Chunk] = []
    title: str | None = None
    buffer: list[str] = []
    page_start: int | None = None
    page_end: int | None = None

    def flush() -> None:
        nonlocal buffer, page_start, page_end
        if not buffer:
            return
        chunks.append(
            Chunk(
                chunk_id=f"{meta.report_id}:{len(chunks)}",
                text="\n".join(buffer),
                report_id=meta.report_id,
                stock_code=meta.stock_code,
                broker_id=meta.broker_id,
                report_date=meta.report_date,
                page_start=page_start or 1,
                page_end=page_end or page_start or 1,
                block_type="text",
            )
        )
        buffer = []
        page_start = None
        page_end = None

    for raw in blocks:
        block = raw if isinstance(raw, Block) else Block.model_validate(raw)
        text = block.text.strip()
        if not text or block.type in _SKIPPED_TYPES:
            continue

        if block.type == "title":
            if _is_legal_title(text):
                break
            flush()
            title = text
            continue

        if block.type == "table":
            flush()
            table_text = f"{title}\n{text}" if title else text
            chunks.append(
                Chunk(
                    chunk_id=f"{meta.report_id}:{len(chunks)}",
                    text=table_text[:MAX_TABLE_CHARS],
                    report_id=meta.report_id,
                    stock_code=meta.stock_code,
                    broker_id=meta.broker_id,
                    report_date=meta.report_date,
                    page_start=block.page,
                    page_end=block.page,
                    block_type="table",
                )
            )
            continue

        for piece in _split_text(text, MAX_TEXT_CHARS):
            if buffer and _joined_len(buffer) + 1 + len(piece) > MAX_TEXT_CHARS:
                flush()
            buffer.append(piece)
            if page_start is None:
                page_start = block.page
            page_end = block.page
            if _joined_len(buffer) >= MIN_TEXT_CHARS:
                flush()

    flush()
    return chunks
