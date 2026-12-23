from __future__ import annotations

import inspect
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.api.v1 import demos, edl, events, health, jobs, local_storage
from app.core.config import Settings, get_settings
from app.core.rate_limit import TenantRateLimiter
from app.core.security_headers import SecurityHeadersMiddleware
from app.db.repository import ConflictError, InvalidStateTransitionError, JobNotFoundError
from app.db.session import create_engine_for_url, create_session_factory, init_db
from app.services.gcs_signer import (
    GcsMediaStorageService,
    MediaStorageService,
)
from app.services.local_runtime import LocalDiskStorageService, LocalSubprocessOrchestrator
from app.services.orchestrator import (
    CloudWorkflowsOrchestrator,
    JobOrchestrator,
)

logger = logging.getLogger("smartcrop.api")


def _is_local_subprocess_mode(settings: Settings) -> bool:
    return settings.environment == "local" and settings.workflow_mode == "local_subprocess"


def _default_storage(settings: Settings) -> MediaStorageService:
    if _is_local_subprocess_mode(settings):
        return LocalDiskStorageService(
            Path(settings.local_storage_dir),
            base_url=settings.local_base_url,
            max_upload_bytes=settings.max_upload_bytes,
        )
    return GcsMediaStorageService(settings)


def _default_orchestrator(
    settings: Settings, active_storage: MediaStorageService
) -> JobOrchestrator:
    if _is_local_subprocess_mode(settings):
        root = (
            active_storage.root_dir
            if isinstance(active_storage, LocalDiskStorageService)
            else Path(settings.local_storage_dir)
        )
        return LocalSubprocessOrchestrator(settings, root)
    return CloudWorkflowsOrchestrator(settings)


def create_app(
    settings: Settings | None = None,
    *,
    storage: MediaStorageService | None = None,
    orchestrator: JobOrchestrator | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> FastAPI:
    """Create and configure the stateless Smart-Cropping Engine V3 Control Plane."""
    cfg = settings or get_settings()
    owned_engine: AsyncEngine | None = None
    active_session_factory = session_factory

    if active_session_factory is None:
        owned_engine = create_engine_for_url(cfg.database_url)
        active_session_factory = create_session_factory(owned_engine)

    active_storage = storage if storage is not None else _default_storage(cfg)
    active_orchestrator = (
        orchestrator if orchestrator is not None else _default_orchestrator(cfg, active_storage)
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if owned_engine is not None:
            await init_db(owned_engine)
        try:
            yield
        finally:
            shutdown_fn = getattr(active_orchestrator, "shutdown", None)
            if callable(shutdown_fn):
                res = shutdown_fn()
                if inspect.isawaitable(res):
                    await res
            if owned_engine is not None:
                await owned_engine.dispose()

    application = FastAPI(
        title="Smart-Cropping Engine V3 — Control Plane",
        version="3.0.0",
        lifespan=lifespan,
    )

    application.state.settings = cfg
    application.state.session_factory = active_session_factory
    application.state.storage = active_storage
    application.state.orchestrator = active_orchestrator
    application.state.rate_limiter = TenantRateLimiter(cfg.rate_limit_rpm)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Content-Range",
            "If-Match",
            "Idempotency-Key",
            "Last-Event-ID",
            "X-Dev-Tenant-Id",
            "X-Goog-IAP-JWT-Assertion",
            "x-goog-resumable",
            "x-goog-content-length-range",
        ],
        expose_headers=["ETag", "Location", "Range", "Retry-After", "Content-Disposition"],
    )
    application.add_middleware(SecurityHeadersMiddleware)

    @application.exception_handler(JobNotFoundError)
    async def _handle_not_found(_request: Request, _exc: JobNotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": "Job not found."},
        )

    @application.exception_handler(ConflictError)
    async def _handle_conflict(_request: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc)},
        )

    @application.exception_handler(InvalidStateTransitionError)
    async def _handle_invalid_transition(
        _request: Request, exc: InvalidStateTransitionError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(exc)},
        )

    @application.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled API exception: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error."},
        )

    application.include_router(health.router)

    v1_router = APIRouter(prefix="/api/v1")
    v1_router.include_router(demos.router)
    v1_router.include_router(jobs.router)
    v1_router.include_router(edl.router)
    v1_router.include_router(events.router)
    # Mount local disk upload/download endpoints ONLY in local_subprocess mode (NEVER staging/prod).
    if _is_local_subprocess_mode(cfg):
        v1_router.include_router(local_storage.router)
    application.include_router(v1_router)

    _mount_spa_frontend(application, cfg.static_dist_dir)

    return application


def _mount_spa_frontend(application: FastAPI, static_dist_dir: str) -> None:
    """Serve the built Vite SPA for single-origin Cloud Run IAP deployments."""
    raw_dir = static_dist_dir.strip()
    if not raw_dir:
        return
    dist_dir = Path(raw_dir).expanduser().resolve()
    index_file = dist_dir / "index.html"
    if not dist_dir.is_dir() or not index_file.is_file():
        return

    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        application.mount(
            "/assets",
            StaticFiles(directory=str(assets_dir)),
            name="spa-assets",
        )

    @application.get("/{full_path:path}", include_in_schema=False)
    async def _serve_spa(full_path: str) -> FileResponse:
        if full_path == "api" or full_path.startswith("api/") or full_path in ("healthz", "readyz"):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not Found",
            )
        if "\x00" in full_path or full_path.startswith("/") or ".." in Path(full_path).parts:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not Found",
            )
        if full_path:
            candidate = (dist_dir / full_path).resolve()
            if not candidate.is_relative_to(dist_dir):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Not Found",
                )
            if candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index_file)


_DEFAULT_APP: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Lazy ASGI `app` attribute for `uvicorn app.main:app` without side effects on test import."""
    global _DEFAULT_APP
    if name == "app":
        if _DEFAULT_APP is None:
            _DEFAULT_APP = create_app()
        return _DEFAULT_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
