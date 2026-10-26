"""loguru logger. Never log PDF text, passwords or tokens."""

from __future__ import annotations

import sys

from loguru import logger

from consensus.core.config import get_settings


def configure() -> None:
    logger.remove()
    if get_settings().env == "prod":
        logger.add(sys.stderr, serialize=True, level="INFO")
    else:
        logger.add(sys.stderr, level="DEBUG" if get_settings().env == "dev" else "WARNING")


__all__ = ["configure", "logger"]
