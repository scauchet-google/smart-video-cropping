from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from app.core.config import Settings
from app.db.repository import JobRepository
from app.db.session import create_engine_for_url, create_session_factory
from app.models.contracts import FramingPlan, JobStatus, MediaManifest


def _run_repo_op(settings: Settings, op: Callable[[JobRepository], Awaitable[None]]) -> None:
    """Execute one transactional JobRepository operation against settings.database_url."""

    async def _runner() -> None:
        engine = create_engine_for_url(settings.database_url)
        try:
            factory = create_session_factory(engine)
            async with factory() as session:
                repo = JobRepository(session)
                await op(repo)
        finally:
            await engine.dispose()

    asyncio.run(_runner())


def report_stage0_started(settings: Settings, job_id: str, tenant_id: str) -> None:
    """Transition QUEUED_ANALYSIS -> ANALYZING and emit STAGE0_PROBE 10% SSE event."""

    async def _op(repo: JobRepository) -> None:
        await repo.update_stage_progress(
            job_id,
            tenant_id,
            checkpoint_stage="STAGE0_PROBE",
            progress_pct=10,
            message="Inspecting video geometry and detecting shot boundaries.",
            ensure_status=JobStatus.ANALYZING,
        )

    _run_repo_op(settings, _op)


def report_stage0_complete(
    settings: Settings,
    job_id: str,
    tenant_id: str,
    manifest: MediaManifest,
    manifest_uri: str,
) -> None:
    """Persist Stage 0 media metadata and emit STAGE0_DONE 35% SSE event."""

    async def _op(repo: JobRepository) -> None:
        await repo.update_media_probe(
            job_id,
            tenant_id,
            duration_sec=manifest.media.duration_sec,
            media_width=manifest.media.display_width,
            media_height=manifest.media.display_height,
            media_manifest_gcs=manifest_uri,
            shots_count=len(manifest.shots),
        )

    _run_repo_op(settings, _op)


def report_stage2_started(
    settings: Settings,
    job_id: str,
    tenant_id: str,
    *,
    model_name: str | None = None,
) -> None:
    """Ensure ANALYZING state and emit STAGE2_DIRECTOR 45% SSE event."""
    if model_name is None or model_name == "gemini-helium":
        message = "Running Gemini Helium editorial framing direction."
    else:
        message = f"Running {model_name} editorial framing direction."

    async def _op(repo: JobRepository) -> None:
        await repo.update_stage_progress(
            job_id,
            tenant_id,
            checkpoint_stage="STAGE2_DIRECTOR",
            progress_pct=45,
            message=message,
            ensure_status=JobStatus.ANALYZING,
        )

    _run_repo_op(settings, _op)


def report_stage2_chapter_progress(
    settings: Settings,
    job_id: str,
    tenant_id: str,
    *,
    completed_chapters: int,
    total_chapters: int,
    completed_shots: int,
    total_shots: int,
    resumed: bool = False,
) -> None:
    """Emit incremental Stage 2 chapter progress mapped cleanly into [45, 85]."""
    safe_total_chapters = max(1, total_chapters)
    safe_completed_chapters = max(0, min(completed_chapters, safe_total_chapters))
    ratio = safe_completed_chapters / safe_total_chapters
    progress_pct = max(45, min(85, 45 + int(round(40 * ratio))))
    message = (
        f"Directed chapter {safe_completed_chapters}/{safe_total_chapters} "
        f"({completed_shots}/{total_shots} shots)."
    )

    async def _op(repo: JobRepository) -> None:
        await repo.update_stage_progress(
            job_id,
            tenant_id,
            checkpoint_stage="STAGE2_DIRECTOR",
            progress_pct=progress_pct,
            message=message,
            ensure_status=JobStatus.ANALYZING,
            payload={
                "completed_chapters": safe_completed_chapters,
                "total_chapters": safe_total_chapters,
                "completed_shots": completed_shots,
                "total_shots": total_shots,
                "resumed_from_checkpoint": resumed,
            },
        )

    _run_repo_op(settings, _op)


def report_stage2_complete(
    settings: Settings,
    job_id: str,
    tenant_id: str,
    registry_uri: str,
    solved_plan: FramingPlan,
    edl_uri: str,
    cost_metrics: dict[str, Any] | None = None,
) -> None:
    """Persist EdlVersionRow v1, TrackRegistry URI, and transition to AWAITING_AUDIT."""
    mode_counts: dict[str, int] = {}
    flagged = 0
    for seg in solved_plan.segments:
        key = seg.framing_mode.value
        mode_counts[key] = mode_counts.get(key, 0) + 1
        if seg.needs_review:
            flagged += 1
    edl_summary: dict[str, Any] = {
        "segment_count": len(solved_plan.segments),
        "flagged_count": flagged,
        "modes": mode_counts,
        "content_preset": solved_plan.content_preset.value,
        "smoothing_preset": solved_plan.smoothing_preset.value,
    }

    async def _op(repo: JobRepository) -> None:
        await repo.record_analysis_complete(
            job_id,
            tenant_id,
            track_registry_gcs=registry_uri,
            edl_gcs_uri=edl_uri,
            edl_summary=edl_summary,
            source_model=solved_plan.source_model,
            cost_metrics=cost_metrics,
        )

    _run_repo_op(settings, _op)


def report_render_started(
    settings: Settings,
    job_id: str,
    tenant_id: str,
    render_run_id: str,
    label: str = "Rendering",
) -> None:
    """Idempotently mark job and render_run RENDERING and emit 15% SSE event."""

    async def _op(repo: JobRepository) -> None:
        await repo.mark_render_run_started(
            job_id,
            tenant_id,
            render_run_id,
            label=label,
            progress_pct=15,
        )

    _run_repo_op(settings, _op)


def report_render_complete(
    settings: Settings,
    job_id: str,
    tenant_id: str,
    render_run_id: str,
    output_uri: str,
    *,
    output_bytes: int = 0,
    codec_summary: dict[str, Any] | None = None,
    duration_ms: int = 0,
) -> None:
    """Mark render_run COMPLETED, update last_good_render_id, and emit 100% job_status SSE."""

    async def _op(repo: JobRepository) -> None:
        await repo.complete_render_run(
            job_id,
            tenant_id,
            render_run_id,
            output_gcs_uri=output_uri,
            output_bytes=output_bytes,
            codec_summary=codec_summary or {},
            duration_ms=duration_ms,
        )

    _run_repo_op(settings, _op)


def report_failure(
    settings: Settings,
    job_id: str,
    tenant_id: str,
    error_code: str,
    error_message: str,
    render_run_id: str | None = None,
) -> None:
    """Mark job (and optional render_run) FAILED while preserving last_good_render_id."""

    async def _op(repo: JobRepository) -> None:
        await repo.record_failure(
            job_id,
            tenant_id,
            error_code=error_code,
            error_message=error_message[:2000],
            render_run_id=render_run_id,
        )

    _run_repo_op(settings, _op)
