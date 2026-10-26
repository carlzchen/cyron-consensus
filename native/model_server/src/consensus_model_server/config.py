"""Environment-driven settings for the host-native model server."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_TOKEN = "change-me"  # noqa: S105 - explicitly rejected at startup
DEFAULT_EMBED_MODEL = "BAAI/bge-m3"
DEFAULT_RERANK_MODEL = "BAAI/bge-reranker-v2-m3"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CC_",
        case_sensitive=False,
        extra="ignore",
        protected_namespaces=(),
    )

    model_server_token: str = DEFAULT_TOKEN
    embed_model: str = DEFAULT_EMBED_MODEL
    rerank_model: str = DEFAULT_RERANK_MODEL


def get_settings() -> Settings:
    return Settings()
