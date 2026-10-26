from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from consensus_model_server.normalize import normalize_docling, normalize_mineru

FIXTURES = Path(__file__).resolve().parents[3] / "tests" / "fixtures"
CASES = ["AP202609101829204192", "AP202609031828952674"]


@pytest.mark.parametrize("name", CASES)
def test_normalize_mineru_matches_parsed_fixture(name: str) -> None:
    content_list = json.loads((FIXTURES / "mineru" / f"{name}.content_list.json").read_text(encoding="utf-8"))
    expected = json.loads((FIXTURES / "parsed" / f"{name}.json").read_text(encoding="utf-8"))

    assert normalize_mineru(content_list).model_dump() == expected


def test_normalize_mineru_image_caption_and_list() -> None:
    content_list: list[dict[str, Any]] = [
        {"type": "image", "page_idx": 0, "bbox": [1, 2, 3, 4], "caption": ["图 1"]},
        {"type": "chart", "page_idx": 0, "bbox": [1, 2, 3, 4]},
        {"type": "list", "page_idx": 0, "bbox": [1, 2, 3, 4], "text": "项目一"},
        {"type": "unknown", "page_idx": 1, "bbox": [1, 2, 3, 4], "text": "兜底"},
    ]

    document = normalize_mineru(content_list)

    assert [block.type for block in document.blocks] == [
        "image_caption",
        "image_caption",
        "list",
        "text",
    ]
    assert [block.text for block in document.blocks] == ["图 1", "", "项目一", "兜底"]
    assert document.page_count == 2


class _Prov:
    def __init__(self, page_no: int) -> None:
        self.page_no = page_no
        self.bbox = SimpleNamespace(l=1.0, t=2.0, r=3.0, b=4.0)


class _TextItem:
    label = "text"

    def __init__(self, text: str, page_no: int = 1) -> None:
        self.text = text
        self.prov = [_Prov(page_no)]


class _SectionHeaderItem:
    label = "section_header"

    def __init__(self, text: str, level: int, page_no: int = 1) -> None:
        self.text = text
        self.level = level
        self.prov = [_Prov(page_no)]


class _TableItem:
    label = "table"

    def __init__(self, html: str, caption: str, page_no: int = 1) -> None:
        self.html = html
        self.caption = caption
        self.prov = [_Prov(page_no)]

    def export_to_html(self) -> str:
        return self.html

    def caption_text(self, document: Any = None) -> str:
        return self.caption


def test_normalize_docling() -> None:
    items = [
        (_SectionHeaderItem("标题", level=1), 0),
        (_TextItem("正文"), 0),
        (
            _TableItem(
                "<table><tr><td>A</td><td>B</td></tr></table>",
                caption="表 1",
                page_no=2,
            ),
            0,
        ),
        (_SectionHeaderItem("列表", level=2), 0),
    ]
    document = normalize_docling(SimpleNamespace(iterate_items=lambda: items))

    assert document.parser == "docling"
    assert document.page_count == 2
    assert [block.type for block in document.blocks] == ["title", "text", "table", "title"]
    assert document.blocks[0].level == 1
    assert document.blocks[2].text == "表 1\nA B"
    assert document.blocks[2].bbox == [1.0, 2.0, 3.0, 4.0]
    assert document.pages[0].text == "标题\n正文\n列表"
    assert document.pages[1].text == "表 1\nA B"
