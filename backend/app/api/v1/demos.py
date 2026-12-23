from __future__ import annotations

import asyncio

from fastapi import APIRouter

from app.api.v1.deps import AuthDep, StorageDep
from app.models.contracts import DemoListResponse
from app.services.demo_catalog import list_demos

router = APIRouter(tags=["demos"])


@router.get("/demos", response_model=DemoListResponse)
async def get_demos(_principal: AuthDep, storage: StorageDep) -> DemoListResponse:
    """Return server-allowlisted sample clips discovered under sample/ (zero raw gs:// URIs)."""
    demos = await asyncio.to_thread(list_demos, storage)
    return DemoListResponse(demos=demos)
