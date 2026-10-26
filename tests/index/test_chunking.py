"""Chunking rules from src/consensus/index/README.md (spec §4.12)."""

import json
from pathlib import Path

from consensus.core.types import Block
from consensus.index.chunking import MAX_TABLE_CHARS, MAX_TEXT_CHARS, Chunk, ReportMeta, chunk_document

REPORT_ID = "AP202609101829204192"
META = ReportMeta(report_id=REPORT_ID, stock_code="000333", broker_id=1, report_date=20260910)
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "parsed" / f"{REPORT_ID}.json"


def _blocks() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["blocks"]


def _chunks() -> list[Chunk]:
    return chunk_document(META, _blocks())


# ---------------------------------------------------------------- AC1
def test_tables_are_their_own_chunks_and_start_with_the_nearest_title():
    chunks = _chunks()
    tables = [c for c in chunks if c.block_type == "table"]

    assert len(tables) == 7  # blocks 12, 20, 45, 49, 50, 51, 53 (the disclaimer table is not indexed)
    assert [c.text.split("\n", 1)[0] for c in tables] == [
        "核心观点",
        "基础数据",
        "相关研究报告",
        "相关研究报告",
        "相关研究报告",
        "相关研究报告",
        "相关研究报告",
    ]
    # one table per chunk: no chunk joins two table bodies
    assert "盈利预测和财务指标" in tables[0].text
    assert "资产负债表" not in tables[0].text
    assert "资产负债表" in tables[3].text
    assert "关键财务与估值指标" not in tables[3].text
    for table in tables:
        assert table.page_start == table.page_end


def test_text_chunks_never_cross_a_title():
    chunks = _chunks()
    text = [c for c in chunks if c.block_type == "text"]
    assert len(text) == 4

    # 「核心观点」body (split at 500 chars) is not mixed with another section
    assert "2026H1 收入" in text[0].text
    assert "风险提示" in text[0].text
    assert "公司家电主业" in text[1].text
    assert "《美的集团（000333.SZ）" not in text[0].text
    assert "《美的集团（000333.SZ）" not in text[1].text
    # 「公司研究·财报点评」section
    assert "家用电器·白色家电" in text[2].text
    assert "2026H1 收入" not in text[2].text
    # 「相关研究报告」section
    assert "《美的集团（000333.SZ）" in text[3].text
    assert "家用电器·白色家电" not in text[3].text


def test_headers_and_footers_are_skipped():
    chunks = _chunks()
    for chunk in chunks:
        assert "国信证券GUOSEN SECURITIES" not in chunk.text
        assert "请务必阅读正文之后的免责声明" not in chunk.text
        assert chunk.text not in {"2", "3", "4", "证券研究报告"}


def test_disclaimer_section_and_everything_after_it_is_not_indexed():
    chunks = _chunks()
    for marker in ("免责声明", "分析师声明", "国信证券投资评级", "重要声明", "证券投资咨询业务的说明"):
        assert all(marker not in c.text for c in chunks)

    assert chunks  # the main body is still indexed
    assert max(c.page_end for c in chunks) == 4  # page 5 is legal boilerplate, page 6 is the back cover


def test_chunk_ids_are_sequential_and_pages_are_ordered():
    chunks = _chunks()
    assert [c.chunk_id for c in chunks] == [f"{REPORT_ID}:{i}" for i in range(len(chunks))]
    for chunk in chunks:
        assert 1 <= chunk.page_start <= chunk.page_end
        assert len(chunk.text) <= MAX_TEXT_CHARS
        assert chunk.report_id == REPORT_ID
        assert chunk.stock_code == "000333"
        assert chunk.broker_id == 1
        assert chunk.report_date == 20260910


def test_text_is_merged_until_500_chars_then_cut():
    blocks = [
        Block(idx=0, page=1, type="title", text="第一节"),
        Block(idx=1, page=1, type="text", text="甲" * 300),
        Block(idx=2, page=1, type="text", text="乙" * 300),
        Block(idx=3, page=2, type="text", text="丙" * 100),
    ]
    chunks = chunk_document(META, blocks)

    assert [len(c.text) for c in chunks] == [601, 100]  # 300 + 300 joined by "\n"
    assert chunks[0].page_start == chunks[0].page_end == 1
    assert chunks[1].page_start == chunks[1].page_end == 2


# ---------------------------------------------------------------- edge cases
def test_text_block_longer_than_3000_chars_is_split_into_several_chunks():
    text = "甲" * 5000
    blocks = [
        Block(idx=0, page=1, type="title", text="长文"),
        Block(idx=1, page=2, type="text", text=text),
    ]
    chunks = chunk_document(META, blocks)

    assert [len(c.text) for c in chunks] == [3000, 2000]
    assert all(len(c.text) <= MAX_TEXT_CHARS == 3000 for c in chunks)
    assert "".join(c.text for c in chunks) == text
    assert all(c.block_type == "text" for c in chunks)
    assert all(c.page_start == c.page_end == 2 for c in chunks)


def test_adding_a_block_that_would_overflow_cuts_the_chunk_first():
    blocks = [
        Block(idx=0, page=1, type="title", text="长节"),
        Block(idx=1, page=1, type="text", text="丙" * 400),
        Block(idx=2, page=1, type="text", text="丁" * 2950),
    ]
    chunks = chunk_document(META, blocks)

    assert [len(c.text) for c in chunks] == [400, 2950]
    assert all(len(c.text) <= MAX_TEXT_CHARS for c in chunks)


def test_overlong_table_is_truncated():
    blocks = [
        Block(idx=0, page=1, type="title", text="超长表格"),
        Block(idx=1, page=1, type="table", text="数" * 5000),
    ]
    chunks = chunk_document(META, blocks)

    assert len(chunks) == 1
    assert chunks[0].block_type == "table"
    assert len(chunks[0].text) == MAX_TABLE_CHARS == 3000  # README 「评审修订」 wins over the earlier 4000
    assert chunks[0].text.startswith("超长表格\n")


def test_empty_blocks_and_empty_sections_are_dropped():
    blocks = [
        Block(idx=0, page=1, type="title", text="空章节"),
        Block(idx=1, page=1, type="image_caption", text=""),
        Block(idx=2, page=1, type="header", text="页眉"),
        Block(idx=3, page=2, type="title", text="正文"),
        Block(idx=4, page=2, type="text", text="内容"),
    ]
    chunks = chunk_document(META, blocks)

    assert [c.text for c in chunks] == ["内容"]
    assert chunks[0].page_start == chunks[0].page_end == 2


def test_dict_blocks_and_dict_meta_are_accepted():
    meta = {"report_id": REPORT_ID, "stock_code": "000333", "broker_id": 9, "report_date": "2026-09-10"}
    chunks = chunk_document(
        meta,
        [
            {"idx": 0, "page": 1, "type": "title", "text": "标题"},
            {"idx": 1, "page": 1, "type": "text", "text": "正文"},
        ],
    )
    assert chunks[0].report_date == 20260910
    assert chunks[0].broker_id == 9
