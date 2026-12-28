"""Unit tests for Stage 2 frame-index alignment, Stage 3 symmetric slew, and fast-track LK."""

from __future__ import annotations

import ast
import io
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest
from PIL import Image

from app.core.config import Settings
from app.models.contracts import (
    ContentPreset,
    FramingMode,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    NormalizedPoint,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
)
from worker.stages.stage0_probe import run_stage0
from worker.stages.stage2_fast_track import (
    FilmstripBatchOutput,
    FilmstripTileOutput,
    _accept_refined_anchors,
    _Anchor,
    _build_refined_track_frames,
    _crop_size_norm,
    _deduplicate_sorted_frames,
    _interpolate_coarse_priors,
    bridge_anchors_bidirectional_lk,
    rdp_simplify_trajectory,
    refine_fast_tracks,
    render_filmstrip_jpeg,
    select_filmstrip_frame_indices,
    should_refine_shot,
)
from worker.stages.stage2_video_director import (
    VideoBox1000,
    VideoKeyframeOutput,
    _normalize_keyframe_times,
    _shot_sampled_frame_indices,
)
from worker.stages.stage3_camera import PRESET_PARAMS, clamp_slew, solve_shot_axis


def _make_profile(
    duration_sec: float = 4.0,
    fps: int = 25,
    width: int = 4096,
    height: int = 2160,
) -> MediaProfile:
    return MediaProfile(
        source_codec="h264",
        coded_width=width,
        coded_height=height,
        display_width=width,
        display_height=height,
        source_fps_avg=f"{fps}/1",
        target_fps_num=fps,
        target_fps_den=1,
        duration_sec=duration_sec,
        total_frames=int(round(duration_sec * fps)),
        pix_fmt="yuv420p",
        has_audio=False,
    )


def _make_textured_moving_frames(
    n_frames: int,
    cx_norm_fn: Any,
    *,
    w: int = 320,
    h: int = 180,
    patch_r: int = 28,
) -> list[np.ndarray[Any, Any]]:
    """Build synthetic BGR frames containing a high-contrast textured square on a dim backdrop."""
    rng = np.random.default_rng(42)
    patch = rng.integers(80, 250, size=(2 * patch_r, 2 * patch_r, 3), dtype=np.uint8)
    frames: list[np.ndarray[Any, Any]] = []
    cy = h // 2
    for i in range(n_frames):
        canvas = np.full((h, w, 3), 24, dtype=np.uint8)
        cx = int(round(float(cx_norm_fn(i)) * w))
        x0 = max(0, cx - patch_r)
        y0 = max(0, cy - patch_r)
        x1 = min(w, cx + patch_r)
        y1 = min(h, cy + patch_r)
        px0 = x0 - (cx - patch_r)
        py0 = y0 - (cy - patch_r)
        canvas[y0:y1, x0:x1] = patch[py0 : py0 + (y1 - y0), px0 : px0 + (x1 - x0)]
        frames.append(canvas)
    return frames


@pytest.mark.unit
def test_clamp_slew_is_zero_phase_symmetric_and_strictly_lipschitz() -> None:
    """Reversing the input reverses clamp_slew output and every step obeys max_step."""
    arr = np.concatenate([np.full(20, 0.2), np.full(20, 0.8), np.full(20, 0.3)])
    max_step = 0.025
    fwd = clamp_slew(arr, max_step)
    rev = clamp_slew(arr[::-1], max_step)[::-1]

    np.testing.assert_allclose(fwd, rev, atol=1e-12)
    assert float(np.max(np.abs(np.diff(fwd)))) <= max_step + 1e-12
    # Step edge at index 19->20 must be centered (0.50), not delayed until after index 20.
    assert fwd[19] > 0.35
    assert fwd[20] < 0.65


@pytest.mark.unit
def test_responsive_preset_tracks_fast_crossover_without_clipping() -> None:
    """Updated RESPONSIVE preset (3.0 wc/s, symmetric slew) keeps a fast 2.8 wc/s swing framed."""
    assert PRESET_PARAMS[SmoothingPreset.RESPONSIVE].max_vel_wc_per_s == pytest.approx(3.0)
    fps = 25.0
    w_crop = (9.0 / 16.0) / (4096.0 / 2160.0)
    t = np.arange(0, 100) / fps
    # Sinusoid with peak speed ~2.8 wc/s (0.28 * 2*pi*0.47 ≈ 0.83 norm/s ≈ 2.8 wc/s)
    target = 0.5 + 0.28 * np.sin(2.0 * np.pi * 0.47 * t)
    solved = solve_shot_axis(target, w_crop, 0.0, 1.0, fps, SmoothingPreset.RESPONSIVE)
    assert float(np.max(np.abs(solved - target))) < 0.08


@pytest.mark.unit
def test_frame_index_midpoint_mapping_and_tiny_shot_fallback() -> None:
    """frame_index maps to start_offset + (k + 0.5) / sample_fps for 0 and non-zero offsets."""
    box = VideoBox1000(y_min=100, x_min=200, y_max=400, x_max=500)
    shot = ShotSegment(shot_id="s1", start_frame=50, end_frame=150, start_time=2.0, end_time=6.0)
    kfs = [VideoKeyframeOutput(frame_index=k, primary_box=box) for k in range(4)]

    mapped_1fps = _normalize_keyframe_times(kfs, shot, video_start_offset=2, sample_fps=1.0)
    assert [t for t, _ in mapped_1fps] == pytest.approx([2.5, 3.5, 4.5, 5.5])

    mapped_2fps = _normalize_keyframe_times(kfs, shot, video_start_offset=2, sample_fps=2.0)
    assert [t for t, _ in mapped_2fps] == pytest.approx([2.25, 2.75, 3.25, 3.75])

    # Tiny 0.25s shot sitting between 3-fps bin midpoints (0.167, 0.500) falls back to nearest.
    tiny = ShotSegment(shot_id="s2", start_frame=5, end_frame=11, start_time=0.20, end_time=0.45)
    assert _shot_sampled_frame_indices(tiny, 0, 3.0, 6) == [0]


@pytest.mark.unit
def test_fast_track_module_forbids_deprecated_gemini_params() -> None:
    """AST guard ensuring stage2_fast_track obeys Gemini 4+ parameter constraints."""
    src_file = Path(__file__).resolve().parents[2] / "worker" / "stages" / "stage2_fast_track.py"
    tree = ast.parse(src_file.read_text(encoding="utf-8"), filename=str(src_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in (
            "thinking_budget",
            "temperature",
            "top_p",
            "top_k",
            "response_schema",
        ):
            raise AssertionError(f"Forbidden Gemini 4+ kwarg '{node.arg}'")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "gemini-2." not in node.value
            assert "gemini-3." not in node.value
            assert node.value != "MINIMAL"


@pytest.mark.unit
def test_should_refine_shot_gating_matrix() -> None:
    """Refinement triggers only on fast or responsive TRACK_SUBJECT shots >= 0.8s."""
    cfg = Settings()
    prof = _make_profile(4.0, fps=25)
    box_a = NormalizedBox(x_min=0.40, y_min=0.20, x_max=0.60, y_max=0.70)
    box_b = NormalizedBox(x_min=0.42, y_min=0.20, x_max=0.62, y_max=0.70)
    box_far = NormalizedBox(x_min=0.55, y_min=0.20, x_max=0.75, y_max=0.70)

    slow_track = Track(
        track_id=1,
        shot_id="s1",
        kind=TrackKind.FACE,
        label="speaker",
        confidence=0.9,
        frames=[
            TrackFrame(
                frame_idx=12, time_sec=0.5, bbox=box_a, eye_anchor=NormalizedPoint(x=0.50, y=0.30)
            ),
            TrackFrame(
                frame_idx=62, time_sec=2.5, bbox=box_b, eye_anchor=NormalizedPoint(x=0.52, y=0.30)
            ),
        ],
    )
    fast_track = slow_track.model_copy(
        update={
            "frames": [
                TrackFrame(
                    frame_idx=12,
                    time_sec=0.5,
                    bbox=box_a,
                    eye_anchor=NormalizedPoint(x=0.50, y=0.30),
                ),
                TrackFrame(
                    frame_idx=37,
                    time_sec=1.5,
                    bbox=box_far,
                    eye_anchor=NormalizedPoint(x=0.65, y=0.30),
                ),
            ]
        }
    )
    shot = ShotSegment(
        shot_id="s1", start_frame=0, end_frame=100, start_time=0.0, end_time=4.0, motion_score=1.2
    )
    dec = ShotDecision(
        segment_id="seg_1",
        shot_id="s1",
        start_frame=0,
        end_frame=100,
        start_time=0.0,
        end_time=4.0,
        framing_mode=FramingMode.TRACK_SUBJECT,
        smoothing_preset=SmoothingPreset.CINEMATIC,
        primary_track_id=1,
    )

    # Slow track is skipped even under SPORTS_ACTION or high panning motion_score.
    assert not should_refine_shot(
        shot, dec, slow_track, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.AUTO_DIRECTOR, cfg
    )
    assert not should_refine_shot(
        shot, dec, slow_track, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.SPORTS_ACTION, cfg
    )
    assert not should_refine_shot(
        shot.model_copy(update={"motion_score": 8.0}),
        dec,
        slow_track,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.AUTO_DIRECTOR,
        cfg,
    )
    # RESPONSIVE entity with eye_ratio >= 0.5 stays eligible (guards against 1-fps aliasing).
    assert should_refine_shot(
        shot,
        dec.model_copy(update={"smoothing_preset": SmoothingPreset.RESPONSIVE}),
        slow_track,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.AUTO_DIRECTOR,
        cfg,
    )
    assert should_refine_shot(
        shot, dec, fast_track, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.AUTO_DIRECTOR, cfg
    )
    # Wide non-face track (0/2 or 1/10 eye ratio) is skipped; 4/5 close-up face stays eligible.
    wide_a = NormalizedBox(x_min=0.20, y_min=0.10, x_max=0.70, y_max=0.80)
    wide_b = NormalizedBox(x_min=0.35, y_min=0.10, x_max=0.85, y_max=0.80)
    mixed_frames = [
        TrackFrame(
            frame_idx=i * 10,
            time_sec=i * 0.4,
            bbox=wide_a if i % 2 == 0 else wide_b,
            eye_anchor=NormalizedPoint(x=0.45, y=0.30) if i == 0 else None,
        )
        for i in range(10)
    ]
    assert not should_refine_shot(
        shot,
        dec,
        slow_track.model_copy(update={"kind": TrackKind.OBJECT, "frames": mixed_frames}),
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.AUTO_DIRECTOR,
        cfg,
    )
    closeup_frames = [
        TrackFrame(
            frame_idx=i * 10,
            time_sec=i * 0.4,
            bbox=wide_a if i < 2 else wide_b,
            eye_anchor=None if i == 4 else NormalizedPoint(x=0.45 if i < 2 else 0.60, y=0.30),
        )
        for i in range(5)
    ]
    assert should_refine_shot(
        shot,
        dec,
        slow_track.model_copy(update={"frames": closeup_frames}),
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.AUTO_DIRECTOR,
        cfg,
    )
    # Tiny or already-2-fps non-face OBJECT tracks are skipped (preserves 2 fps HIGH ball tracks).
    tiny_obj = slow_track.model_copy(
        update={
            "kind": TrackKind.OBJECT,
            "frames": [
                TrackFrame(
                    frame_idx=0,
                    time_sec=0.0,
                    bbox=NormalizedBox(x_min=0.10, y_min=0.40, x_max=0.20, y_max=0.50),
                ),
                TrackFrame(
                    frame_idx=25,
                    time_sec=1.0,
                    bbox=NormalizedBox(x_min=0.50, y_min=0.40, x_max=0.60, y_max=0.50),
                ),
            ],
        }
    )
    assert not should_refine_shot(
        shot, dec, tiny_obj, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.SPORTS_ACTION, cfg
    )
    obj_2fps = slow_track.model_copy(
        update={
            "kind": TrackKind.OBJECT,
            "frames": [
                TrackFrame(frame_idx=0, time_sec=0.0, bbox=box_a),
                TrackFrame(frame_idx=12, time_sec=0.48, bbox=box_far),
            ],
        }
    )
    assert not should_refine_shot(
        shot.model_copy(update={"sample_fps": 2.0}),
        dec,
        obj_2fps,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.SPORTS_ACTION,
        cfg,
    )
    assert not should_refine_shot(
        shot, dec, obj_2fps, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.SPORTS_ACTION, cfg
    )
    # Single-frame CINEMATIC skipped; single-frame RESPONSIVE with eye_anchor accepted.
    single_eye = slow_track.model_copy(update={"frames": slow_track.frames[:1]})
    assert not should_refine_shot(
        shot, dec, single_eye, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.AUTO_DIRECTOR, cfg
    )
    assert should_refine_shot(
        shot,
        dec.model_copy(update={"smoothing_preset": SmoothingPreset.RESPONSIVE}),
        single_eye,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.AUTO_DIRECTOR,
        cfg,
    )
    # Switching between eye_anchor and bbox center without actual motion must not trigger.
    switch_track = slow_track.model_copy(
        update={
            "frames": [
                TrackFrame(
                    frame_idx=0,
                    time_sec=0.0,
                    bbox=NormalizedBox(x_min=0.35, y_min=0.20, x_max=0.65, y_max=0.70),
                    eye_anchor=NormalizedPoint(x=0.36, y=0.30),
                ),
                TrackFrame(
                    frame_idx=50,
                    time_sec=2.0,
                    bbox=NormalizedBox(x_min=0.35, y_min=0.20, x_max=0.65, y_max=0.70),
                    eye_anchor=None,
                ),
            ]
        }
    )
    assert not should_refine_shot(
        shot, dec, switch_track, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.AUTO_DIRECTOR, cfg
    )
    # Narrow active_rect with 1:1 output has fixed x and movable y; vertical jump must trigger.
    prof_hd = _make_profile(4.0, fps=25, width=1920, height=1080)
    narrow_shot = shot.model_copy(
        update={"active_rect": NormalizedBox(x_min=0.30, y_min=0.0, x_max=0.70, y_max=1.0)}
    )
    vert_track = slow_track.model_copy(
        update={
            "frames": [
                TrackFrame(
                    frame_idx=0,
                    time_sec=0.0,
                    bbox=NormalizedBox(x_min=0.40, y_min=0.10, x_max=0.60, y_max=0.30),
                    eye_anchor=NormalizedPoint(x=0.50, y=0.18),
                ),
                TrackFrame(
                    frame_idx=25,
                    time_sec=1.0,
                    bbox=NormalizedBox(x_min=0.40, y_min=0.45, x_max=0.60, y_max=0.65),
                    eye_anchor=NormalizedPoint(x=0.50, y=0.53),
                ),
            ]
        }
    )
    assert should_refine_shot(
        narrow_shot,
        dec,
        vert_track,
        prof_hd,
        TargetAspect.SQUARE_1_1,
        ContentPreset.AUTO_DIRECTOR,
        cfg,
    )
    assert not should_refine_shot(
        shot,
        dec.model_copy(update={"framing_mode": FramingMode.STATIC_CENTER}),
        fast_track,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.SPORTS_ACTION,
        cfg,
    )
    assert not should_refine_shot(
        shot.model_copy(update={"end_frame": 10, "end_time": 0.4}),
        dec,
        fast_track,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.SPORTS_ACTION,
        cfg,
    )
    assert not should_refine_shot(
        shot,
        dec,
        fast_track,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.SPORTS_ACTION,
        Settings(enable_fast_track_refinement=False),
    )


@pytest.mark.unit
def test_filmstrip_indices_render_and_rdp_simplification() -> None:
    """Indices include both endpoints, JPEG renders cleanly, and RDP enforces epsilon bound."""
    shot = ShotSegment(shot_id="s1", start_frame=0, end_frame=345, start_time=0.0, end_time=13.8)
    indices = select_filmstrip_frame_indices(shot, fps=25.0, sample_fps=2.0)
    assert indices[0] == 0
    assert indices[-1] == 344
    assert indices[1] == 12

    frames = {
        i: np.full((202, 384, 3), (20 * k) % 255, dtype=np.uint8) for k, i in enumerate(indices[:6])
    }
    jpg = render_filmstrip_jpeg(frames, indices[:6])
    assert jpg is not None
    img = Image.open(io.BytesIO(jpg))
    assert img.size == (4 * 384, 2 * 202)

    # Purely linear trajectory keeps only endpoints + pinned index.
    linear = [(i, 0.1 + 0.02 * i, 0.5) for i in range(21)]
    assert rdp_simplify_trajectory(linear, epsilon=0.005, pinned_indices={10}) == [0, 10, 20]

    # Curved trajectory keeps interior points so linear np.interp error stays <= epsilon.
    curved = [(i, 0.5 + 0.3 * np.sin(np.pi * i / 20.0), 0.5) for i in range(21)]
    kept = rdp_simplify_trajectory(curved, epsilon=0.005)
    kt = [curved[i][0] for i in kept]
    kx = [curved[i][1] for i in kept]
    recon = np.interp(np.arange(21), kt, kx)
    assert float(np.max(np.abs(recon - np.array([p[1] for p in curved])))) <= 0.005 + 1e-9


@pytest.mark.unit
def test_bidirectional_lk_tracks_smooth_curve_and_rejects_teleport() -> None:
    """Bidirectional PyrLK accurately recovers an arc peak and rejects inconsistent closure."""

    def cx_fn(i: int) -> float:
        return 0.30 + 0.35 * np.sin(np.pi * i / 12.0)

    bgr = _make_textured_moving_frames(13, cx_fn)
    grays = {i: cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for i, f in enumerate(bgr)}
    box = NormalizedBox(x_min=0.20, y_min=0.32, x_max=0.40, y_max=0.68)

    bridged, closure, accepted = bridge_anchors_bidirectional_lk(
        grays, 0, (0.30, 0.50), box, 12, (0.30, 0.50), box, track_head=True
    )
    assert accepted is True
    assert closure < 0.03
    # Linear interp between (0, 0.30) and (12, 0.30) stays at 0.30; LK must find the 0.65 peak.
    assert bridged[6][0] == pytest.approx(0.65, abs=0.03)

    # Wrong end anchor simulates an occlusion / lost lock -> closure gate rejects.
    _, bad_closure, bad_accepted = bridge_anchors_bidirectional_lk(
        grays, 0, (0.30, 0.50), box, 12, (0.80, 0.50), box, track_head=True
    )
    assert bad_accepted is False
    assert bad_closure > 0.08


@pytest.mark.unit
def test_isolated_outlier_anchor_pruned_via_skip_bridge() -> None:
    """A single misread middle tile is dropped when both adjacent bridges fail and skip passes."""

    def cx_fn(i: int) -> float:
        return 0.50 - 0.15 * np.sin(np.pi * i / 24.0)

    bgr = _make_textured_moving_frames(25, cx_fn)
    grays = {i: cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for i, f in enumerate(bgr)}
    box = NormalizedBox(x_min=0.40, y_min=0.32, x_max=0.60, y_max=0.68)
    bad_box = NormalizedBox(x_min=0.65, y_min=0.32, x_max=0.85, y_max=0.68)
    anchors = [
        _Anchor(0, box, NormalizedPoint(x=0.50, y=0.50)),
        _Anchor(12, bad_box, NormalizedPoint(x=0.75, y=0.50)),  # misread tile (true ~0.35)
        _Anchor(24, box, NormalizedPoint(x=0.50, y=0.50)),
    ]
    refined = _build_refined_track_frames(anchors, grays, fps=25.0)
    rf_f = [fr.frame_idx for fr in refined]
    rf_x = [fr.eye_anchor.x if fr.eye_anchor is not None else fr.bbox.center_x for fr in refined]
    assert float(np.interp(12, rf_f, rf_x)) == pytest.approx(0.35, abs=0.04)


@pytest.mark.unit
def test_refine_fast_tracks_end_to_end_and_stage0_tracking_proxy(tmp_path: Path) -> None:
    """Stage 0 builds track_proxy.mp4 only on high-motion video; refine_fast_tracks densifies."""

    # High-motion synthetic video (37 frames @ 25 fps -> 4 filmstrip tiles: 0, 12, 24, 36)
    def cx_fn(i: int) -> float:
        return 0.25 + 0.50 * (i / 36.0) + 0.10 * np.sin(2.0 * np.pi * i / 36.0)

    bgr_frames = _make_textured_moving_frames(37, cx_fn, w=640, h=360, patch_r=56)
    fast_mp4 = tmp_path / "fast.mp4"
    writer = cv2.VideoWriter(str(fast_mp4), cv2.VideoWriter_fourcc(*"mp4v"), 25.0, (640, 360))
    for fr in bgr_frames:
        writer.write(fr)
    writer.release()

    out_fast = tmp_path / "s0_fast"
    manifest = run_stage0(
        fast_mp4,
        output_dir=out_fast,
        job_id="job-fast",
        settings=Settings(fast_track_motion_threshold=3.0),
    )
    assert (out_fast / "track_proxy.mp4").is_file()
    assert manifest.shots[0].motion_score is not None
    assert manifest.shots[0].motion_score >= 3.0

    # Static clip skips track_proxy.mp4
    static_mp4 = tmp_path / "static.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x224466:s=320x180:r=25",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(static_mp4),
        ],
        check=True,
    )
    out_static = tmp_path / "s0_static"
    run_stage0(
        static_mp4, output_dir=out_static, settings=Settings(fast_track_motion_threshold=3.0)
    )
    assert not (out_static / "track_proxy.mp4").exists()

    # Run refine_fast_tracks using exact mock filmstrip answers (last tile absent -> skipped)
    shot = manifest.shots[0]
    coarse = Track(
        track_id=1,
        shot_id=shot.shot_id,
        kind=TrackKind.FACE,
        label="player",
        confidence=0.9,
        frames=[
            TrackFrame(
                frame_idx=0,
                time_sec=0.0,
                bbox=NormalizedBox(x_min=0.15, y_min=0.30, x_max=0.35, y_max=0.70),
                eye_anchor=NormalizedPoint(x=0.25, y=0.50),
                gaze_dir_x=0.4,
                lip_activity=0.7,
                speaking_score=0.85,
            )
        ],
    )
    dec = ShotDecision(
        segment_id="seg_1",
        shot_id=shot.shot_id,
        start_frame=shot.start_frame,
        end_frame=shot.end_frame,
        start_time=shot.start_time,
        end_time=shot.end_time,
        framing_mode=FramingMode.TRACK_SUBJECT,
        smoothing_preset=SmoothingPreset.RESPONSIVE,
        primary_track_id=1,
        rationale="Player drives right across frame.",
    )
    registry = TrackRegistry(
        job_id="job-fast", media=manifest.media, shots=manifest.shots, tracks=[coarse]
    )

    seen_payloads: list[dict[str, Any]] = []

    class _FakeModels:
        def generate_content(self, **kwargs: Any) -> Any:
            payload = json.loads(kwargs["contents"][-1])
            seen_payloads.append(payload)
            assert payload["shot_context"] == "Player drives right across frame."
            assert len(payload["prior_boxes_yxyx_1000"]) == len(payload["frame_indices"])
            assert payload["prior_boxes_yxyx_1000"][0] == [300, 150, 700, 350]
            tiles: list[FilmstripTileOutput] = []
            for f_idx in payload["frame_indices"]:
                if f_idx == shot.end_frame - 1:
                    tiles.append(
                        FilmstripTileOutput(
                            frame_idx=f_idx,
                            present=False,
                            y_min=0,
                            x_min=0,
                            y_max=1000,
                            x_max=1000,
                            face_cx=None,
                            face_cy=None,
                        )
                    )
                    continue
                cx = int(round(cx_fn(f_idx) * 1000))
                tiles.append(
                    FilmstripTileOutput(
                        frame_idx=f_idx,
                        present=True,
                        y_min=340,
                        x_min=max(0, cx - 90),
                        y_max=660,
                        x_max=min(1000, cx + 90),
                        face_cx=cx,
                        face_cy=500,
                    )
                )
            return SimpleNamespace(
                parsed=None,
                text=FilmstripBatchOutput(tiles=tiles).model_dump_json(),
                usage_metadata=SimpleNamespace(
                    prompt_token_count=800,
                    cached_content_token_count=0,
                    candidates_token_count=200,
                    thoughts_token_count=50,
                ),
            )

    refined, p_tok, c_tok, o_tok = refine_fast_tracks(
        manifest,
        registry,
        [dec],
        Settings(),
        preset=ContentPreset.AUTO_DIRECTOR,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        resolve_tracking_video=lambda: out_fast / "track_proxy.mp4",
        client_factory=lambda: SimpleNamespace(models=_FakeModels()),
    )
    assert (p_tok, c_tok, o_tok) == (800, 0, 250)
    assert seen_payloads
    rf = refined.tracks[0].frames
    assert len(rf) > 3
    assert rf[-1].frame_idx < shot.end_frame - 1  # absent last tile omitted (3/4 = 0.75 >= 0.70)
    assert all(fr.speaking_score == pytest.approx(0.85) for fr in rf)
    assert all(fr.gaze_dir_x == pytest.approx(0.4) for fr in rf)
    assert all(fr.lip_activity == pytest.approx(0.7) for fr in rf)


@pytest.mark.unit
def test_priors_omit_large_gaps_jumps_and_deduplicate() -> None:
    """Priors deduplicate preferring eye_anchor and emit None across >1.5s gaps or >1 wc jumps."""
    b_left = NormalizedBox(x_min=0.10, y_min=0.20, x_max=0.20, y_max=0.50)
    b_right = NormalizedBox(x_min=0.60, y_min=0.20, x_max=0.70, y_max=0.50)
    raw = [
        TrackFrame(frame_idx=0, time_sec=0.0, bbox=b_left),
        TrackFrame(
            frame_idx=0, time_sec=0.0, bbox=b_left, eye_anchor=NormalizedPoint(x=0.15, y=0.30)
        ),
        TrackFrame(frame_idx=20, time_sec=0.8, bbox=b_right),  # jump 0.50 > 0.3164
    ]
    dedup = _deduplicate_sorted_frames(raw)
    assert len(dedup) == 2
    assert dedup[0].eye_anchor is not None

    priors = _interpolate_coarse_priors(raw, [0, 10, 20, 70], fps=25.0, w_crop=0.3164)
    assert priors[0] == [200, 100, 500, 200]
    assert priors[1] is None  # inside large jump
    assert priors[2] == [200, 600, 500, 700]
    assert priors[3] is None  # 2.0s away from frame 20 (> 1.5s)


@pytest.mark.unit
def test_bidirectional_lk_rejects_unsupported_blank_frames() -> None:
    """Blank frames with <5 surviving features reject a bridge even when endpoints match."""
    bgr = _make_textured_moving_frames(13, lambda _: 0.50)
    grays = {i: cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for i, f in enumerate(bgr)}
    for i in range(4, 9):
        grays[i] = np.full_like(grays[0], 24)
    box = NormalizedBox(x_min=0.40, y_min=0.32, x_max=0.60, y_max=0.68)
    _, _, accepted = bridge_anchors_bidirectional_lk(
        grays, 0, (0.50, 0.50), box, 12, (0.50, 0.50), box, track_head=True
    )
    assert accepted is False


@pytest.mark.unit
def test_accept_refined_anchors_guardrails() -> None:
    """Pre-RDP gate checks presence, overlap, crop-unit divergence, and local non-eye width."""
    active = NormalizedBox(x_min=0.0, y_min=0.0, x_max=1.0, y_max=1.0)
    w_crop, h_crop = 0.3164, 1.0
    coarse = [
        TrackFrame(
            frame_idx=0,
            time_sec=0.0,
            bbox=NormalizedBox(x_min=0.20, y_min=0.30, x_max=0.36, y_max=0.60),
        ),
        TrackFrame(
            frame_idx=24,
            time_sec=0.96,
            bbox=NormalizedBox(x_min=0.30, y_min=0.30, x_max=0.46, y_max=0.60),
        ),
    ]
    good_anchors = [
        _Anchor(0, NormalizedBox(x_min=0.20, y_min=0.30, x_max=0.36, y_max=0.60), None),
        _Anchor(12, NormalizedBox(x_min=0.25, y_min=0.30, x_max=0.41, y_max=0.60), None),
        _Anchor(24, NormalizedBox(x_min=0.30, y_min=0.30, x_max=0.46, y_max=0.60), None),
    ]
    assert _accept_refined_anchors(coarse, good_anchors, 3, w_crop, h_crop, active)[0] is True
    # 2/3 = 0.667 < 0.70 rejected
    ok, rsn = _accept_refined_anchors(coarse, good_anchors[:2], 3, w_crop, h_crop, active)
    assert not ok and rsn.startswith("low_presence")
    # Zero overlap rejected
    no_ov = [_Anchor(50, good_anchors[0].box, None), _Anchor(62, good_anchors[1].box, None)]
    ok, rsn = _accept_refined_anchors(coarse, no_ov, 2, w_crop, h_crop, active)
    assert not ok and rsn == "no_overlap"
    # Median divergence > 0.40 w_crop (~0.127) rejected
    shifted = [
        _Anchor(0, NormalizedBox(x_min=0.40, y_min=0.30, x_max=0.56, y_max=0.60), None),
        _Anchor(12, NormalizedBox(x_min=0.45, y_min=0.30, x_max=0.61, y_max=0.60), None),
        _Anchor(24, NormalizedBox(x_min=0.50, y_min=0.30, x_max=0.66, y_max=0.60), None),
    ]
    ok, rsn = _accept_refined_anchors(coarse, shifted, 3, w_crop, h_crop, active)
    assert not ok and rsn.startswith("divergence")
    # Single overlapping anchor > 0.45 w_crop rejected
    ok, rsn = _accept_refined_anchors(coarse[:1], shifted, 3, w_crop, h_crop, active)
    assert not ok and rsn.startswith("single_divergence")
    # Local non-eye width explosion rejected even when 1 anchor has eye_anchor
    wide_box = NormalizedBox(x_min=0.10, y_min=0.30, x_max=0.60, y_max=0.60)  # w=0.50 > 1.25*0.3164
    mixed_wide = [
        _Anchor(0, wide_box, None),
        _Anchor(12, wide_box, None),
        _Anchor(24, good_anchors[2].box, NormalizedPoint(x=0.38, y=0.40)),
    ]
    ok, rsn = _accept_refined_anchors(coarse, mixed_wide, 3, w_crop, h_crop, active)
    assert not ok and rsn.startswith("width_growth")


@pytest.mark.unit
def test_refine_fast_tracks_preserves_tokens_tails_kind_and_skips_truncated(tmp_path: Path) -> None:
    """Verify truncated decode skip, parse-error token retention, tail retention, and kind rule."""
    prof = _make_profile(1.48, fps=25, width=640, height=360)
    shot = ShotSegment(shot_id="s1", start_frame=0, end_frame=37, start_time=0.0, end_time=1.48)
    manifest = MediaManifest(job_id="j", media=prof, shots=[shot])
    assert _crop_size_norm(prof, shot, TargetAspect.PORTRAIT_9_16)[0] == pytest.approx(
        (9.0 / 16.0) / (640.0 / 360.0)
    )
    coarse = Track(
        track_id=1,
        shot_id="s1",
        kind=TrackKind.PERSON,
        label="runner",
        confidence=0.9,
        frames=[
            TrackFrame(
                frame_idx=0,
                time_sec=0.0,
                bbox=NormalizedBox(x_min=0.20, y_min=0.30, x_max=0.36, y_max=0.65),
                speaking_score=0.6,
            ),
            TrackFrame(
                frame_idx=36,
                time_sec=1.44,
                bbox=NormalizedBox(x_min=0.50, y_min=0.30, x_max=0.66, y_max=0.65),
                speaking_score=0.6,
            ),
        ],
    )
    dec = ShotDecision(
        segment_id="seg_1",
        shot_id="s1",
        start_frame=0,
        end_frame=37,
        start_time=0.0,
        end_time=1.48,
        framing_mode=FramingMode.TRACK_SUBJECT,
        smoothing_preset=SmoothingPreset.RESPONSIVE,
        primary_track_id=1,
    )
    registry = TrackRegistry(job_id="j", media=prof, shots=[shot], tracks=[coarse])

    # 1. Truncated video (only 10 frames for a 37-frame shot) -> skipped with 0 API calls.
    short_mp4 = tmp_path / "short.mp4"
    w = cv2.VideoWriter(str(short_mp4), cv2.VideoWriter_fourcc(*"mp4v"), 25.0, (640, 360))
    for fr in _make_textured_moving_frames(10, lambda _: 0.3, w=640, h=360):
        w.write(fr)
    w.release()
    calls = 0

    class _CountingFail:
        def generate_content(self, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            return SimpleNamespace(
                parsed=None,
                text="{not valid json",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=100,
                    cached_content_token_count=10,
                    candidates_token_count=20,
                    thoughts_token_count=5,
                ),
            )

    out_reg, pt, ct, ot = refine_fast_tracks(
        manifest,
        registry,
        [dec],
        Settings(),
        preset=ContentPreset.AUTO_DIRECTOR,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        resolve_tracking_video=lambda: short_mp4,
        client_factory=lambda: SimpleNamespace(models=_CountingFail()),
    )
    assert calls == 0
    assert (pt, ct, ot) == (0, 0, 0)
    assert out_reg.tracks[0] == coarse

    # 2. Full video + invalid JSON -> coarse kept, but tokens from both retry attempts preserved.
    full_mp4 = tmp_path / "full.mp4"
    w = cv2.VideoWriter(str(full_mp4), cv2.VideoWriter_fourcc(*"mp4v"), 25.0, (640, 360))
    for fr in _make_textured_moving_frames(37, lambda i: 0.28 + 0.30 * (i / 36.0), w=640, h=360):
        w.write(fr)
    w.release()
    out_reg, pt, ct, ot = refine_fast_tracks(
        manifest,
        registry,
        [dec],
        Settings(),
        preset=ContentPreset.AUTO_DIRECTOR,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        resolve_tracking_video=lambda: full_mp4,
        client_factory=lambda: SimpleNamespace(models=_CountingFail()),
    )
    assert calls == 2
    assert (pt, ct, ot) == (200, 20, 50)
    assert out_reg.tracks[0] == coarse

    # 3. Accepted 3/4 tiles with only 1/3 eye -> trailing coarse f36 retained, kind stays PERSON.
    class _PartialEyeModels:
        def generate_content(self, **kwargs: Any) -> Any:
            payload = json.loads(kwargs["contents"][-1])
            tiles = []
            for fi in payload["frame_indices"]:
                if fi == 36:
                    tiles.append(
                        FilmstripTileOutput(
                            frame_idx=fi,
                            present=False,
                            y_min=0,
                            x_min=0,
                            y_max=1000,
                            x_max=1000,
                            face_cx=None,
                            face_cy=None,
                        )
                    )
                else:
                    cx = int(round((0.28 + 0.30 * (fi / 36.0)) * 1000))
                    tiles.append(
                        FilmstripTileOutput(
                            frame_idx=fi,
                            present=True,
                            y_min=300,
                            x_min=cx - 80,
                            y_max=650,
                            x_max=cx + 80,
                            face_cx=cx if fi == 0 else None,
                            face_cy=380 if fi == 0 else None,
                        )
                    )
            return SimpleNamespace(
                parsed=None,
                text=FilmstripBatchOutput(tiles=tiles).model_dump_json(),
                usage_metadata=SimpleNamespace(
                    prompt_token_count=50,
                    cached_content_token_count=0,
                    candidates_token_count=10,
                    thoughts_token_count=0,
                ),
            )

    out_reg, _, _, _ = refine_fast_tracks(
        manifest,
        registry,
        [dec],
        Settings(),
        preset=ContentPreset.AUTO_DIRECTOR,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        resolve_tracking_video=lambda: full_mp4,
        client_factory=lambda: SimpleNamespace(models=_PartialEyeModels()),
    )
    assert out_reg.tracks[0].kind == TrackKind.PERSON  # 1/3 < 0.50 -> not promoted to FACE
    assert out_reg.tracks[0].frames[-1].frame_idx == 36  # trailing coarse frame retained
