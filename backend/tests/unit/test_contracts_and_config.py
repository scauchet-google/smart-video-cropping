from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.db.repository import JobRepository
from app.db.session import create_engine_for_url, create_session_factory, init_db
from app.models.contracts import (
    BillingTier,
    ChapterCheckpoint,
    ContentPreset,
    CreateJobRequest,
    DirectorChapterOutput,
    DirectorSegmentOutput,
    EdlShotPatch,
    EdlUpdateRequest,
    FramingMode,
    FramingPlan,
    GeminiBox1000,
    GlobalContextBrief,
    JobEventPayload,
    JobStatus,
    ManualCropKeyframe,
    MediaManifest,
    NormalizedBox,
    PreviewPathPoint,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    SourceType,
    TargetAspect,
    WideFallback,
)


@pytest.mark.unit
def test_settings_live_project_defaults() -> None:
    cfg = Settings()
    assert cfg.gcp_project == "fsa-smart-crop"
    assert cfg.gcp_region == "europe-west1"
    assert cfg.vertex_location == "global"
    assert cfg.gcs_bucket == "fsa-smart-crop"
    assert cfg.gemini_model == "gemini-helium"
    assert cfg.gemini_fallback_model == "gemini-4-hydrogen"
    assert cfg.director_concurrency == 8
    assert cfg.max_shot_duration_sec == 60.0
    assert cfg.analysis_proxy_threshold_bytes == 1_800 * 1024 * 1024
    assert cfg.transcript_prepass_min_duration_sec == 300
    assert cfg.enable_content_layers is True
    assert cfg.enable_fast_track_refinement is True
    assert cfg.fast_track_motion_threshold == 5.0
    assert cfg.environment == "local"
    assert cfg.database_url == "sqlite+aiosqlite:///./smart_crop_local.db"
    assert cfg.rate_limit_rpm == 120
    assert cfg.analysis_workflow_name == "analysis-workflow"
    assert cfg.render_workflow_name == "render-workflow"
    assert not hasattr(cfg, "stt_location")


@pytest.mark.unit
def test_settings_security_invariants() -> None:
    with pytest.raises(ValidationError):
        Settings(allowed_origins=["*"])
    with pytest.raises(ValidationError):
        Settings(environment="prod", auth_mode="dev_bypass")
    with pytest.raises(ValidationError):
        Settings(environment="prod", auth_mode="iap", iap_audience="")
    with pytest.raises(ValidationError):
        Settings(environment="staging", auth_mode="oidc", oidc_audience="")
    with pytest.raises(ValidationError):
        Settings(gemini_model="gemini-2.5-flash")
    with pytest.raises(ValidationError):
        Settings(gemini_model="gemini-3.8-flash")
    with pytest.raises(ValidationError):
        Settings(gemini_fallback_model="gemini-3.8-flash")
    with pytest.raises(ValidationError):
        Settings(gemini_fallback_model="gemini-2.0-pro")

    prod_iap = Settings(
        environment="prod",
        auth_mode="iap",
        iap_audience="/projects/123/global/backendServices/456",
    )
    assert prod_iap.auth_mode == "iap"


@pytest.mark.unit
def test_locked_enums_match_global_tdd() -> None:
    assert [s.value for s in JobStatus] == [
        "PENDING_UPLOAD",
        "QUEUED_ANALYSIS",
        "ANALYZING",
        "AWAITING_AUDIT",
        "QUEUED_RENDER",
        "RENDERING",
        "COMPLETED",
        "FAILED",
        "CANCELLED",
    ]
    assert [m.value for m in FramingMode] == [
        "TRACK_SUBJECT",
        "SPEAKER_CUT",
        "SPLIT_SCREEN_2UP",
        "FIT_WIDTH_BLUR_PAD",
        "STATIC_CENTER",
        "MANUAL_CROP",
    ]
    assert [p.value for p in ContentPreset] == [
        "AUTO_DIRECTOR",
        "SPEAKER_INTERVIEW",
        "SPORTS_ACTION",
        "SCREEN_DEMO",
    ]
    assert [s.value for s in SmoothingPreset] == ["LOCKED", "CINEMATIC", "RESPONSIVE"]
    assert [a.value for a in TargetAspect] == ["9:16", "4:5", "1:1"]
    assert [b.value for b in BillingTier] == ["INTERACTIVE", "ARCHIVE"]


@pytest.mark.unit
def test_box_validation_and_gemini_conversion() -> None:
    gbox = GeminiBox1000(y_min=100, x_min=200, y_max=600, x_max=800)
    nbox = gbox.to_normalized_box()
    assert nbox == NormalizedBox(x_min=0.2, y_min=0.1, x_max=0.8, y_max=0.6)
    with pytest.raises(ValidationError):
        NormalizedBox(x_min=0.5, y_min=0.1, x_max=0.5, y_max=0.6)
    with pytest.raises(ValidationError):
        NormalizedBox(x_min=0.1, y_min=0.1, x_max=0.5, y_max=0.6, unknown=1)  # type: ignore[call-arg]


@pytest.mark.unit
def test_rest_and_sse_dtos_strict_validation() -> None:
    upload_req = CreateJobRequest(
        source_type=SourceType.UPLOAD,
        title="Interview",
        filename="interview.mp4",
        content_type="video/mp4",
        size_bytes=1024,
    )
    assert upload_req.billing_tier == BillingTier.INTERACTIVE

    # Reject raw client gs:// injection / unknown fields (SSRF defense)
    with pytest.raises(ValidationError):
        CreateJobRequest(
            source_type=SourceType.UPLOAD,
            title="SSRF",
            filename="a.mp4",
            content_type="video/mp4",
            size_bytes=100,
            source_gs_url="gs://secret-bucket/x.mp4",  # type: ignore[call-arg]
        )

    # Reject unsupported MIME type
    with pytest.raises(ValidationError):
        CreateJobRequest(
            source_type=SourceType.UPLOAD,
            title="Bad MIME",
            filename="bad.exe",
            content_type="application/octet-stream",
            size_bytes=100,
        )

    # Reject video_url overwrite on PUT /edl
    with pytest.raises(ValidationError):
        EdlUpdateRequest(
            smoothing_preset=SmoothingPreset.CINEMATIC,
            wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
            segments=[
                EdlShotPatch(
                    segment_id="seg_1",
                    shot_id="shot_0001",
                    start_frame=0,
                    end_frame=30,
                    start_time=0.0,
                    end_time=1.0,
                    framing_mode=FramingMode.STATIC_CENTER,
                )
            ],
            video_url="http://169.254.169.254/latest",  # type: ignore[call-arg]
        )

    ev = JobEventPayload(
        seq=1,
        job_id="00000000-0000-0000-0000-000000000001",
        event_type="job_status",
        status=JobStatus.ANALYZING,
        stage="STAGE_0",
        progress_pct=25,
        message="Probing media",
        created_at=datetime.now(UTC),
    )
    assert ev.event_type == "job_status"


@pytest.mark.unit
def test_shot_decision_and_framing_plan_invariants(sample_media_manifest: MediaManifest) -> None:
    assert sample_media_manifest.media.target_fps == 30.0
    with pytest.raises(ValidationError):
        ShotDecision(
            segment_id="seg_1",
            shot_id="shot_0001",
            start_frame=0,
            end_frame=150,
            start_time=0.0,
            end_time=5.0,
            framing_mode=FramingMode.MANUAL_CROP,
        )
    with pytest.raises(ValidationError):
        ShotDecision(
            segment_id="seg_2",
            shot_id="shot_0001",
            start_frame=0,
            end_frame=150,
            start_time=0.0,
            end_time=5.0,
            framing_mode=FramingMode.SPLIT_SCREEN_2UP,
            primary_track_id=1,
            secondary_track_id=1,
        )

    plan = FramingPlan(
        job_id=sample_media_manifest.job_id,
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=150,
                start_time=0.0,
                end_time=5.0,
                framing_mode=FramingMode.MANUAL_CROP,
                manual_keyframes=[
                    ManualCropKeyframe(frame_idx=0, time_sec=0.0, cx=0.5, cy=0.5, zoom=1.0)
                ],
                preview_path=[
                    PreviewPathPoint(
                        frame_idx=0, time_sec=0.0, cx=0.5, cy=0.5, w_norm=0.3164, h_norm=1.0
                    )
                ],
            )
        ],
    )
    assert plan.edl_version == 1
    assert plan.source_model == "gemini-helium"

    seg = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=30,
        start_time=0.0,
        end_time=1.0,
    )
    assert seg.is_synthetic_boundary is False
    assert sample_media_manifest.midpoints_archive_gcs_uri is None
    assert sample_media_manifest.analysis_proxy_gcs_uri is None

    brief = GlobalContextBrief(
        speakers=["Host", "Guest"],
        topic_summary="Product launch discussion.",
        visual_cues=["Split interview stage", "Slide deck on right"],
        primary_speaker_hint="Host",
    )
    assert brief.primary_speaker_hint == "Host"
    with pytest.raises(ValidationError):
        GlobalContextBrief(unknown_field=True)  # type: ignore[call-arg]

    ckpt = ChapterCheckpoint(
        chapter_index=0,
        shot_ids=["shot_0001", "shot_0002"],
        video_start_offset=0,
        sample_fps=1.0,
        model_name="gemini-helium",
        prompt_tokens=1000,
        cached_tokens=200,
        output_tokens=150,
    )
    assert ckpt.chapter_output is None
    with pytest.raises(ValidationError):
        ChapterCheckpoint(
            chapter_index=0,
            video_start_offset=0,
            sample_fps=1.0,
            model_name="gemini-helium",
            extra_key=1,  # type: ignore[call-arg]
        )

    chapter = DirectorChapterOutput(
        chapter_index=0,
        segments=[
            DirectorSegmentOutput(
                shot_id="shot_0001",
                start_time=0.0,
                end_time=5.0,
                framing_mode=FramingMode.STATIC_CENTER,
                smoothing_preset=SmoothingPreset.LOCKED,
                confidence=0.95,
                rationale="Wide landscape shot.",
            )
        ],
    )
    assert chapter.segments[0].primary_track_id is None


@pytest.mark.unit
def test_no_deprecated_or_pruned_option_a_imports(backend_root: Path) -> None:
    forbidden = ("videointelligence", "mediapipe", "google.cloud.speech")
    for root_name in ("app", "worker"):
        for py_file in (backend_root / root_name).rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for bad in forbidden:
                            assert bad not in alias.name, f"Forbidden '{bad}' in {py_file}"
                elif isinstance(node, ast.ImportFrom) and node.module:
                    for bad in forbidden:
                        assert bad not in node.module, f"Forbidden '{bad}' in {py_file}"


@pytest.mark.unit
def test_subdivide_long_shots_contiguous_and_bounded() -> None:
    from worker.stages.stage0_probe import _subdivide_long_shots

    # 30 fps * 60s = 1800 max frames. Test a 3650-frame uncut shot (k=3) + a short 900-frame shot.
    out = _subdivide_long_shots([(0, 3650), (3650, 4550)], max_shot_frames=1800)
    assert len(out) == 4
    # First 3 come from (0, 3650): lengths 1217, 1217, 1216 -> contiguous, <= 1800
    assert out[0] == (0, 1217, False)
    assert out[1] == (1217, 2434, True)
    assert out[2] == (2434, 3650, True)
    # Short shot untouched and non-synthetic
    assert out[3] == (3650, 4550, False)
    for sf, ef, _ in out:
        assert 0 < (ef - sf) <= 1800


@pytest.mark.unit
def test_numpy_active_rect_pillarbox_and_fallback() -> None:
    from worker.stages.stage0_probe import _frame_active_box_numpy, _union_and_guard_boxes

    fallback = NormalizedBox(x_min=0.0, y_min=0.0, x_max=1.0, y_max=1.0)
    # 100x200 frame with 25% black bars on left and right
    frame = np.zeros((100, 200, 3), dtype=np.uint8)
    frame[:, 50:150, :] = 180
    box = _frame_active_box_numpy(frame)
    assert box is not None
    rect = _union_and_guard_boxes([box], fallback=fallback)
    assert rect.x_min == pytest.approx(0.25, abs=0.01)
    assert rect.x_max == pytest.approx(0.75, abs=0.01)
    assert rect.y_min == 0.0
    assert rect.y_max == 1.0

    # All-black frame falls back cleanly
    black = np.zeros((100, 200, 3), dtype=np.uint8)
    assert _frame_active_box_numpy(black) is None
    assert _union_and_guard_boxes([], fallback=fallback) == fallback


@pytest.mark.unit
def test_db_reporter_stage2_chapter_progress(tmp_path: Path) -> None:
    import asyncio

    from worker.db_reporter import report_stage2_chapter_progress, report_stage2_started

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'progress.db'}"
    cfg = Settings(database_url=db_url)

    async def _seed() -> str:
        engine = create_engine_for_url(db_url)
        try:
            await init_db(engine)
            factory = create_session_factory(engine)
            async with factory() as session:
                repo = JobRepository(session)
                job = await repo.create_job(
                    tenant_id="tenant-a",
                    created_by="tester",
                    source_type=SourceType.DEMO,
                    title="Long Talk",
                    source_gcs_uri="gs://fsa-smart-crop/sample/ForBiggerEscapes.mp4",
                    declared_mime="video/mp4",
                    declared_bytes=1024,
                    content_preset=ContentPreset.AUTO_DIRECTOR,
                    smoothing_preset=SmoothingPreset.CINEMATIC,
                    wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
                    target_aspect=TargetAspect.PORTRAIT_9_16,
                    billing_tier=BillingTier.INTERACTIVE,
                )
                return job.id
        finally:
            await engine.dispose()

    job_id = asyncio.run(_seed())
    report_stage2_started(cfg, job_id, "tenant-a")
    report_stage2_chapter_progress(
        cfg,
        job_id,
        "tenant-a",
        completed_chapters=2,
        total_chapters=4,
        completed_shots=18,
        total_shots=36,
        resumed=True,
    )

    async def _read_events() -> list[tuple[int, str, dict[str, object]]]:
        engine = create_engine_for_url(db_url)
        try:
            factory = create_session_factory(engine)
            async with factory() as session:
                repo = JobRepository(session)
                events = await repo.list_events_since(job_id, after_seq=0, limit=50)
                return [(e.progress_pct, e.message, dict(e.payload or {})) for e in events]
        finally:
            await engine.dispose()

    events = asyncio.run(_read_events())
    assert any("Choosing framing" in msg and pct == 45 for pct, msg, _ in events)
    assert all(
        token not in msg
        for _, msg, _ in events
        for token in ("HITL", "Air Gap", "EDL", "Gemini Helium")
    )
    last_pct, last_msg, last_payload = events[-1]
    assert last_pct == 65  # 45 + round(40 * 2/4)
    assert "2/4" in last_msg
    assert last_payload == {
        "completed_chapters": 2,
        "total_chapters": 4,
        "completed_shots": 18,
        "total_shots": 36,
        "resumed_from_checkpoint": True,
    }
