from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.models.contracts import (
    FaceLandmarks,
    FramingMode,
    FramingPlan,
    ManualCropKeyframe,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    NormalizedPoint,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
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
    jitter_norm = 15.0 / 1920.0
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


@pytest.mark.unit
def test_stage2_video_director_forbids_deprecated_gemini_params(backend_root: Path) -> None:
    """AST guard ensuring Option B video director forbids thinking_budget, MINIMAL, or 2.5-flash."""
    stage2_file = backend_root / "worker" / "stages" / "stage2_video_director.py"
    assert stage2_file.is_file()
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
