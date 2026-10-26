"""FastAPI application (planner-owned). Every module's router is mounted here under /api/v1; workers implement
operations inside their own module's router.py (see contracts/openapi.yaml x-module)."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from consensus.core.errors import AppError, ErrorCode
from consensus.core.log import configure, logger

ROUTER_MODULES = [
    "accounts",
    "ingest",
    "analytics",
    "pipeline",
    "extract",
    "changes",
    "graph",
    "brief",
    "search",
    "signals",
    "evals",
    "ops",
]


def create_app() -> FastAPI:
    configure()
    app = FastAPI(
        title="Cyron Consensus", version="1.0.0", openapi_url="/api/v1/openapi.json", docs_url="/api/v1/docs"
    )

    @app.exception_handler(AppError)
    async def _app_error(_req: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content=exc.body())

    @app.exception_handler(RequestValidationError)
    async def _validation(_req: Request, exc: RequestValidationError) -> JSONResponse:
        details = {"errors": [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "")} for e in exc.errors()]}
        return JSONResponse(
            status_code=422,
            content=AppError(ErrorCode.VALIDATION_ERROR, "invalid request", 422, details).body(),
        )

    @app.exception_handler(Exception)
    async def _unhandled(_req: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error: {}", type(exc).__name__)
        return JSONResponse(
            status_code=500, content=AppError(ErrorCode.INTERNAL_ERROR, "internal error", 500).body()
        )

    import importlib

    for name in ROUTER_MODULES:
        mod = importlib.import_module(f"consensus.{name}.router")
        app.include_router(mod.router, prefix="/api/v1", tags=[name])
    return app


app = create_app()
