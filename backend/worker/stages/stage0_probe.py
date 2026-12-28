from __future__ import annotations

import io
import json
import logging
import math
import re
import shutil
import subprocess
import zipfile
from fractions import Fraction
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from scenedetect import (
    AdaptiveDetector,
    SceneManager,
    StatsManager,
    ThresholdDetector,
    open_video,
)

from app.core.config import Settings
from app.models.contracts import (
    ContactSheetSpec,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    ShotSegment,
    ShotThumbnailTile,
    TargetAspect,
)

logger = logging.getLogger(__name__)

CONTACT_SHEET_COLUMNS: int = 10
CONTACT_SHEET_ROWS: int = 10
CONTACT_SHEET_TILE_WIDTH: int = 160
CONTACT_SHEET_TILE_HEIGHT: int = 90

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


def _union_and_guard_boxes(
    detected_boxes: list[tuple[float, float, float, float]],
    fallback: NormalizedBox,
) -> NormalizedBox:
    """Compute 3-frame union with >=4% border tightening and >=0.25 min-area guard."""
    if not detected_boxes:
        return fallback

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
        return fallback

    return NormalizedBox(
        x_min=round(u_x_min, 6),
        y_min=round(u_y_min, 6),
        x_max=round(u_x_max, 6),
        y_max=round(u_y_max, 6),
    )


def _frame_active_box_numpy(
    frame: np.ndarray[Any, Any],
) -> tuple[float, float, float, float] | None:
    """Detect active picture bbox on one decoded BGR frame using vectorized luma > 24."""
    if frame.size == 0 or frame.ndim < 2:
        return None
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    height, width = gray.shape[:2]
    if width < 16 or height < 16:
        return None

    mask = gray > 24
    rows = np.any(mask, axis=1)
    cols = np.any(mask, axis=0)
    if not bool(np.any(rows)) or not bool(np.any(cols)):
        return None

    y_indices = np.flatnonzero(rows)
    x_indices = np.flatnonzero(cols)
    y0, y1 = int(y_indices[0]), int(y_indices[-1]) + 1
    x0, x1 = int(x_indices[0]), int(x_indices[-1]) + 1
    if (x1 - x0) < 16 or (y1 - y0) < 16:
        return None

    x_min = max(0.0, min(1.0, x0 / float(width)))
    y_min = max(0.0, min(1.0, y0 / float(height)))
    x_max = max(0.0, min(1.0, x1 / float(width)))
    y_max = max(0.0, min(1.0, y1 / float(height)))
    if x_max <= x_min or y_max <= y_min:
        return None
    return (x_min, y_min, x_max, y_max)


def _subdivide_long_shots(
    intervals: list[tuple[int, int]],
    max_shot_frames: int,
) -> list[tuple[int, int, bool]]:
    """Evenly split any shot longer than max_shot_frames into contiguous sub-shots."""
    result: list[tuple[int, int, bool]] = []
    safe_max = max(1, max_shot_frames)
    for sf, ef in intervals:
        span = ef - sf
        if span <= safe_max:
            result.append((sf, ef, False))
            continue
        k = math.ceil(span / safe_max)
        base, rem = divmod(span, k)
        cur = sf
        for sub_idx in range(k):
            length = base + (1 if sub_idx < rem else 0)
            nxt = cur + length
            result.append((cur, nxt, sub_idx > 0))
            cur = nxt
    return result


def _sample_shots_single_pass(
    input_path: Path,
    profile: MediaProfile,
    shot_specs: list[tuple[str, float, float]],
    output_dir: Path | None,
) -> list[NormalizedBox]:
    """Extract per-shot active_rect and optional 320x180 midpoint JPEGs via one VideoCapture."""
    fallback = profile.global_active_rect
    if not shot_specs:
        return []

    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        logger.warning(
            "OpenCV VideoCapture failed to open %s; falling back to global_active_rect.",
            input_path.name,
        )
        return [fallback for _ in shot_specs]

    shot_boxes: list[list[tuple[float, float, float, float]]] = [[] for _ in shot_specs]
    written_midpoints: set[str] = set()
    zip_handle: zipfile.ZipFile | None = None
    best_cover_frame: np.ndarray[Any, Any] | None = None
    best_cover_luma: float = -1.0
    found_non_black_cover = False

    try:
        cap_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if cap_fps <= 0.0:
            cap_fps = profile.target_fps
        cap_frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        max_ts = max(0.0, profile.duration_sec - 0.02)

        requests: list[tuple[int, int, bool]] = []
        for shot_idx, (_shot_id, start_time, end_time) in enumerate(shot_specs):
            shot_dur = max(0.0, end_time - start_time)
            for frac, is_mid in ((0.2, False), (0.5, True), (0.8, False)):
                ts = max(0.0, min(start_time + frac * shot_dur, max_ts))
                frame_idx = max(0, int(round(ts * cap_fps)))
                if cap_frame_count > 0:
                    frame_idx = min(frame_idx, cap_frame_count - 1)
                requests.append((frame_idx, shot_idx, is_mid))

        requests.sort(key=lambda item: (item[0], item[1]))

        if output_dir is not None:
            output_dir.mkdir(parents=True, exist_ok=True)
            zip_handle = zipfile.ZipFile(
                output_dir / "midpoints.zip",
                mode="w",
                compression=zipfile.ZIP_STORED,
            )

        cur_pos = -1
        last_decoded_idx = -1
        last_frame: np.ndarray[Any, Any] | None = None

        for target_idx, shot_idx, is_mid in requests:
            frame: np.ndarray[Any, Any] | None = None
            if target_idx == last_decoded_idx and last_frame is not None:
                frame = last_frame
            else:
                delta = target_idx - cur_pos
                if 0 < delta <= 60:
                    grabbed = True
                    while cur_pos < target_idx:
                        if not cap.grab():
                            grabbed = False
                            break
                        cur_pos += 1
                    if grabbed and cur_pos == target_idx:
                        ok, retrieved = cap.retrieve()
                        if ok and retrieved is not None:
                            frame = retrieved
                else:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, float(target_idx))
                    ok, read_frame = cap.read()
                    if ok and read_frame is not None:
                        frame = read_frame
                        cur_pos = target_idx
                    else:
                        cur_pos = -1

                if frame is not None:
                    last_decoded_idx = target_idx
                    last_frame = frame

            if frame is None:
                continue

            box = _frame_active_box_numpy(frame)
            if box is not None:
                shot_boxes[shot_idx].append(box)

            if is_mid and zip_handle is not None:
                shot_id = shot_specs[shot_idx][0]
                if shot_id not in written_midpoints:
                    thumb = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA)
                    enc_ok, encoded = cv2.imencode(
                        ".jpg",
                        thumb,
                        [int(cv2.IMWRITE_JPEG_QUALITY), 85],
                    )
                    if enc_ok:
                        zip_handle.writestr(f"{shot_id}.jpg", encoded.tobytes())
                        written_midpoints.add(shot_id)
                    if not found_non_black_cover:
                        luma = float(thumb.mean())
                        if luma >= 24.0:
                            best_cover_frame = frame.copy()
                            best_cover_luma = luma
                            found_non_black_cover = True
                        elif luma > best_cover_luma:
                            best_cover_frame = frame.copy()
                            best_cover_luma = luma
    finally:
        if zip_handle is not None:
            zip_handle.close()
        cap.release()

    if output_dir is not None and best_cover_frame is not None:
        cover = cv2.resize(best_cover_frame, (640, 360), interpolation=cv2.INTER_AREA)
        cov_ok, cov_encoded = cv2.imencode(
            ".jpg",
            cover,
            [int(cv2.IMWRITE_JPEG_QUALITY), 85],
        )
        if cov_ok:
            (output_dir / "thumbnail.jpg").write_bytes(cov_encoded.tobytes())

    return [_union_and_guard_boxes(boxes, fallback=fallback) for boxes in shot_boxes]


def build_analysis_proxy(
    input_path: Path,
    profile: MediaProfile,
    proxy_path: Path,
) -> Path:
    """Build a compact 480p H.264/AAC analysis proxy for large (>1.8 GiB) or MKV sources."""
    ffmpeg = _resolve_binary("ffmpeg")
    proxy_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(input_path),
        "-map",
        "0:V:0",
        "-vf",
        "scale=-2:480:flags=bilinear,setsar=1:1",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "30",
        "-maxrate",
        "900k",
        "-bufsize",
        "1800k",
        "-pix_fmt",
        "yuv420p",
    ]
    if profile.has_audio:
        cmd.extend(["-map", "0:a:0?", "-c:a", "aac", "-b:a", "64k", "-ac", "1"])
    else:
        cmd.append("-an")
    cmd.extend(["-sn", "-dn", "-movflags", "+faststart", str(proxy_path)])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise RuntimeError(
            f"FFmpeg analysis proxy build failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )
    return proxy_path


def build_tracking_proxy(
    input_path: Path,
    profile: MediaProfile,
    proxy_path: Path,
) -> Path:
    """Build a lightweight 384px-wide CFR H.264 video-only proxy for fast-track refinement."""
    ffmpeg = _resolve_binary("ffmpeg")
    proxy_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(input_path),
        "-map",
        "0:V:0",
        "-vf",
        "scale=384:-2:flags=fast_bilinear,setsar=1:1",
        "-fps_mode",
        "cfr",
        "-r",
        profile.target_fps_str,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-crf",
        "28",
        "-pix_fmt",
        "yuv420p",
        "-an",
        "-sn",
        "-dn",
        "-movflags",
        "+faststart",
        str(proxy_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise RuntimeError(
            f"FFmpeg tracking proxy build failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )
    return proxy_path


def _shot_motion_score(
    stats_manager: StatsManager | None,
    start_frame: int,
    end_frame: int,
    fps: float,
) -> float | None:
    """Compute 25-fps-normalized 75th-percentile inter-frame luma delta inside a shot."""
    if stats_manager is None or (end_frame - start_frame) < 3:
        return None
    vals: list[float] = []
    # Skip start_frame so hard-cut transitions do not inflate interior motion.
    for f_idx in range(start_frame + 1, end_frame):
        if stats_manager.metrics_exist(f_idx, ["delta_lum"]):
            raw = stats_manager.get_metrics(f_idx, ["delta_lum"])[0]
            if raw is not None:
                vals.append(float(raw))
    if not vals:
        return None
    scale = max(1.0, fps) / 25.0
    return round(float(np.percentile(vals, 75)) * scale, 3)


def detect_shots(
    input_path: Path,
    profile: MediaProfile,
    threshold: float = 3.0,
    *,
    max_shot_duration_sec: float = 60.0,
    output_dir: Path | None = None,
) -> list[ShotSegment]:
    """Detect frame-exact shot boundaries using PySceneDetect on canonical CFR frames."""
    fps = profile.target_fps
    total_frames = profile.total_frames
    min_scene_frames = max(1, int(round(0.25 * fps)))
    max_shot_frames = max(1, int(round(max_shot_duration_sec * fps)))

    cut_frames: list[int] = []
    stats_manager: StatsManager | None = None
    try:
        video = open_video(str(input_path))
        stats_manager = StatsManager()
        scene_manager = SceneManager(stats_manager)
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

    subdivided = _subdivide_long_shots(merged, max_shot_frames=max_shot_frames)

    shot_specs: list[tuple[str, float, float]] = []
    shot_meta: list[tuple[str, int, int, float, float, bool]] = []
    for idx, (sf, ef, is_synthetic) in enumerate(subdivided):
        shot_id = f"shot_{idx + 1:04d}"
        start_time = round(sf / fps, 6)
        end_time = round(ef / fps, 6)
        if end_time <= start_time:
            end_time = round(start_time + (1.0 / fps), 6)
        shot_specs.append((shot_id, start_time, end_time))
        shot_meta.append((shot_id, sf, ef, start_time, end_time, is_synthetic))

    active_rects = _sample_shots_single_pass(
        input_path,
        profile,
        shot_specs,
        output_dir=output_dir,
    )

    shots: list[ShotSegment] = []
    for (shot_id, sf, ef, start_time, end_time, is_synthetic), active_rect in zip(
        shot_meta, active_rects, strict=True
    ):
        shots.append(
            ShotSegment(
                shot_id=shot_id,
                start_frame=sf,
                end_frame=ef,
                start_time=start_time,
                end_time=end_time,
                is_synthetic_boundary=is_synthetic,
                active_rect=active_rect,
                motion_score=_shot_motion_score(stats_manager, sf, ef, fps),
            )
        )

    return shots


def build_contact_sheets_from_midpoints_zip(
    midpoints_zip_bytes: bytes,
    shot_ids: list[str],
    *,
    columns: int = CONTACT_SHEET_COLUMNS,
    rows: int = CONTACT_SHEET_ROWS,
    tile_width: int = CONTACT_SHEET_TILE_WIDTH,
    tile_height: int = CONTACT_SHEET_TILE_HEIGHT,
    jpeg_quality: int = 82,
) -> tuple[list[tuple[int, bytes]], dict[str, ShotThumbnailTile]]:
    """Build fixed-grid JPEG contact sheets and per-shot tile maps from midpoints.zip bytes.

    Each sheet canvas has fixed dimensions ``(columns * tile_width, rows * tile_height)``
    (default 1600x900 for 10x10 tiles of 160x90) so client CSS grid math stays uniform.
    Shots missing or unreadable in the archive are omitted from the returned tile mapping.
    """
    if columns < 1 or rows < 1:
        raise ValueError("columns and rows must be >= 1.")
    if tile_width <= 0 or tile_height <= 0:
        raise ValueError("tile_width and tile_height must be > 0.")
    if not midpoints_zip_bytes or not shot_ids:
        return [], {}

    try:
        zf = zipfile.ZipFile(io.BytesIO(midpoints_zip_bytes), mode="r")
    except zipfile.BadZipFile:
        logger.warning("Corrupt midpoints.zip archive; unable to build contact sheets.")
        return [], {}

    per_sheet = columns * rows
    sheet_w = columns * tile_width
    sheet_h = rows * tile_height
    canvases: dict[int, np.ndarray[Any, Any]] = {}
    tiles: dict[str, ShotThumbnailTile] = {}

    with zf:
        archive_names = set(zf.namelist())
        for shot_id in shot_ids:
            if shot_id in tiles:
                continue
            member_name = f"{shot_id}.jpg"
            if member_name not in archive_names:
                continue
            try:
                raw_bytes = zf.read(member_name)
            except KeyError:
                continue
            if not raw_bytes:
                continue
            arr = np.frombuffer(raw_bytes, dtype=np.uint8)
            frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if frame is None or frame.size == 0:
                continue

            resized = cv2.resize(frame, (tile_width, tile_height), interpolation=cv2.INTER_AREA)
            slot = len(tiles)
            sheet_idx = slot // per_sheet
            in_sheet = slot % per_sheet
            row = in_sheet // columns
            col = in_sheet % columns

            canvas = canvases.get(sheet_idx)
            if canvas is None:
                canvas = np.zeros((sheet_h, sheet_w, 3), dtype=np.uint8)
                canvases[sheet_idx] = canvas

            y0 = row * tile_height
            x0 = col * tile_width
            canvas[y0 : y0 + tile_height, x0 : x0 + tile_width] = resized
            tiles[shot_id] = ShotThumbnailTile(sheet_index=sheet_idx, col=col, row=row)

    encoded_sheets: list[tuple[int, bytes]] = []
    for sheet_idx in sorted(canvases):
        ok, encoded = cv2.imencode(
            ".jpg",
            canvases[sheet_idx],
            [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality],
        )
        if ok:
            encoded_sheets.append((sheet_idx, encoded.tobytes()))

    if len(encoded_sheets) != len(canvases):
        valid_indices = {idx for idx, _ in encoded_sheets}
        tiles = {sid: tile for sid, tile in tiles.items() if tile.sheet_index in valid_indices}

    return encoded_sheets, tiles


def run_stage0(
    input_path: Path,
    output_dir: Path | None = None,
    *,
    job_id: str = "local",
    settings: Settings | None = None,
) -> MediaManifest:
    """Execute Stage 0 probe, active-picture detection, and shot segmentation."""
    effective_settings = settings if settings is not None else Settings()
    profile = probe_media(input_path)
    global_rect = detect_active_rect(input_path, profile)
    profile = profile.model_copy(update={"global_active_rect": global_rect})
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)

    shots = detect_shots(
        input_path,
        profile,
        max_shot_duration_sec=effective_settings.max_shot_duration_sec,
        output_dir=output_dir,
    )

    contact_sheets: list[ContactSheetSpec] = []
    if output_dir is not None:
        midpoints_path = output_dir / "midpoints.zip"
        if midpoints_path.is_file():
            sheets_bytes, tiles_by_shot = build_contact_sheets_from_midpoints_zip(
                midpoints_path.read_bytes(),
                [shot.shot_id for shot in shots],
            )
            gcs_prefix = f"gs://{effective_settings.artifacts_bucket}/artifacts/{job_id}"
            for sheet_idx, jpeg_bytes in sheets_bytes:
                sheet_name = f"contact_sheet_{sheet_idx}.jpg"
                (output_dir / sheet_name).write_bytes(jpeg_bytes)
                contact_sheets.append(
                    ContactSheetSpec(
                        sheet_index=sheet_idx,
                        gcs_uri=f"{gcs_prefix}/{sheet_name}",
                        columns=CONTACT_SHEET_COLUMNS,
                        rows=CONTACT_SHEET_ROWS,
                        tile_width=CONTACT_SHEET_TILE_WIDTH,
                        tile_height=CONTACT_SHEET_TILE_HEIGHT,
                    )
                )
            if tiles_by_shot:
                shots = [
                    shot.model_copy(update={"thumbnail_tile": tiles_by_shot[shot.shot_id]})
                    if shot.shot_id in tiles_by_shot
                    else shot
                    for shot in shots
                ]

    manifest = MediaManifest(
        job_id=job_id,
        media=profile,
        shots=shots,
        contact_sheets=contact_sheets,
    )

    if output_dir is not None:
        should_build_proxy = (
            input_path.stat().st_size > effective_settings.analysis_proxy_threshold_bytes
            or input_path.suffix.lower() == ".mkv"
        )
        if should_build_proxy:
            build_analysis_proxy(input_path, profile, output_dir / "analysis_proxy.mp4")

        has_fast_motion = any(
            (shot.motion_score or 0.0) >= effective_settings.fast_track_motion_threshold
            for shot in shots
        )
        if effective_settings.enable_fast_track_refinement and has_fast_motion:
            build_tracking_proxy(input_path, profile, output_dir / "track_proxy.mp4")

        manifest_path = output_dir / "media_manifest.json"
        manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    return manifest
