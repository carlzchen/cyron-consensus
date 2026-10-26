"""Wire models mirroring contracts/internal.yaml (same shapes as consensus.core.types)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

BlockType = Literal["title", "text", "table", "image_caption", "list", "header", "footer"]
ParserName = Literal["mineru", "docling"]

DENSE_DIM = 1024


class Health(BaseModel):
    ok: bool
    device: str
    loaded: list[str]


class EmbedRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=32)


class Embedding(BaseModel):
    dense: list[float] = Field(min_length=DENSE_DIM, max_length=DENSE_DIM)
    sparse: dict[str, float] = Field(default_factory=dict)


class EmbedResponse(BaseModel):
    embeddings: list[Embedding]


class RerankRequest(BaseModel):
    query: str
    docs: list[str] = Field(max_length=100)


class RerankResponse(BaseModel):
    scores: list[float]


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
    parser: ParserName
    parser_version: str
    page_count: int
    pages: list[Page]
    blocks: list[Block]
