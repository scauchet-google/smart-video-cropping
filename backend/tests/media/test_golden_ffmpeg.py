from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from app.models.contracts import (
    FramingMode,
    FramingPlan,
    ManualCropKeyframe,
    MediaManifest,
    NormalizedBox,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
)


def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"ffmpeg failed ({proc.returncode}): {proc.stderr}"


def _ffprobe_json(path: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    data: dict[str, Any] = json.loads(proc.stdout)
    return data


def _mp4_top_atoms(path: Path) -> list[str]:
    atoms: list[str] = []
    with path.open("rb") as fp:
        fp.seek(0, 2)
        end = fp.tell()
        pos = 0
        while pos + 8 <= end:
            fp.seek(pos)
            hdr = fp.read(8)
            size, typ = struct.unpack(">I4s", hdr)
            if size == 1:
                size = struct.unpack(">Q", fp.read(8))[0]
            elif size == 0:
                size = end - pos
            atoms.append(typ.decode("latin1"))
            if size < 8:
                break
            pos += size
    return atoms


def _assert_bt709_faststart_mp4(
    path: Path,
    *,
    expect_w: int = 1080,
    expect_h: int = 1920,
    expect_audio: bool = True,
) -> dict[str, Any]:
    assert path.exists() and path.stat().st_size > 1024
    atoms = _mp4_top_atoms(path)
    assert "moov" in atoms and "mdat" in atoms
    assert atoms.index("moov") < atoms.index("mdat"), f"Missing +faststart: {atoms}"

    info = _ffprobe_json(path)
    v_streams = [s for s in info["streams"] if s["codec_type"] == "video"]
    a_streams = [s for s in info["streams"] if s["codec_type"] == "audio"]
    assert len(v_streams) == 1
    vs = v_streams[0]
    assert vs["width"] == expect_w and vs["height"] == expect_h
    assert vs["width"] % 2 == 0 and vs["height"] % 2 == 0
    assert vs["pix_fmt"] == "yuv420p"
    assert vs.get("color_space") == "bt709"
    assert vs.get("color_transfer") == "bt709"
    assert vs.get("color_primaries") == "bt709"
    assert vs.get("color_range") == "tv"

    if expect_audio:
        assert len(a_streams) == 1
        assert a_streams[0]["codec_name"] == "aac"
    else:
        assert len(a_streams) == 0
    return info


def _build_synthetic_track(
    track_id: int,
    shot: ShotSegment,
    fps: float,
    *,
    cx_start: float,
    cx_end: float,
    cy: float = 0.45,
    speaking_fn: Any = None,
) -> Track:
    n = shot.frame_count
    frames: list[TrackFrame] = []
    for i in range(n):
        frac = i / max(1, n - 1)
        cx = cx_start + (cx_end - cx_start) * frac
        spk = float(speaking_fn(i, n)) if speaking_fn is not None else 0.85
        frames.append(
            TrackFrame(
                frame_idx=shot.start_frame + i,
                time_sec=(shot.start_frame + i) / fps,
                bbox=NormalizedBox(
                    x_min=max(0.0, cx - 0.08),
                    y_min=max(0.0, cy - 0.15),
                    x_max=min(1.0, cx + 0.08),
                    y_max=min(1.0, cy + 0.15),
                ),
                speaking_score=spk,
            )
        )
    return Track(
        track_id=track_id,
        shot_id=shot.shot_id,
        kind=TrackKind.FACE,
        label=f"Subject {track_id}",
        confidence=0.95,
        frames=frames,
    )


def _read_middle_frame_bgr(path: Path) -> np.ndarray:
    cap = cv2.VideoCapture(str(path))
    try:
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, total // 2))
        ok, frame = cap.read()
        assert ok and frame is not None
        return frame
    finally:
        cap.release()


# ---------------------------------------------------------------------------
# Case 1 — 1080p SDR TRACK_SUBJECT
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_01_1080p_sdr_track_subject(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import run_stage0
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    src = tmp_path / "sdr_1080p.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=1.5:size=1920x1080:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.5:sample_rate=48000",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(src),
        ]
    )

    manifest = run_stage0(src)
    assert manifest.media.display_width == 1920
    assert manifest.media.display_height == 1080
    assert manifest.media.has_audio is True
    assert manifest.media.is_hdr is False

    shot = manifest.shots[0]
    track = _build_synthetic_track(1, shot, manifest.media.target_fps, cx_start=0.30, cx_end=0.70)
    registry = TrackRegistry(
        job_id=manifest.job_id, media=manifest.media, shots=manifest.shots, tracks=[track]
    )
    plan = FramingPlan(
        job_id=manifest.job_id,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        segments=[
            ShotDecision(
                segment_id=f"seg_{idx + 1}",
                shot_id=s.shot_id,
                start_frame=s.start_frame,
                end_frame=s.end_frame,
                start_time=s.start_time,
                end_time=s.end_time,
                framing_mode=FramingMode.TRACK_SUBJECT if idx == 0 else FramingMode.STATIC_CENTER,
                primary_track_id=1 if idx == 0 else None,
            )
            for idx, s in enumerate(manifest.shots)
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / "out_sdr.mp4"
    render_video(src, out, manifest, solved)
    _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=True)


# ---------------------------------------------------------------------------
# Case 2 — SPLIT_SCREEN_2UP, FIT_WIDTH_BLUR_PAD, STATIC_CENTER, MANUAL_CROP, SPEAKER_CUT
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_02_all_remaining_framing_modes(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import probe_media
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    src = tmp_path / "modes_720p.mp4"
    # 5 seconds @ 24fps = 120 frames, bright colorful testsrc2 + audio
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=5:size=1280x720:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=520:duration=5:sample_rate=48000",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(src),
        ]
    )
    profile = probe_media(src)
    shots = [
        ShotSegment(
            shot_id=f"shot_{i + 1:04d}",
            start_frame=i * 24,
            end_frame=(i + 1) * 24,
            start_time=float(i),
            end_time=float(i + 1),
        )
        for i in range(5)
    ]
    manifest = MediaManifest(job_id="job-modes", media=profile, shots=shots)

    t_split_1 = _build_synthetic_track(1, shots[0], 24.0, cx_start=0.25, cx_end=0.25)
    t_split_2 = _build_synthetic_track(2, shots[0], 24.0, cx_start=0.75, cx_end=0.75)
    t_cut_1 = _build_synthetic_track(
        3,
        shots[4],
        24.0,
        cx_start=0.25,
        cx_end=0.25,
        speaking_fn=lambda i, n: 0.9 if i < 12 else 0.1,
    )
    t_cut_2 = _build_synthetic_track(
        4,
        shots[4],
        24.0,
        cx_start=0.75,
        cx_end=0.75,
        speaking_fn=lambda i, n: 0.1 if i < 12 else 0.9,
    )
    registry = TrackRegistry(
        job_id="job-modes",
        media=profile,
        shots=shots,
        tracks=[t_split_1, t_split_2, t_cut_1, t_cut_2],
    )
    plan = FramingPlan(
        job_id="job-modes",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id=shots[0].shot_id,
                start_frame=0,
                end_frame=24,
                start_time=0.0,
                end_time=1.0,
                framing_mode=FramingMode.SPLIT_SCREEN_2UP,
                primary_track_id=1,
                secondary_track_id=2,
            ),
            ShotDecision(
                segment_id="seg_2",
                shot_id=shots[1].shot_id,
                start_frame=24,
                end_frame=48,
                start_time=1.0,
                end_time=2.0,
                framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
                blur_intensity=0.8,
            ),
            ShotDecision(
                segment_id="seg_3",
                shot_id=shots[2].shot_id,
                start_frame=48,
                end_frame=72,
                start_time=2.0,
                end_time=3.0,
                framing_mode=FramingMode.STATIC_CENTER,
            ),
            ShotDecision(
                segment_id="seg_4",
                shot_id=shots[3].shot_id,
                start_frame=72,
                end_frame=96,
                start_time=3.0,
                end_time=4.0,
                framing_mode=FramingMode.MANUAL_CROP,
                manual_keyframes=[
                    ManualCropKeyframe(frame_idx=72, time_sec=3.0, cx=0.30, cy=0.50, zoom=1.0),
                    ManualCropKeyframe(frame_idx=95, time_sec=3.95, cx=0.70, cy=0.50, zoom=1.2),
                ],
            ),
            ShotDecision(
                segment_id="seg_5",
                shot_id=shots[4].shot_id,
                start_frame=96,
                end_frame=120,
                start_time=4.0,
                end_time=5.0,
                framing_mode=FramingMode.SPEAKER_CUT,
                primary_track_id=3,
                secondary_track_id=4,
            ),
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / "out_modes.mp4"
    render_video(src, out, manifest, solved)
    _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=True)

    # Verify SPLIT_SCREEN_2UP divider band around y=960 on frame 12
    cap = cv2.VideoCapture(str(out))
    try:
        cap.set(cv2.CAP_PROP_POS_FRAMES, 12)
        ok, frame = cap.read()
        assert ok and frame is not None
        mid_row_mean = float(np.mean(frame[959:961, :, :]))
        assert mid_row_mean < 45.0, f"Expected dark split divider near y=960, got {mid_row_mean}"
    finally:
        cap.release()


# ---------------------------------------------------------------------------
# Case 3 — 10-bit HDR10 PQ + Untagged HDR -> BT.709 SDR
# ---------------------------------------------------------------------------


@pytest.mark.media
@pytest.mark.parametrize("tagged", [True, False])
def test_golden_03_hdr10_pq_and_untagged_hdr_to_bt709(tmp_path: Path, tagged: bool) -> None:
    from worker.stages.stage0_probe import probe_media
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    src = tmp_path / f"hdr_{'tagged' if tagged else 'untagged'}.mp4"
    vf = (
        "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv"
        if tagged
        else "format=yuv420p10le"
    )
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=1:size=1280x720:rate=24",
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p10le",
            str(src),
        ]
    )

    profile = probe_media(src)
    if tagged:
        assert profile.is_hdr is True
    else:
        # Force is_hdr=True on untagged 10-bit clip to prove setparams-before-zscale never crashes
        profile = profile.model_copy(update={"is_hdr": True})

    shot = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=profile.total_frames,
        start_time=0.0,
        end_time=profile.duration_sec,
    )
    manifest = MediaManifest(job_id="job-hdr", media=profile, shots=[shot])
    registry = TrackRegistry(job_id="job-hdr", media=profile, shots=[shot], tracks=[])
    plan = FramingPlan(
        job_id="job-hdr",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=shot.end_frame,
                start_time=0.0,
                end_time=shot.end_time,
                framing_mode=FramingMode.STATIC_CENTER,
            )
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / f"out_hdr_{tagged}.mp4"
    render_video(src, out, manifest, solved)
    _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=False)


# ---------------------------------------------------------------------------
# Case 4 — Baked-In Pillarbox Black Bars (cropdetect Clamping)
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_04_baked_pillarbox_cropdetect(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import detect_active_rect, probe_media
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    src = tmp_path / "pillarbox_720p.mp4"
    # 880x720 bright source padded symmetrically into 1280x720 (200px black bars left & right)
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "color=c=0x44aaee:s=880x720:d=1.5:r=24",
            "-vf",
            "pad=1280:720:200:0:black",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ]
    )

    profile = probe_media(src)
    active_rect = detect_active_rect(src, profile)
    assert active_rect.x_min >= 0.12, f"Left pillarbox not detected: {active_rect}"
    assert active_rect.x_max <= 0.88, f"Right pillarbox not detected: {active_rect}"

    shot = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=profile.total_frames,
        start_time=0.0,
        end_time=profile.duration_sec,
        active_rect=active_rect,
    )
    # Track placed near the left black bar — solver must clamp crop inside active_rect
    track = _build_synthetic_track(1, shot, 24.0, cx_start=0.17, cx_end=0.17)
    manifest = MediaManifest(job_id="job-pillar", media=profile, shots=[shot])
    registry = TrackRegistry(job_id="job-pillar", media=profile, shots=[shot], tracks=[track])
    plan = FramingPlan(
        job_id="job-pillar",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=shot.end_frame,
                start_time=0.0,
                end_time=shot.end_time,
                framing_mode=FramingMode.TRACK_SUBJECT,
                primary_track_id=1,
            )
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / "out_pillar.mp4"
    render_video(src, out, manifest, solved)
    _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=False)

    # Confirm left edge of rendered output has no solid black bar leakage
    mid = _read_middle_frame_bgr(out)
    left_strip_luma = float(np.mean(mid[:, :40, :]))
    assert left_strip_luma > 35.0, f"Black pillarbox leaked into left edge: luma={left_strip_luma}"


# ---------------------------------------------------------------------------
# Case 5 — VFR + Opus Audio Transcode & A/V Sync (<= 20ms-40ms)
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_05_vfr_and_opus_audio_sync(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import run_stage0
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    src = tmp_path / "opus_clip.mkv"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=2.0:size=1280x720:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2.0:sample_rate=48000",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "libopus",
            "-b:a",
            "96k",
            str(src),
        ]
    )

    manifest = run_stage0(src)
    assert manifest.media.has_audio is True
    assert manifest.media.audio_codec == "opus"

    registry = TrackRegistry(
        job_id=manifest.job_id, media=manifest.media, shots=manifest.shots, tracks=[]
    )
    plan = FramingPlan(
        job_id=manifest.job_id,
        segments=[
            ShotDecision(
                segment_id=f"seg_{i + 1}",
                shot_id=s.shot_id,
                start_frame=s.start_frame,
                end_frame=s.end_frame,
                start_time=s.start_time,
                end_time=s.end_time,
                framing_mode=FramingMode.STATIC_CENTER,
            )
            for i, s in enumerate(manifest.shots)
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / "out_opus.mp4"
    render_video(src, out, manifest, solved)
    info = _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=True)

    vs = next(s for s in info["streams"] if s["codec_type"] == "video")
    aus = next(s for s in info["streams"] if s["codec_type"] == "audio")
    v_dur = float(vs["duration"])
    a_dur = float(aus["duration"])
    assert abs(v_dur - a_dur) <= 0.045, f"A/V duration drift too large: v={v_dur}, a={a_dur}"
    assert abs(float(vs.get("start_time", 0.0))) <= 0.02


# ---------------------------------------------------------------------------
# Case 6 — Silent Audio-Less MP4
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_06_silent_audio_less_mp4(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import run_stage0
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    src = tmp_path / "silent_720p.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=1.5:size=1280x720:rate=24",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ]
    )

    manifest = run_stage0(src)
    assert manifest.media.has_audio is False
    assert manifest.media.audio_codec is None

    registry = TrackRegistry(
        job_id=manifest.job_id, media=manifest.media, shots=manifest.shots, tracks=[]
    )
    plan = FramingPlan(
        job_id=manifest.job_id,
        segments=[
            ShotDecision(
                segment_id=f"seg_{i + 1}",
                shot_id=s.shot_id,
                start_frame=s.start_frame,
                end_frame=s.end_frame,
                start_time=s.start_time,
                end_time=s.end_time,
                framing_mode=FramingMode.STATIC_CENTER,
            )
            for i, s in enumerate(manifest.shots)
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / "out_silent.mp4"
    render_video(src, out, manifest, solved)
    _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=False)


# ---------------------------------------------------------------------------
# Case 7 — 90-Degree Rotated Mobile Clip
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_07_rotated_90_deg_mobile_clip(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import run_stage0
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    raw = tmp_path / "raw_1280x720.mp4"
    src = tmp_path / "rotated_90.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=1.0:size=1280x720:rate=24",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(raw),
        ]
    )
    _run_ffmpeg(["-display_rotation", "90", "-i", str(raw), "-c", "copy", str(src)])

    manifest = run_stage0(src)
    assert abs(manifest.media.rotation_deg) in (90, 270)
    assert manifest.media.display_width == 720
    assert manifest.media.display_height == 1280
    assert manifest.media.narrow_source is True

    registry = TrackRegistry(
        job_id=manifest.job_id, media=manifest.media, shots=manifest.shots, tracks=[]
    )
    plan = FramingPlan(
        job_id=manifest.job_id,
        segments=[
            ShotDecision(
                segment_id=f"seg_{i + 1}",
                shot_id=s.shot_id,
                start_frame=s.start_frame,
                end_frame=s.end_frame,
                start_time=s.start_time,
                end_time=s.end_time,
                framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
            )
            for i, s in enumerate(manifest.shots)
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / "out_rot.mp4"
    render_video(src, out, manifest, solved)
    _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=False)


# ---------------------------------------------------------------------------
# Case 8 — yuv444p Even-Width Regression (Crashed V2 libx264 rc=187)
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_08_yuv444p_even_width_no_libx264_crash(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import run_stage0
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    src = tmp_path / "yuv444p_720p.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=1.0:size=1280x720:rate=24",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv444p",
            str(src),
        ]
    )

    manifest = run_stage0(src)
    assert manifest.media.pix_fmt == "yuv444p"

    registry = TrackRegistry(
        job_id=manifest.job_id, media=manifest.media, shots=manifest.shots, tracks=[]
    )
    plan = FramingPlan(
        job_id=manifest.job_id,
        segments=[
            ShotDecision(
                segment_id=f"seg_{i + 1}",
                shot_id=s.shot_id,
                start_frame=s.start_frame,
                end_frame=s.end_frame,
                start_time=s.start_time,
                end_time=s.end_time,
                framing_mode=FramingMode.STATIC_CENTER,
            )
            for i, s in enumerate(manifest.shots)
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    out = tmp_path / "out_444.mp4"
    render_video(src, out, manifest, solved)
    _assert_bt709_faststart_mp4(out, expect_w=1080, expect_h=1920, expect_audio=False)


# ---------------------------------------------------------------------------
# Case 9 — >100 Keyframes (Crashed V2 av_expr at >=96) + Map-Reduce Concat
# ---------------------------------------------------------------------------


@pytest.mark.media
def test_golden_09_over_100_keyframes_and_mapreduce_concat(tmp_path: Path) -> None:
    from worker.stages.stage0_probe import probe_media
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import concat_and_mux_audio, render_video

    src = tmp_path / "long_150f.mp4"
    # 5 seconds @ 30fps = 150 frames (> 96 V2 av_expr crash limit!)
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=duration=5.0:size=1280x720:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=5.0:sample_rate=48000",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(src),
        ]
    )

    profile = probe_media(src)
    s1 = ShotSegment(shot_id="shot_0001", start_frame=0, end_frame=75, start_time=0.0, end_time=2.5)
    s2 = ShotSegment(
        shot_id="shot_0002", start_frame=75, end_frame=150, start_time=2.5, end_time=5.0
    )
    manifest = MediaManifest(job_id="job-150f", media=profile, shots=[s1, s2])
    t1 = _build_synthetic_track(1, s1, 30.0, cx_start=0.25, cx_end=0.75)
    t2 = _build_synthetic_track(2, s2, 30.0, cx_start=0.75, cx_end=0.25)
    registry = TrackRegistry(job_id="job-150f", media=profile, shots=[s1, s2], tracks=[t1, t2])
    plan = FramingPlan(
        job_id="job-150f",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=75,
                start_time=0.0,
                end_time=2.5,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.RESPONSIVE,
                primary_track_id=1,
            ),
            ShotDecision(
                segment_id="seg_2",
                shot_id="shot_0002",
                start_frame=75,
                end_frame=150,
                start_time=2.5,
                end_time=5.0,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.RESPONSIVE,
                primary_track_id=2,
            ),
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    assert sum(len(seg.preview_path) for seg in solved.segments) == 150

    # 9a. Single-pass render across all 150 keyframes
    out_single = tmp_path / "out_150f_single.mp4"
    render_video(src, out_single, manifest, solved)
    single_info = _assert_bt709_faststart_mp4(
        out_single, expect_w=1080, expect_h=1920, expect_audio=True
    )
    single_frames = int(
        next(s for s in single_info["streams"] if s["codec_type"] == "video")["nb_frames"]
    )
    assert single_frames == 150

    # 9b. Shot-aligned 2-chunk Map-Reduce render + lossless concat + single-pass audio mux
    chunk0 = tmp_path / "chunk_0000.mp4"
    chunk1 = tmp_path / "chunk_0001.mp4"
    render_video(src, chunk0, manifest, solved, start_shot_idx=0, end_shot_idx=1, video_only=True)
    render_video(src, chunk1, manifest, solved, start_shot_idx=1, end_shot_idx=2, video_only=True)

    out_mr = tmp_path / "out_150f_mapreduce.mp4"
    concat_and_mux_audio([chunk0, chunk1], src, out_mr, profile)
    mr_info = _assert_bt709_faststart_mp4(out_mr, expect_w=1080, expect_h=1920, expect_audio=True)
    mr_vs = next(s for s in mr_info["streams"] if s["codec_type"] == "video")
    mr_as = next(s for s in mr_info["streams"] if s["codec_type"] == "audio")
    assert int(mr_vs["nb_frames"]) == 150
    assert abs(float(mr_vs["duration"]) - float(mr_as["duration"])) <= 0.045
