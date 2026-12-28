from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthPrincipal, verify_request_auth
from app.core.config import Settings
from app.core.rate_limit import TenantRateLimiter
from app.db.repository import JobRepository
from app.db.session import get_db_session
from app.services.gcs_signer import MediaStorageService
from app.services.orchestrator import JobOrchestrator


def get_app_settings(request: Request) -> Settings:
    """Return the application Settings bound on FastAPI state."""
    settings: Settings = request.app.state.settings
    return settings


def get_storage(request: Request) -> MediaStorageService:
    """Return the MediaStorageService bound on FastAPI state."""
    storage: MediaStorageService = request.app.state.storage
    return storage


def get_orchestrator(request: Request) -> JobOrchestrator:
    """Return the JobOrchestrator bound on FastAPI state."""
    orchestrator: JobOrchestrator = request.app.state.orchestrator
    return orchestrator


def get_rate_limiter(request: Request) -> TenantRateLimiter:
    """Return the per-tenant rate limiter bound on FastAPI state."""
    limiter: TenantRateLimiter = request.app.state.rate_limiter
    return limiter


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
StorageDep = Annotated[MediaStorageService, Depends(get_storage)]
OrchestratorDep = Annotated[JobOrchestrator, Depends(get_orchestrator)]
RateLimiterDep = Annotated[TenantRateLimiter, Depends(get_rate_limiter)]
SessionDep = Annotated[AsyncSession, Depends(get_db_session)]


def get_auth_principal(
    settings: SettingsDep,
    rate_limiter: RateLimiterDep,
    authorization: Annotated[str | None, Header()] = None,
    iap_jwt: Annotated[str | None, Header(alias="X-Goog-IAP-JWT-Assertion")] = None,
    dev_tenant_id: Annotated[str | None, Header(alias="X-Dev-Tenant-Id")] = None,
) -> AuthPrincipal:
    """Authenticate request and enforce per-tenant API rate limits."""
    principal = verify_request_auth(
        authorization=authorization,
        iap_jwt=iap_jwt,
        dev_tenant_id=dev_tenant_id,
        settings=settings,
    )
    rate_limiter.check(principal.tenant_id)
    return principal


def get_repository(session: SessionDep) -> JobRepository:
    """Return a request-scoped JobRepository."""
    return JobRepository(session)


AuthDep = Annotated[AuthPrincipal, Depends(get_auth_principal)]
RepoDep = Annotated[JobRepository, Depends(get_repository)]


def ensure_utc(dt: datetime) -> datetime:
    """Return a timezone-aware UTC datetime (SQLite returns naive datetimes)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def ensure_utc_optional(dt: datetime | None) -> datetime | None:
    """Return a timezone-aware UTC datetime when present."""
    return ensure_utc(dt) if dt is not None else None


def gcs_uri_to_object_path(gcs_uri: str) -> str:
    """Extract the bucket-relative object path from a canonical gs:// URI safely."""
    if not gcs_uri.startswith("gs://"):
        raise HTTPException(status_code=500, detail="Invalid stored media URI.")
    rest = gcs_uri[5:]
    bucket, sep, obj_path = rest.partition("/")
    if not bucket or not sep or not obj_path or ".." in obj_path.split("/"):
        raise HTTPException(status_code=500, detail="Malformed stored media URI.")
    return obj_path
