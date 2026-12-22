from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any

from scenedetect import AdaptiveDetector, SceneManager, ThresholdDetector, open_video

from app.models.contracts import (
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    ShotSegment,
    TargetAspect,
)

logger = logging.getLogger(__name__)

_STANDARD_FPS: tuple[tuple[int, int], ...] = (
    (24000, 1001),
    (24, 1),
    (25, 1),
    (30000, 1001),
    (30, 1),
    (50, 1),
    (60000, 1001),
    (60, 1),
)

_CROPDETECT_RE = re.compile(r"crop=(\d+):(\d+):(\d+):(\d+)")
_HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
_HDR_PIX_FMT_TOKENS = ("10le", "10be", "12le", "12be", "p010", "p016")


def _resolve_binary(name: str) -> str:
    resolved = shutil.which(name)
    if resolved is None:
        raise RuntimeError(f"Required media binary '{name}' not found on PATH.")
    return resolved


def _parse_fraction(raw: str | None) -> Fraction:
    if not raw or raw in ("0/0", "N/A", "unknown"):
        return Fraction(0, 1)
    try:
        frac = Fraction(raw)
        return frac if frac > 0 else Fraction(0, 1)
    except (ValueError, ZeroDivisionError):
        return Fraction(0, 1)


def _parse_sar(raw: str | None) -> tuple[int, int]:
    if not raw or raw in ("0:1", "0:0", "N/A", "unknown"):
        return (1, 1)
    parts = raw.split(":")
    if len(parts) != 2:
        return (1, 1)
    try:
        num = int(parts[0])
        den = int(parts[1])
        if num > 0 and den > 0:
            return (num, den)
    except ValueError:
        pass
    return (1, 1)


def _extract_rotation_deg(video_stream: dict[str, Any]) -> int:
    side_data_list = video_stream.get("side_data_list")
    if isinstance(side_data_list, list):
        for item in side_data_list:
            if isinstance(item, dict) and "rotation" in item:
                try:
                    return int(round(float(item["rotation"]))) % 360
                except (TypeError, ValueError):
                    pass
    tags = video_stream.get("tags")
    if isinstance(tags, dict) and "rotate" in tags:
        try:
            return int(round(float(tags["rotate"]))) % 360
        except (TypeError, ValueError):
            pass
    return 0


def _select_target_fps(avg_fps: Fraction, r_fps: Fraction) -> tuple[int, int]:
    base = float(avg_fps) if avg_fps > 0 else float(r_fps)
    if base <= 0.0:
        return (30, 1)
    if base > 60.5:
        return (60, 1)
    if base < 20.0:
        return (max(1, round(base)), 1)

    best_num, best_den = min(
        _STANDARD_FPS,
        key=lambda pair: abs((pair[0] / pair[1]) - base),
    )
    if abs((best_num / best_den) - base) / base <= 0.02:
        return (best_num, best_den)
    return (max(1, round(base)), 1)


def _count_packets_duration(input_path: Path, target_fps: float) -> float:
    ffprobe = _resolve_binary("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-select_streams",
        "V:0",
        "-count_packets",
        "-show_entries",
        "stream=nb_read_packets",
        "-of",
        "csv=p=0",
        str(input_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode == 0 and proc.stdout.strip().isdigit():
        packets = int(proc.stdout.strip())
        if packets > 0 and target_fps > 0:
            return packets / target_fps
    return 0.0


def probe_media(input_path: Path) -> MediaProfile:
    """Inspect a local video file via ffprobe and compute normalized MediaProfile."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Input media file not found: {input_path}")

    ffprobe = _resolve_binary("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(input_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed (rc={proc.returncode}): {proc.stderr.strip()}")

    payload: dict[str, Any] = json.loads(proc.stdout)
    streams: list[dict[str, Any]] = payload.get("streams", [])
    fmt: dict[str, Any] = payload.get("format", {})

    video_stream: dict[str, Any] | None = None
    audio_stream: dict[str, Any] | None = None
    for stream in streams:
        codec_type = stream.get("codec_type")
        if codec_type == "video" and video_stream is None:
            disposition = stream.get("disposition", {})
            if isinstance(disposition, dict) and int(disposition.get("attached_pic", 0)) == 1:
                continue
            video_stream = stream
        elif codec_type == "audio" and audio_stream is None:
            audio_stream = stream

    if video_stream is None:
        raise ValueError("INVALID_MEDIA_NO_VIDEO: input contains no non-thumbnail video stream.")

    coded_w = int(video_stream.get("width", 0))
    coded_h = int(video_stream.get("height", 0))
    if coded_w <= 0 or coded_h <= 0:
        raise ValueError(f"INVALID_MEDIA_DIMENSIONS: invalid coded size {coded_w}x{coded_h}.")

    rotation_deg = _extract_rotation_deg(video_stream)
    sar_num, sar_den = _parse_sar(video_stream.get("sample_aspect_ratio"))

    if rotation_deg in (90, 270):
        raw_disp_w, raw_disp_h = coded_h, coded_w
        eff_sar_num, eff_sar_den = sar_den, sar_num
    else:
        raw_disp_w, raw_disp_h = coded_w, coded_h
        eff_sar_num, eff_sar_den = sar_num, sar_den

    # Match FFmpeg decode filter: scale=trunc(iw*sar/2)*2:trunc(ih/2)*2
    display_w = max(2, (int((raw_disp_w * eff_sar_num) / eff_sar_den) // 2) * 2)
    display_h = max(2, (raw_disp_h // 2) * 2)

    avg_fps = _parse_fraction(video_stream.get("avg_frame_rate"))
    r_fps = _parse_fraction(video_stream.get("r_frame_rate"))
    is_vfr = False
    if avg_fps > 0 and r_fps > 0:
        rel_diff = abs(float(r_fps) - float(avg_fps)) / max(float(r_fps), float(avg_fps))
        if rel_diff > 0.01:
            is_vfr = True

    target_fps_num, target_fps_den = _select_target_fps(avg_fps, r_fps)
    target_fps = target_fps_num / target_fps_den

    raw_dur = video_stream.get("duration") or fmt.get("duration")
    duration_sec = 0.0
    if raw_dur is not None:
        try:
            duration_sec = float(raw_dur)
        except (TypeError, ValueError):
            duration_sec = 0.0

    if duration_sec <= 0.0:
        nb_frames_raw = video_stream.get("nb_frames")
        if nb_frames_raw is not None and str(nb_frames_raw).isdigit():
            duration_sec = int(nb_frames_raw) / target_fps
        else:
            duration_sec = _count_packets_duration(input_path, target_fps)

    if duration_sec <= 0.0:
        raise ValueError("INVALID_MEDIA_DURATION: unable to determine positive video duration.")

    video_start_time = 0.0
    raw_start = video_stream.get("start_time")
    if raw_start is not None:
        try:
            video_start_time = float(raw_start)
        except (TypeError, ValueError):
            video_start_time = 0.0

    total_frames = max(1, round(duration_sec * target_fps))

    pix_fmt = str(video_stream.get("pix_fmt") or "yuv420p")
    color_primaries = str(video_stream.get("color_primaries") or "unknown")
    color_transfer = str(video_stream.get("color_transfer") or "unknown")
    color_space = str(video_stream.get("color_space") or "unknown")
    is_hdr = (
        color_transfer in _HDR_TRANSFERS
        or color_primaries == "bt2020"
        or any(tok in pix_fmt for tok in _HDR_PIX_FMT_TOKENS)
    )

    has_audio = audio_stream is not None
    audio_codec = (
        str(audio_stream["codec_name"]) if audio_stream and "codec_name" in audio_stream else None
    )
    audio_sr = (
        int(audio_stream["sample_rate"])
        if audio_stream and audio_stream.get("sample_rate")
        else None
    )
    audio_ch = (
        int(audio_stream["channels"])
        if audio_stream and audio_stream.get("channels") is not None
        else None
    )

    narrow_source = (display_w / display_h) <= (TargetAspect.PORTRAIT_9_16.ratio + 1e-6)
    warnings: list[str] = []
    if display_h < 720:
        warnings.append("LOW_RESOLUTION_SOURCE")
    if narrow_source:
        warnings.append("NARROW_SOURCE_ASPECT")
    if is_vfr:
        warnings.append("VARIABLE_FRAME_RATE_NORMALIZED")

    source_fps_avg = f"{float(avg_fps):.6f}" if avg_fps > 0 else f"{target_fps:.6f}"

    return MediaProfile(
        source_codec=str(video_stream.get("codec_name") or "unknown"),
        coded_width=coded_w,
        coded_height=coded_h,
        rotation_deg=rotation_deg,
        sar=f"{sar_num}:{sar_den}",
        display_width=display_w,
        display_height=display_h,
        source_fps_avg=source_fps_avg,
        is_vfr=is_vfr,
        target_fps_num=target_fps_num,
        target_fps_den=target_fps_den,
        video_start_time_sec=video_start_time,
        duration_sec=duration_sec,
        total_frames=total_frames,
        pix_fmt=pix_fmt,
        color_primaries=color_primaries,
        color_transfer=color_transfer,
        color_space=color_space,
        is_hdr=is_hdr,
        has_audio=has_audio,
        audio_codec=audio_codec,
        audio_sample_rate=audio_sr,
        audio_channels=audio_ch,
        narrow_source=narrow_source,
        warnings=warnings,
    )


def detect_active_rect(
    input_path: Path,
    profile: MediaProfile,
    sample_times: list[float] | None = None,
) -> NormalizedBox:
    """Detect active picture region excluding baked-in pillarboxes/letterboxes."""
    full_box = NormalizedBox(x_min=0.0, y_min=0.0, x_max=1.0, y_max=1.0)
    dur = profile.duration_sec
    if sample_times is None:
        max_t = max(0.0, dur - 0.05)
        sample_times = [
            min(max_t, dur * 0.2),
            min(max_t, dur * 0.5),
            min(max_t, dur * 0.8),
        ]

    ffmpeg = _resolve_binary("ffmpeg")
    disp_w = float(profile.display_width)
    disp_h = float(profile.display_height)

    detected_boxes: list[tuple[float, float, float, float]] = []
    vf = (
        "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2:flags=lanczos,"
        "setsar=1:1,cropdetect=limit=24:round=2:skip=0:reset=1"
    )

    for ts in sample_times:
        clamped_ts = max(0.0, min(ts, max(0.0, dur - 0.02)))
        cmd = [
            ffmpeg,
            "-v",
            "info",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            f"{clamped_ts:.6f}",
            "-i",
            str(input_path),
            "-map",
            "0:V:0",
            "-an",
            "-sn",
            "-dn",
            "-frames:v",
            "2",
            "-vf",
            vf,
            "-f",
            "null",
            "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
        if proc.returncode != 0:
            continue
        matches = _CROPDETECT_RE.findall(proc.stderr)
        if not matches:
            continue
        cw_s, ch_s, cx_s, cy_s = matches[-1]
        cw, ch, cx, cy = int(cw_s), int(ch_s), int(cx_s), int(cy_s)
        if cw < 16 or ch < 16:
            continue
        x_min = max(0.0, min(1.0, cx / disp_w))
        y_min = max(0.0, min(1.0, cy / disp_h))
        x_max = max(0.0, min(1.0, (cx + cw) / disp_w))
        y_max = max(0.0, min(1.0, (cy + ch) / disp_h))
        if x_max > x_min and y_max > y_min:
            detected_boxes.append((x_min, y_min, x_max, y_max))

    if not detected_boxes:
        return full_box

    # Union across sampled frames avoids clipping dark foreground subjects.
    u_x_min = min(b[0] for b in detected_boxes)
    u_y_min = min(b[1] for b in detected_boxes)
    u_x_max = max(b[2] for b in detected_boxes)
    u_y_max = max(b[3] for b in detected_boxes)

    # Only tighten edges when border >= 4% of frame span.
    border_thresh = 0.04
    if u_x_min < border_thresh:
        u_x_min = 0.0
    if (1.0 - u_x_max) < border_thresh:
        u_x_max = 1.0
    if u_y_min < border_thresh:
        u_y_min = 0.0
    if (1.0 - u_y_max) < border_thresh:
        u_y_max = 1.0

    # Guard against near-black frames collapsing the active area.
    area = (u_x_max - u_x_min) * (u_y_max - u_y_min)
    if area < 0.25 or u_x_max <= u_x_min or u_y_max <= u_y_min:
        return full_box

    return NormalizedBox(
        x_min=round(u_x_min, 6),
        y_min=round(u_y_min, 6),
        x_max=round(u_x_max, 6),
        y_max=round(u_y_max, 6),
    )


def detect_shots(
    input_path: Path,
    profile: MediaProfile,
    threshold: float = 3.0,
) -> list[ShotSegment]:
    """Detect frame-exact shot boundaries using PySceneDetect on canonical CFR frames."""
    fps = profile.target_fps
    total_frames = profile.total_frames
    min_scene_frames = max(1, int(round(0.25 * fps)))

    cut_frames: list[int] = []
    try:
        video = open_video(str(input_path))
        scene_manager = SceneManager()
        scene_manager.add_detector(
            AdaptiveDetector(
                adaptive_threshold=threshold,
                min_scene_len=min_scene_frames,
                window_width=2,
            )
        )
        scene_manager.add_detector(
            ThresholdDetector(
                threshold=12,
                min_scene_len=min_scene_frames,
                fade_bias=0.0,
            )
        )
        scene_manager.detect_scenes(video=video, show_progress=False)
        scene_list = scene_manager.get_scene_list()
        for start_tc, _end_tc in scene_list:
            start_sec = float(start_tc.get_seconds())
            frame_idx = int(round(start_sec * fps))
            if 0 < frame_idx < total_frames:
                cut_frames.append(frame_idx)
    except Exception:
        logger.warning(
            "PySceneDetect failed for %s; falling back to single shot.",
            input_path.name,
            exc_info=True,
        )

    # Deduplicate and enforce minimum shot duration (merge <0.25s flash frames).
    sorted_cuts = sorted(set(cut_frames))
    boundaries = [0, *sorted_cuts, total_frames]

    merged: list[tuple[int, int]] = []
    for idx in range(len(boundaries) - 1):
        sf, ef = boundaries[idx], boundaries[idx + 1]
        if ef <= sf:
            continue
        if merged and (ef - sf) < min_scene_frames:
            prev_sf, _prev_ef = merged[-1]
            merged[-1] = (prev_sf, ef)
        else:
            merged.append((sf, ef))

    # If the first shot itself was a flash frame and another shot follows, merge forward.
    if len(merged) > 1 and (merged[0][1] - merged[0][0]) < min_scene_frames:
        merged[1] = (merged[0][0], merged[1][1])
        merged.pop(0)

    if not merged:
        merged = [(0, total_frames)]

    shots: list[ShotSegment] = []
    for idx, (sf, ef) in enumerate(merged):
        start_time = round(sf / fps, 6)
        end_time = round(ef / fps, 6)
        if end_time <= start_time:
            end_time = round(start_time + (1.0 / fps), 6)
        shot_dur = end_time - start_time
        sample_times = [
            start_time + 0.2 * shot_dur,
            start_time + 0.5 * shot_dur,
            start_time + 0.8 * shot_dur,
        ]
        active_rect = detect_active_rect(input_path, profile, sample_times=sample_times)
        shots.append(
            ShotSegment(
                shot_id=f"shot_{idx + 1:04d}",
                start_frame=sf,
                end_frame=ef,
                start_time=start_time,
                end_time=end_time,
                active_rect=active_rect,
            )
        )

    return shots


def run_stage0(
    input_path: Path,
    output_dir: Path | None = None,
    *,
    job_id: str = "local",
) -> MediaManifest:
    """Execute Stage 0 probe, active-picture detection, and shot segmentation."""
    profile = probe_media(input_path)
    global_rect = detect_active_rect(input_path, profile)
    profile = profile.model_copy(update={"global_active_rect": global_rect})
    shots = detect_shots(input_path, profile)

    manifest = MediaManifest(
        job_id=job_id,
        media=profile,
        shots=shots,
    )

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = output_dir / "media_manifest.json"
        manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    return manifest
