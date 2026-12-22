from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.repository import JobRepository
from app.db.session import create_engine_for_url, create_session_factory, init_db
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    FramingMode,
    FramingPlan,
    JobStatus,
    MediaManifest,
    ShotDecision,
    SmoothingPreset,
    SourceType,
    TargetAspect,
    WideFallback,
)
from app.services.local_runtime import LocalDiskStorageService
from worker import cli, db_reporter


@pytest.mark.unit
def test_local_disk_storage_hmac_tokens_and_verification(tmp_path: Path) -> None:
    storage = LocalDiskStorageService(
        root_dir=tmp_path / "store",
        base_url="http://127.0.0.1:8000",
        signing_secret="test-secret-key",
    )
    obj_path = "raw/dev-local/job-1/source.mp4"
    mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

    session = storage.sign_resumable_upload(obj_path, "video/mp4", len(mp4_bytes))
    assert session.upload_url.startswith("http://127.0.0.1:8000/api/v1/local-storage/upload/")
    assert session.upload_headers["x-goog-resumable"] == "start"
    assert session.upload_headers["x-goog-content-length-range"] == f"1,{len(mp4_bytes)}"
    assert session.upload_headers["Content-Type"] == "video/mp4"

    token = session.upload_url.rsplit("/", 1)[-1]
    claims = storage.verify_token(token, "upload")
    assert claims["object_path"] == obj_path
    assert claims["max_bytes"] == len(mp4_bytes)

    with pytest.raises(ValueError):
        storage.verify_token(token, "read")
    with pytest.raises(ValueError):
        storage.verify_token(token + "tampered", "upload")

    local_file = storage.resolve_local_path(obj_path)
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_bytes(mp4_bytes)

    storage.verify_uploaded_object(obj_path, len(mp4_bytes), "video/mp4")
    with pytest.raises(ValueError):
        storage.verify_uploaded_object(obj_path, len(mp4_bytes) + 1, "video/mp4")

    read_link = storage.sign_read_url(obj_path, download_filename="clip_9x16_v1.mp4")
    read_token = read_link.url.rsplit("/", 1)[-1]
    read_claims = storage.verify_token(read_token, "read")
    assert read_claims["filename"] == "clip_9x16_v1.mp4"

    storage.write_json("artifacts/job-1/edl_v1.json", {"ok": True})
    assert storage.read_json("artifacts/job-1/edl_v1.json") == {"ok": True}
    assert storage.delete_prefix("artifacts/job-1") >= 1
    assert storage.read_json("artifacts/job-1/edl_v1.json") is None


@pytest.mark.unit
def test_local_disk_storage_blocks_path_traversal(tmp_path: Path) -> None:
    storage = LocalDiskStorageService(root_dir=tmp_path / "store")
    with pytest.raises(ValueError):
        storage.resolve_local_path("../../etc/passwd")
    with pytest.raises(ValueError):
        storage.sign_read_url("../outside.mp4")


@pytest.mark.unit
def test_db_reporter_full_lifecycle_and_mark_failed(
    tmp_path: Path, sample_media_manifest: MediaManifest
) -> None:
    import asyncio

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'bridge.db'}"
    cfg = Settings(environment="local", auth_mode="dev_bypass", database_url=db_url)
    job_id = "job-bridge-1"
    tenant_id = "dev-local"

    async def _seed() -> str:
        engine = create_engine_for_url(db_url)
        await init_db(engine)
        factory = create_session_factory(engine)
        async with factory() as session:
            repo = JobRepository(session)
            await repo.create_job(
                job_id=job_id,
                tenant_id=tenant_id,
                created_by="dev@local",
                title="Bridge Test",
                source_type=SourceType.DEMO,
                demo_id="for_bigger_fun",
                source_gcs_uri=f"gs://fsa-smart-crop/raw/{tenant_id}/{job_id}/source.mp4",
                declared_mime="video/mp4",
                declared_bytes=1024,
                content_preset=ContentPreset.AUTO_DIRECTOR,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
                target_aspect=TargetAspect.PORTRAIT_9_16,
                billing_tier=BillingTier.INTERACTIVE,
            )
        await engine.dispose()
        return job_id

    asyncio.run(_seed())

    db_reporter.report_stage0_started(cfg, job_id, tenant_id)
    db_reporter.report_stage0_complete(
        cfg,
        job_id,
        tenant_id,
        sample_media_manifest,
        f"gs://fsa-smart-crop/artifacts/{job_id}/media_manifest.json",
    )
    db_reporter.report_stage2_started(cfg, job_id, tenant_id)

    solved_plan = FramingPlan(
        job_id=job_id,
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=150,
                start_time=0.0,
                end_time=5.0,
                framing_mode=FramingMode.STATIC_CENTER,
                smoothing_preset=SmoothingPreset.LOCKED,
            )
        ],
    )
    db_reporter.report_stage2_complete(
        cfg,
        job_id,
        tenant_id,
        f"gs://fsa-smart-crop/artifacts/{job_id}/track_registry.json",
        solved_plan,
        f"gs://fsa-smart-crop/artifacts/{job_id}/edl_v1.json",
    )

    async def _create_render_run() -> str:
        engine = create_engine_for_url(db_url)
        factory = create_session_factory(engine)
        async with factory() as session:
            repo = JobRepository(session)
            job = await repo.require_job(job_id, tenant_id)
            assert job.status == JobStatus.AWAITING_AUDIT.value
            assert job.active_edl_version == 1
            assert job.duration_sec == sample_media_manifest.media.duration_sec
            run, _ = await repo.create_or_get_render_run(
                job_id,
                tenant_id,
                edl_version=1,
                idempotency_key="idem-bridge",
                target_aspect=TargetAspect.PORTRAIT_9_16,
                smoothing_preset=SmoothingPreset.CINEMATIC,
            )
            run_id = run.id
        await engine.dispose()
        return run_id

    run_id = asyncio.run(_create_render_run())
    db_reporter.report_render_started(cfg, job_id, tenant_id, run_id, label="Map 1/2")
    db_reporter.report_render_started(cfg, job_id, tenant_id, run_id, label="Map 2/2")
    db_reporter.report_render_complete(
        cfg,
        job_id,
        tenant_id,
        run_id,
        f"gs://fsa-smart-crop/outputs/{tenant_id}/{job_id}/{run_id}/final.mp4",
        output_bytes=123456,
        duration_ms=420,
    )

    # Second render fails via CLI mark-failed; last_good_render_id must be preserved!
    async def _create_second_run() -> str:
        engine = create_engine_for_url(db_url)
        factory = create_session_factory(engine)
        async with factory() as session:
            repo = JobRepository(session)
            run2, _ = await repo.create_or_get_render_run(
                job_id,
                tenant_id,
                edl_version=1,
                idempotency_key="idem-bridge-2",
                target_aspect=TargetAspect.PORTRAIT_9_16,
                smoothing_preset=SmoothingPreset.CINEMATIC,
            )
            run2_id = run2.id
        await engine.dispose()
        return run2_id

    run2_id = asyncio.run(_create_second_run())
    rc = cli.main(
        [
            "mark-failed",
            "--job-id",
            job_id,
            "--tenant-id",
            tenant_id,
            "--render-run-id",
            run2_id,
            "--error-code",
            "WORKFLOW_FAILED",
            "--error-message",
            "Simulated workflow error",
            "--sync-db",
        ],
        settings=cfg,
    )
    assert rc == 0

    async def _verify_final() -> None:
        engine = create_engine_for_url(db_url)
        factory = create_session_factory(engine)
        async with factory() as session:
            repo = JobRepository(session)
            job = await repo.require_job(job_id, tenant_id)
            assert job.status == JobStatus.FAILED.value
            assert job.last_good_render_id == run_id
            assert job.error_code == "WORKFLOW_FAILED"
            events = await repo.list_events_since(job_id, after_seq=0)
            assert any(e.event_type == "stage_progress" for e in events)
            assert any(e.status == JobStatus.AWAITING_AUDIT.value for e in events)
            assert any(e.status == JobStatus.COMPLETED.value for e in events)
            assert events[-1].event_type == "job_error"
        await engine.dispose()

    asyncio.run(_verify_final())
