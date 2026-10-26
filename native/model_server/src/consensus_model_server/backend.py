"""Backends for the model server.

``RealBackend`` imports mineru / docling / FlagEmbedding **inside functions** so
CI (which does not install the ``models`` extra) can import this module and run
tests against ``FakeBackend``.
"""

from __future__ import annotations

import math
import tempfile
import threading
import time
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Protocol

from consensus_model_server.config import Settings
from consensus_model_server.normalize import (
    DEFAULT_DOCLING_VERSION,
    DEFAULT_MINERU_VERSION,
    normalize_docling,
    normalize_mineru,
)
from consensus_model_server.schemas import DENSE_DIM, Embedding, ParsedDocument, ParserName


class Backend(Protocol):
    def health(self) -> dict[str, object]: ...

    def embed(self, texts: list[str]) -> list[Embedding]: ...

    def rerank(self, query: str, docs: list[str]) -> list[float]: ...

    def parse(self, pdf: bytes, parser: ParserName) -> ParsedDocument: ...


def _package_version(distribution: str, fallback: str) -> str:
    try:
        return version(distribution)
    except PackageNotFoundError:
        return fallback


class RealBackend:
    """Lazy host-native backend: models are loaded (and imported) on first use."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._embedder: Any | None = None
        self._reranker: Any | None = None
        self._device: str | None = None

    @property
    def device(self) -> str:
        if self._device is None:
            try:
                import torch

                if torch.backends.mps.is_available():
                    self._device = "mps"
                elif torch.cuda.is_available():
                    self._device = "cuda"
                else:
                    self._device = "cpu"
            except Exception:
                self._device = "cpu"
        return self._device

    @property
    def loaded(self) -> list[str]:
        loaded: list[str] = []
        if self._embedder is not None:
            loaded.append("embed")
        if self._reranker is not None:
            loaded.append("rerank")
        return loaded

    def health(self) -> dict[str, object]:
        return {"ok": True, "device": self.device, "loaded": self.loaded}

    def _get_embedder(self) -> Any:
        if self._embedder is None:
            from FlagEmbedding import BGEM3FlagModel

            self._embedder = BGEM3FlagModel(self.settings.embed_model, use_fp16=True)
        return self._embedder

    def _get_reranker(self) -> Any:
        if self._reranker is None:
            from FlagEmbedding import FlagReranker

            self._reranker = FlagReranker(self.settings.rerank_model, use_fp16=True)
        return self._reranker

    def embed(self, texts: list[str]) -> list[Embedding]:
        encoded = self._get_embedder().encode(texts, return_dense=True, return_sparse=True)
        dense_rows = encoded["dense_vecs"]
        sparse_rows = encoded["lexical_weights"]
        embeddings: list[Embedding] = []
        for dense_row, sparse_row in zip(dense_rows, sparse_rows, strict=True):
            dense = [float(value) for value in dense_row]
            norm = math.sqrt(sum(value * value for value in dense)) or 1.0
            sparse = {str(token): float(weight) for token, weight in sparse_row.items()}
            embeddings.append(Embedding(dense=[value / norm for value in dense], sparse=sparse))
        return embeddings

    def rerank(self, query: str, docs: list[str]) -> list[float]:
        if not docs:
            return []
        scores = self._get_reranker().compute_score([[query, doc] for doc in docs], normalize=True)
        try:
            return [float(score) for score in scores]
        except TypeError:
            return [float(scores)]

    def parse(self, pdf: bytes, parser: ParserName) -> ParsedDocument:
        if parser == "mineru":
            return self._parse_mineru(pdf)
        if parser == "docling":
            return self._parse_docling(pdf)
        raise ValueError(f"unknown parser: {parser}")

    @staticmethod
    def _temp_pdf(pdf: bytes) -> Path:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
            handle.write(pdf)
            return Path(handle.name)

    def _parse_mineru(self, pdf: bytes) -> ParsedDocument:
        from mineru.parser import parse
        from mineru.render.content_list import render_content_list

        path = self._temp_pdf(pdf)
        try:
            result = parse(path, tier="standard", page_range="all")
            items = render_content_list(result.middle_json)
        finally:
            path.unlink(missing_ok=True)
        return normalize_mineru(
            items,
            parser_version=_package_version("mineru", DEFAULT_MINERU_VERSION),
        )

    def _parse_docling(self, pdf: bytes) -> ParsedDocument:
        from docling.document_converter import DocumentConverter

        path = self._temp_pdf(pdf)
        try:
            document = DocumentConverter().convert(path).document
        finally:
            path.unlink(missing_ok=True)
        return normalize_docling(
            document,
            parser_version=_package_version("docling", DEFAULT_DOCLING_VERSION),
        )


@dataclass
class FakeBackend:
    """Deterministic test double; no model libraries are imported."""

    device: str = "cpu"
    embed_dim: int = DENSE_DIM
    parsed: ParsedDocument | None = None
    parse_results: dict[str, ParsedDocument | Exception] = field(default_factory=dict)
    parse_delay: float = 0.0
    calls: list[tuple[str, object]] = field(default_factory=list)
    max_concurrency: int = field(default=0, init=False)
    _active: int = field(default=0, init=False, repr=False)
    _guard: Any = field(default_factory=threading.Lock, init=False, repr=False)

    def health(self) -> dict[str, object]:
        return {"ok": True, "device": self.device, "loaded": ["fake"]}

    def embed(self, texts: list[str]) -> list[Embedding]:
        self.calls.append(("embed", len(texts)))
        embeddings: list[Embedding] = []
        for text in texts:
            dense = [0.0] * self.embed_dim
            for char in text:
                dense[ord(char) % self.embed_dim] += 1.0
            norm = math.sqrt(sum(value * value for value in dense)) or 1.0
            sparse = {str(ord(char) % 250_000): 1.0 for char in set(text)}
            embeddings.append(Embedding(dense=[value / norm for value in dense], sparse=sparse))
        return embeddings

    def rerank(self, query: str, docs: list[str]) -> list[float]:
        self.calls.append(("rerank", len(docs)))
        query_chars = set(query)
        return [len(query_chars & set(doc)) / max(1, len(query_chars | set(doc))) for doc in docs]

    def parse(self, pdf: bytes, parser: ParserName) -> ParsedDocument:
        with self._guard:
            self._active += 1
            self.max_concurrency = max(self.max_concurrency, self._active)
        try:
            self.calls.append(("parse", parser))
            if self.parse_delay:
                time.sleep(self.parse_delay)
            result = self.parse_results.get(parser)
            if isinstance(result, Exception):
                raise result
            if result is not None:
                return result
            if self.parsed is not None:
                return self.parsed
            raise AssertionError("FakeBackend: no parse result configured")
        finally:
            with self._guard:
                self._active -= 1
