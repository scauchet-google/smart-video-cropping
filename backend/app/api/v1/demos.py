from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.deps import AuthDep
from app.models.contracts import DemoListResponse
from app.services.demo_catalog import list_demos

router = APIRouter(tags=["demos"])


@router.get("/demos", response_model=DemoListResponse)
async def get_demos(_principal: AuthDep) -> DemoListResponse:
    """Return the server-allowlisted sample clip catalog (zero raw gs:// URIs)."""
    return DemoListResponse(demos=list_demos())
