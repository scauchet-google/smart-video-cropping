from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.deps import AuthDep, RepoDep, ensure_utc
from app.db.repository import JobNotFoundError, JobRepository
from app.models.contracts import JobEventPayload, JobStatus

router = APIRouter(tags=["events"])

_HITL_AUDIT_RE = re.compile(r"\bHITL\s+audit\b", re.IGNORECASE)
_HITL_RE = re.compile(r"\bHITL\b", re.IGNORECASE)
_AIR_GAP_RE = re.compile(
    r"\s*(?:over|across(?:\s+the)?)\s+Air\s+Gap\b|\bAir\s+Gap\b", re.IGNORECASE
)
_EDL_VERSION_RE = re.compile(r"\bEDL\s+v(\d+)\b", re.IGNORECASE)
_EDL_WORD_RE = re.compile(r"\bEDL\b")
_CREATED_STATUS_RE = re.compile(r"^Job created with status ([A-Z_]+)\.?$")
_RETRY_STAGE_RE = re.compile(r"^Retrying analysis from [A-Z0-9_]+\.?$")

_CREATED_STATUS_MESSAGES: dict[str, str] = {
    JobStatus.PENDING_UPLOAD.value: "Waiting for upload.",
    JobStatus.QUEUED_ANALYSIS.value: "Analysis queued.",
}


def _sanitize_event_message(message: str) -> str:
    """Replace internal system jargon with plain editor-facing progress text."""
    cleaned = message.strip()
    created_match = _CREATED_STATUS_RE.match(cleaned)
    if created_match:
        return _CREATED_STATUS_MESSAGES.get(created_match.group(1), "Project created.")
    if _RETRY_STAGE_RE.match(cleaned):
        return "Retrying analysis."
    cleaned = _HITL_AUDIT_RE.sub("review", cleaned)
    cleaned = _HITL_RE.sub("review", cleaned)
    cleaned = _AIR_GAP_RE.sub("", cleaned)
    cleaned = _EDL_VERSION_RE.sub(r"version \1", cleaned)
    cleaned = _EDL_WORD_RE.sub("framing plan", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }
)


def _resolve_cursor(header_value: str | None, query_value: int | None) -> int:
    if header_value and header_value.strip().isdigit():
        return int(header_value.strip())
    if query_value is not None and query_value >= 0:
        return query_value
    return 0


@router.get("/jobs/{job_id}/events")
async def stream_job_events(
    job_id: str,
    request: Request,
    principal: AuthDep,
    repo: RepoDep,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    last_event_id_query: Annotated[int | None, Query(alias="last_event_id", ge=0)] = None,
    once: Annotated[bool, Query()] = False,
) -> StreamingResponse:
    """Stream tenant-isolated job telemetry via DB-backed SSE with Last-Event-ID replay."""
    try:
        await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    cursor = _resolve_cursor(last_event_id_header, last_event_id_query)
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    poll_interval: float = float(getattr(request.app.state, "sse_poll_interval", 0.5))
    keepalive_every: int = int(getattr(request.app.state, "sse_keepalive_ticks", 30))

    async def event_generator() -> AsyncIterator[str]:
        nonlocal cursor
        idle_ticks = 0
        while not await request.is_disconnected():
            async with session_factory() as stream_session:
                stream_repo = JobRepository(stream_session)
                events = await stream_repo.list_events_since(job_id, after_seq=cursor, limit=50)

            if events:
                idle_ticks = 0
                for ev in events:
                    cursor = ev.seq
                    ev_type = cast(
                        Literal["job_status", "stage_progress", "job_error"],
                        ev.event_type,
                    )
                    payload = JobEventPayload(
                        seq=ev.seq,
                        job_id=job_id,
                        event_type=ev_type,
                        status=JobStatus(ev.status),
                        stage=ev.stage,
                        progress_pct=ev.progress_pct,
                        message=_sanitize_event_message(ev.message),
                        payload=dict(ev.payload or {}),
                        created_at=ensure_utc(ev.created_at),
                    )
                    data_json = payload.model_dump_json()
                    yield f"id: {ev.seq}\nevent: {ev.event_type}\ndata: {data_json}\n\n"
                    if ev.status in TERMINAL_STATUSES and ev.event_type in (
                        "job_status",
                        "job_error",
                    ):
                        return
                if once:
                    return
            else:
                if once:
                    yield ": keepalive\n\n"
                    return
                idle_ticks += 1
                if idle_ticks >= keepalive_every:
                    idle_ticks = 0
                    yield ": keepalive\n\n"
                await asyncio.sleep(poll_interval)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
