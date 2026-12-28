from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Response, status

from app.api.v1.deps import AuthDep, StorageDep
from app.models.contracts import DemoListResponse
from app.services.demo_catalog import list_demos, load_or_extract_demo_poster, resolve_demo

router = APIRouter(tags=["demos"])


@router.get("/demos", response_model=DemoListResponse)
async def get_demos(_principal: AuthDep, storage: StorageDep) -> DemoListResponse:
    """Return server-allowlisted sample clips discovered under sample/ (zero raw gs:// URIs)."""
    demos = await asyncio.to_thread(list_demos, storage)
    return DemoListResponse(demos=demos)


@router.get("/demos/{demo_id}/thumbnail")
async def get_demo_thumbnail(
    demo_id: str,
    _principal: AuthDep,
    storage: StorageDep,
) -> Response:
    """Serve a cached or lazily extracted JPEG poster frame for an allowlisted sample clip."""
    resolved = await asyncio.to_thread(resolve_demo, demo_id, storage)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sample clip not found.",
        )
    demo_item, demo_object_path = resolved
    jpg_bytes = await asyncio.to_thread(
        load_or_extract_demo_poster,
        demo_item.demo_id,
        demo_object_path,
        storage,
    )
    if not jpg_bytes:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sample clip thumbnail not available.",
        )
    return Response(
        content=jpg_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )
