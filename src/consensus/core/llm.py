"""LLM access (constitution 6). OpenAI-compatible endpoint: DeepSeek by default, local Ollama via CC_LLM_BASE_URL.

complete_json validates against contracts/types/llm/{schema_name}.schema.json; one retry with the validation
error, then AppError(LLM_SCHEMA_INVALID). Tests use FakeLLM (auto-installed by core.testing fixtures)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import jsonschema

from consensus.core.config import get_settings
from consensus.core.errors import AppError, ErrorCode

SCHEMAS = Path(__file__).resolve().parents[3] / "contracts" / "types" / "llm"


@lru_cache(maxsize=32)
def load_schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))


class LLMBackend(Protocol):
    def chat(self, messages: list[dict[str, str]], *, json_mode: bool, temperature: float) -> str: ...
    def stream(self, messages: list[dict[str, str]], *, temperature: float) -> Iterator[str]: ...


class OpenAIBackend:
    def __init__(self) -> None:
        from openai import OpenAI

        s = get_settings()
        self.model = s.llm_model
        self.client = OpenAI(
            base_url=s.llm_base_url, api_key=s.llm_api_key or "none", timeout=s.llm_timeout_s
        )

    def chat(self, messages: list[dict[str, str]], *, json_mode: bool, temperature: float) -> str:
        kw: dict[str, Any] = {"response_format": {"type": "json_object"}} if json_mode else {}
        try:
            r = self.client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                **kw,
            )
        except Exception as e:
            raise AppError(ErrorCode.LLM_UNAVAILABLE, f"LLM call failed: {type(e).__name__}", 503) from e
        return r.choices[0].message.content or ""

    def stream(self, messages: list[dict[str, str]], *, temperature: float) -> Iterator[str]:
        try:
            for chunk in self.client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore
                temperature=temperature,
                stream=True,
            ):
                delta = chunk.choices[0].delta.content if chunk.choices else None  # type: ignore[union-attr]
                if delta:
                    yield delta
        except Exception as e:
            raise AppError(ErrorCode.LLM_UNAVAILABLE, f"LLM stream failed: {type(e).__name__}", 503) from e


@dataclass
class FakeLLM:
    """Deterministic test double.

    json_responses: schema_name -> dict | list[dict] (consumed in order) | callable(system, user) -> dict
    text_response: str | callable(system, user) -> str
    calls: every call recorded as (kind, schema_name_or_None, system, user)."""

    json_responses: dict[str, Any] = field(default_factory=dict)
    text_response: Any = "ok"
    calls: list[tuple[str, str | None, str, str]] = field(default_factory=list)

    def json(self, schema_name: str, system: str, user: str) -> Any:
        self.calls.append(("json", schema_name, system, user))
        r = self.json_responses.get(schema_name)
        if r is None:
            raise AssertionError(f"FakeLLM has no response for schema {schema_name}")
        if callable(r):
            return r(system, user)
        if isinstance(r, list):
            return r.pop(0) if len(r) > 1 else r[0]
        return r

    def text(self, system: str, user: str) -> str:
        self.calls.append(("text", None, system, user))
        return self.text_response(system, user) if callable(self.text_response) else str(self.text_response)


_fake: FakeLLM | None = None


def set_llm(fake: FakeLLM | None) -> None:
    global _fake
    _fake = fake


@lru_cache(maxsize=1)
def _backend() -> LLMBackend:
    return OpenAIBackend()


def complete_json(schema_name: str, system: str, user: str, *, temperature: float = 0.0) -> dict[str, Any]:
    schema = load_schema(schema_name)
    if _fake is not None:
        out = _fake.json(schema_name, system, user)
        try:
            jsonschema.validate(out, schema)
        except jsonschema.ValidationError as e:
            raise AppError(ErrorCode.LLM_SCHEMA_INVALID, f"fake output invalid: {e.message}", 502) from e
        return dict(out)
    if get_settings().llm_fake:
        raise AppError(ErrorCode.LLM_UNAVAILABLE, "CC_LLM_FAKE is set but no FakeLLM installed", 503)
    sys_msg = (
        system
        + "\n\n只输出一个 JSON 对象，必须符合下面的 JSON Schema：\n"
        + json.dumps(schema, ensure_ascii=False)
    )
    messages = [{"role": "system", "content": sys_msg}, {"role": "user", "content": user}]
    last_err = ""
    for _attempt in range(2):
        raw = _backend().chat(messages, json_mode=True, temperature=temperature)
        try:
            out = json.loads(raw)
            jsonschema.validate(out, schema)
            return dict(out)
        except (json.JSONDecodeError, jsonschema.ValidationError) as e:
            last_err = getattr(e, "message", str(e))
            messages += [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"输出不符合 schema：{last_err}。请只输出修正后的 JSON。"},
            ]
    raise AppError(ErrorCode.LLM_SCHEMA_INVALID, f"LLM output invalid after retry: {last_err[:300]}", 502)


def complete_text(system: str, user: str, *, temperature: float = 0.2) -> str:
    if _fake is not None:
        return _fake.text(system, user)
    return _backend().chat(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        json_mode=False,
        temperature=temperature,
    )


def stream_text(system: str, user: str, *, temperature: float = 0.2) -> Iterator[str]:
    if _fake is not None:
        text = _fake.text(system, user)
        yield from (text[i : i + 8] for i in range(0, len(text), 8))
        return
    yield from _backend().stream(
        [{"role": "system", "content": system}, {"role": "user", "content": user}], temperature=temperature
    )


TextFn = Callable[[str, str], str]
