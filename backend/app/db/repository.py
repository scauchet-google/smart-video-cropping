from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EdlVersionRow, JobEventRow, JobRow, RenderRunRow
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    JobStatus,
    SmoothingPreset,
    SourceType,
    TargetAspect,
    WideFallback,
)

ACTIVE_JOB_STATUSES: frozenset[str] = frozenset(
    {
        JobStatus.PENDING_UPLOAD.value,
        JobStatus.QUEUED_ANALYSIS.value,
        JobStatus.ANALYZING.value,
        JobStatus.QUEUED_RENDER.value,
        JobStatus.RENDERING.value,
    }
)

RUNNING_JOB_STATUSES: frozenset[str] = frozenset(
    {
        JobStatus.ANALYZING.value,
        JobStatus.RENDERING.value,
    }
)

ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.PENDING_UPLOAD: frozenset({JobStatus.QUEUED_ANALYSIS, JobStatus.CANCELLED}),
    JobStatus.QUEUED_ANALYSIS: frozenset(
        {JobStatus.ANALYZING, JobStatus.FAILED, JobStatus.CANCELLED}
    ),
    JobStatus.ANALYZING: frozenset(
        {JobStatus.AWAITING_AUDIT, JobStatus.FAILED, JobStatus.CANCELLED}
    ),
    JobStatus.AWAITING_AUDIT: frozenset({JobStatus.QUEUED_RENDER, JobStatus.CANCELLED}),
    JobStatus.QUEUED_RENDER: frozenset(
        {JobStatus.RENDERING, JobStatus.FAILED, JobStatus.CANCELLED}
    ),
    JobStatus.RENDERING: frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}),
    JobStatus.COMPLETED: frozenset({JobStatus.QUEUED_RENDER}),
    JobStatus.FAILED: frozenset({JobStatus.QUEUED_ANALYSIS, JobStatus.QUEUED_RENDER}),
    JobStatus.CANCELLED: frozenset(),
}


class JobNotFoundError(Exception):
    """Raised when a job does not exist or belongs to a different tenant."""


class InvalidStateTransitionError(Exception):
    """Raised when a requested job status transition violates ALLOWED_TRANSITIONS."""


class ConflictError(Exception):
    """Raised on optimistic lock failure or concurrent state conflict (HTTP 409)."""


class JobRepository:
    """Tenant-isolated transactional repository for jobs, EDLs, renders, and SSE events."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_job(
        self,
        *,
        tenant_id: str,
        created_by: str,
        title: str,
        source_type: SourceType,
        source_gcs_uri: str,
        declared_mime: str,
        declared_bytes: int,
        content_preset: ContentPreset,
        smoothing_preset: SmoothingPreset,
        wide_fallback: WideFallback,
        target_aspect: TargetAspect,
        billing_tier: BillingTier,
        demo_id: str | None = None,
        job_id: str | None = None,
    ) -> JobRow:
        now = datetime.now(UTC)
        new_id = job_id or str(uuid.uuid4())
        initial_status = (
            JobStatus.PENDING_UPLOAD
            if source_type == SourceType.UPLOAD
            else JobStatus.QUEUED_ANALYSIS
        )
        row = JobRow(
            id=new_id,
            tenant_id=tenant_id,
            created_by=created_by,
            title=title,
            source_type=source_type.value,
            demo_id=demo_id,
            source_gcs_uri=source_gcs_uri,
            declared_mime=declared_mime,
            declared_bytes=declared_bytes,
            status=initial_status.value,
            content_preset=content_preset.value,
            smoothing_preset=smoothing_preset.value,
            wide_fallback=wide_fallback.value,
            target_aspect=target_aspect.value,
            billing_tier=billing_tier.value,
            progress_pct=0,
            cost_metrics_json={},
            row_version=1,
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        await self._session.flush()
        await self.append_event(
            job_id=new_id,
            event_type="job_status",
            status=initial_status,
            stage="INIT",
            progress_pct=0,
            message=f"Job created with status {initial_status.value}.",
        )
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def get_job(self, job_id: str, tenant_id: str) -> JobRow | None:
        stmt = select(JobRow).where(
            JobRow.id == job_id,
            JobRow.tenant_id == tenant_id,
            JobRow.deleted_at.is_(None),
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def require_job(self, job_id: str, tenant_id: str) -> JobRow:
        row = await self.get_job(job_id, tenant_id)
        if row is None:
            raise JobNotFoundError(f"Job {job_id} not found.")
        return row

    async def count_active_jobs(self, tenant_id: str) -> int:
        stmt = select(func.count(JobRow.id)).where(
            JobRow.tenant_id == tenant_id,
            JobRow.deleted_at.is_(None),
            JobRow.status.in_(ACTIVE_JOB_STATUSES),
        )
        result = await self._session.execute(stmt)
        return int(result.scalar_one())

    async def list_jobs(
        self,
        tenant_id: str,
        *,
        limit: int = 20,
        cursor: str | None = None,
        status: JobStatus | None = None,
        content_preset: ContentPreset | None = None,
        q: str | None = None,
    ) -> tuple[list[JobRow], str | None]:
        clamped_limit = max(1, min(limit, 100))
        stmt = select(JobRow).where(
            JobRow.tenant_id == tenant_id,
            JobRow.deleted_at.is_(None),
        )
        if status is not None:
            stmt = stmt.where(JobRow.status == status.value)
        if content_preset is not None:
            stmt = stmt.where(JobRow.content_preset == content_preset.value)
        if q:
            stmt = stmt.where(JobRow.title.ilike(f"%{q.strip()}%"))
        if cursor:
            try:
                cursor_dt = datetime.fromisoformat(cursor)
                stmt = stmt.where(JobRow.created_at < cursor_dt)
            except ValueError as exc:
                raise ConflictError("Invalid pagination cursor.") from exc

        stmt = stmt.order_by(JobRow.created_at.desc(), JobRow.id.desc()).limit(clamped_limit + 1)
        result = await self._session.execute(stmt)
        rows = list(result.scalars().all())
        next_cursor: str | None = None
        if len(rows) > clamped_limit:
            rows = rows[:clamped_limit]
            next_cursor = rows[-1].created_at.isoformat()
        return rows, next_cursor

    async def transition_status(
        self,
        job_id: str,
        tenant_id: str,
        *,
        new_status: JobStatus,
        stage: str,
        message: str,
        expected_status: JobStatus | None = None,
        progress_pct: int | None = None,
        verified_bytes: int | None = None,
        duration_sec: float | None = None,
        media_manifest_gcs: str | None = None,
        track_registry_gcs: str | None = None,
        active_workflow_exec: str | None = None,
        checkpoint_stage: str | None = None,
        cost_metrics_json: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        event_payload: dict[str, Any] | None = None,
    ) -> JobRow:
        row = await self.require_job(job_id, tenant_id)
        current_status = JobStatus(row.status)
        if expected_status is not None and current_status != expected_status:
            raise InvalidStateTransitionError(
                f"Expected status {expected_status.value}, found {current_status.value}."
            )
        if new_status not in ALLOWED_TRANSITIONS[current_status]:
            raise InvalidStateTransitionError(
                f"Transition {current_status.value} -> {new_status.value} is not allowed."
            )

        now = datetime.now(UTC)
        next_progress = row.progress_pct if progress_pct is None else progress_pct
        values: dict[str, Any] = {
            "status": new_status.value,
            "progress_pct": next_progress,
            "row_version": row.row_version + 1,
            "updated_at": now,
        }
        if verified_bytes is not None:
            values["verified_bytes"] = verified_bytes
        if duration_sec is not None:
            values["duration_sec"] = duration_sec
        if media_manifest_gcs is not None:
            values["media_manifest_gcs"] = media_manifest_gcs
        if track_registry_gcs is not None:
            values["track_registry_gcs"] = track_registry_gcs
        if active_workflow_exec is not None:
            values["active_workflow_exec"] = active_workflow_exec
        if checkpoint_stage is not None:
            values["checkpoint_stage"] = checkpoint_stage
        if cost_metrics_json is not None:
            values["cost_metrics_json"] = cost_metrics_json
        if new_status == JobStatus.FAILED:
            values["error_code"] = error_code or "INTERNAL_ERROR"
            values["error_message"] = error_message or message
        elif new_status in (JobStatus.QUEUED_ANALYSIS, JobStatus.QUEUED_RENDER):
            values["error_code"] = None
            values["error_message"] = None

        stmt = (
            update(JobRow)
            .where(
                JobRow.id == job_id,
                JobRow.tenant_id == tenant_id,
                JobRow.status == current_status.value,
                JobRow.row_version == row.row_version,
            )
            .values(**values)
        )
        res = cast(CursorResult[Any], await self._session.execute(stmt))
        if res.rowcount != 1:
            await self._session.rollback()
            raise ConflictError("Concurrent job modification detected.")

        ev_type: Literal["job_status", "stage_progress", "job_error"] = (
            "job_error" if new_status == JobStatus.FAILED else "job_status"
        )
        await self.append_event(
            job_id=job_id,
            event_type=ev_type,
            status=new_status,
            stage=stage,
            progress_pct=next_progress,
            message=message,
            payload=event_payload or {},
        )
        await self._session.commit()
        updated = await self.require_job(job_id, tenant_id)
        return updated

    async def save_edl_version(
        self,
        job_id: str,
        tenant_id: str,
        *,
        expected_edl_version: int,
        author_type: Literal["SYSTEM", "USER"],
        author_id: str,
        edl_gcs_uri: str,
        edl_summary: dict[str, Any],
        smoothing_preset: SmoothingPreset | None = None,
        wide_fallback: WideFallback | None = None,
        target_aspect: TargetAspect | None = None,
    ) -> EdlVersionRow:
        row = await self.require_job(job_id, tenant_id)
        if row.active_edl_version != expected_edl_version:
            raise ConflictError(
                f"Stale EDL version: expected {expected_edl_version}, "
                f"current is {row.active_edl_version}."
            )
        next_version = expected_edl_version + 1
        now = datetime.now(UTC)
        update_values: dict[str, Any] = {
            "active_edl_version": next_version,
            "row_version": row.row_version + 1,
            "updated_at": now,
        }
        if smoothing_preset is not None:
            update_values["smoothing_preset"] = smoothing_preset.value
        if wide_fallback is not None:
            update_values["wide_fallback"] = wide_fallback.value
        if target_aspect is not None:
            update_values["target_aspect"] = target_aspect.value

        stmt = (
            update(JobRow)
            .where(
                JobRow.id == job_id,
                JobRow.tenant_id == tenant_id,
                JobRow.active_edl_version == expected_edl_version,
                JobRow.row_version == row.row_version,
            )
            .values(**update_values)
        )
        res = cast(CursorResult[Any], await self._session.execute(stmt))
        if res.rowcount != 1:
            await self._session.rollback()
            raise ConflictError("Concurrent EDL update detected.")

        edl_row = EdlVersionRow(
            job_id=job_id,
            version=next_version,
            author_type=author_type,
            author_id=author_id,
            edl_gcs_uri=edl_gcs_uri,
            edl_summary=edl_summary,
            created_at=now,
        )
        self._session.add(edl_row)
        await self._session.commit()
        await self._session.refresh(edl_row)
        return edl_row

    async def get_edl_version(self, job_id: str, version: int) -> EdlVersionRow | None:
        stmt = select(EdlVersionRow).where(
            EdlVersionRow.job_id == job_id,
            EdlVersionRow.version == version,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_or_get_render_run(
        self,
        job_id: str,
        tenant_id: str,
        *,
        edl_version: int,
        idempotency_key: str,
        target_aspect: TargetAspect,
        smoothing_preset: SmoothingPreset,
        task_count: int = 1,
    ) -> tuple[RenderRunRow, bool]:
        """Create a new render_run or return the existing one for Idempotency-Key.

        Returns ``(render_run_row, created)``.
        """
        row = await self.require_job(job_id, tenant_id)
        existing_stmt = select(RenderRunRow).where(
            RenderRunRow.job_id == job_id,
            RenderRunRow.idempotency_key == idempotency_key,
        )
        existing = (await self._session.execute(existing_stmt)).scalar_one_or_none()
        if existing is not None:
            return existing, False

        current_status = JobStatus(row.status)
        if not row.track_registry_gcs:
            raise ConflictError("Cannot render before analysis produces track_registry.")
        if JobStatus.QUEUED_RENDER not in ALLOWED_TRANSITIONS[current_status]:
            raise ConflictError(f"Cannot trigger render from status {current_status.value}.")
        if edl_version < 1 or edl_version > row.active_edl_version:
            raise ConflictError(f"Requested edl_version {edl_version} does not exist.")

        now = datetime.now(UTC)
        run_id = str(uuid.uuid4())
        run_row = RenderRunRow(
            id=run_id,
            job_id=job_id,
            edl_version=edl_version,
            idempotency_key=idempotency_key,
            target_aspect=target_aspect.value,
            smoothing_preset=smoothing_preset.value,
            status=JobStatus.QUEUED_RENDER.value,
            task_count=max(1, task_count),
            codec_summary={},
            created_at=now,
        )
        self._session.add(run_row)
        await self._session.flush()

        stmt = (
            update(JobRow)
            .where(
                JobRow.id == job_id,
                JobRow.tenant_id == tenant_id,
                JobRow.status == current_status.value,
                JobRow.row_version == row.row_version,
            )
            .values(
                status=JobStatus.QUEUED_RENDER.value,
                latest_render_run_id=run_id,
                error_code=None,
                error_message=None,
                progress_pct=0,
                row_version=row.row_version + 1,
                updated_at=now,
            )
        )
        res = cast(CursorResult[Any], await self._session.execute(stmt))
        if res.rowcount != 1:
            await self._session.rollback()
            raise ConflictError("Concurrent render trigger detected.")

        await self.append_event(
            job_id=job_id,
            event_type="job_status",
            status=JobStatus.QUEUED_RENDER,
            stage="RENDER_QUEUE",
            progress_pct=0,
            message=f"Render run {run_id} queued for EDL v{edl_version}.",
            payload={"render_run_id": run_id, "edl_version": edl_version},
        )
        await self._session.commit()
        await self._session.refresh(run_row)
        return run_row, True

    async def complete_render_run(
        self,
        job_id: str,
        tenant_id: str,
        render_run_id: str,
        *,
        output_gcs_uri: str,
        output_bytes: int,
        codec_summary: dict[str, Any],
        duration_ms: int,
    ) -> RenderRunRow:
        row = await self.require_job(job_id, tenant_id)
        run_row = await self.get_render_run(job_id, render_run_id)
        if run_row is None:
            raise JobNotFoundError(f"Render run {render_run_id} not found.")
        now = datetime.now(UTC)
        run_row.status = JobStatus.COMPLETED.value
        run_row.output_gcs_uri = output_gcs_uri
        run_row.output_bytes = output_bytes
        run_row.codec_summary = codec_summary
        run_row.duration_ms = duration_ms
        run_row.completed_at = now

        row.status = JobStatus.COMPLETED.value
        row.latest_render_run_id = render_run_id
        row.last_good_render_id = render_run_id
        row.progress_pct = 100
        row.error_code = None
        row.error_message = None
        row.row_version += 1
        row.updated_at = now

        await self.append_event(
            job_id=job_id,
            event_type="job_status",
            status=JobStatus.COMPLETED,
            stage="STAGE_4_RENDER",
            progress_pct=100,
            message="Render completed successfully.",
            payload={"render_run_id": render_run_id, "output_bytes": output_bytes},
        )
        await self._session.commit()
        await self._session.refresh(run_row)
        return run_row

    async def fail_render_run(
        self,
        job_id: str,
        tenant_id: str,
        render_run_id: str,
        *,
        error_code: str,
        error_message: str,
    ) -> RenderRunRow:
        """Mark render_run FAILED while preserving jobs.last_good_render_id (US-08)."""
        row = await self.require_job(job_id, tenant_id)
        run_row = await self.get_render_run(job_id, render_run_id)
        if run_row is None:
            raise JobNotFoundError(f"Render run {render_run_id} not found.")
        now = datetime.now(UTC)
        run_row.status = JobStatus.FAILED.value
        run_row.error_code = error_code
        run_row.error_message = error_message
        run_row.completed_at = now

        row.status = JobStatus.FAILED.value
        row.error_code = error_code
        row.error_message = error_message
        row.row_version += 1
        row.updated_at = now

        await self.append_event(
            job_id=job_id,
            event_type="job_error",
            status=JobStatus.FAILED,
            stage="STAGE_4_RENDER",
            progress_pct=row.progress_pct,
            message=error_message,
            payload={"render_run_id": render_run_id, "error_code": error_code},
        )
        await self._session.commit()
        await self._session.refresh(run_row)
        return run_row

    async def get_render_run(self, job_id: str, render_run_id: str) -> RenderRunRow | None:
        stmt = select(RenderRunRow).where(
            RenderRunRow.id == render_run_id,
            RenderRunRow.job_id == job_id,
        )
        result = await self._session.execute(stmt)
        return result.scalar_one_or_none()

    async def soft_delete_job(self, job_id: str, tenant_id: str) -> None:
        row = await self.require_job(job_id, tenant_id)
        if row.status in RUNNING_JOB_STATUSES:
            raise ConflictError(f"Cannot delete job while status is {row.status}.")
        now = datetime.now(UTC)
        row.deleted_at = now
        row.row_version += 1
        row.updated_at = now
        await self._session.commit()

    async def append_event(
        self,
        job_id: str,
        *,
        event_type: Literal["job_status", "stage_progress", "job_error"],
        status: JobStatus,
        stage: str,
        progress_pct: int,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> JobEventRow:
        ev = JobEventRow(
            job_id=job_id,
            event_type=event_type,
            status=status.value,
            stage=stage,
            progress_pct=progress_pct,
            message=message,
            payload=payload or {},
            created_at=datetime.now(UTC),
        )
        self._session.add(ev)
        await self._session.flush()
        return ev

    async def list_events_since(
        self,
        job_id: str,
        after_seq: int = 0,
        *,
        limit: int = 50,
    ) -> list[JobEventRow]:
        stmt = (
            select(JobEventRow)
            .where(JobEventRow.job_id == job_id, JobEventRow.seq > after_seq)
            .order_by(JobEventRow.seq.asc())
            .limit(max(1, min(limit, 200)))
        )
        result = await self._session.execute(stmt)
        return list(result.scalars().all())

    async def update_stage_progress(
        self,
        job_id: str,
        tenant_id: str,
        *,
        checkpoint_stage: str,
        progress_pct: int,
        message: str,
        ensure_status: JobStatus | None = None,
        payload: dict[str, Any] | None = None,
    ) -> JobRow:
        """Advance job status if needed and record checkpoint + stage_progress SSE event."""
        row = await self.require_job(job_id, tenant_id)
        current_status = JobStatus(row.status)
        now = datetime.now(UTC)
        if ensure_status is not None and current_status != ensure_status:
            if ensure_status in ALLOWED_TRANSITIONS[current_status]:
                row.status = ensure_status.value
                current_status = ensure_status
            else:
                raise InvalidStateTransitionError(
                    f"Transition {current_status.value} -> {ensure_status.value} is not allowed."
                )

        row.checkpoint_stage = checkpoint_stage
        row.progress_pct = max(0, min(100, progress_pct))
        row.row_version += 1
        row.updated_at = now

        await self.append_event(
            job_id=job_id,
            event_type="stage_progress",
            status=current_status,
            stage=checkpoint_stage,
            progress_pct=row.progress_pct,
            message=message,
            payload=payload or {},
        )
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def update_media_probe(
        self,
        job_id: str,
        tenant_id: str,
        *,
        duration_sec: float,
        media_width: int,
        media_height: int,
        media_manifest_gcs: str,
        shots_count: int = 0,
    ) -> JobRow:
        """Persist Stage 0 probe outputs and emit STAGE0_DONE progress event."""
        row = await self.require_job(job_id, tenant_id)
        now = datetime.now(UTC)
        if JobStatus(row.status) == JobStatus.QUEUED_ANALYSIS:
            row.status = JobStatus.ANALYZING.value
        row.duration_sec = duration_sec
        row.media_manifest_gcs = media_manifest_gcs
        row.checkpoint_stage = "STAGE0_DONE"
        row.progress_pct = 35
        row.row_version += 1
        row.updated_at = now

        await self.append_event(
            job_id=job_id,
            event_type="stage_progress",
            status=JobStatus(row.status),
            stage="STAGE0_DONE",
            progress_pct=35,
            message=(
                f"Probed {media_width}x{media_height} ({duration_sec:.1f}s, {shots_count} shots)."
            ),
            payload={
                "media_duration_sec": duration_sec,
                "media_width": media_width,
                "media_height": media_height,
                "shots": shots_count,
                "media_manifest_gcs_uri": media_manifest_gcs,
            },
        )
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def record_analysis_complete(
        self,
        job_id: str,
        tenant_id: str,
        *,
        track_registry_gcs: str,
        edl_gcs_uri: str,
        edl_summary: dict[str, Any],
        source_model: str,
        cost_metrics: dict[str, Any] | None = None,
    ) -> JobRow:
        """Persist Stage 2 Air Gap outputs (EDL v1 + TrackRegistry) and enter AWAITING_AUDIT."""
        row = await self.require_job(job_id, tenant_id)
        now = datetime.now(UTC)

        existing_v1 = await self.get_edl_version(job_id, 1)
        if existing_v1 is None:
            self._session.add(
                EdlVersionRow(
                    job_id=job_id,
                    version=1,
                    author_type="SYSTEM",
                    author_id=source_model,
                    edl_gcs_uri=edl_gcs_uri,
                    edl_summary=edl_summary,
                    created_at=now,
                )
            )
            await self._session.flush()
        else:
            existing_v1.edl_gcs_uri = edl_gcs_uri
            existing_v1.edl_summary = edl_summary

        row.track_registry_gcs = track_registry_gcs
        row.active_edl_version = max(1, row.active_edl_version)
        row.checkpoint_stage = "AWAITING_AUDIT"
        row.progress_pct = 100
        row.status = JobStatus.AWAITING_AUDIT.value
        row.error_code = None
        row.error_message = None
        if cost_metrics is not None:
            row.cost_metrics_json = cost_metrics
        row.row_version += 1
        row.updated_at = now

        await self.append_event(
            job_id=job_id,
            event_type="job_status",
            status=JobStatus.AWAITING_AUDIT,
            stage="AWAITING_AUDIT",
            progress_pct=100,
            message="Analysis complete. Ready for HITL audit.",
            payload={
                "active_edl_version": row.active_edl_version,
                "track_registry_gcs_uri": track_registry_gcs,
                "edl_gcs_uri": edl_gcs_uri,
            },
        )
        await self._session.commit()
        await self._session.refresh(row)
        return row

    async def mark_render_run_started(
        self,
        job_id: str,
        tenant_id: str,
        render_run_id: str,
        *,
        label: str = "Rendering",
        progress_pct: int = 15,
    ) -> RenderRunRow:
        """Idempotently transition QUEUED_RENDER -> RENDERING across concurrent Map tasks."""
        row = await self.require_job(job_id, tenant_id)
        run_row = await self.get_render_run(job_id, render_run_id)
        if run_row is None:
            raise JobNotFoundError(f"Render run {render_run_id} not found.")
        now = datetime.now(UTC)

        if run_row.status == JobStatus.QUEUED_RENDER.value:
            run_row.status = JobStatus.RENDERING.value
        if row.status == JobStatus.QUEUED_RENDER.value:
            row.status = JobStatus.RENDERING.value
        row.checkpoint_stage = "STAGE_3_4_RENDER"
        row.progress_pct = max(row.progress_pct, min(95, progress_pct))
        row.row_version += 1
        row.updated_at = now

        await self.append_event(
            job_id=job_id,
            event_type="stage_progress",
            status=JobStatus(row.status),
            stage="STAGE_3_4_RENDER",
            progress_pct=row.progress_pct,
            message=f"{label} in progress.",
            payload={"render_run_id": render_run_id, "label": label},
        )
        await self._session.commit()
        await self._session.refresh(run_row)
        return run_row

    async def record_failure(
        self,
        job_id: str,
        tenant_id: str,
        *,
        error_code: str,
        error_message: str,
        render_run_id: str | None = None,
    ) -> JobRow:
        """Mark job (and optional render_run) FAILED while preserving last_good_render_id."""
        if render_run_id:
            existing_run = await self.get_render_run(job_id, render_run_id)
            if existing_run is not None:
                await self.fail_render_run(
                    job_id,
                    tenant_id,
                    render_run_id,
                    error_code=error_code,
                    error_message=error_message,
                )
                return await self.require_job(job_id, tenant_id)

        row = await self.require_job(job_id, tenant_id)
        terminal = {
            JobStatus.COMPLETED.value,
            JobStatus.FAILED.value,
            JobStatus.CANCELLED.value,
        }
        if row.status in terminal:
            return row

        now = datetime.now(UTC)
        row.status = JobStatus.FAILED.value
        row.error_code = error_code or "WORKER_FAILED"
        row.error_message = error_message or "Worker stage failed."
        row.row_version += 1
        row.updated_at = now

        await self.append_event(
            job_id=job_id,
            event_type="job_error",
            status=JobStatus.FAILED,
            stage=row.checkpoint_stage or "WORKER",
            progress_pct=row.progress_pct,
            message=row.error_message,
            payload={"error_code": row.error_code},
        )
        await self._session.commit()
        await self._session.refresh(row)
        return row
