"""Normalise MinerU content lists and Docling documents into ``ParsedDocument``.

The MinerU rules are pinned by ``tests/fixtures/mineru/*.content_list.json`` and
``tests/fixtures/parsed/*.json``; see native/model_server/README.md.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html.parser import HTMLParser
from typing import Any

from consensus_model_server.schemas import Block, BlockType, Page, ParsedDocument, ParserName

DEFAULT_MINERU_VERSION = "4.0.12"
DEFAULT_DOCLING_VERSION = "2.0.0"


class _HtmlTableParser(HTMLParser):
    """Collect table rows/cells in document order (rowspan/colspan are ignored)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "tr":
            if self._row is not None:
                self.rows.append(self._row)
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "tr":
            if self._row is not None:
                self.rows.append(self._row)
            self._row = None
        elif tag in ("td", "th"):
            if self._cell is not None and self._row is not None:
                self._row.append("".join(self._cell).strip())
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def _html_rows(html: str | None) -> list[list[str]]:
    if not html:
        return []
    parser = _HtmlTableParser()
    parser.feed(html)
    parser.close()
    return parser.rows


def _text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item is not None and str(item) != ""]
    return [str(value)]


def _table_text(
    html: str | None,
    caption: Sequence[str] = (),
    footnote: Sequence[str] = (),
) -> str:
    rows = "\n".join(" ".join(cells) for cells in _html_rows(html))
    prefix = " ".join([*caption, *footnote])
    if prefix and rows:
        return f"{prefix}\n{rows}"
    return prefix or rows


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _assemble(
    parser: ParserName,
    parser_version: str,
    blocks: list[Block],
) -> ParsedDocument:
    page_texts: dict[int, list[str]] = {}
    for block in blocks:
        page_texts.setdefault(block.page, []).append(block.text)
    pages = [Page(page=page, text="\n".join(page_texts[page])) for page in sorted(page_texts)]
    return ParsedDocument(
        parser=parser,
        parser_version=parser_version,
        page_count=max(page_texts, default=0),
        pages=pages,
        blocks=blocks,
    )


def normalize_mineru(
    content_list: Sequence[Mapping[str, Any]],
    parser_version: str = DEFAULT_MINERU_VERSION,
) -> ParsedDocument:
    """MinerU ``render_content_list`` output -> ParsedDocument."""
    blocks: list[Block] = []
    for idx, item in enumerate(content_list):
        kind = item.get("type")
        page_idx = item.get("page_idx", 0)
        page = int(page_idx) + 1 if isinstance(page_idx, int) else 1
        text = _as_text(item.get("text"))
        html: str | None = None
        level: int | None = None
        block_type: BlockType = "text"

        if kind == "text":
            text_level = item.get("text_level")
            if text_level is not None:
                block_type = "title"
                level = int(text_level)
        elif kind == "table":
            block_type = "table"
            html = _as_text(item.get("table_body")) or None
            text = _table_text(
                html,
                _text_list(item.get("table_caption")),
                _text_list(item.get("table_footnote")),
            )
        elif kind in ("header", "aside_text"):
            block_type = "header"
        elif kind in ("footer", "page_number"):
            block_type = "footer"
        elif kind in ("chart", "image"):
            block_type = "image_caption"
            if not text:
                for key in ("caption", "image_caption", "chart_caption"):
                    captions = _text_list(item.get(key))
                    if captions:
                        text = " ".join(captions)
                        break
        elif kind == "list":
            block_type = "list"

        bbox_value = item.get("bbox")
        bbox = [float(v) for v in bbox_value] if isinstance(bbox_value, (list, tuple)) else None
        blocks.append(
            Block(
                idx=idx,
                page=max(1, page),
                type=block_type,
                text=text,
                html=html,
                bbox=bbox,
                level=level,
            )
        )
    return _assemble("mineru", parser_version, blocks)


def _iter_docling_items(document: Any) -> list[tuple[Any, int | None]]:
    entries = list(document.iterate_items())
    out: list[tuple[Any, int | None]] = []
    for entry in entries:
        if isinstance(entry, tuple):
            item = entry[0]
            level = entry[1] if len(entry) > 1 else None
        else:
            item = entry
            level = getattr(item, "level", None)
        out.append((item, level if isinstance(level, int) else None))
    return out


def _docling_page(item: Any) -> int:
    prov = getattr(item, "prov", None) or []
    if not prov:
        return 1
    page_no = getattr(prov[0], "page_no", 1)
    try:
        page = int(page_no)
    except (TypeError, ValueError):
        page = 1
    return max(1, page)


def _docling_bbox(item: Any) -> list[float] | None:
    prov = getattr(item, "prov", None) or []
    if not prov:
        return None
    bbox = getattr(prov[0], "bbox", None)
    if bbox is None:
        return None
    coords = [getattr(bbox, name, None) for name in ("l", "t", "r", "b")]
    if any(value is None for value in coords):
        return None
    return [float(value) for value in coords if value is not None]


def _docling_caption(item: Any, document: Any) -> list[str]:
    caption_text = getattr(item, "caption_text", None)
    if not callable(caption_text):
        return []
    for argument in (document, None):
        try:
            value = caption_text() if argument is None else caption_text(argument)
        except Exception:
            value = None
        captions = _text_list(value)
        if captions:
            return captions
    return []


def _docling_table_html(item: Any, document: Any) -> str | None:
    export = getattr(item, "export_to_html", None)
    if not callable(export):
        return None
    for argument in (None, document):
        try:
            value = export() if argument is None else export(argument)
        except Exception:
            value = None
        if isinstance(value, str):
            return value
    return None


def _docling_kind(item: Any) -> str:
    name = type(item).__name__.lower()
    label = getattr(item, "label", None)
    label = getattr(label, "value", label)
    label = str(label).lower() if label is not None else ""
    if name.endswith("tableitem") or label == "table" or callable(getattr(item, "export_to_html", None)):
        return "table"
    if name.endswith("sectionheaderitem") or label in ("section_header", "title", "heading"):
        return "title"
    if name.endswith("listitem") or label in ("list", "list_item"):
        return "list"
    return "text"


def normalize_docling(
    document: Any,
    parser_version: str = DEFAULT_DOCLING_VERSION,
) -> ParsedDocument:
    """Docling ``DocumentConverter().convert(path).document`` -> ParsedDocument."""
    blocks: list[Block] = []
    for idx, (item, item_level) in enumerate(_iter_docling_items(document)):
        kind = _docling_kind(item)
        page = _docling_page(item)
        text = _as_text(getattr(item, "text", None))
        html: str | None = None
        level: int | None = None
        block_type: BlockType = "text"

        if kind == "table":
            block_type = "table"
            html = _docling_table_html(item, document)
            text = _table_text(html, _docling_caption(item, document))
        elif kind == "title":
            block_type = "title"
            raw_level = getattr(item, "level", item_level)
            level = int(raw_level) if isinstance(raw_level, int) else None
        elif kind == "list":
            block_type = "list"

        blocks.append(
            Block(
                idx=idx,
                page=page,
                type=block_type,
                text=text,
                html=html,
                bbox=_docling_bbox(item),
                level=level,
            )
        )
    return _assemble("docling", parser_version, blocks)
