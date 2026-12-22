from __future__ import annotations

from fastapi import APIRouter, Response, status
from sqlalchemy import text

from app.api.v1.deps import SessionDep

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Unauthenticated liveness probe."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(response: Response, session: SessionDep) -> dict[str, str]:
    """Unauthenticated readiness probe verifying database connectivity."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "degraded", "db": "error"}
    return {"status": "ready", "db": "ok"}
