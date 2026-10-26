"""Model server client (contracts/internal.yaml): embeddings (BGE-M3 dense+sparse), rerank, PDF parsing."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

import httpx

from consensus.core.config import get_settings
from consensus.core.errors import AppError, ErrorCode
from consensus.core.types import Embedding, ParsedDocument
from consensus.core.vector import DENSE_DIM


class ModelClient(Protocol):
    def embed(self, texts: list[str]) -> list[Embedding]: ...
    def rerank(self, query: str, docs: list[str]) -> list[float]: ...
    def parse(self, pdf: bytes, prefer: Literal["mineru", "docling"] = "mineru") -> ParsedDocument: ...
    def health(self) -> dict[str, object]: ...


class HttpModelClient:
    def __init__(self) -> None:
        s = get_settings()
        self.base = s.model_server_url.rstrip("/")
        self.headers = {"X-Model-Token": s.model_server_token}

    def _post(self, path: str, timeout: float, **kw: object) -> dict:
        try:
            r = httpx.post(f"{self.base}{path}", headers=self.headers, timeout=timeout, **kw)  # type: ignore[arg-type]
        except httpx.HTTPError as e:
            raise AppError(
                ErrorCode.MODEL_SERVER_UNAVAILABLE, f"model server unreachable: {type(e).__name__}", 503
            ) from e
        if r.status_code in (401, 500, 503) or r.status_code >= 504:
            # transient / misconfiguration: callers treat it as "try later" (no failure counted)
            raise AppError(
                ErrorCode.MODEL_SERVER_UNAVAILABLE,
                f"model server {path} -> {r.status_code}",
                503,
                {"body": r.text[:300]},
            )
        if r.status_code >= 400:
            # 413 too large, 422 bad input, 502 both parsers failed: a real failure for THIS input (count it)
            raise AppError(
                ErrorCode.UPSTREAM_ERROR,
                f"model server {path} -> {r.status_code}",
                502,
                {"status": r.status_code, "body": r.text[:300]},
            )
        return dict(r.json())

    def embed(self, texts: list[str]) -> list[Embedding]:
        out: list[Embedding] = []
        for i in range(0, len(texts), 32):
            data = self._post("/v1/embed", 120, json={"texts": texts[i : i + 32]})
            out += [
                Embedding(dense=e["dense"], sparse={int(k): float(v) for k, v in e["sparse"].items()})
                for e in data["embeddings"]
            ]
        return out

    def rerank(self, query: str, docs: list[str]) -> list[float]:
        if not docs:
            return []
        return [
            float(x) for x in self._post("/v1/rerank", 120, json={"query": query, "docs": docs})["scores"]
        ]

    def parse(self, pdf: bytes, prefer: Literal["mineru", "docling"] = "mineru") -> ParsedDocument:
        data = self._post(
            "/v1/parse", 600, files={"file": ("report.pdf", pdf, "application/pdf")}, data={"prefer": prefer}
        )
        return ParsedDocument.model_validate(data)

    def health(self) -> dict[str, object]:
        try:
            r = httpx.get(f"{self.base}/v1/health", headers=self.headers, timeout=3)
            return dict(r.json()) if r.status_code == 200 else {"ok": False, "status": r.status_code}
        except httpx.HTTPError as e:
            return {"ok": False, "error": type(e).__name__}


def _hash_vec(text: str, dim: int = DENSE_DIM) -> list[float]:
    h = hashlib.sha256(text.encode()).digest()
    return [((h[i % 32] + i) % 97) / 97.0 for i in range(dim)]


@dataclass
class FakeModelClient:
    """Deterministic double. Dense vectors: characters' bag-of-codepoints folded into DENSE_DIM, so texts that
    share characters are similar. rerank: `rerank_fn(query, doc)` if set (test thresholds such as 0.5 / 0.3
    exactly), else character-overlap ratio. parse: `parse_by_prefer[prefer]` (doc or exception) if set, else
    raises `parse_error` if set, else returns `parsed`."""

    parsed: ParsedDocument | None = None
    rerank_fn: Callable[[str, str], float] | None = None
    parse_by_prefer: dict[str, object] = field(default_factory=dict)
    parse_error: Exception | None = None
    calls: list[tuple[str, object]] = field(default_factory=list)

    def embed(self, texts: list[str]) -> list[Embedding]:
        self.calls.append(("embed", len(texts)))
        out = []
        for t in texts:
            v = [0.0] * DENSE_DIM
            for ch in t:
                v[ord(ch) % DENSE_DIM] += 1.0
            norm = sum(x * x for x in v) ** 0.5 or 1.0
            sparse: dict[int, float] = {}
            for ch in set(t):
                sparse[ord(ch) % 250000] = 1.0
            out.append(Embedding(dense=[x / norm for x in v], sparse=sparse))
        return out

    def rerank(self, query: str, docs: list[str]) -> list[float]:
        self.calls.append(("rerank", len(docs)))
        if self.rerank_fn is not None:
            return [float(self.rerank_fn(query, d)) for d in docs]
        q = set(query)
        return [len(q & set(d)) / max(1, len(q | set(d))) for d in docs]

    def parse(self, pdf: bytes, prefer: Literal["mineru", "docling"] = "mineru") -> ParsedDocument:
        self.calls.append(("parse", prefer))
        if prefer in self.parse_by_prefer:
            r = self.parse_by_prefer[prefer]
            if isinstance(r, Exception):
                raise r
            return r  # type: ignore[return-value]
        if self.parse_error:
            raise self.parse_error
        if self.parsed is None:
            raise AssertionError("FakeModelClient.parsed not set")
        return self.parsed

    def health(self) -> dict[str, object]:
        return {"ok": True, "fake": True}


_override: ModelClient | None = None


def set_model_client(client: ModelClient | None) -> None:
    global _override
    _override = client


def get_model_client() -> ModelClient:
    if _override is not None:
        return _override
    if get_settings().models_fake:
        raise AppError(ErrorCode.MODEL_SERVER_UNAVAILABLE, "CC_MODELS_FAKE set but no fake installed", 503)
    return HttpModelClient()
