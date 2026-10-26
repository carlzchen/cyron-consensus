"""Draft a retrieval evaluation set from parsed reports (US-12).

The generated questions are **drafts**: each item carries ``reviewed: false``
and the gold anchor (``report_id`` + page) comes from the block that produced
the question.  A human must review and extend the file before the retrieval
suite is used for real measurements.

Usage::

    python -m consensus.evals.build_retrieval_set --limit 20 \
        --out src/consensus/evals/data/retrieval_questions.json
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import text

from consensus.core import mongo
from consensus.core.db import session_scope
from consensus.core.log import logger
from consensus.core.types import ParsedDocument

DEFAULT_OUT = Path(__file__).resolve().parent / "data" / "retrieval_questions.json"
_SNIPPET = re.compile(r"\s+")


def _snippet(content: str, size: int = 24) -> str:
    return _SNIPPET.sub(" ", content or "").strip()[:size]


def draft_questions(
    report: dict[str, Any], doc: ParsedDocument, *, max_per_report: int = 3
) -> list[dict[str, Any]]:
    """Question drafts for one parsed report, anchored at the source block page."""
    report_id = str(report["report_id"])
    stock_code = str(report["stock_code"])
    title = str(report.get("title") or report_id)
    drafts: list[dict[str, Any]] = []
    for block in doc.blocks:
        if len(drafts) >= max_per_report:
            break
        if block.type == "table" and block.html:
            question = f"{title} 中第 {block.page} 页的财务预测表给出了哪些关键数据？"
        elif block.type in ("text", "title") and len(_snippet(block.text, 40)) >= 16:
            topic = _snippet(block.text)
            question = f"{title} 中关于「{topic}」的主要观点是什么？"
        else:
            continue
        drafts.append(
            {
                "id": f"{report_id}-{len(drafts) + 1}",
                "question": question,
                "stock_code": stock_code,
                "gold": [{"report_id": report_id, "page": int(block.page)}],
                "reviewed": False,
            }
        )
    return drafts


def build(limit: int = 20, out: Path = DEFAULT_OUT) -> list[dict[str, Any]]:
    with session_scope() as s:
        reports = (
            s.execute(
                text(
                    "SELECT report_id, stock_code, title FROM reports "
                    "WHERE status IN ('parsed', 'extracted') "
                    "ORDER BY report_date DESC, report_id LIMIT :limit"
                ),
                {"limit": limit},
            )
            .mappings()
            .all()
        )
    docs = mongo.get_db()[mongo.PARSED_DOCS]
    drafts: list[dict[str, Any]] = []
    for report in reports:
        raw = docs.find_one({"_id": str(report["report_id"])})
        if not raw:
            continue
        doc = ParsedDocument.model_validate({k: v for k, v in raw.items() if k not in {"_id", "created_at"}})
        drafts.extend(draft_questions(dict(report), doc))

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(drafts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    logger.info("wrote {} draft retrieval questions to {}", len(drafts), out)
    return drafts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=20, help="number of parsed reports to scan")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output JSON path")
    args = parser.parse_args()
    build(limit=args.limit, out=args.out)


if __name__ == "__main__":
    main()
