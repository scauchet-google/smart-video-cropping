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
    _Anchor,
    _build_refined_track_frames,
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

    assert not should_refine_shot(
        shot, dec, slow_track, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.AUTO_DIRECTOR, cfg
    )
    assert should_refine_shot(
        shot, dec, slow_track, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.SPORTS_ACTION, cfg
    )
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
        shot.model_copy(update={"motion_score": 8.0}),
        dec,
        slow_track,
        prof,
        TargetAspect.PORTRAIT_9_16,
        ContentPreset.AUTO_DIRECTOR,
        cfg,
    )
    assert should_refine_shot(
        shot, dec, fast_track, prof, TargetAspect.PORTRAIT_9_16, ContentPreset.AUTO_DIRECTOR, cfg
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

    # High-motion synthetic video (25 frames @ 25 fps, sweeping textured patch)
    def cx_fn(i: int) -> float:
        return 0.25 + 0.50 * (i / 24.0) + 0.12 * np.sin(2.0 * np.pi * i / 24.0)

    bgr_frames = _make_textured_moving_frames(25, cx_fn, w=640, h=360, patch_r=56)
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
    )
    registry = TrackRegistry(
        job_id="job-fast", media=manifest.media, shots=manifest.shots, tracks=[coarse]
    )

    class _FakeModels:
        def generate_content(self, **kwargs: Any) -> Any:
            payload = json.loads(kwargs["contents"][-1])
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
    rf = refined.tracks[0].frames
    assert len(rf) > 2
    assert rf[-1].frame_idx < shot.end_frame - 1  # absent last tile omitted
