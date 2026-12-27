"""FastAPI application factory for Dellivery NDR Rescue."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import time
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic_ai.models import Model
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import router as auth_router
from app.api.chat_routes import router as chat_router
from app.api.eval_routes import router as eval_router
from app.api.messaging_routes import router as messaging_router
from app.api.ops_routes import router as ops_router
from app.api.webhook_routes import router as webhook_router
from app.api.ws_hub import ConnectionManager, router as ws_router
from app.voice.gemini_live import router as voice_router
from app.core.config import Settings, get_settings
from app.core.db import get_db, get_session_factory
from app.core.logging import configure_logging, scrub_pii
from app.messaging.inbound import drain, flag_interrupted, resume_unanswered, spawn
from app.messaging.providers import enabled_providers
from app.models.seed import seed_default_brands
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient
from app.tms.rate_limiter import PostgresRateLimiter

logger = logging.getLogger(__name__)

TmsClientFactory = Callable[[str], TmsClient]


def _resolve_static_dir() -> Path | None:
    """Resolve the built React SPA directory if present."""
    raw = os.getenv("STATIC_DIR", "").strip()
    candidates = (
        [Path(raw)]
        if raw
        else [
            Path("/app/static"),
            Path(__file__).resolve().parents[2] / "frontend" / "dist",
        ]
    )
    for candidate in candidates:
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate.resolve()
    return None


def _mount_spa(application: FastAPI, static_dir: Path) -> None:
    """Serve built SPA assets and fallback routes without masking /api or /ws."""
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        application.mount(
            "/assets",
            StaticFiles(directory=str(assets_dir)),
            name="spa-assets",
        )

    index_file = static_dir / "index.html"

    @application.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str) -> FileResponse:
        if (
            full_path == "api"
            or full_path.startswith("api/")
            or full_path == "ws"
            or full_path.startswith("ws/")
        ):
            raise HTTPException(status_code=404, detail="Not found")

        if full_path:
            candidate = (static_dir / full_path).resolve()
            if candidate.is_relative_to(static_dir) and candidate.is_file():
                return FileResponse(candidate)

        return FileResponse(index_file)


def create_app(
    tms_client_factory: TmsClientFactory | None = None,
    llm_model_override: Model | None = None,
    settings_override: Settings | None = None,
) -> FastAPI:
    """Create and configure the Dellivery NDR Rescue FastAPI application."""
    effective_settings = settings_override or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        configure_logging(effective_settings.LOG_LEVEL)
        if settings_override is None and not _app.dependency_overrides:
            try:
                async with get_session_factory()() as session:
                    await seed_default_brands(session)
                    await session.commit()
            except Exception as exc:
                logger.warning(
                    "startup_brand_seed_skipped error_type=%s",
                    type(exc).__name__,
                )
            if enabled_providers(effective_settings):
                try:
                    await flag_interrupted(_app, effective_settings)
                except Exception as exc:
                    logger.warning(
                        "startup_messaging_recovery_failed error_type=%s", type(exc).__name__
                    )
                spawn(_app, resume_unanswered(_app, effective_settings))
        yield
        await drain(_app, timeout_seconds=8)

    application = FastAPI(
        title="Dellivery NDR Rescue API",
        version="0.1.0",
        lifespan=lifespan,
    )

    application.state.settings = effective_settings
    application.state.tms_client_factory = tms_client_factory
    application.state.llm_model_override = llm_model_override
    application.state.orchestrator = Orchestrator(effective_settings)
    application.state.ws_manager = ConnectionManager()
    application.state.active_voice_calls = set()
    application.state.messaging_tasks = set()
    application.state.rate_limiter = PostgresRateLimiter(
        get_session_factory(),
        rpm=effective_settings.TMS_RATE_LIMIT_RPM,
    )

    @application.middleware("http")
    async def request_logging_middleware(request: Request, call_next: Any) -> Any:
        request_id = request.headers.get("x-request-id") or uuid4().hex[:12]
        started = time.monotonic()
        response = await call_next(request)
        duration_ms = round((time.monotonic() - started) * 1000, 1)
        response.headers["X-Request-ID"] = request_id
        # Never log query strings, bodies, cookies, or authorization headers.
        logger.info(
            "http_request request_id=%s method=%s path=%s status=%d duration_ms=%s",
            request_id,
            request.method,
            scrub_pii(request.url.path),
            response.status_code,
            duration_ms,
        )
        return response

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled_exception error_type=%s detail=%s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )

    @application.get("/api/health", tags=["health"])
    async def health_check(session: AsyncSession = Depends(get_db)) -> JSONResponse:
        """Unauthenticated liveness/readiness probe verifying database connectivity."""
        try:
            await session.execute(text("SELECT 1"))
        except Exception:
            return JSONResponse(status_code=503, content={"status": "degraded"})
        return JSONResponse(status_code=200, content={"status": "ok"})

    application.include_router(auth_router)
    application.include_router(eval_router)
    application.include_router(chat_router)
    application.include_router(webhook_router)
    application.include_router(messaging_router)
    application.include_router(ops_router)
    application.include_router(ws_router)
    application.include_router(voice_router)

    static_dir = _resolve_static_dir()
    if static_dir is not None:
        _mount_spa(application, static_dir)

    return application


app = create_app()
