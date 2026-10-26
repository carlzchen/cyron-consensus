"""Error model. ErrorCode values must equal contracts/openapi.yaml#/components/schemas/ErrorCode (tested)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHORIZED = "UNAUTHORIZED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    ACCOUNT_LOCKED = "ACCOUNT_LOCKED"
    ACCOUNT_DISABLED = "ACCOUNT_DISABLED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    USER_NOT_FOUND = "USER_NOT_FOUND"
    USERNAME_TAKEN = "USERNAME_TAKEN"
    STOCK_NOT_FOUND = "STOCK_NOT_FOUND"
    NOT_IN_UNIVERSE = "NOT_IN_UNIVERSE"
    WATCHLIST_NOT_FOUND = "WATCHLIST_NOT_FOUND"
    WATCHLIST_PARSE_LIMIT = "WATCHLIST_PARSE_LIMIT"
    REPORT_NOT_FOUND = "REPORT_NOT_FOUND"
    PAGE_NOT_FOUND = "PAGE_NOT_FOUND"
    PDF_NOT_AVAILABLE = "PDF_NOT_AVAILABLE"
    BRIEF_NOT_FOUND = "BRIEF_NOT_FOUND"
    BRIEF_NOT_PENDING = "BRIEF_NOT_PENDING"
    BRIEF_IN_PROGRESS = "BRIEF_IN_PROGRESS"
    BRIEF_NUMBER_MISMATCH = "BRIEF_NUMBER_MISMATCH"
    JOB_NOT_FOUND = "JOB_NOT_FOUND"
    JOB_NOT_RETRYABLE = "JOB_NOT_RETRYABLE"
    JOB_NOT_CANCELLABLE = "JOB_NOT_CANCELLABLE"
    EVAL_RUN_NOT_FOUND = "EVAL_RUN_NOT_FOUND"
    SIGNAL_RUN_NOT_FOUND = "SIGNAL_RUN_NOT_FOUND"
    GRAPH_NODE_NOT_FOUND = "GRAPH_NODE_NOT_FOUND"
    INVALID_DATE_RANGE = "INVALID_DATE_RANGE"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    LLM_SCHEMA_INVALID = "LLM_SCHEMA_INVALID"
    MODEL_SERVER_UNAVAILABLE = "MODEL_SERVER_UNAVAILABLE"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    CONFLICT = "CONFLICT"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class AppError(Exception):
    def __init__(self, code: ErrorCode, message: str, status: int, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details or {}

    def body(self) -> dict[str, Any]:
        return {"error": {"code": str(self.code), "message": self.message, "details": self.details}}
