from __future__ import annotations

import asyncio
import mimetypes
import os
import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from fastapi.responses import FileResponse

from app.api.v1.deps import StorageDep
from app.services.local_runtime import LocalDiskStorageService

router = APIRouter(tags=["local-storage"])

_RANGE_RE = re.compile(r"^bytes (\d+)-(\d+)/(\d+|\*)$")
_PROBE_RE = re.compile(r"^bytes \*/(\d+|\*)$")
_EXPOSE_HEADERS = "Location, Range, Content-Type, ETag"


def _require_local_storage(storage: object) -> LocalDiskStorageService:
    if not isinstance(storage, LocalDiskStorageService):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Local storage endpoint is disabled.",
        )
    return storage


def _write_chunk_to_part(part_path: Path, start: int, data: bytes) -> None:
    part_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "r+b" if part_path.exists() else "wb"
    with part_path.open(mode) as fh:
        fh.seek(start)
        fh.write(data)


def _finalize_part(part_path: Path, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    os.replace(part_path, target_path)


def _write_single_shot(part_path: Path, target_path: Path, data: bytes) -> None:
    part_path.parent.mkdir(parents=True, exist_ok=True)
    part_path.write_bytes(data)
    os.replace(part_path, target_path)


@router.post("/local-storage/upload/{token}")
async def initiate_local_resumable_upload(
    token: str,
    storage: StorageDep,
    x_goog_resumable: Annotated[str | None, Header(alias="x-goog-resumable")] = None,
    x_goog_content_length_range: Annotated[
        str | None, Header(alias="x-goog-content-length-range")
    ] = None,
) -> Response:
    """GCS-compatible resumable upload session initiator for local_subprocess mode only."""
    local_storage = _require_local_storage(storage)
    try:
        claims = local_storage.verify_token(token, "upload")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    if (x_goog_resumable or "").strip().lower() != "start":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required header x-goog-resumable: start.",
        )

    max_bytes = int(claims["max_bytes"])
    expected_range = f"1,{max_bytes}"
    if (x_goog_content_length_range or "").strip() != expected_range:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Signed x-goog-content-length-range header mismatch.",
        )

    target = local_storage.resolve_local_path(str(claims["object_path"]))
    part_path = target.with_name(f".{target.name}.part")
    await asyncio.to_thread(lambda: part_path.unlink(missing_ok=True))

    return Response(
        status_code=status.HTTP_200_OK,
        headers={
            "Location": f"{local_storage.base_url}/api/v1/local-storage/upload/{token}",
            "Access-Control-Expose-Headers": _EXPOSE_HEADERS,
        },
    )


@router.put("/local-storage/upload/{token}")
async def upload_local_resumable_chunk(
    token: str,
    request: Request,
    storage: StorageDep,
    content_range: Annotated[str | None, Header(alias="Content-Range")] = None,
) -> Response:
    """GCS-compatible single-shot or chunked resumable PUT receiver for local dev."""
    local_storage = _require_local_storage(storage)
    try:
        claims = local_storage.verify_token(token, "upload")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    max_bytes = int(claims["max_bytes"])
    target = local_storage.resolve_local_path(str(claims["object_path"]))
    part_path = target.with_name(f".{target.name}.part")
    body = await request.body()

    if content_range is None:
        if len(body) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Uploaded payload exceeds signed byte bound.",
            )
        await asyncio.to_thread(_write_single_shot, part_path, target, body)
        return Response(
            status_code=status.HTTP_200_OK,
            headers={
                "ETag": f'"{len(body)}"',
                "Access-Control-Expose-Headers": _EXPOSE_HEADERS,
            },
        )

    cr = content_range.strip()
    if _PROBE_RE.match(cr):
        if target.is_file() and target.stat().st_size == max_bytes:
            return Response(
                status_code=status.HTTP_200_OK,
                headers={"Access-Control-Expose-Headers": _EXPOSE_HEADERS},
            )
        headers = {"Access-Control-Expose-Headers": _EXPOSE_HEADERS}
        if part_path.is_file() and part_path.stat().st_size > 0:
            headers["Range"] = f"bytes=0-{part_path.stat().st_size - 1}"
        return Response(status_code=308, headers=headers)

    match = _RANGE_RE.match(cr)
    if not match:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed Content-Range header.",
        )

    start = int(match.group(1))
    end = int(match.group(2))
    total_str = match.group(3)
    expected_chunk_len = end - start + 1

    if start > end or expected_chunk_len != len(body):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chunk body length does not match Content-Range span.",
        )
    if end + 1 > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Chunk range exceeds signed upload byte limit.",
        )
    if total_str != "*":
        total_bytes = int(total_str)
        if total_bytes > max_bytes or end >= total_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Declared Content-Range total exceeds signed byte limit.",
            )

    await asyncio.to_thread(_write_chunk_to_part, part_path, start, body)

    written_end = end + 1
    is_complete = (total_str != "*" and written_end == int(total_str)) or (
        total_str == "*" and written_end == max_bytes
    )
    if is_complete:
        await asyncio.to_thread(_finalize_part, part_path, target)
        return Response(
            status_code=status.HTTP_200_OK,
            headers={
                "ETag": f'"{written_end}"',
                "Access-Control-Expose-Headers": _EXPOSE_HEADERS,
            },
        )

    return Response(
        status_code=308,
        headers={
            "Range": f"bytes=0-{end}",
            "Access-Control-Expose-Headers": _EXPOSE_HEADERS,
        },
    )


@router.get("/local-storage/objects/{token}")
async def read_local_object(token: str, storage: StorageDep) -> FileResponse:
    """Serve HMAC-signed local media artifacts with Range & Content-Disposition support."""
    local_storage = _require_local_storage(storage)
    try:
        claims = local_storage.verify_token(token, "read")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    target = local_storage.resolve_local_path(str(claims["object_path"]))
    if not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Object not found.")

    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    filename = claims.get("filename")
    return FileResponse(
        path=target,
        media_type=media_type,
        filename=filename if isinstance(filename, str) else None,
        headers={"X-Content-Type-Options": "nosniff"},
    )
