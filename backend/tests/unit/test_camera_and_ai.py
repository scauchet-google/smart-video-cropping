from __future__ import annotations

import ast
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image

from app.core.config import Settings
from app.models.contracts import (
    ContentPreset,
    DirectorChapterOutput,
    DirectorSegmentOutput,
    FaceLandmarks,
    FramingMode,
    FramingPlan,
    ManualCropKeyframe,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    NormalizedPoint,
    ScreenMetrics,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    SpeakerTurn,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
)


def _make_face_track(
    track_id: int,
    shot_id: str,
    num_frames: int,
    *,
    fps: float = 30.0,
    start_frame: int = 0,
    cx_fn: Any = None,
    cy: float = 0.35,
    gaze_dir_x: float = 0.0,
    speaking_fn: Any = None,
) -> Track:
    frames: list[TrackFrame] = []
    for i in range(num_frames):
        f_idx = start_frame + i
        t_sec = f_idx / fps
        cx = float(cx_fn(i)) if cx_fn is not None else 0.5
        spk = float(speaking_fn(i)) if speaking_fn is not None else 0.8
        half_w = 0.07
        half_h = 0.14
        x_min = max(0.0, cx - half_w)
        x_max = min(1.0, cx + half_w)
        y_min = max(0.0, cy - half_h)
        y_max = min(1.0, cy + half_h)
        bbox = NormalizedBox(x_min=x_min, y_min=y_min, x_max=x_max, y_max=y_max)
        head_bbox = NormalizedBox(
            x_min=max(0.0, x_min - 0.01),
            y_min=max(0.0, y_min - 0.04),
            x_max=min(1.0, x_max + 0.01),
            y_max=min(1.0, y_max + 0.02),
        )
        eye_anchor = NormalizedPoint(x=cx, y=max(0.05, min(0.95, cy - 0.04)))
        frames.append(
            TrackFrame(
                frame_idx=f_idx,
                time_sec=t_sec,
                bbox=bbox,
                head_bbox=head_bbox,
                eye_anchor=eye_anchor,
                gaze_dir_x=gaze_dir_x,
                lip_activity=spk,
                speaking_score=spk,
                face_landmarks=FaceLandmarks(
                    head_bbox=head_bbox,
                    eye_anchor=eye_anchor,
                    gaze_dir_x=gaze_dir_x,
                    lip_activity=spk,
                    speaking_score=spk,
                ),
            )
        )
    return Track(
        track_id=track_id,
        shot_id=shot_id,
        kind=TrackKind.FACE,
        label=f"Speaker {track_id}",
        confidence=0.95,
        diarized_speaker_tag=str(track_id),
        mean_speaking_score=float(np.mean([f.speaking_score for f in frames])) if frames else 0.0,
        frames=frames,
    )


# ---------------------------------------------------------------------------
# Stage 3 — CameraPathSolver Tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_camera_solver_static_deadzone_zero_wobble(sample_media_profile: MediaProfile) -> None:
    """±15px bbox jitter on a stationary speaker must lock on tripod (zero V2 wobble)."""
    from worker.stages.stage3_camera import solve_shot_camera

    shot = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=120,
        start_time=0.0,
        end_time=4.0,
    )
    jitter_norm = 15.0 / 1920.0  # ~0.0078125 normalized
    track = _make_face_track(
        1,
        "shot_0001",
        120,
        cx_fn=lambda i: 0.50 + (jitter_norm if i % 2 == 0 else -jitter_norm),
    )
    decision = ShotDecision(
        segment_id="seg_0001",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=120,
        start_time=0.0,
        end_time=4.0,
        framing_mode=FramingMode.TRACK_SUBJECT,
        smoothing_preset=SmoothingPreset.LOCKED,
        primary_track_id=1,
    )

    path = solve_shot_camera(
        shot,
        decision,
        [track],
        sample_media_profile,
        smoothing=SmoothingPreset.LOCKED,
    )
    assert len(path) == 120
    cxs = [pt.cx for pt in path]
    # V2 passed 81% of +/-15px jitter (~0.0126 spread); V3 LOCKED deadzone must crush it.
    assert max(cxs) - min(cxs) <= 0.004, (
        f"Expected tripod lock, got cx spread {max(cxs) - min(cxs)}"
    )


@pytest.mark.unit
def test_camera_solver_respect_the_cut_zero_cross_cut_bleed(
    sample_media_profile: MediaProfile,
) -> None:
    """Hard cut between far-left shot and far-right shot must snap cleanly in 1 frame."""
    from worker.stages.stage3_camera import solve_framing_plan

    shot1 = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=90, start_time=0.0, end_time=3.0
    )
    shot2 = ShotSegment(
        shot_id="shot_0002", start_frame=90, end_frame=180, start_time=3.0, end_time=6.0
    )
    profile = sample_media_profile.model_copy(update={"duration_sec": 6.0, "total_frames": 180})
    manifest = MediaManifest(job_id="job-cut-test", media=profile, shots=[shot1, shot2])

    t1 = _make_face_track(1, "shot_0001", 90, start_frame=0, cx_fn=lambda _: 0.20)
    t2 = _make_face_track(2, "shot_0002", 90, start_frame=90, cx_fn=lambda _: 0.80)
    registry = TrackRegistry(
        job_id="job-cut-test",
        media=profile,
        shots=[shot1, shot2],
        tracks=[t1, t2],
    )
    plan = FramingPlan(
        job_id="job-cut-test",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=90,
                start_time=0.0,
                end_time=3.0,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                primary_track_id=1,
            ),
            ShotDecision(
                segment_id="seg_2",
                shot_id="shot_0002",
                start_frame=90,
                end_frame=180,
                start_time=3.0,
                end_time=6.0,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                primary_track_id=2,
            ),
        ],
    )

    solved = solve_framing_plan(manifest, registry, plan)
    seg1_path = solved.segments[0].preview_path
    seg2_path = solved.segments[1].preview_path

    assert len(seg1_path) == 90
    assert len(seg2_path) == 90
    assert seg1_path[-1].cx < 0.35, f"Shot 1 leaked right before cut: {seg1_path[-1].cx}"
    assert seg2_path[0].cx > 0.65, f"Shot 2 smeared from shot 1 across cut: {seg2_path[0].cx}"


@pytest.mark.unit
def test_camera_solver_nose_room_headroom_and_active_rect_clamping(
    sample_media_profile: MediaProfile,
) -> None:
    """Verify gaze nose-room bias, headroom bounds, and strict active_rect clamping."""
    from worker.stages.stage3_camera import solve_shot_camera

    active = NormalizedBox(x_min=0.125, y_min=0.0, x_max=0.875, y_max=1.0)
    shot = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=60,
        start_time=0.0,
        end_time=2.0,
        active_rect=active,
    )
    decision = ShotDecision(
        segment_id="seg_1",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=60,
        start_time=0.0,
        end_time=2.0,
        framing_mode=FramingMode.TRACK_SUBJECT,
        smoothing_preset=SmoothingPreset.LOCKED,
        primary_track_id=1,
    )

    track_right = _make_face_track(1, "shot_0001", 60, cx_fn=lambda _: 0.50, gaze_dir_x=0.85)
    track_left = _make_face_track(1, "shot_0001", 60, cx_fn=lambda _: 0.50, gaze_dir_x=-0.85)
    path_right = solve_shot_camera(
        shot, decision, [track_right], sample_media_profile, smoothing=SmoothingPreset.LOCKED
    )
    path_left = solve_shot_camera(
        shot, decision, [track_left], sample_media_profile, smoothing=SmoothingPreset.LOCKED
    )
    assert np.mean([p.cx for p in path_right]) > np.mean([p.cx for p in path_left])

    # Subject near left pillarbox edge must be clamped strictly inside active_rect
    edge_track = _make_face_track(1, "shot_0001", 60, cx_fn=lambda _: 0.14, cy=0.25)
    edge_path = solve_shot_camera(
        shot, decision, [edge_track], sample_media_profile, smoothing=SmoothingPreset.CINEMATIC
    )
    for pt in edge_path:
        assert pt.cx - 0.5 * pt.w_norm >= active.x_min - 1e-3
        assert pt.cx + 0.5 * pt.w_norm <= active.x_max + 1e-3
        assert pt.cy - 0.5 * pt.h_norm >= active.y_min - 1e-3
        assert pt.cy + 0.5 * pt.h_norm <= active.y_max + 1e-3


@pytest.mark.unit
def test_camera_solver_all_six_framing_modes(sample_media_profile: MediaProfile) -> None:
    """All 6 FramingModes produce valid, frame-exact PreviewPathPoint trajectories."""
    from worker.stages.stage3_camera import solve_shot_camera

    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=180, start_time=0.0, end_time=6.0
    )
    t_left = _make_face_track(
        1,
        "shot_0001",
        180,
        cx_fn=lambda _: 0.25,
        speaking_fn=lambda i: 0.95 if i < 90 else 0.05,
    )
    t_right = _make_face_track(
        2,
        "shot_0001",
        180,
        cx_fn=lambda _: 0.75,
        speaking_fn=lambda i: 0.05 if i < 90 else 0.95,
    )

    # 1. SPEAKER_CUT
    d_cut = ShotDecision(
        segment_id="s_cut",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=180,
        start_time=0.0,
        end_time=6.0,
        framing_mode=FramingMode.SPEAKER_CUT,
        primary_track_id=1,
        secondary_track_id=2,
    )
    p_cut = solve_shot_camera(shot, d_cut, [t_left, t_right], sample_media_profile)
    assert len(p_cut) == 180
    assert p_cut[15].cx < 0.45
    assert p_cut[-15].cx > 0.55

    # 2. SPLIT_SCREEN_2UP
    d_split = ShotDecision(
        segment_id="s_split",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=180,
        start_time=0.0,
        end_time=6.0,
        framing_mode=FramingMode.SPLIT_SCREEN_2UP,
        primary_track_id=1,
        secondary_track_id=2,
    )
    p_split = solve_shot_camera(shot, d_split, [t_left, t_right], sample_media_profile)
    assert len(p_split) == 180
    assert p_split[0].top_roi is not None
    assert p_split[0].bottom_roi is not None
    assert isinstance(p_split[0].top_roi, NormalizedBox)
    assert isinstance(p_split[0].bottom_roi, NormalizedBox)
    assert p_split[0].top_roi.center_x < 0.45
    assert p_split[0].bottom_roi.center_x > 0.55

    # 3. FIT_WIDTH_BLUR_PAD & 4. STATIC_CENTER
    for mode in (FramingMode.FIT_WIDTH_BLUR_PAD, FramingMode.STATIC_CENTER):
        d_static = ShotDecision(
            segment_id=f"s_{mode.value}",
            shot_id="shot_0001",
            start_frame=0,
            end_frame=180,
            start_time=0.0,
            end_time=6.0,
            framing_mode=mode,
        )
        p_static = solve_shot_camera(shot, d_static, [], sample_media_profile)
        assert len(p_static) == 180
        assert abs(p_static[0].cx - 0.5) < 0.02

    # 5. MANUAL_CROP with pan keyframes
    d_manual = ShotDecision(
        segment_id="s_manual",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=180,
        start_time=0.0,
        end_time=6.0,
        framing_mode=FramingMode.MANUAL_CROP,
        manual_keyframes=[
            ManualCropKeyframe(frame_idx=0, time_sec=0.0, cx=0.25, cy=0.5, zoom=1.0),
            ManualCropKeyframe(frame_idx=179, time_sec=5.967, cx=0.75, cy=0.5, zoom=1.2),
        ],
    )
    p_manual = solve_shot_camera(shot, d_manual, [], sample_media_profile)
    assert len(p_manual) == 180
    assert p_manual[0].cx < 0.35
    assert p_manual[-1].cx > 0.65
    assert p_manual[-1].w_norm < p_manual[0].w_norm


# ---------------------------------------------------------------------------
# Stage 2 — SoM Strip, Gemini 4 Hydrogen Payload Audit & Deterministic Fallback
# ---------------------------------------------------------------------------


def _make_tiny_gray_mp4(path: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=640x360:d=2:r=24",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.mark.unit
def test_som_contact_strip_renders_annotated_boxes(tmp_path: Path) -> None:
    """SoM contact strip must actually render colored boxes/IDs onto extracted frames."""
    from worker.stages.stage2_director import render_som_strip

    video_path = _make_tiny_gray_mp4(tmp_path / "gray.mp4")
    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=48, start_time=0.0, end_time=2.0
    )
    track = _make_face_track(1, "shot_0001", 48, fps=24.0, cx_fn=lambda _: 0.5, cy=0.5)
    out_jpg = tmp_path / "som_shot_0001.jpg"

    result = render_som_strip(video_path, shot, [track], out_jpg)
    assert result.exists()
    assert result.stat().st_size > 1000

    with Image.open(result) as img:
        w, h = img.size
        assert w >= 320 and h >= 180
        arr = np.asarray(img.convert("RGB"), dtype=np.int16)
        # Solid gray has R==G==B everywhere; annotated colored boxes/badges break neutrality.
        channel_spread = np.max(arr, axis=2) - np.min(arr, axis=2)
        colored_pixels = int(np.sum(channel_spread > 25))
        assert colored_pixels > 100, "SoM strip appears unannotated (no colored box/badge pixels)."


class _RecordingModels:
    def __init__(self, response_obj: Any = None, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._response_obj = response_obj
        self._error = error

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._response_obj


class _AsyncRecordingModels:
    def __init__(self, sync_recorder: _RecordingModels) -> None:
        self._sync = sync_recorder

    async def generate_content(self, **kwargs: Any) -> Any:
        return self._sync.generate_content(**kwargs)


def _make_fake_genai_client(response_obj: Any = None, error: Exception | None = None) -> Any:
    sync_models = _RecordingModels(response_obj=response_obj, error=error)
    return SimpleNamespace(
        models=sync_models,
        aio=SimpleNamespace(models=_AsyncRecordingModels(sync_models)),
        recorded_calls=sync_models.calls,
    )


@pytest.mark.unit
def test_director_gemini4_request_payload_audit(
    tmp_path: Path,
    test_settings: Settings,
    sample_media_profile: MediaProfile,
) -> None:
    """Verify Gemini 4 Hydrogen contract: valid thinking_level, no forbidden params, null kept."""
    from worker.stages.stage2_director import run_stage2_director

    video_path = _make_tiny_gray_mp4(tmp_path / "clip.mp4")
    profile = sample_media_profile.model_copy(
        update={
            "coded_width": 640,
            "coded_height": 360,
            "display_width": 640,
            "display_height": 360,
            "target_fps_num": 24,
            "target_fps_den": 1,
            "duration_sec": 2.0,
            "total_frames": 48,
        }
    )
    s1 = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=24,
        start_time=0.0,
        end_time=1.0,
        track_ids=[1],
    )
    s2 = ShotSegment(
        shot_id="shot_0002",
        start_frame=24,
        end_frame=48,
        start_time=1.0,
        end_time=2.0,
        track_ids=[],
    )
    manifest = MediaManifest(job_id="job-g4-audit", media=profile, shots=[s1, s2])
    t1 = _make_face_track(1, "shot_0001", 24, fps=24.0)
    registry = TrackRegistry(job_id="job-g4-audit", media=profile, shots=[s1, s2], tracks=[t1])

    chapter_out = DirectorChapterOutput(
        chapter_index=0,
        segments=[
            DirectorSegmentOutput(
                shot_id="shot_0001",
                start_time=0.0,
                end_time=1.0,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                primary_track_id=1,
                confidence=0.93,
                rationale="Active speaker centered.",
            ),
            DirectorSegmentOutput(
                shot_id="shot_0002",
                start_time=1.0,
                end_time=2.0,
                framing_mode=FramingMode.STATIC_CENTER,
                smoothing_preset=SmoothingPreset.LOCKED,
                primary_track_id=None,
                confidence=0.90,
                rationale="Pure scenery with no focal subject.",
            ),
        ],
    )
    fake_resp = SimpleNamespace(
        parsed=chapter_out,
        text=chapter_out.model_dump_json(),
        usage_metadata=SimpleNamespace(
            prompt_token_count=1000, candidates_token_count=200, cached_content_token_count=0
        ),
    )
    fake_client = _make_fake_genai_client(response_obj=fake_resp)

    plan = run_stage2_director(
        video_path,
        manifest,
        registry,
        test_settings,
        work_dir=tmp_path / "work",
        skip_ai=False,
        genai_client=fake_client,
    )

    assert len(fake_client.recorded_calls) >= 1
    call = fake_client.recorded_calls[0]
    assert call["model"] == "gemini-4-hydrogen"
    cfg = call["config"]
    assert getattr(cfg, "response_schema", None) is None, (
        "Must use response_json_schema (not response_schema, which rejects exclusiveMinimum)"
    )
    assert getattr(cfg, "response_json_schema", None) is not None
    assert getattr(cfg, "temperature", None) is None
    assert getattr(cfg, "top_p", None) is None
    assert getattr(cfg, "top_k", None) is None
    tc = getattr(cfg, "thinking_config", None)
    assert tc is not None, "thinking_config must be explicitly set for gemini-4-hydrogen"
    assert getattr(tc, "thinking_budget", None) is None
    level_val = str(getattr(tc, "thinking_level", "")).upper()
    assert "MINIMAL" not in level_val
    assert any(valid in level_val for valid in ("LOW", "MEDIUM", "HIGH", "XHIGH"))

    # Critical V3 regression check: scenery primary_track_id=None must NEVER become last_track!
    by_shot = {seg.shot_id: seg for seg in plan.segments}
    assert by_shot["shot_0001"].framing_mode == FramingMode.TRACK_SUBJECT
    assert by_shot["shot_0001"].primary_track_id == 1
    assert by_shot["shot_0002"].framing_mode == FramingMode.STATIC_CENTER
    assert by_shot["shot_0002"].primary_track_id is None


@pytest.mark.unit
def test_director_deterministic_fallback_and_hallucination_guard(
    tmp_path: Path,
    test_settings: Settings,
    sample_media_profile: MediaProfile,
) -> None:
    """Director must recover cleanly from API failures, hallucinated track IDs, and skip_ai."""
    from worker.stages.stage2_director import build_deterministic_plan, run_stage2_director

    video_path = _make_tiny_gray_mp4(tmp_path / "clip.mp4")
    profile = sample_media_profile.model_copy(
        update={
            "coded_width": 640,
            "coded_height": 360,
            "display_width": 640,
            "display_height": 360,
            "target_fps_num": 24,
            "target_fps_den": 1,
            "duration_sec": 2.0,
            "total_frames": 48,
        }
    )
    s_screen = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=24,
        start_time=0.0,
        end_time=1.0,
        content_signals=ScreenMetrics(static_frame_ratio=0.95, sharp_edge_density=0.55),
        track_ids=[],
    )
    s_speaker = ShotSegment(
        shot_id="shot_0002",
        start_frame=24,
        end_frame=48,
        start_time=1.0,
        end_time=2.0,
        track_ids=[1],
    )
    manifest = MediaManifest(job_id="job-fb", media=profile, shots=[s_screen, s_speaker])
    t1 = _make_face_track(1, "shot_0002", 24, start_frame=24, fps=24.0)
    registry = TrackRegistry(
        job_id="job-fb",
        media=profile,
        shots=[s_screen, s_speaker],
        tracks=[t1],
        transcript_segments=[SpeakerTurn(start_time=1.0, end_time=2.0, speaker_tag="1", text="Hi")],
    )

    # 1. Pure deterministic plan (skip_ai=True)
    det_plan = build_deterministic_plan(
        manifest,
        registry,
        preset=ContentPreset.AUTO_DIRECTOR,
        smoothing=SmoothingPreset.CINEMATIC,
        target_aspect=TargetAspect.PORTRAIT_9_16,
    )
    det_by_shot = {seg.shot_id: seg for seg in det_plan.segments}
    assert det_by_shot["shot_0001"].framing_mode == FramingMode.FIT_WIDTH_BLUR_PAD
    assert det_by_shot["shot_0002"].framing_mode == FramingMode.TRACK_SUBJECT
    assert det_by_shot["shot_0002"].primary_track_id == 1

    # 2. API raises error -> deterministic fallback with needs_review=True
    failing_client = _make_fake_genai_client(error=RuntimeError("503 Service Unavailable"))
    fb_plan = run_stage2_director(
        video_path,
        manifest,
        registry,
        test_settings,
        work_dir=tmp_path / "work_err",
        skip_ai=False,
        genai_client=failing_client,
    )
    assert len(fb_plan.segments) == 2
    assert all(seg.needs_review for seg in fb_plan.segments)

    # 3. Hallucinated track ID 999 -> rejected / sanitized to valid track or fallback
    bad_chapter = DirectorChapterOutput(
        chapter_index=0,
        segments=[
            DirectorSegmentOutput(
                shot_id="shot_0001",
                start_time=0.0,
                end_time=1.0,
                framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
                smoothing_preset=SmoothingPreset.LOCKED,
                confidence=0.88,
                rationale="Slide screen.",
            ),
            DirectorSegmentOutput(
                shot_id="shot_0002",
                start_time=1.0,
                end_time=2.0,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                primary_track_id=999,
                confidence=0.91,
                rationale="Hallucinated track.",
            ),
        ],
    )
    halluc_client = _make_fake_genai_client(
        response_obj=SimpleNamespace(
            parsed=bad_chapter,
            text=bad_chapter.model_dump_json(),
            usage_metadata=None,
        )
    )
    sanitized = run_stage2_director(
        video_path,
        manifest,
        registry,
        test_settings,
        work_dir=tmp_path / "work_halluc",
        skip_ai=False,
        genai_client=halluc_client,
    )
    seg2 = {seg.shot_id: seg for seg in sanitized.segments}["shot_0002"]
    assert seg2.primary_track_id != 999
    assert seg2.needs_review is True


@pytest.mark.unit
def test_stage2_source_forbids_deprecated_gemini_params(backend_root: Path) -> None:
    """AST guard ensuring stage2_director never passes thinking_budget, MINIMAL, or 2.5-flash."""
    stage2_file = backend_root / "worker" / "stages" / "stage2_director.py"
    if not stage2_file.exists():
        pytest.skip("stage2_director.py not yet present")
    source = stage2_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(stage2_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in (
            "thinking_budget",
            "temperature",
            "top_p",
            "top_k",
        ):
            raise AssertionError(f"Forbidden Gemini 4 Hydrogen kwarg '{node.arg}' in {stage2_file}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "gemini-2.5-flash" not in node.value
            assert node.value != "MINIMAL"
