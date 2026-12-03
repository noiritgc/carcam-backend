"""FastAPI application entry point and lifespan wiring."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.db.repository import (
    AnalysisRepository,
    InMemoryAnalysisRepository,
    PostgresAnalysisRepository,
)
from app.errors import AppError
from app.routes.analysis import router as analysis_router
from app.schemas.analysis import HealthResponse
from app.security.rate_limit import SlidingWindowRateLimiter
from app.services.ai_analyzer import AIAnalyzer, GeminiAIAnalyzer
from app.services.pipeline import AnalysisService
from app.services.storage import (
    InMemoryStorageService,
    StorageService,
    SupabaseStorageService,
)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


def create_app(
    *,
    settings: Settings | None = None,
    repo: AnalysisRepository | None = None,
    storage: StorageService | None = None,
    ai_analyzer: AIAnalyzer | None = None,
) -> FastAPI:
    """Create and configure the CarCam FastAPI application."""
    cfg = settings or get_settings()
    _configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        active_repo: Any = repo
        active_storage: Any = storage
        opened_pg = False
        opened_storage = False

        if active_repo is None:
            if cfg.database_url:
                pg_repo = PostgresAnalysisRepository(cfg.database_url)
                await pg_repo.open()
                active_repo = pg_repo
                opened_pg = True
            elif cfg.app_env == "test":
                active_repo = InMemoryAnalysisRepository()
            else:
                raise RuntimeError(
                    "DATABASE_URL must be configured to connect to Supabase Postgres."
                )

        if active_storage is None:
            if cfg.supabase_url and cfg.supabase_service_role_key:
                active_storage = SupabaseStorageService(
                    supabase_url=cfg.supabase_url,
                    service_role_key=cfg.supabase_service_role_key,
                    bucket=cfg.supabase_storage_bucket,
                )
                opened_storage = True
            elif cfg.app_env == "test":
                active_storage = InMemoryStorageService()
            else:
                raise RuntimeError(
                    "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured."
                )

        active_ai = ai_analyzer or GeminiAIAnalyzer(
            enabled=cfg.gemini_enabled,
            api_key=cfg.gemini_api_key,
            model=cfg.gemini_model,
        )

        app.state.settings = cfg
        app.state.rate_limiter = SlidingWindowRateLimiter(
            max_requests_per_minute=cfg.rate_limit_requests_per_minute
        )
        app.state.analysis_service = AnalysisService(
            settings=cfg,
            repo=active_repo,
            storage=active_storage,
            ai_analyzer=active_ai,
        )

        try:
            yield
        finally:
            if opened_storage:
                await active_storage.close()
            if opened_pg:
                await active_repo.close()

    app = FastAPI(
        title="CarCam Backend API",
        version="1.1.0",
        description="Backend MVP API for submitting vehicle photos/videos and retrieving AI repair assessments.",
        lifespan=lifespan,
    )
    app.dependency_overrides[get_settings] = lambda: cfg

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.error_code, "detail": exc.message},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_request", "detail": str(exc)},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logging.getLogger("carcam.app").exception("Unhandled server exception")
        return JSONResponse(
            status_code=500,
            content={"error": "internal_server_error", "detail": "Unexpected backend failure."},
        )

    @app.get("/health", response_model=HealthResponse, tags=["Health"])
    async def health_check() -> HealthResponse:
        return HealthResponse(
            status="ok",
            gemini_enabled=cfg.gemini_enabled,
            auth_required=cfg.auth_required,
        )

    app.include_router(analysis_router)
    return app


app = create_app()
