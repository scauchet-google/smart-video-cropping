from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    CreateJobRequest,
    DirectorChapterOutput,
    DirectorSegmentOutput,
    EdlShotPatch,
    EdlUpdateRequest,
    FramingMode,
    FramingPlan,
    GeminiBox1000,
    JobEventPayload,
    JobStatus,
    ManualCropKeyframe,
    MediaManifest,
    NormalizedBox,
    PreviewPathPoint,
    ShotDecision,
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
    assert cfg.gemini_model == "gemini-4-hydrogen"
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
