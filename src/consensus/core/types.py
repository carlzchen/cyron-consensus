"""Shared internal types (mirror contracts/internal.yaml for the model server)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

BlockType = Literal["title", "text", "table", "image_caption", "list", "header", "footer"]


class Embedding(BaseModel):
    dense: list[float]
    sparse: dict[int, float] = Field(default_factory=dict)


class Block(BaseModel):
    idx: int
    page: int = Field(ge=1)
    type: BlockType
    text: str = ""
    html: str | None = None
    bbox: list[float] | None = None
    level: int | None = None


class Page(BaseModel):
    page: int = Field(ge=1)
    text: str


class ParsedDocument(BaseModel):
    parser: Literal["mineru", "docling"]
    parser_version: str
    page_count: int
    pages: list[Page]
    blocks: list[Block]


class Analyst(BaseModel):
    name: str
    sac_no: str | None = None


class Point(BaseModel):
    kind: Literal["bull", "bear", "catalyst", "risk"]
    text: str
    quote: str
    page: int = Field(ge=1)


class Mention(BaseModel):
    name: str
    relation: Literal["customer", "supplier", "competitor", "peer", "partner"]
    quote: str
    page: int = Field(ge=1)


class ReportExtraction(BaseModel):
    """Output of contracts/types/llm/report_extraction.schema.json."""

    rating_raw: str | None = None
    rating_page: int | None = None
    target_price: str | None = None
    target_price_page: int | None = None
    analysts: list[Analyst] = Field(default_factory=list)
    points: list[Point] = Field(default_factory=list)
    mentions: list[Mention] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)
