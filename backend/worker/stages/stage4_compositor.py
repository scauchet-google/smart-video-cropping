from __future__ import annotations

import contextlib
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import IO, cast

import cv2
import numpy as np
from numpy.typing import NDArray

from app.models.contracts import (
    FramingMode,
    FramingPlan,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    PreviewPathPoint,
    ShotDecision,
)


def _resolve_binary(name: str) -> str:
    resolved = shutil.which(name)
    if resolved is None:
        raise RuntimeError(f"Required media binary '{name}' not found on PATH.")
    return resolved


def build_decode_vf(profile: MediaProfile) -> str:
    """Build normalized FFmpeg decode filtergraph (SAR=1:1, even dims, HDR->BT.709 SDR)."""
    base = "setpts=PTS-STARTPTS,scale=trunc(iw*sar/2)*2:trunc(ih/2)*2:flags=lanczos,setsar=1:1"
    if profile.is_hdr:
        # Prefix setparams so HDR streams missing VUI tags never crash zscale (error 3074).
        pin = (
            profile.color_primaries if profile.color_primaries not in ("", "unknown") else "bt2020"
        )
        tin = (
            profile.color_transfer
            if profile.color_transfer in ("smpte2084", "arib-std-b67")
            else "smpte2084"
        )
        min_mat = profile.color_space if profile.color_space not in ("", "unknown") else "bt2020nc"
        return (
            f"{base},setparams=color_primaries={pin}:color_trc={tin}:colorspace={min_mat}:range=tv,"
            "zscale=t=linear:npl=100,format=gbrpf32le,tonemap=hable:desat=0,"
            "zscale=p=bt709:t=bt709:m=bt709:r=tv,format=bgr24"
        )
    return f"{base},format=bgr24"


def _warp_roi(
    frame_bgr: NDArray[np.uint8],
    cx: float,
    cy: float,
    w_norm: float,
    h_norm: float,
    target_w: int,
    target_h: int,
) -> NDArray[np.uint8]:
    src_h, src_w = frame_bgr.shape[:2]
    w_px = max(2.0, w_norm * src_w)
    h_px = max(2.0, h_norm * src_h)
    x0 = cx * src_w - 0.5 * w_px
    y0 = cy * src_h - 0.5 * h_px
    sx = target_w / w_px
    sy = target_h / h_px
    mat = np.array([[sx, 0.0, -x0 * sx], [0.0, sy, -y0 * sy]], dtype=np.float32)
    warped = cv2.warpAffine(
        frame_bgr,
        mat,
        (target_w, target_h),
        flags=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return cast(NDArray[np.uint8], warped)


def _box_to_cx_cy_w_h(box: NormalizedBox) -> tuple[float, float, float, float]:
    wn = max(1e-4, box.x_max - box.x_min)
    hn = max(1e-4, box.y_max - box.y_min)
    return (box.x_min + 0.5 * wn, box.y_min + 0.5 * hn, wn, hn)


def composite_frame(
    frame_bgr: NDArray[np.uint8],
    point: PreviewPathPoint,
    mode: FramingMode,
    active_rect: NormalizedBox,
    out_width: int,
    out_height: int,
    *,
    blur_intensity: float = 0.7,
) -> NDArray[np.uint8]:
    """Composite a single normalized BGR24 frame into target canvas for any FramingMode."""
    src_h, src_w = frame_bgr.shape[:2]

    if mode == FramingMode.SPLIT_SCREEN_2UP:
        divider = 4
        half_h = (out_height - divider) // 2
        canvas: NDArray[np.uint8] = np.full((out_height, out_width, 3), 20, dtype=np.uint8)
        top_box = point.top_roi or NormalizedBox(
            x_min=active_rect.x_min,
            y_min=active_rect.y_min,
            x_max=min(1.0, active_rect.x_min + 0.5 * active_rect.width),
            y_max=active_rect.y_max,
        )
        bot_box = point.bottom_roi or NormalizedBox(
            x_min=max(0.0, active_rect.x_max - 0.5 * active_rect.width),
            y_min=active_rect.y_min,
            x_max=active_rect.x_max,
            y_max=active_rect.y_max,
        )
        tcx, tcy, twn, thn = _box_to_cx_cy_w_h(top_box)
        bcx, bcy, bwn, bhn = _box_to_cx_cy_w_h(bot_box)
        canvas[:half_h] = _warp_roi(frame_bgr, tcx, tcy, twn, thn, out_width, half_h)
        canvas[half_h + divider : half_h + divider + half_h] = _warp_roi(
            frame_bgr, bcx, bcy, bwn, bhn, out_width, half_h
        )
        return canvas

    if mode == FramingMode.FIT_WIDTH_BLUR_PAD:
        y0 = max(0, min(src_h - 2, int(round(active_rect.y_min * src_h))))
        y1 = max(y0 + 2, min(src_h, int(round(active_rect.y_max * src_h))))
        x0 = max(0, min(src_w - 2, int(round(active_rect.x_min * src_w))))
        x1 = max(x0 + 2, min(src_w, int(round(active_rect.x_max * src_w))))
        crop = frame_bgr[y0:y1, x0:x1]
        ch, cw = crop.shape[:2]

        if blur_intensity <= 0.01:
            bg: NDArray[np.uint8] = np.full((out_height, out_width, 3), 14, dtype=np.uint8)
        else:
            small_w = max(8, out_width // 8)
            small_h = max(8, out_height // 8)
            small = cv2.resize(crop, (small_w, small_h), interpolation=cv2.INTER_AREA)
            ksize = max(3, int(25 * blur_intensity) | 1)
            blurred = cv2.GaussianBlur(small, (ksize, ksize), 10.0 * blur_intensity)
            upscaled = cv2.resize(blurred, (out_width, out_height), interpolation=cv2.INTER_LINEAR)
            bg = np.asarray(upscaled * 0.55, dtype=np.uint8)

        scale = min(out_width / max(1, cw), out_height / max(1, ch))
        fit_w = max(2, min(out_width, (int(round(cw * scale)) // 2) * 2))
        fit_h = max(2, min(out_height, (int(round(ch * scale)) // 2) * 2))
        fg = cast(
            NDArray[np.uint8], cv2.resize(crop, (fit_w, fit_h), interpolation=cv2.INTER_LANCZOS4)
        )
        x_off = (out_width - fit_w) // 2
        y_off = (out_height - fit_h) // 2
        bg[y_off : y_off + fit_h, x_off : x_off + fit_w] = fg
        return bg

    return _warp_roi(
        frame_bgr,
        point.cx,
        point.cy,
        point.w_norm,
        point.h_norm,
        out_width,
        out_height,
    )


def _read_exact(stream: IO[bytes], n_bytes: int) -> bytes:
    """Read exactly n_bytes from a binary pipe, returning short bytes only on EOF."""
    chunks: list[bytes] = []
    remaining = n_bytes
    while remaining > 0:
        buf = stream.read(remaining)
        if not buf:
            break
        chunks.append(buf)
        remaining -= len(buf)
    return b"".join(chunks)


def _drain_stream(stream: IO[bytes], bucket: list[bytes]) -> None:
    bucket.append(stream.read())


def _build_frame_specs(
    manifest: MediaManifest,
    solved_plan: FramingPlan,
    start_frame: int,
    end_frame: int,
) -> list[tuple[PreviewPathPoint, FramingMode, NormalizedBox, float]]:
    """Build dense per-frame lookup over [start_frame, end_frame)."""
    shots_by_id = {s.shot_id: s for s in manifest.shots}
    profile = manifest.media
    fps = profile.target_fps
    fallback_rect = profile.global_active_rect

    # Index solved points from all decisions overlapping [start_frame, end_frame).
    frame_map: dict[int, tuple[PreviewPathPoint, FramingMode, NormalizedBox, float]] = {}
    decisions_sorted: list[ShotDecision] = sorted(
        solved_plan.segments, key=lambda d: (d.start_frame, d.end_frame)
    )

    for dec in decisions_sorted:
        if dec.end_frame <= start_frame or dec.start_frame >= end_frame:
            continue
        shot = shots_by_id.get(dec.shot_id)
        active = shot.active_rect if shot is not None else fallback_rect
        pts_by_idx = {pt.frame_idx: pt for pt in dec.preview_path}
        last_pt = dec.preview_path[0] if dec.preview_path else None

        seg_sf = max(start_frame, dec.start_frame)
        seg_ef = min(end_frame, dec.end_frame)
        for f_idx in range(seg_sf, seg_ef):
            pt = pts_by_idx.get(f_idx)
            if pt is not None:
                last_pt = pt
            elif last_pt is not None:
                pt = last_pt.model_copy(
                    update={"frame_idx": f_idx, "time_sec": round(f_idx / fps, 6)}
                )
            else:
                pt = PreviewPathPoint(
                    frame_idx=f_idx,
                    time_sec=round(f_idx / fps, 6),
                    cx=active.center_x,
                    cy=active.center_y,
                    w_norm=min(
                        active.width,
                        active.height
                        * (
                            solved_plan.target_aspect.ratio
                            / (profile.display_width / profile.display_height)
                        ),
                    ),
                    h_norm=active.height,
                )
            frame_map[f_idx] = (pt, dec.framing_mode, active, dec.blur_intensity)

    specs: list[tuple[PreviewPathPoint, FramingMode, NormalizedBox, float]] = []
    source_ar = profile.display_width / profile.display_height
    default_h = fallback_rect.height
    default_w = min(fallback_rect.width, default_h * (solved_plan.target_aspect.ratio / source_ar))
    for f_idx in range(start_frame, end_frame):
        entry = frame_map.get(f_idx)
        if entry is None:
            pt = PreviewPathPoint(
                frame_idx=f_idx,
                time_sec=round(f_idx / fps, 6),
                cx=fallback_rect.center_x,
                cy=fallback_rect.center_y,
                w_norm=max(1e-4, default_w),
                h_norm=max(1e-4, default_h),
            )
            entry = (pt, FramingMode.STATIC_CENTER, fallback_rect, 0.7)
        specs.append(entry)

    return specs


def render_video(
    input_path: Path,
    output_path: Path,
    manifest: MediaManifest,
    solved_plan: FramingPlan,
    *,
    start_shot_idx: int = 0,
    end_shot_idx: int | None = None,
    video_only: bool = False,
) -> Path:
    """Render full video or shot-aligned chunk via single-pass FFmpeg-OpenCV-FFmpeg pipe."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Input video not found: {input_path}")

    shots = manifest.shots
    effective_end_idx = len(shots) if end_shot_idx is None else min(end_shot_idx, len(shots))
    if start_shot_idx < 0 or start_shot_idx >= effective_end_idx:
        raise ValueError(f"Invalid shot range [{start_shot_idx}, {effective_end_idx}).")

    selected_shots = shots[start_shot_idx:effective_end_idx]
    chunk_start_frame = selected_shots[0].start_frame
    chunk_end_frame = selected_shots[-1].end_frame
    expected_frames = chunk_end_frame - chunk_start_frame

    profile = manifest.media
    fps = profile.target_fps
    fps_int = max(1, round(fps))
    fps_str = profile.target_fps_str

    active_h_px = profile.display_height * profile.global_active_rect.height
    low_res = active_h_px < 720.0
    out_w, out_h = solved_plan.target_aspect.canvas_size(low_res=low_res)

    frame_specs = _build_frame_specs(manifest, solved_plan, chunk_start_frame, chunk_end_frame)

    is_full_video = start_shot_idx == 0 and effective_end_idx == len(shots)
    include_audio = (not video_only) and profile.has_audio and is_full_video

    ffmpeg = _resolve_binary("ffmpeg")
    dec_cmd: list[str] = [
        ffmpeg,
        "-v",
        "error",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
    ]
    if chunk_start_frame > 0:
        start_sec = chunk_start_frame / fps
        t_pre = max(0.0, start_sec - 5.0)
        dec_cmd.extend(
            ["-ss", f"{t_pre:.6f}", "-i", str(input_path), "-ss", f"{start_sec - t_pre:.6f}"]
        )
    else:
        dec_cmd.extend(["-i", str(input_path)])

    dec_cmd.extend(
        [
            "-map",
            "0:V:0",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            build_decode_vf(profile),
            "-fps_mode",
            "cfr",
            "-r",
            fps_str,
            "-frames:v",
            str(expected_frames),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "pipe:1",
        ]
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    enc_vf = (
        "setsar=1:1,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
        "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"
    )
    enc_cmd: list[str] = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{out_w}x{out_h}",
        "-r",
        fps_str,
        "-i",
        "pipe:0",
    ]
    if include_audio:
        enc_cmd.extend(["-i", str(input_path), "-map", "0:v:0", "-map", "1:a:0?"])
    else:
        enc_cmd.extend(["-map", "0:v:0", "-an"])

    enc_cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-profile:v",
            "high",
            "-level",
            "4.1",
            "-vf",
            enc_vf,
            "-g",
            str(2 * fps_int),
            "-keyint_min",
            str(fps_int),
            "-sc_threshold",
            "40",
            "-video_track_timescale",
            "90000",
        ]
    )
    if include_audio:
        enc_cmd.extend(
            [
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-af",
                "aresample=async=1:first_pts=0",
                "-shortest",
            ]
        )
    enc_cmd.extend(["-movflags", "+faststart", str(output_path)])

    dec = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # noqa: S603
    enc = subprocess.Popen(enc_cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)  # noqa: S603
    if dec.stdout is None or dec.stderr is None or enc.stdin is None or enc.stderr is None:
        dec.kill()
        enc.kill()
        raise RuntimeError("Failed to initialize FFmpeg subprocess pipes.")

    dec_err_bucket: list[bytes] = []
    enc_err_bucket: list[bytes] = []
    dec_err_thread = threading.Thread(
        target=_drain_stream, args=(dec.stderr, dec_err_bucket), daemon=True
    )
    enc_err_thread = threading.Thread(
        target=_drain_stream, args=(enc.stderr, enc_err_bucket), daemon=True
    )
    dec_err_thread.start()
    enc_err_thread.start()

    frame_bytes = profile.display_width * profile.display_height * 3
    last_src_frame: NDArray[np.uint8] | None = None
    decoded_count = 0

    try:
        for point, mode, active_rect, blur_intensity in frame_specs:
            raw = _read_exact(dec.stdout, frame_bytes)
            if len(raw) == frame_bytes:
                src_frame = np.frombuffer(raw, dtype=np.uint8).reshape(
                    (profile.display_height, profile.display_width, 3)
                )
                last_src_frame = src_frame
                decoded_count += 1
            elif last_src_frame is not None:
                # Pad 1-2 trailing frames cleanly on VFR rounding EOF to preserve exact chunk count.
                src_frame = last_src_frame
            else:
                raise RuntimeError("FFmpeg decoder produced 0 frames before EOF.")

            out_frame = composite_frame(
                src_frame,
                point,
                mode,
                active_rect,
                out_w,
                out_h,
                blur_intensity=blur_intensity,
            )
            enc.stdin.write(out_frame.tobytes())
    except Exception:
        dec.kill()
        enc.kill()
        raise
    finally:
        dec.stdout.close()
        with contextlib.suppress(OSError):
            enc.stdin.close()
        timeout_sec = max(300.0, 2.5 * (expected_frames / fps))
        try:
            dec_rc = dec.wait(timeout=timeout_sec)
            enc_rc = enc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired as exc:
            dec.kill()
            enc.kill()
            dec.wait()
            enc.wait()
            raise RuntimeError(f"FFmpeg render timed out after {timeout_sec:.1f}s.") from exc
        dec_err_thread.join(timeout=10.0)
        enc_err_thread.join(timeout=10.0)

    if decoded_count == 0 or dec_rc != 0 or enc_rc != 0:
        dec_err = b"".join(dec_err_bucket).decode("utf-8", errors="replace").strip()
        enc_err = b"".join(enc_err_bucket).decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"FFmpeg pipe render failed (dec={dec_rc}, enc={enc_rc}): {dec_err} | {enc_err}"
        )

    return output_path


def concat_and_mux_audio(
    chunk_paths: list[Path],
    source_audio_path: Path,
    output_path: Path,
    profile: MediaProfile,
) -> Path:
    """Losslessly concatenate video-only Map chunks and mux continuous synced audio."""
    if not chunk_paths:
        raise ValueError("chunk_paths must contain at least one rendered chunk.")
    for chunk in chunk_paths:
        if not chunk.is_file():
            raise FileNotFoundError(f"Rendered chunk missing: {chunk}")
    if profile.has_audio and not source_audio_path.is_file():
        raise FileNotFoundError(f"Source audio file missing: {source_audio_path}")

    ffmpeg = _resolve_binary("ffmpeg")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="smartcrop_concat_") as tmp_dir:
        concat_list = Path(tmp_dir) / "concat_list.txt"
        lines: list[str] = []
        for chunk in chunk_paths:
            escaped = str(chunk.resolve()).replace("'", "'\\''")
            lines.append(f"file '{escaped}'")
        concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")

        cmd: list[str] = [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
        ]
        if profile.has_audio:
            cmd.extend(
                [
                    "-i",
                    str(source_audio_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0?",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-af",
                    "aresample=async=1:first_pts=0",
                    "-shortest",
                ]
            )
        else:
            cmd.extend(["-map", "0:v:0", "-c:v", "copy", "-an"])

        cmd.extend(["-movflags", "+faststart", str(output_path)])
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
        if proc.returncode != 0:
            raise RuntimeError(
                f"FFmpeg concat/mux failed (rc={proc.returncode}): {proc.stderr.strip()}"
            )

    return output_path
