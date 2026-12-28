from __future__ import annotations

import asyncio
import contextlib
import io
import math
import re
import uuid
import zipfile
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from PIL import Image, ImageStat

from app.api.v1.deps import (
    AuthDep,
    OrchestratorDep,
    RepoDep,
    SessionDep,
    SettingsDep,
    StorageDep,
    ensure_utc,
    ensure_utc_optional,
    gcs_uri_to_object_path,
)
from app.core.config import Settings
from app.db.models import JobRow, RenderRunRow
from app.db.repository import (
    ConflictError,
    InvalidStateTransitionError,
    JobNotFoundError,
)
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    CostMetrics,
    CreateJobRequest,
    CreateJobResponse,
    DownloadResponse,
    JobDetail,
    JobErrorDetail,
    JobListResponse,
    JobStatus,
    JobSummary,
    RenderRunSummary,
    RenderTriggerRequest,
    RenderTriggerResponse,
    SmoothingPreset,
    SourceType,
    TargetAspect,
    UploadCompleteRequest,
    WideFallback,
)
from app.services.demo_catalog import extract_poster_from_video_path, resolve_demo, sample_mime_type
from app.services.gcs_signer import MediaStorageService
from app.services.local_runtime import LocalDiskStorageService

router = APIRouter(tags=["jobs"])

_MIME_TO_EXT: dict[str, str] = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
}

_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _safe_download_filename(title: str, target_aspect: str, edl_version: int) -> str:
    stem = _FILENAME_SAFE_RE.sub("_", title.strip()).strip("_") or "reframed"
    stem = stem[:80]
    aspect_slug = target_aspect.replace(":", "x")
    return f"{stem}_{aspect_slug}_v{edl_version}.mp4"


def _to_render_run_summary(row: RenderRunRow | None) -> RenderRunSummary | None:
    if row is None:
        return None
    render_status = cast(
        Literal["QUEUED_RENDER", "RENDERING", "COMPLETED", "FAILED", "CANCELLED"],
        row.status,
    )
    return RenderRunSummary(
        id=row.id,
        edl_version=row.edl_version,
        target_aspect=TargetAspect(row.target_aspect),
        smoothing_preset=SmoothingPreset(row.smoothing_preset),
        status=render_status,
        task_count=row.task_count,
        output_bytes=row.output_bytes,
        codec_summary=dict(row.codec_summary or {}),
        duration_ms=row.duration_ms,
        error_code=row.error_code,
        error_message=row.error_message,
        created_at=ensure_utc(row.created_at),
        completed_at=ensure_utc_optional(row.completed_at),
    )


def _to_job_summary(row: JobRow) -> JobSummary:
    return JobSummary(
        job_id=row.id,
        title=row.title,
        status=JobStatus(row.status),
        content_preset=ContentPreset(row.content_preset),
        smoothing_preset=SmoothingPreset(row.smoothing_preset),
        wide_fallback=WideFallback(row.wide_fallback),
        target_aspect=TargetAspect(row.target_aspect),
        billing_tier=BillingTier(row.billing_tier),
        duration_sec=row.duration_sec,
        active_edl_version=row.active_edl_version,
        progress_pct=row.progress_pct,
        thumbnail_url=f"/api/v1/jobs/{row.id}/thumbnail" if row.media_manifest_gcs else None,
        created_at=ensure_utc(row.created_at),
        updated_at=ensure_utc(row.updated_at),
    )


def _to_job_detail(
    row: JobRow,
    latest_run: RenderRunRow | None,
    last_good_run: RenderRunRow | None,
) -> JobDetail:
    cost_metrics = CostMetrics.model_validate(row.cost_metrics_json or {})
    error_detail: JobErrorDetail | None = None
    if row.error_code or row.error_message:
        error_detail = JobErrorDetail(
            code=row.error_code or "INTERNAL_ERROR",
            message=row.error_message or "Job failed.",
            stage=row.checkpoint_stage,
        )
    return JobDetail(
        job_id=row.id,
        title=row.title,
        status=JobStatus(row.status),
        content_preset=ContentPreset(row.content_preset),
        smoothing_preset=SmoothingPreset(row.smoothing_preset),
        wide_fallback=WideFallback(row.wide_fallback),
        target_aspect=TargetAspect(row.target_aspect),
        billing_tier=BillingTier(row.billing_tier),
        progress_pct=row.progress_pct,
        checkpoint_stage=row.checkpoint_stage,
        active_edl_version=row.active_edl_version,
        thumbnail_url=f"/api/v1/jobs/{row.id}/thumbnail" if row.media_manifest_gcs else None,
        latest_render_run=_to_render_run_summary(latest_run),
        last_good_render_run=_to_render_run_summary(last_good_run),
        cost_metrics=cost_metrics,
        error=error_detail,
        created_at=ensure_utc(row.created_at),
        updated_at=ensure_utc(row.updated_at),
    )


def _compute_map_task_count(duration_sec: float | None, settings: Settings) -> int:
    if duration_sec is None or duration_sec <= float(settings.map_reduce_threshold_sec):
        return 1
    chunks = math.ceil(duration_sec / max(1.0, float(settings.map_chunk_target_sec)))
    return max(2, min(settings.max_map_tasks, chunks))


@router.post("/jobs", response_model=CreateJobResponse, status_code=status.HTTP_201_CREATED)
async def create_job(
    payload: CreateJobRequest,
    response: Response,
    principal: AuthDep,
    settings: SettingsDep,
    repo: RepoDep,
    session: SessionDep,
    storage: StorageDep,
    orchestrator: OrchestratorDep,
) -> CreateJobResponse:
    """Create an upload job (201 + V4 signed PUT) or allowlisted demo job (202)."""
    active_count = await repo.count_active_jobs(principal.tenant_id)
    if active_count >= settings.max_active_jobs_per_tenant:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Active job concurrency limit reached for tenant.",
        )

    if payload.source_type == SourceType.UPLOAD:
        if payload.content_type is None or payload.size_bytes is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="UPLOAD jobs require content_type and size_bytes.",
            )
        if payload.size_bytes > settings.max_upload_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Declared upload size exceeds maximum allowed limit.",
            )
        job_id = str(uuid.uuid4())
        ext = _MIME_TO_EXT.get(payload.content_type, ".mp4")
        object_path = f"raw/{principal.tenant_id}/{job_id}/source{ext}"
        source_gcs_uri = f"gs://{settings.raw_bucket}/{object_path}"

        signed = await asyncio.to_thread(
            storage.sign_resumable_upload,
            object_path,
            payload.content_type,
            payload.size_bytes,
        )
        row = await repo.create_job(
            job_id=job_id,
            tenant_id=principal.tenant_id,
            created_by=principal.subject,
            title=payload.title,
            source_type=SourceType.UPLOAD,
            source_gcs_uri=source_gcs_uri,
            declared_mime=payload.content_type,
            declared_bytes=payload.size_bytes,
            content_preset=payload.content_preset,
            smoothing_preset=payload.smoothing_preset,
            wide_fallback=payload.wide_fallback,
            target_aspect=payload.target_aspect,
            billing_tier=payload.billing_tier,
        )
        response.status_code = status.HTTP_201_CREATED
        return CreateJobResponse(
            job_id=row.id,
            status=JobStatus.PENDING_UPLOAD,
            upload_url=signed.upload_url,
            upload_headers=signed.upload_headers,
            expires_at=ensure_utc(signed.expires_at),
        )

    # DEMO job: resolve strictly via server-allowlisted sample/ catalog.
    if payload.demo_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="DEMO jobs require demo_id.",
        )
    resolved = await asyncio.to_thread(resolve_demo, payload.demo_id, storage)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Demo clip not found.")
    demo_item, demo_object_path = resolved
    source_gcs_uri = f"gs://{settings.raw_bucket}/{demo_object_path}"

    row = await repo.create_job(
        tenant_id=principal.tenant_id,
        created_by=principal.subject,
        title=payload.title,
        source_type=SourceType.DEMO,
        demo_id=demo_item.demo_id,
        source_gcs_uri=source_gcs_uri,
        declared_mime=sample_mime_type(demo_object_path),
        declared_bytes=1,
        content_preset=payload.content_preset,
        smoothing_preset=payload.smoothing_preset,
        wide_fallback=payload.wide_fallback,
        target_aspect=payload.target_aspect,
        billing_tier=payload.billing_tier,
    )
    exec_id = await orchestrator.start_analysis(
        job_id=row.id,
        tenant_id=principal.tenant_id,
        source_gcs_uri=source_gcs_uri,
        preset=payload.content_preset,
        smoothing=payload.smoothing_preset,
        target_aspect=payload.target_aspect,
        billing_tier=payload.billing_tier,
    )
    row.active_workflow_exec = exec_id
    row.duration_sec = demo_item.duration_sec
    await session.commit()

    response.status_code = status.HTTP_202_ACCEPTED
    return CreateJobResponse(job_id=row.id, status=JobStatus.QUEUED_ANALYSIS)


@router.post("/jobs/{job_id}/upload-complete", status_code=status.HTTP_202_ACCEPTED)
async def upload_complete(
    job_id: str,
    principal: AuthDep,
    repo: RepoDep,
    storage: StorageDep,
    orchestrator: OrchestratorDep,
    _payload: UploadCompleteRequest | None = None,
) -> dict[str, str]:
    """Verify uploaded GCS object size & magic bytes and launch analysis-workflow."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    if job.status != JobStatus.PENDING_UPLOAD.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job cannot complete upload from status {job.status}.",
        )

    object_path = gcs_uri_to_object_path(job.source_gcs_uri)
    try:
        await asyncio.to_thread(
            storage.verify_uploaded_object,
            object_path,
            job.declared_bytes,
            job.declared_mime,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    exec_id = await orchestrator.start_analysis(
        job_id=job.id,
        tenant_id=principal.tenant_id,
        source_gcs_uri=job.source_gcs_uri,
        preset=ContentPreset(job.content_preset),
        smoothing=SmoothingPreset(job.smoothing_preset),
        target_aspect=TargetAspect(job.target_aspect),
        billing_tier=BillingTier(job.billing_tier),
    )
    try:
        updated = await repo.transition_status(
            job.id,
            principal.tenant_id,
            expected_status=JobStatus.PENDING_UPLOAD,
            new_status=JobStatus.QUEUED_ANALYSIS,
            verified_bytes=job.declared_bytes,
            active_workflow_exec=exec_id,
            stage="UPLOAD_VERIFIED",
            progress_pct=5,
            message="Upload verified; analysis queued.",
        )
    except (InvalidStateTransitionError, ConflictError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return {"job_id": updated.id, "status": updated.status}


@router.get("/jobs", response_model=JobListResponse)
async def list_jobs(
    principal: AuthDep,
    repo: RepoDep,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    job_status: Annotated[JobStatus | None, Query(alias="status")] = None,
    content_preset: Annotated[ContentPreset | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> JobListResponse:
    """List tenant-scoped jobs with cursor pagination and filters."""
    try:
        rows, next_cursor = await repo.list_jobs(
            principal.tenant_id,
            limit=limit,
            cursor=cursor,
            status=job_status,
            content_preset=content_preset,
            q=q,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return JobListResponse(items=[_to_job_summary(r) for r in rows], next_cursor=next_cursor)


def _extract_cover_from_midpoints_zip(zip_bytes: bytes) -> bytes | None:
    """Select the first non-black JPEG from midpoints.zip (fallback to brightest)."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            jpg_names = sorted(
                name
                for name in zf.namelist()
                if name.lower().endswith(".jpg") and not name.startswith("__MACOSX/")
            )
            best_bytes: bytes | None = None
            best_luma = -1.0
            for name in jpg_names:
                raw = zf.read(name)
                if not raw:
                    continue
                try:
                    with Image.open(io.BytesIO(raw)) as img:
                        luma = float(ImageStat.Stat(img.convert("L")).mean[0])
                except Exception:
                    if best_bytes is None:
                        best_bytes = raw
                    continue
                if luma >= 24.0:
                    return raw
                if luma > best_luma:
                    best_luma = luma
                    best_bytes = raw
            return best_bytes
    except zipfile.BadZipFile:
        return None


def _load_or_extract_thumbnail(
    storage: MediaStorageService,
    job_id: str,
    source_gcs_uri: str | None = None,
) -> bytes | None:
    thumb_path = f"artifacts/{job_id}/thumbnail.jpg"
    existing = storage.read_bytes(thumb_path)
    if existing:
        return existing

    extracted: bytes | None = None
    midpoints_raw = storage.read_bytes(f"artifacts/{job_id}/midpoints.zip")
    if midpoints_raw:
        extracted = _extract_cover_from_midpoints_zip(midpoints_raw)
    elif source_gcs_uri and isinstance(storage, LocalDiskStorageService):
        with contextlib.suppress(Exception):
            local_video = storage.resolve_local_path(gcs_uri_to_object_path(source_gcs_uri))
            if local_video.is_file():
                extracted = extract_poster_from_video_path(local_video)

    if extracted:
        with contextlib.suppress(Exception):
            storage.write_bytes(thumb_path, extracted, content_type="image/jpeg")
    return extracted


@router.get("/jobs/{job_id}/thumbnail")
async def get_job_thumbnail(
    job_id: str,
    principal: AuthDep,
    repo: RepoDep,
    storage: StorageDep,
) -> Response:
    """Serve a tenant-scoped JPEG cover thumbnail (with lazy backfill)."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    jpg_bytes = await asyncio.to_thread(
        _load_or_extract_thumbnail, storage, job.id, job.source_gcs_uri
    )
    if not jpg_bytes:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job thumbnail not available.",
        )
    return Response(
        content=jpg_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/jobs/{job_id}", response_model=JobDetail)
async def get_job(
    job_id: str,
    principal: AuthDep,
    repo: RepoDep,
) -> JobDetail:
    """Fetch tenant-scoped job detail including latest and last-good render runs."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    latest_run = (
        await repo.get_render_run(job.id, job.latest_render_run_id)
        if job.latest_render_run_id
        else None
    )
    last_good_run = (
        latest_run
        if (job.last_good_render_id and job.last_good_render_id == job.latest_render_run_id)
        else (
            await repo.get_render_run(job.id, job.last_good_render_id)
            if job.last_good_render_id
            else None
        )
    )
    return _to_job_detail(job, latest_run, last_good_run)


@router.post(
    "/jobs/{job_id}/render",
    response_model=RenderTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_render(
    job_id: str,
    payload: RenderTriggerRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
    principal: AuthDep,
    settings: SettingsDep,
    repo: RepoDep,
    session: SessionDep,
    orchestrator: OrchestratorDep,
) -> RenderTriggerResponse:
    """Trigger render-workflow across the Air Gap (NEVER invokes start_analysis)."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    task_count = _compute_map_task_count(job.duration_sec, settings)
    try:
        run_row, created = await repo.create_or_get_render_run(
            job.id,
            principal.tenant_id,
            edl_version=payload.edl_version,
            idempotency_key=idempotency_key.strip(),
            target_aspect=payload.target_aspect,
            smoothing_preset=payload.smoothing_preset,
            task_count=task_count,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if created:
        output_gcs_uri = f"gs://{settings.outputs_bucket}/outputs/{principal.tenant_id}/{job.id}/{run_row.id}/final.mp4"
        exec_id = await orchestrator.start_render(
            job_id=job.id,
            tenant_id=principal.tenant_id,
            render_run_id=run_row.id,
            edl_version=payload.edl_version,
            duration_sec=job.duration_sec,
            source_gcs_uri=job.source_gcs_uri,
            output_gcs_uri=output_gcs_uri,
        )
        run_row.workflow_exec = exec_id
        refreshed_job = await repo.require_job(job.id, principal.tenant_id)
        refreshed_job.active_workflow_exec = exec_id
        await session.commit()

    return RenderTriggerResponse(render_run_id=run_row.id, status=JobStatus(run_row.status))


@router.get("/jobs/{job_id}/download", response_model=DownloadResponse)
async def download_render(
    job_id: str,
    principal: AuthDep,
    settings: SettingsDep,
    repo: RepoDep,
    storage: StorageDep,
    render_run_id: Annotated[str | None, Query()] = None,
) -> DownloadResponse:
    """Mint fresh short-lived V4 signed playback & attachment download URLs."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    target_run_id = render_run_id or job.last_good_render_id or job.latest_render_run_id
    if not target_run_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No completed render available for this job.",
        )

    run_row = await repo.get_render_run(job.id, target_run_id)
    if run_row is None or run_row.status != JobStatus.COMPLETED.value or not run_row.output_gcs_uri:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Completed render artifact not found.",
        )

    object_path = gcs_uri_to_object_path(run_row.output_gcs_uri)
    filename = _safe_download_filename(job.title, run_row.target_aspect, run_row.edl_version)
    ttl_sec = settings.signed_url_ttl_minutes * 60

    playback_link = await asyncio.to_thread(
        storage.sign_read_url,
        object_path,
        ttl_seconds=ttl_sec,
        download_filename=None,
    )
    download_link = await asyncio.to_thread(
        storage.sign_read_url,
        object_path,
        ttl_seconds=ttl_sec,
        download_filename=filename,
    )
    return DownloadResponse(
        playback_url=playback_link.url,
        download_url=download_link.url,
        filename=filename,
        bytes=run_row.output_bytes or 0,
        codec_summary=dict(run_row.codec_summary or {}),
        expires_at=ensure_utc(download_link.expires_at),
    )


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_job(
    job_id: str,
    principal: AuthDep,
    settings: SettingsDep,
    repo: RepoDep,
    session: SessionDep,
    orchestrator: OrchestratorDep,
) -> dict[str, str]:
    """Retry a FAILED job from its last completed checkpoint."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    if job.status != JobStatus.FAILED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Retry is allowed only for FAILED jobs (current: {job.status}).",
        )

    if job.track_registry_gcs and job.active_edl_version >= 1:
        task_count = _compute_map_task_count(job.duration_sec, settings)
        run_row, _ = await repo.create_or_get_render_run(
            job.id,
            principal.tenant_id,
            edl_version=job.active_edl_version,
            idempotency_key=f"retry-{uuid.uuid4().hex}",
            target_aspect=TargetAspect(job.target_aspect),
            smoothing_preset=SmoothingPreset(job.smoothing_preset),
            task_count=task_count,
        )
        output_gcs_uri = f"gs://{settings.outputs_bucket}/outputs/{principal.tenant_id}/{job.id}/{run_row.id}/final.mp4"
        exec_id = await orchestrator.start_render(
            job_id=job.id,
            tenant_id=principal.tenant_id,
            render_run_id=run_row.id,
            edl_version=job.active_edl_version,
            duration_sec=job.duration_sec,
            source_gcs_uri=job.source_gcs_uri,
            output_gcs_uri=output_gcs_uri,
        )
        run_row.workflow_exec = exec_id
        refreshed = await repo.require_job(job.id, principal.tenant_id)
        refreshed.active_workflow_exec = exec_id
        await session.commit()
        return {
            "job_id": job.id,
            "status": JobStatus.QUEUED_RENDER.value,
            "resumed_from_stage": "STAGE_3_4_RENDER",
        }

    resumed_stage = "STAGE_2_DIRECTOR" if job.media_manifest_gcs else "STAGE_0_PROBE"
    exec_id = await orchestrator.start_analysis(
        job_id=job.id,
        tenant_id=principal.tenant_id,
        source_gcs_uri=job.source_gcs_uri,
        preset=ContentPreset(job.content_preset),
        smoothing=SmoothingPreset(job.smoothing_preset),
        target_aspect=TargetAspect(job.target_aspect),
        billing_tier=BillingTier(job.billing_tier),
    )
    updated = await repo.transition_status(
        job.id,
        principal.tenant_id,
        expected_status=JobStatus.FAILED,
        new_status=JobStatus.QUEUED_ANALYSIS,
        active_workflow_exec=exec_id,
        stage=resumed_stage,
        progress_pct=0,
        message="Retrying analysis.",
    )
    return {
        "job_id": updated.id,
        "status": updated.status,
        "resumed_from_stage": resumed_stage,
    }


@router.post("/jobs/{job_id}/cancel", status_code=status.HTTP_200_OK)
async def cancel_job(
    job_id: str,
    principal: AuthDep,
    repo: RepoDep,
    orchestrator: OrchestratorDep,
) -> dict[str, str]:
    """Cancel an active job or pending upload and stop any running workflow execution."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    try:
        updated = await repo.transition_status(
            job.id,
            principal.tenant_id,
            new_status=JobStatus.CANCELLED,
            stage="CANCELLED",
            message="Job cancelled by user.",
        )
    except (InvalidStateTransitionError, ConflictError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if job.active_workflow_exec:
        await orchestrator.cancel_execution(job.active_workflow_exec)

    return {"job_id": updated.id, "status": updated.status}


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(
    job_id: str,
    principal: AuthDep,
    repo: RepoDep,
) -> Response:
    """Soft-delete a non-running job."""
    try:
        await repo.soft_delete_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return Response(status_code=status.HTTP_204_NO_CONTENT)
