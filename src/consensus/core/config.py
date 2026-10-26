"""Settings from CC_* environment variables (.env.example lists them all)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_EXAMPLE = "change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CC_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"

    mysql_url: str = "mysql+pymysql://consensus_app:change-me@127.0.0.1:3306/consensus"
    mysql_owner_url: str = "mysql+pymysql://consensus_owner:change-me@127.0.0.1:3306/consensus"
    mongo_url: str = "mongodb://127.0.0.1:27017"
    mongo_db: str = "consensus"
    redis_url: str = "redis://127.0.0.1:6379/0"
    minio_endpoint: str = "127.0.0.1:9000"
    minio_access_key: str = "consensus"
    minio_secret_key: str = _EXAMPLE
    minio_secure: bool = False
    minio_bucket_prefix: str = ""
    milvus_uri: str = "http://127.0.0.1:19530"
    milvus_token: str = ""
    milvus_collection_suffix: str = ""
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = _EXAMPLE

    jwt_secret: str = _EXAMPLE
    jwt_ttl_hours: int = 12

    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_timeout_s: float = 90.0
    llm_fake: bool = False

    model_server_url: str = "http://127.0.0.1:8101"
    model_server_token: str = _EXAMPLE
    models_fake: bool = False

    eastmoney_min_interval_s: float = 1.0
    pdf_min_interval_s: float = 2.0
    parse_limit: int = 60
    history_start: str = "2024-10-26"
    parse_window_days: int = 365

    @model_validator(mode="after")
    def _fail_closed(self) -> Settings:
        if self.env == "prod":
            weak = [
                name
                for name in ("jwt_secret", "minio_secret_key", "neo4j_password", "model_server_token")
                if getattr(self, name) == _EXAMPLE or len(getattr(self, name)) < 16
            ]
            if len(self.jwt_secret) < 32:
                weak.append("jwt_secret(<32 bytes)")
            if weak:
                raise ValueError(f"refusing to start with default/weak secrets: {weak}")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
