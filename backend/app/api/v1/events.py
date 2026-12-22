from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.deps import AuthDep, RepoDep
from app.db.repository import JobNotFoundError, JobRepository
from app.models.contracts import JobEventPayload, JobStatus

router = APIRouter(tags=["events"])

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
                        message=ev.message,
                        payload=dict(ev.payload or {}),
                        created_at=ev.created_at,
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
