from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repository import (
    ConflictError,
    InvalidStateTransitionError,
    JobNotFoundError,
    JobRepository,
)
from app.db.session import create_engine_for_url, create_session_factory, init_db
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    JobStatus,
    SmoothingPreset,
    SourceType,
    TargetAspect,
    WideFallback,
)


@pytest_asyncio.fixture
async def db_session(tmp_path: Path) -> AsyncIterator[AsyncSession]:
    db_file = tmp_path / "test_repo.db"
    engine = create_engine_for_url(f"sqlite+aiosqlite:///{db_file}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with factory() as session:
        yield session
    await engine.dispose()


async def _seed_upload_job(
    repo: JobRepository, *, tenant_id: str = "tenant-a", title: str = "Clip A"
) -> str:
    row = await repo.create_job(
        tenant_id=tenant_id,
        created_by="user@example.com",
        title=title,
        source_type=SourceType.UPLOAD,
        source_gcs_uri=f"gs://fsa-smart-crop/raw/{tenant_id}/job/source.mp4",
        declared_mime="video/mp4",
        declared_bytes=1024,
        content_preset=ContentPreset.AUTO_DIRECTOR,
        smoothing_preset=SmoothingPreset.CINEMATIC,
        wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        billing_tier=BillingTier.INTERACTIVE,
    )
    return row.id


@pytest.mark.unit
async def test_repository_tenant_isolation_and_pagination(db_session: AsyncSession) -> None:
    repo = JobRepository(db_session)
    job_a = await _seed_upload_job(repo, tenant_id="tenant-a", title="Alpha Clip")
    job_b = await _seed_upload_job(repo, tenant_id="tenant-b", title="Beta Clip")

    assert await repo.get_job(job_a, "tenant-a") is not None
    assert await repo.get_job(job_a, "tenant-b") is None
    with pytest.raises(JobNotFoundError):
        await repo.require_job(job_b, "tenant-a")

    items_a, cursor = await repo.list_jobs("tenant-a", limit=10)
    assert [r.id for r in items_a] == [job_a]
    assert cursor is None
    assert await repo.count_active_jobs("tenant-a") == 1


@pytest.mark.unit
async def test_repository_state_machine_and_sse_event_replay(db_session: AsyncSession) -> None:
    repo = JobRepository(db_session)
    job_id = await _seed_upload_job(repo)

    # Illegal transition PENDING_UPLOAD -> COMPLETED must fail
    with pytest.raises(InvalidStateTransitionError):
        await repo.transition_status(
            job_id,
            "tenant-a",
            new_status=JobStatus.COMPLETED,
            stage="TEST",
            message="illegal",
        )

    await repo.transition_status(
        job_id,
        "tenant-a",
        expected_status=JobStatus.PENDING_UPLOAD,
        new_status=JobStatus.QUEUED_ANALYSIS,
        stage="UPLOAD",
        message="Upload verified.",
        verified_bytes=1024,
    )
    await repo.transition_status(
        job_id,
        "tenant-a",
        expected_status=JobStatus.QUEUED_ANALYSIS,
        new_status=JobStatus.ANALYZING,
        stage="STAGE_0",
        message="Probing source.",
        progress_pct=10,
    )
    await repo.transition_status(
        job_id,
        "tenant-a",
        expected_status=JobStatus.ANALYZING,
        new_status=JobStatus.AWAITING_AUDIT,
        stage="STAGE_2",
        message="Ready for review.",
        progress_pct=100,
        track_registry_gcs=f"gs://fsa-smart-crop/artifacts/{job_id}/track_registry.json",
    )

    all_events = await repo.list_events_since(job_id, after_seq=0)
    assert len(all_events) == 4
    seqs = [e.seq for e in all_events]
    assert seqs == sorted(seqs) and len(set(seqs)) == 4

    replayed = await repo.list_events_since(job_id, after_seq=seqs[1])
    assert [e.seq for e in replayed] == seqs[2:]
    assert replayed[-1].status == JobStatus.AWAITING_AUDIT.value


@pytest.mark.unit
async def test_repository_edl_optimistic_locking_and_air_gap_render_idempotency(
    db_session: AsyncSession,
) -> None:
    repo = JobRepository(db_session)
    job_id = await _seed_upload_job(repo)
    await repo.transition_status(
        job_id,
        "tenant-a",
        new_status=JobStatus.QUEUED_ANALYSIS,
        stage="UPLOAD",
        message="queued",
    )
    await repo.transition_status(
        job_id,
        "tenant-a",
        new_status=JobStatus.ANALYZING,
        stage="STAGE_0",
        message="analyzing",
    )
    await repo.transition_status(
        job_id,
        "tenant-a",
        new_status=JobStatus.AWAITING_AUDIT,
        stage="STAGE_2",
        message="audit",
        track_registry_gcs=f"gs://fsa-smart-crop/artifacts/{job_id}/track_registry.json",
    )

    v1 = await repo.save_edl_version(
        job_id,
        "tenant-a",
        expected_edl_version=0,
        author_type="SYSTEM",
        author_id="gemini-4-hydrogen",
        edl_gcs_uri=f"gs://fsa-smart-crop/artifacts/{job_id}/edl_v1.json",
        edl_summary={"segments": 3},
    )
    assert v1.version == 1

    # Stale If-Match (expected 0 instead of 1) raises ConflictError
    with pytest.raises(ConflictError):
        await repo.save_edl_version(
            job_id,
            "tenant-a",
            expected_edl_version=0,
            author_type="USER",
            author_id="editor@example.com",
            edl_gcs_uri=f"gs://fsa-smart-crop/artifacts/{job_id}/edl_v2.json",
            edl_summary={"segments": 3},
        )

    v2 = await repo.save_edl_version(
        job_id,
        "tenant-a",
        expected_edl_version=1,
        author_type="USER",
        author_id="editor@example.com",
        edl_gcs_uri=f"gs://fsa-smart-crop/artifacts/{job_id}/edl_v2.json",
        edl_summary={"segments": 4},
        smoothing_preset=SmoothingPreset.LOCKED,
    )
    assert v2.version == 2

    # Idempotency-Key deduplication on render_runs
    run1, created1 = await repo.create_or_get_render_run(
        job_id,
        "tenant-a",
        edl_version=2,
        idempotency_key="idem-1",
        target_aspect=TargetAspect.PORTRAIT_9_16,
        smoothing_preset=SmoothingPreset.LOCKED,
    )
    assert created1 is True
    run1_dup, created_dup = await repo.create_or_get_render_run(
        job_id,
        "tenant-a",
        edl_version=2,
        idempotency_key="idem-1",
        target_aspect=TargetAspect.PORTRAIT_9_16,
        smoothing_preset=SmoothingPreset.LOCKED,
    )
    assert created_dup is False
    assert run1_dup.id == run1.id

    # Concurrent distinct key while QUEUED_RENDER raises ConflictError
    with pytest.raises(ConflictError):
        await repo.create_or_get_render_run(
            job_id,
            "tenant-a",
            edl_version=2,
            idempotency_key="idem-concurrent",
            target_aspect=TargetAspect.PORTRAIT_9_16,
            smoothing_preset=SmoothingPreset.LOCKED,
        )

    await repo.complete_render_run(
        job_id,
        "tenant-a",
        run1.id,
        output_gcs_uri=f"gs://fsa-smart-crop/outputs/tenant-a/{job_id}/{run1.id}/final.mp4",
        output_bytes=5_000_000,
        codec_summary={"video": "h264"},
        duration_ms=12000,
    )
    job_after_ok = await repo.require_job(job_id, "tenant-a")
    assert job_after_ok.last_good_render_id == run1.id
    assert job_after_ok.status == JobStatus.COMPLETED.value

    # Air Gap re-render from COMPLETED; if second render fails, last_good_render_id stays intact!
    run2, created2 = await repo.create_or_get_render_run(
        job_id,
        "tenant-a",
        edl_version=2,
        idempotency_key="idem-2",
        target_aspect=TargetAspect.PORTRAIT_9_16,
        smoothing_preset=SmoothingPreset.RESPONSIVE,
    )
    assert created2 is True
    await repo.fail_render_run(
        job_id,
        "tenant-a",
        run2.id,
        error_code="RENDER_TIMEOUT",
        error_message="Simulated preemption",
    )
    job_after_fail = await repo.require_job(job_id, "tenant-a")
    assert job_after_fail.status == JobStatus.FAILED.value
    assert job_after_fail.last_good_render_id == run1.id


@pytest.mark.unit
async def test_repository_soft_delete_guard(db_session: AsyncSession) -> None:
    repo = JobRepository(db_session)
    job_id = await _seed_upload_job(repo)
    await repo.transition_status(
        job_id,
        "tenant-a",
        new_status=JobStatus.QUEUED_ANALYSIS,
        stage="UPLOAD",
        message="queued",
    )
    await repo.transition_status(
        job_id,
        "tenant-a",
        new_status=JobStatus.ANALYZING,
        stage="STAGE_0",
        message="analyzing",
    )
    with pytest.raises(ConflictError):
        await repo.soft_delete_job(job_id, "tenant-a")

    await repo.transition_status(
        job_id,
        "tenant-a",
        new_status=JobStatus.CANCELLED,
        stage="CANCEL",
        message="cancelled",
    )
    await repo.soft_delete_job(job_id, "tenant-a")
    assert await repo.get_job(job_id, "tenant-a") is None
