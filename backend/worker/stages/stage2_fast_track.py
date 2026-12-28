"""Conditional fast-action tracking: labeled 2-fps filmstrip anchors + bidirectional PyrLK.

Triggered only for high-motion TRACK_SUBJECT shots so slow talking-head footage pays zero
extra Gemini tokens, CPU time, or track_registry.json bloat.
"""

from __future__ import annotations

import json
import logging
import math
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from google.genai import errors as genai_errors
from google.genai import types
from numpy.typing import NDArray
from pydantic import Field

from app.core.config import Settings
from app.models.contracts import (
    ContentPreset,
    FaceLandmarks,
    FramingMode,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    NormalizedPoint,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    StrictModel,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
)

logger = logging.getLogger(__name__)

_FILMSTRIP_COLS = 4
_FILMSTRIP_ROWS = 5
_FILMSTRIP_BATCH_SIZE = _FILMSTRIP_COLS * _FILMSTRIP_ROWS
_FILMSTRIP_FPS = 2.0
_MAX_TILE_W = 384
_MIN_TILE_H = 160
_MAX_TILE_H = 320
_MIN_SHOT_DUR_SEC = 0.8
_MIN_BOX_SPAN = 1e-3

_COARSE_JUMP_WC_THRESHOLD = 0.20
_COARSE_VEL_WC_THRESHOLD = 0.25
_MAX_NONFACE_WIDTH_WC = 1.25
_MIN_NONFACE_OBJECT_WIDTH = 0.12
_RESPONSIVE_ENTITY_MAX_WIDTH_WC = 0.95
_MAX_DIVERGENCE_WC = 0.40
_MAX_SINGLE_ANCHOR_DIVERGENCE_WC = 0.45
_MAX_WIDTH_GROWTH_RATIO = 1.6
_MIN_PRESENCE_RATIO = 0.70
_PRIOR_MAX_GAP_SEC = 1.5
_PRIOR_MAX_JUMP_WC = 1.0

_LK_MAX_GAP_SEC = 1.2
_LK_FB_ERR_BASE_PX = 1.5
_LK_CLOSURE_MAX = 0.08
_LK_MAX_LOW_FEAT_STREAK = 2
_LK_MAX_LOW_FEAT_RATIO = 0.20
_RDP_EPSILON = 0.005

_REQUEST_TIMEOUT_MS = 120_000
_FILMSTRIP_MAX_OUTPUT_TOKENS = 4096

_FILMSTRIP_SYSTEM_PROMPT: str = """You localize ONE specific target across a grid of video frames.
Each tile in the attached contact sheet is stamped in its top-left corner with `F<frame_idx>`.
Return ONLY valid JSON conforming to FilmstripBatchOutput.

Rules:
- Emit one entry for EVERY `frame_idx` listed in the request payload.
- Coordinates MUST be in that INDIVIDUAL TILE's own [0..1000] normalized space (NOT the full
  grid canvas!), where (0, 0) is the tile's top-left corner and (1000, 1000) is its bottom-right.
- Use `shot_context` and `prior_boxes_yxyx_1000` (aligned to `frame_indices`, each entry
  [y_min, x_min, y_max, x_max] in [0..1000] or null when unsupported) to stay locked on the SAME
  identity when multiple similar people or objects appear.
- A prior box is an approximate coarse hint and may be slightly lagged: re-localize tightly around
  the actual target in each tile rather than copying the prior verbatim.
- For a person, draw a tight box (y_min, x_min, y_max, x_max) around head and upper torso (or the
  visible torso if the head is out of frame) and set `face_cx`/`face_cy` to the center of the
  face/eyes when clearly visible, otherwise null.
- For a non-human target or focal object, draw a tight box around that exact object or focal region
  with `face_cx=null`, `face_cy=null`. Never expand the box to enclose a whole crowd or background.
- If the target has completely left the frame or is fully occluded, set `present: false`,
  y_min=0, x_min=0, y_max=1000, x_max=1000, face_cx=null, face_cy=null.
"""


class FilmstripTileOutput(StrictModel):
    """Single tile localization in that individual tile's [0..1000] coordinate system."""

    frame_idx: int = Field(ge=0)
    present: bool
    y_min: int = Field(ge=0, le=1000)
    x_min: int = Field(ge=0, le=1000)
    y_max: int = Field(ge=0, le=1000)
    x_max: int = Field(ge=0, le=1000)
    face_cx: int | None = Field(ge=0, le=1000)
    face_cy: int | None = Field(ge=0, le=1000)


class FilmstripBatchOutput(StrictModel):
    """Structured Output for one 4x5 labeled filmstrip contact sheet."""

    tiles: list[FilmstripTileOutput] = Field(min_length=1)


@dataclass(frozen=True)
class _Anchor:
    frame_idx: int
    box: NormalizedBox
    eye: NormalizedPoint | None


@dataclass(frozen=True)
class _SampledPoint:
    frame_idx: int
    cx: float
    cy: float
    box: NormalizedBox
    eye: NormalizedPoint | None
    is_anchor: bool


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _is_timeout_error(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower()


def _extract_usage_tokens(response: Any) -> tuple[int, int, int]:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return (0, 0, 0)
    prompt = int(getattr(usage, "prompt_token_count", 0) or 0)
    cached = int(getattr(usage, "cached_content_token_count", 0) or 0)
    candidates = int(getattr(usage, "candidates_token_count", 0) or 0)
    thoughts = int(getattr(usage, "thoughts_token_count", 0) or 0)
    return (max(0, prompt), max(0, cached), max(0, candidates + thoughts))


def _derive_head_bbox(
    primary_box: NormalizedBox,
    eye_anchor: NormalizedPoint | None,
) -> NormalizedBox | None:
    if eye_anchor is None:
        return None
    top_y = min(primary_box.y_min, max(0.0, eye_anchor.y - 0.06))
    forehead_h = max(0.025, eye_anchor.y - top_y)
    bot_y = min(primary_box.y_max, _clamp01(eye_anchor.y + 1.55 * forehead_h))
    if bot_y <= top_y + _MIN_BOX_SPAN:
        bot_y = _clamp01(top_y + 0.08)
    head_half_w = max(0.03, min(0.5 * primary_box.width, 0.85 * (bot_y - top_y)))
    x0 = _clamp01(max(primary_box.x_min, eye_anchor.x - head_half_w))
    x1 = _clamp01(min(primary_box.x_max, eye_anchor.x + head_half_w))
    if x1 <= x0 + _MIN_BOX_SPAN:
        x0, x1 = primary_box.x_min, primary_box.x_max
    return NormalizedBox(x_min=x0, y_min=top_y, x_max=x1, y_max=bot_y)


def _crop_size_norm(
    profile: MediaProfile, shot: ShotSegment, target_aspect: TargetAspect
) -> tuple[float, float]:
    """Compute normalized crop (w_norm, h_norm) fitting inside shot.active_rect."""
    source_ar = profile.display_width / max(1, profile.display_height)
    active = shot.active_rect
    h_base = active.height
    w_base = h_base * (target_aspect.ratio / max(1e-4, source_ar))
    if w_base > active.width:
        w_base = active.width
        h_base = min(active.height, w_base * (source_ar / max(1e-4, target_aspect.ratio)))
    return (
        float(max(1e-4, min(1.0, w_base))),
        float(max(1e-4, min(1.0, h_base))),
    )


def _deduplicate_sorted_frames(frames: list[TrackFrame]) -> list[TrackFrame]:
    """Sort TrackFrames by frame_idx and collapse duplicates, preferring eye_anchor entries."""
    by_idx: dict[int, TrackFrame] = {}
    for fr in sorted(frames, key=lambda f: f.frame_idx):
        existing = by_idx.get(fr.frame_idx)
        if existing is None or (existing.eye_anchor is None and fr.eye_anchor is not None):
            by_idx[fr.frame_idx] = fr
    return [by_idx[k] for k in sorted(by_idx)]


def _pair_anchors(prev: TrackFrame, cur: TrackFrame) -> tuple[float, float, float, float]:
    """Return consistent (px, py, cx, cy) using eyes only when both frames supply eye_anchor."""
    if prev.eye_anchor is not None and cur.eye_anchor is not None:
        return (prev.eye_anchor.x, prev.eye_anchor.y, cur.eye_anchor.x, cur.eye_anchor.y)
    return (prev.bbox.center_x, prev.bbox.center_y, cur.bbox.center_x, cur.bbox.center_y)


def _effective_sample_fps(shot: ShotSegment, frames: list[TrackFrame], fps: float) -> float:
    """Estimate the coarse track's sampling rate from shot.sample_fps or median frame spacing."""
    if shot.sample_fps is not None and shot.sample_fps > 0.0:
        return float(shot.sample_fps)
    safe_fps = max(1.0, fps)
    dts = [
        (cur.frame_idx - prev.frame_idx) / safe_fps
        for prev, cur in zip(frames, frames[1:], strict=False)
        if cur.frame_idx > prev.frame_idx
    ]
    if not dts:
        return 0.0
    med_dt = float(np.median(dts))
    return (1.0 / med_dt) if med_dt > 0.0 else 0.0


def should_refine_shot(
    shot: ShotSegment,
    decision: ShotDecision,
    primary_track: Track | None,
    profile: MediaProfile,
    target_aspect: TargetAspect,
    preset: ContentPreset,
    settings: Settings,
) -> bool:
    """Return True when a TRACK_SUBJECT shot warrants filmstrip + optical-flow refinement."""
    del preset  # Refinement gating uses measured subject geometry/motion, not preset labels.
    if not settings.enable_fast_track_refinement:
        return False
    if decision.framing_mode != FramingMode.TRACK_SUBJECT or primary_track is None:
        return False
    if shot.duration_sec < _MIN_SHOT_DUR_SEC or shot.frame_count < 4:
        return False

    frames = _deduplicate_sorted_frames(primary_track.frames)
    if not frames:
        return False

    w_crop, h_crop = _crop_size_norm(profile, shot, target_aspect)
    move_x = w_crop < (shot.active_rect.width - 1e-4)
    move_y = h_crop < (shot.active_rect.height - 1e-4)
    if not move_x and not move_y:
        return False

    eye_ratio = sum(1 for f in frames if f.eye_anchor is not None) / len(frames)
    median_w = float(np.median([f.bbox.width for f in frames]))
    if eye_ratio < 0.5 and median_w > (_MAX_NONFACE_WIDTH_WC * w_crop):
        return False

    eff_fps = _effective_sample_fps(shot, frames, profile.target_fps)
    if (
        eye_ratio == 0.0
        and primary_track.kind == TrackKind.OBJECT
        and (median_w < _MIN_NONFACE_OBJECT_WIDTH or eff_fps >= _FILMSTRIP_FPS - 1e-6)
    ):
        return False

    if len(frames) == 1:
        return decision.smoothing_preset == SmoothingPreset.RESPONSIVE and (
            frames[0].eye_anchor is not None
        )

    safe_fps = max(1.0, profile.target_fps)
    for prev, cur in zip(frames, frames[1:], strict=False):
        px, py, cx, cy = _pair_anchors(prev, cur)
        dt = (cur.frame_idx - prev.frame_idx) / safe_fps
        if move_x:
            dx = abs(cx - px)
            if dx > (_COARSE_JUMP_WC_THRESHOLD * w_crop):
                return True
            if dt >= 0.1 and (dx / dt) > (_COARSE_VEL_WC_THRESHOLD * w_crop):
                return True
        if move_y:
            dy = abs(cy - py)
            if dy > (_COARSE_JUMP_WC_THRESHOLD * h_crop):
                return True
            if dt >= 0.1 and (dy / dt) > (_COARSE_VEL_WC_THRESHOLD * h_crop):
                return True

    return decision.smoothing_preset == SmoothingPreset.RESPONSIVE and (
        eye_ratio >= 0.5
        or (
            median_w <= (_RESPONSIVE_ENTITY_MAX_WIDTH_WC * w_crop)
            and primary_track.kind in (TrackKind.FACE, TrackKind.PERSON)
        )
    )


def select_filmstrip_frame_indices(
    shot: ShotSegment,
    fps: float,
    sample_fps: float = _FILMSTRIP_FPS,
) -> list[int]:
    """Select exact inclusive frame indices spanning [start_frame, end_frame - 1]."""
    first = shot.start_frame
    last = shot.end_frame - 1
    if last <= first:
        return [first]
    step = max(1, int(round(max(1.0, fps) / max(0.5, sample_fps))))
    indices = list(range(first, last + 1, step))
    if indices[-1] != last:
        indices.append(last)
    return indices


def render_filmstrip_jpeg(
    frames_by_idx: dict[int, NDArray[np.uint8]],
    tile_indices: list[int],
) -> bytes | None:
    """Render up to 20 labeled exact-frame tiles into a single 4x5 JPEG contact sheet."""
    present = [idx for idx in tile_indices if idx in frames_by_idx]
    if not present:
        return None

    sample = frames_by_idx[present[0]]
    src_h, src_w = sample.shape[:2]
    ar = max(0.5, src_w / max(1, src_h))
    tile_w = min(_MAX_TILE_W, max(160, (src_w // 2) * 2))
    raw_h = int(round(tile_w / ar))
    tile_h = max(_MIN_TILE_H, min(_MAX_TILE_H, (raw_h // 2) * 2))

    cols = min(_FILMSTRIP_COLS, len(present))
    rows = max(1, min(_FILMSTRIP_ROWS, math.ceil(len(present) / cols)))
    canvas: NDArray[np.uint8] = np.full((rows * tile_h, cols * tile_w, 3), 18, dtype=np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX

    for pos, f_idx in enumerate(present[:_FILMSTRIP_BATCH_SIZE]):
        frame = frames_by_idx[f_idx]
        tile: NDArray[np.uint8] = (
            np.asarray(
                cv2.resize(frame, (tile_w, tile_h), interpolation=cv2.INTER_AREA),
                dtype=np.uint8,
            )
            if frame.shape[:2] != (tile_h, tile_w)
            else frame.copy()
        )
        label = f"F{f_idx}"
        (tw, th), baseline = cv2.getTextSize(label, font, 0.55, 1)
        cv2.rectangle(tile, (2, 2), (min(tile_w - 2, 10 + tw), 10 + th + baseline), (0, 0, 0), -1)
        cv2.putText(tile, label, (6, 6 + th), font, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        r, c = divmod(pos, cols)
        canvas[r * tile_h : (r + 1) * tile_h, c * tile_w : (c + 1) * tile_w] = tile

    ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    return bytes(buf.tobytes()) if ok else None


def _interpolate_coarse_priors(
    coarse_frames: list[TrackFrame],
    tile_indices: list[int],
    fps: float,
    w_crop: float,
) -> list[list[int] | None]:
    """Interpolate coarse boxes to [y_min, x_min, y_max, x_max] [0..1000] priors per tile."""
    frames = _deduplicate_sorted_frames(coarse_frames)
    if not frames:
        return [None for _ in tile_indices]

    safe_fps = max(1.0, fps)
    f_arr = np.array([f.frame_idx for f in frames], dtype=np.float64)
    y0 = np.interp(tile_indices, f_arr, [f.bbox.y_min for f in frames])
    x0 = np.interp(tile_indices, f_arr, [f.bbox.x_min for f in frames])
    y1 = np.interp(tile_indices, f_arr, [f.bbox.y_max for f in frames])
    x1 = np.interp(tile_indices, f_arr, [f.bbox.x_max for f in frames])

    jump_ranges: list[tuple[int, int]] = []
    for prev, cur in zip(frames, frames[1:], strict=False):
        px, _, cx, _ = _pair_anchors(prev, cur)
        if abs(cx - px) > (_PRIOR_MAX_JUMP_WC * w_crop):
            jump_ranges.append((prev.frame_idx, cur.frame_idx))

    priors: list[list[int] | None] = []
    for k, ti in enumerate(tile_indices):
        if len(frames) >= 2:
            nearest_sec = min(abs(ti - f.frame_idx) for f in frames) / safe_fps
            if nearest_sec > _PRIOR_MAX_GAP_SEC or any(lo < ti < hi for lo, hi in jump_ranges):
                priors.append(None)
                continue
        iy0 = int(max(0, min(999, round(float(y0[k]) * 1000.0))))
        ix0 = int(max(0, min(999, round(float(x0[k]) * 1000.0))))
        iy1 = int(max(iy0 + 1, min(1000, round(float(y1[k]) * 1000.0))))
        ix1 = int(max(ix0 + 1, min(1000, round(float(x1[k]) * 1000.0))))
        priors.append([iy0, ix0, iy1, ix1])
    return priors


def _localize_filmstrip_batch(
    client: Any,
    settings: Settings,
    grid_jpeg: bytes,
    tile_indices: list[int],
    subject_label: str,
    *,
    shot_context: str = "",
    prior_boxes: list[list[int] | None] | None = None,
    usage_out: list[int] | None = None,
) -> tuple[list[_Anchor], int, int, int]:
    """Call Gemini on one labeled 4x5 filmstrip JPEG to obtain exact-frame anchors."""
    cols = min(_FILMSTRIP_COLS, len(tile_indices))
    rows = max(1, min(_FILMSTRIP_ROWS, math.ceil(len(tile_indices) / cols)))
    payload: dict[str, Any] = {
        "subject": subject_label,
        "shot_context": shot_context[:240],
        "grid_cols": cols,
        "grid_rows": rows,
        "frame_indices": tile_indices,
    }
    if prior_boxes is not None:
        payload["prior_boxes_yxyx_1000"] = prior_boxes
    prompt = json.dumps(payload, separators=(",", ":"))
    image_part = types.Part(
        inline_data=types.Blob(data=grid_jpeg, mime_type="image/jpeg"),
        media_resolution=types.PartMediaResolution(
            level=types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH
        ),
    )
    config = types.GenerateContentConfig(
        system_instruction=_FILMSTRIP_SYSTEM_PROMPT,
        response_mime_type="application/json",
        response_json_schema=FilmstripBatchOutput.model_json_schema(),
        max_output_tokens=_FILMSTRIP_MAX_OUTPUT_TOKENS,
        http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
    )

    rng = secrets.SystemRandom()
    active_model = settings.gemini_model
    total_p = total_c = total_o = 0
    last_exc: Exception | None = None

    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=active_model,
                contents=[image_part, prompt],
                config=config,
            )
            p_tok, c_tok, o_tok = _extract_usage_tokens(response)
            total_p += p_tok
            total_c += c_tok
            total_o += o_tok
            if usage_out is not None and len(usage_out) == 3:
                usage_out[0] += p_tok
                usage_out[1] += c_tok
                usage_out[2] += o_tok
            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, FilmstripBatchOutput):
                batch_out = parsed
            else:
                raw_text = getattr(response, "text", None)
                if not raw_text:
                    raise ValueError("Empty response text from filmstrip localizer.")
                batch_out = FilmstripBatchOutput.model_validate_json(raw_text)

            allowed = set(tile_indices)
            by_idx: dict[int, _Anchor] = {}
            for tile in batch_out.tiles:
                if tile.frame_idx not in allowed or not tile.present:
                    continue
                x0 = _clamp01(min(tile.x_min, tile.x_max) / 1000.0)
                x1 = _clamp01(max(tile.x_min, tile.x_max) / 1000.0)
                y0 = _clamp01(min(tile.y_min, tile.y_max) / 1000.0)
                y1 = _clamp01(max(tile.y_min, tile.y_max) / 1000.0)
                if (x1 - x0) < _MIN_BOX_SPAN or (y1 - y0) < _MIN_BOX_SPAN:
                    continue
                eye: NormalizedPoint | None = None
                if tile.face_cx is not None and tile.face_cy is not None:
                    eye = NormalizedPoint(
                        x=_clamp01(tile.face_cx / 1000.0),
                        y=_clamp01(tile.face_cy / 1000.0),
                    )
                by_idx[tile.frame_idx] = _Anchor(
                    frame_idx=tile.frame_idx,
                    box=NormalizedBox(x_min=x0, y_min=y0, x_max=x1, y_max=y1),
                    eye=eye,
                )
            return [by_idx[k] for k in sorted(by_idx)], total_p, total_c, total_o
        except genai_errors.APIError as exc:
            last_exc = exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
            if attempt == 1:
                active_model = settings.gemini_fallback_model
            time.sleep((2.0**attempt) + rng.uniform(0.1, 0.4))
        except Exception as exc:
            last_exc = exc
            if attempt >= 1:
                if _is_timeout_error(exc) and attempt == 1:
                    active_model = settings.gemini_fallback_model
                    time.sleep(1.0)
                    continue
                raise
            time.sleep(0.5)

    raise RuntimeError(f"Filmstrip localizer failed: {last_exc}")


def _seed_lk_grid(
    cx_px: float,
    cy_px: float,
    box_w_px: float,
    box_h_px: float,
    frame_w: int,
    frame_h: int,
    *,
    track_head: bool,
) -> NDArray[np.float32]:
    rx = max(3.0, (0.30 if track_head else 0.32) * box_w_px)
    ry = max(3.0, (0.25 if track_head else 0.28) * box_h_px)
    gx = np.linspace(max(1.0, cx_px - rx), min(float(frame_w - 2), cx_px + rx), 7)
    gy = np.linspace(max(1.0, cy_px - ry), min(float(frame_h - 2), cy_px + ry), 7)
    xx, yy = np.meshgrid(gx, gy)
    return np.stack([xx.ravel(), yy.ravel()], axis=1).astype(np.float32).reshape(-1, 1, 2)


def _track_lk_one_way(
    grays: dict[int, NDArray[np.uint8]],
    f_start: int,
    pt_start: tuple[float, float],
    box_start: NormalizedBox,
    f_end: int,
    frame_w: int,
    frame_h: int,
    *,
    track_head: bool,
) -> tuple[dict[int, tuple[float, float]], bool]:
    """Track one center point from f_start to f_end at stride=1; return (traj, supported)."""
    cx = pt_start[0] * frame_w
    cy = pt_start[1] * frame_h
    bw = box_start.width * frame_w
    bh = box_start.height * frame_h
    pts = _seed_lk_grid(cx, cy, bw, bh, frame_w, frame_h, track_head=track_head)
    fb_thresh = _LK_FB_ERR_BASE_PX * (frame_w / 320.0)
    step = 1 if f_end >= f_start else -1
    traj: dict[int, tuple[float, float]] = {f_start: pt_start}

    total_steps = abs(f_end - f_start)
    low_feat_steps = 0
    low_feat_streak = 0
    max_low_feat_streak = 0

    cur = f_start
    while cur != f_end:
        nxt = cur + step
        g_cur = grays.get(cur)
        g_nxt = grays.get(nxt)
        step_supported = False
        if g_cur is not None and g_nxt is not None and len(pts) > 0:
            p1, st, _ = cv2.calcOpticalFlowPyrLK(
                g_cur,
                g_nxt,
                pts,
                None,
                winSize=(15, 15),
                maxLevel=3,
            )
            if p1 is not None and st is not None:
                p0r, st_r, _ = cv2.calcOpticalFlowPyrLK(
                    g_nxt,
                    g_cur,
                    p1,
                    None,
                    winSize=(15, 15),
                    maxLevel=3,
                )
                if p0r is not None and st_r is not None:
                    fb_err = np.linalg.norm(pts.reshape(-1, 2) - p0r.reshape(-1, 2), axis=1)
                    good = (st.ravel() == 1) & (st_r.ravel() == 1) & (fb_err < fb_thresh)
                    if int(good.sum()) >= 5:
                        dp = p1.reshape(-1, 2)[good] - pts.reshape(-1, 2)[good]
                        cx += float(np.median(dp[:, 0]))
                        cy += float(np.median(dp[:, 1]))
                        pts = p1[good].reshape(-1, 1, 2)
                        if len(pts) < 15:
                            pts = _seed_lk_grid(
                                cx, cy, bw, bh, frame_w, frame_h, track_head=track_head
                            )
                        step_supported = True
        if step_supported:
            low_feat_streak = 0
        else:
            low_feat_steps += 1
            low_feat_streak += 1
            max_low_feat_streak = max(max_low_feat_streak, low_feat_streak)
        traj[nxt] = (_clamp01(cx / frame_w), _clamp01(cy / frame_h))
        cur = nxt

    supported = max_low_feat_streak <= _LK_MAX_LOW_FEAT_STREAK and low_feat_steps <= (
        _LK_MAX_LOW_FEAT_RATIO * max(1, total_steps)
    )
    return traj, supported


def bridge_anchors_bidirectional_lk(
    grays: dict[int, NDArray[np.uint8]],
    f_start: int,
    pt_start: tuple[float, float],
    box_start: NormalizedBox,
    f_end: int,
    pt_end: tuple[float, float],
    box_end: NormalizedBox,
    *,
    track_head: bool,
    closure_max: float = _LK_CLOSURE_MAX,
) -> tuple[dict[int, tuple[float, float]], float, bool]:
    """Bridge [f_start, f_end] with bidirectional PyrLK; return (traj, closure, accepted)."""
    sample = grays.get(f_start)
    if sample is None or f_end <= f_start + 1:
        return {f_start: pt_start, f_end: pt_end}, 0.0, True

    frame_h, frame_w = sample.shape[:2]
    fwd, fwd_ok = _track_lk_one_way(
        grays, f_start, pt_start, box_start, f_end, frame_w, frame_h, track_head=track_head
    )
    bwd, bwd_ok = _track_lk_one_way(
        grays, f_end, pt_end, box_end, f_start, frame_w, frame_h, track_head=track_head
    )
    fwd_err = math.hypot(fwd[f_end][0] - pt_end[0], fwd[f_end][1] - pt_end[1])
    bwd_err = math.hypot(bwd[f_start][0] - pt_start[0], bwd[f_start][1] - pt_start[1])
    closure = max(fwd_err, bwd_err)
    if not fwd_ok or not bwd_ok or closure > closure_max:
        return {f_start: pt_start, f_end: pt_end}, closure, False

    span = float(f_end - f_start)
    blended: dict[int, tuple[float, float]] = {}
    for f_idx in range(f_start, f_end + 1):
        w = (f_idx - f_start) / span
        fx, fy = fwd[f_idx]
        bx, by = bwd[f_idx]
        blended[f_idx] = (_clamp01((1.0 - w) * fx + w * bx), _clamp01((1.0 - w) * fy + w * by))
    return blended, closure, True


def rdp_simplify_trajectory(
    points: list[tuple[int, float, float]],
    *,
    epsilon: float = _RDP_EPSILON,
    pinned_indices: set[int] | None = None,
) -> list[int]:
    """Iterative time-parameterized RDP matching Stage 3 linear np.interp error semantics."""
    n = len(points)
    if n <= 2:
        return list(range(n))

    keep = [False] * n
    keep[0] = True
    keep[-1] = True
    if pinned_indices:
        for idx in pinned_indices:
            if 0 <= idx < n:
                keep[idx] = True

    anchors = [i for i, flag in enumerate(keep) if flag]
    stack: list[tuple[int, int]] = [
        (a, b) for a, b in zip(anchors, anchors[1:], strict=False) if b - a > 1
    ]

    while stack:
        lo, hi = stack.pop()
        t0, x0, y0 = points[lo]
        t1, x1, y1 = points[hi]
        dt = float(t1 - t0)
        if dt <= 0.0:
            continue
        best_idx = -1
        best_err = epsilon
        for i in range(lo + 1, hi):
            ti, xi, yi = points[i]
            u = (ti - t0) / dt
            xh = x0 + u * (x1 - x0)
            yh = y0 + u * (y1 - y0)
            err = math.hypot(xi - xh, yi - yh)
            if err > best_err:
                best_err = err
                best_idx = i
        if best_idx != -1:
            keep[best_idx] = True
            if best_idx - lo > 1:
                stack.append((lo, best_idx))
            if hi - best_idx > 1:
                stack.append((best_idx, hi))

    return [i for i, flag in enumerate(keep) if flag]


def _translate_box_to_center(
    box: NormalizedBox,
    cx: float,
    cy: float,
) -> NormalizedBox:
    bw = box.width
    bh = box.height
    x0 = max(0.0, min(1.0 - bw, cx - 0.5 * bw))
    y0 = max(0.0, min(1.0 - bh, cy - 0.5 * bh))
    x1 = min(1.0, max(x0 + _MIN_BOX_SPAN, x0 + bw))
    y1 = min(1.0, max(y0 + _MIN_BOX_SPAN, y0 + bh))
    return NormalizedBox(x_min=x0, y_min=y0, x_max=x1, y_max=y1)


def _decode_shot_frames(
    cap: cv2.VideoCapture,
    start_frame: int,
    end_frame: int,
    tile_set: set[int],
    cur_pos: int,
) -> tuple[dict[int, NDArray[np.uint8]], dict[int, NDArray[np.uint8]], int]:
    """Read grayscale frames for [start_frame, end_frame) and BGR frames for tile_set."""
    grays: dict[int, NDArray[np.uint8]] = {}
    bgr_tiles: dict[int, NDArray[np.uint8]] = {}

    if cur_pos < 0 or start_frame < cur_pos or (start_frame - cur_pos) > 300:
        cap.set(cv2.CAP_PROP_POS_FRAMES, float(start_frame))
        cur_pos = start_frame
    else:
        while cur_pos < start_frame:
            if not cap.grab():
                return grays, bgr_tiles, -1
            cur_pos += 1

    for f_idx in range(start_frame, end_frame):
        ok, frame = cap.read()
        if not ok or frame is None or frame.size == 0:
            return grays, bgr_tiles, -1
        cur_pos = f_idx + 1
        h, w = frame.shape[:2]
        if w > _MAX_TILE_W:
            new_h = max(2, (int(round(h * (_MAX_TILE_W / float(w)))) // 2) * 2)
            resized = np.asarray(
                cv2.resize(frame, (_MAX_TILE_W, new_h), interpolation=cv2.INTER_AREA),
                dtype=np.uint8,
            )
        else:
            resized = np.asarray(frame, dtype=np.uint8)
        grays[f_idx] = np.asarray(cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY), dtype=np.uint8)
        if f_idx in tile_set:
            bgr_tiles[f_idx] = resized

    return grays, bgr_tiles, cur_pos


def _bridge_pair(
    a: _Anchor,
    b: _Anchor,
    grays: dict[int, NDArray[np.uint8]],
    fps: float,
) -> tuple[dict[int, tuple[float, float]] | None, float, bool]:
    gap_frames = b.frame_idx - a.frame_idx
    if gap_frames <= 1 or (gap_frames / max(1.0, fps)) > _LK_MAX_GAP_SEC:
        return None, 0.0, False
    both_eye = a.eye is not None and b.eye is not None
    p0 = (
        (a.eye.x, a.eye.y) if (both_eye and a.eye is not None) else (a.box.center_x, a.box.center_y)
    )
    p1 = (
        (b.eye.x, b.eye.y) if (both_eye and b.eye is not None) else (b.box.center_x, b.box.center_y)
    )
    return bridge_anchors_bidirectional_lk(
        grays, a.frame_idx, p0, a.box, b.frame_idx, p1, b.box, track_head=both_eye
    )


def _prune_isolated_outlier_anchors(
    anchors: list[_Anchor],
    grays: dict[int, NDArray[np.uint8]],
    fps: float,
) -> tuple[
    list[_Anchor], dict[tuple[int, int], tuple[dict[int, tuple[float, float]] | None, float, bool]]
]:
    """Drop an interior anchor when both adjacent bridges fail yet the skip-1 bridge passes."""
    cache: dict[tuple[int, int], tuple[dict[int, tuple[float, float]] | None, float, bool]] = {}

    def _get(a: _Anchor, b: _Anchor) -> tuple[dict[int, tuple[float, float]] | None, float, bool]:
        key = (a.frame_idx, b.frame_idx)
        if key not in cache:
            cache[key] = _bridge_pair(a, b, grays, fps)
        return cache[key]

    if len(anchors) < 3:
        return anchors, cache

    kept: list[_Anchor] = [anchors[0]]
    i = 1
    while i < len(anchors) - 1:
        prev_a = kept[-1]
        cur_a = anchors[i]
        next_a = anchors[i + 1]
        _, left_cl, left_ok = _get(prev_a, cur_a)
        _, right_cl, right_ok = _get(cur_a, next_a)
        if (
            not left_ok
            and not right_ok
            and left_cl > _LK_CLOSURE_MAX
            and right_cl > _LK_CLOSURE_MAX
        ):
            skip_traj, skip_cl, skip_ok = _get(prev_a, next_a)
            if skip_ok and skip_traj is not None and cur_a.frame_idx in skip_traj:
                cx = cur_a.eye.x if cur_a.eye is not None else cur_a.box.center_x
                cy = cur_a.eye.y if cur_a.eye is not None else cur_a.box.center_y
                sx, sy = skip_traj[cur_a.frame_idx]
                if math.hypot(cx - sx, cy - sy) > _LK_CLOSURE_MAX:
                    logger.debug(
                        "Dropped isolated outlier anchor f%d (left=%.3f right=%.3f skip=%.3f).",
                        cur_a.frame_idx,
                        left_cl,
                        right_cl,
                        skip_cl,
                    )
                    i += 1
                    continue
        kept.append(cur_a)
        i += 1
    kept.append(anchors[-1])
    return kept, cache


def _accept_refined_anchors(
    coarse_frames: list[TrackFrame],
    kept_anchors: list[_Anchor],
    requested_tiles: int,
    w_crop: float,
    h_crop: float,
    active: NormalizedBox,
) -> tuple[bool, str]:
    """Pre-RDP acceptance gate evaluated on unique pruned anchors."""
    if not kept_anchors:
        return False, "empty"

    presence = len(kept_anchors) / max(1, requested_tiles)
    if presence < _MIN_PRESENCE_RATIO:
        return False, f"low_presence:{presence:.2f}"

    lo_f = kept_anchors[0].frame_idx
    hi_f = kept_anchors[-1].frame_idx
    overlap = [f for f in coarse_frames if lo_f <= f.frame_idx <= hi_f]
    if not overlap:
        return False, "no_overlap"

    move_x = w_crop < (active.width - 1e-4)
    move_y = h_crop < (active.height - 1e-4)
    af = np.array([a.frame_idx for a in kept_anchors], dtype=np.float64)
    abx = np.array([a.box.center_x for a in kept_anchors], dtype=np.float64)
    aby = np.array([a.box.center_y for a in kept_anchors], dtype=np.float64)
    eye_anchors = [a for a in kept_anchors if a.eye is not None]
    ef = np.array([a.frame_idx for a in eye_anchors], dtype=np.float64) if eye_anchors else None
    aex = (
        np.array([a.eye.x for a in eye_anchors if a.eye is not None], dtype=np.float64)
        if eye_anchors
        else None
    )
    aey = (
        np.array([a.eye.y for a in eye_anchors if a.eye is not None], dtype=np.float64)
        if eye_anchors
        else None
    )

    errs: list[float] = []
    for cf in overlap:
        use_eye = (
            cf.eye_anchor is not None
            and ef is not None
            and aex is not None
            and aey is not None
            and float(ef[0]) <= cf.frame_idx <= float(ef[-1])
        )
        if (
            use_eye
            and cf.eye_anchor is not None
            and ef is not None
            and aex is not None
            and aey is not None
        ):
            rx = float(np.interp(cf.frame_idx, ef, aex))
            ry = float(np.interp(cf.frame_idx, ef, aey))
            cx, cy = cf.eye_anchor.x, cf.eye_anchor.y
        else:
            rx = float(np.interp(cf.frame_idx, af, abx))
            ry = float(np.interp(cf.frame_idx, af, aby))
            cx, cy = cf.bbox.center_x, cf.bbox.center_y
        err = 0.0
        if move_x:
            err = max(err, abs(rx - cx) / max(1e-4, w_crop))
        if move_y:
            err = max(err, abs(ry - cy) / max(1e-4, h_crop))
        errs.append(err)

    if len(errs) >= 2:
        med_err = float(np.median(errs))
        if med_err > _MAX_DIVERGENCE_WC:
            return False, f"divergence:{med_err:.2f}"
    elif len(errs) == 1 and errs[0] > _MAX_SINGLE_ANCHOR_DIVERGENCE_WC:
        return False, f"single_divergence:{errs[0]:.2f}"

    non_eye = [a for a in kept_anchors if a.eye is None]
    if non_eye and coarse_frames:
        cf_idx = np.array([f.frame_idx for f in coarse_frames], dtype=np.float64)
        cf_w = np.array([f.bbox.width for f in coarse_frames], dtype=np.float64)
        bad_w = 0
        for a in non_eye:
            cw = float(np.interp(a.frame_idx, cf_idx, cf_w))
            if a.box.width > (_MAX_NONFACE_WIDTH_WC * w_crop) and a.box.width > (
                _MAX_WIDTH_GROWTH_RATIO * max(0.05, cw)
            ):
                bad_w += 1
        if (bad_w / len(non_eye)) >= 0.50:
            return False, f"width_growth:{bad_w}/{len(non_eye)}"

    return True, "accepted"


def _merge_coarse_metadata_and_tails(
    coarse_frames: list[TrackFrame],
    refined_frames: list[TrackFrame],
) -> list[TrackFrame]:
    """Interpolate coarse metadata onto refined frames and retain outer coarse frames."""
    if not coarse_frames or not refined_frames:
        return refined_frames

    cf_idx = np.array([f.frame_idx for f in coarse_frames], dtype=np.float64)
    cf_gaze = np.array([f.gaze_dir_x for f in coarse_frames], dtype=np.float64)
    cf_lip = np.array([f.lip_activity for f in coarse_frames], dtype=np.float64)
    cf_spk = np.array([f.speaking_score for f in coarse_frames], dtype=np.float64)

    enriched: list[TrackFrame] = []
    for rf in refined_frames:
        gaze = float(np.clip(np.interp(rf.frame_idx, cf_idx, cf_gaze), -1.0, 1.0))
        lip = float(_clamp01(float(np.interp(rf.frame_idx, cf_idx, cf_lip))))
        spk = float(_clamp01(float(np.interp(rf.frame_idx, cf_idx, cf_spk))))
        nearest_idx = int(np.argmin(np.abs(cf_idx - rf.frame_idx)))
        active_spk = coarse_frames[nearest_idx].active_speaker
        fl = rf.face_landmarks
        if fl is not None:
            fl = fl.model_copy(
                update={"gaze_dir_x": gaze, "lip_activity": lip, "speaking_score": spk}
            )
        enriched.append(
            rf.model_copy(
                update={
                    "gaze_dir_x": gaze,
                    "lip_activity": lip,
                    "speaking_score": spk,
                    "active_speaker": active_spk,
                    "face_landmarks": fl,
                }
            )
        )

    lo_f = enriched[0].frame_idx
    hi_f = enriched[-1].frame_idx
    outer = [f for f in coarse_frames if f.frame_idx < lo_f or f.frame_idx > hi_f]
    return _deduplicate_sorted_frames([*outer, *enriched])


def _prune_and_build_refined_track(
    anchors: list[_Anchor],
    grays: dict[int, NDArray[np.uint8]],
    fps: float,
) -> tuple[list[_Anchor], list[TrackFrame]]:
    """Prune outliers, bridge anchor pairs with bidirectional PyrLK, and RDP-compact."""
    if not anchors:
        return [], []

    anchors, bridge_cache = _prune_isolated_outlier_anchors(anchors, grays, fps)

    sampled: list[_SampledPoint] = []
    for idx, anchor in enumerate(anchors):
        ax = anchor.eye.x if anchor.eye is not None else anchor.box.center_x
        ay = anchor.eye.y if anchor.eye is not None else anchor.box.center_y
        if not sampled or sampled[-1].frame_idx != anchor.frame_idx:
            sampled.append(_SampledPoint(anchor.frame_idx, ax, ay, anchor.box, anchor.eye, True))

        if idx + 1 >= len(anchors):
            continue
        nxt = anchors[idx + 1]
        gap_frames = nxt.frame_idx - anchor.frame_idx
        if gap_frames <= 1 or (gap_frames / max(1.0, fps)) > _LK_MAX_GAP_SEC:
            continue

        both_eye = anchor.eye is not None and nxt.eye is not None
        if both_eye and anchor.eye is not None and nxt.eye is not None:
            p0 = (anchor.eye.x, anchor.eye.y)
            p1 = (nxt.eye.x, nxt.eye.y)
        else:
            p0 = (anchor.box.center_x, anchor.box.center_y)
            p1 = (nxt.box.center_x, nxt.box.center_y)

        key = (anchor.frame_idx, nxt.frame_idx)
        bridged, closure, accepted = bridge_cache.get(key) or _bridge_pair(anchor, nxt, grays, fps)
        if not accepted or bridged is None:
            logger.debug(
                "Rejected LK bridge f%d->f%d (closure=%.3f > %.3f); using linear interp.",
                anchor.frame_idx,
                nxt.frame_idx,
                closure,
                _LK_CLOSURE_MAX,
            )
            continue

        off0_x = anchor.box.center_x - p0[0]
        off0_y = anchor.box.center_y - p0[1]
        off1_x = nxt.box.center_x - p1[0]
        off1_y = nxt.box.center_y - p1[1]
        span = float(gap_frames)

        for f_idx in range(anchor.frame_idx + 1, nxt.frame_idx):
            tx, ty = bridged[f_idx]
            u = (f_idx - anchor.frame_idx) / span
            bw = anchor.box.width + u * (nxt.box.width - anchor.box.width)
            bh = anchor.box.height + u * (nxt.box.height - anchor.box.height)
            bcx = tx + off0_x + u * (off1_x - off0_x)
            bcy = ty + off0_y + u * (off1_y - off0_y)
            interp_box = _translate_box_to_center(
                NormalizedBox(
                    x_min=0.0,
                    y_min=0.0,
                    x_max=max(_MIN_BOX_SPAN, min(1.0, bw)),
                    y_max=max(_MIN_BOX_SPAN, min(1.0, bh)),
                ),
                bcx,
                bcy,
            )
            eye_pt = NormalizedPoint(x=tx, y=ty) if both_eye else None
            sampled.append(_SampledPoint(f_idx, tx, ty, interp_box, eye_pt, False))

    pinned = {i for i, sp in enumerate(sampled) if sp.is_anchor}
    kept = rdp_simplify_trajectory(
        [(sp.frame_idx, sp.cx, sp.cy) for sp in sampled],
        epsilon=_RDP_EPSILON,
        pinned_indices=pinned,
    )

    out_frames: list[TrackFrame] = []
    for i in kept:
        sp = sampled[i]
        head_bbox = _derive_head_bbox(sp.box, sp.eye)
        fl = (
            FaceLandmarks(
                head_bbox=head_bbox,
                eye_anchor=sp.eye,
                gaze_dir_x=0.0,
                lip_activity=0.0,
                speaking_score=0.0,
            )
            if sp.eye is not None
            else None
        )
        out_frames.append(
            TrackFrame(
                frame_idx=sp.frame_idx,
                time_sec=round(sp.frame_idx / max(1.0, fps), 4),
                bbox=sp.box,
                head_bbox=head_bbox,
                eye_anchor=sp.eye,
                face_landmarks=fl,
            )
        )
    return anchors, out_frames


def _build_refined_track_frames(
    anchors: list[_Anchor],
    grays: dict[int, NDArray[np.uint8]],
    fps: float,
) -> list[TrackFrame]:
    """Bridge anchor pairs with bidirectional PyrLK, gate on closure, and RDP-compact."""
    _, out_frames = _prune_and_build_refined_track(anchors, grays, fps)
    return out_frames


def refine_fast_tracks(
    manifest: MediaManifest,
    registry: TrackRegistry,
    segments: list[ShotDecision],
    settings: Settings,
    *,
    preset: ContentPreset,
    target_aspect: TargetAspect,
    resolve_tracking_video: Callable[[], Path | None],
    client_factory: Callable[[], Any],
) -> tuple[TrackRegistry, int, int, int]:
    """Refine fast-motion TRACK_SUBJECT tracks using filmstrip anchors + bidirectional PyrLK."""
    if not settings.enable_fast_track_refinement:
        return registry, 0, 0, 0

    shots_by_id = {s.shot_id: s for s in manifest.shots}
    reg_shots_by_id = {s.shot_id: s for s in registry.shots}
    tracks_by_id = {t.track_id: t for t in registry.tracks}
    targets: list[tuple[ShotSegment, ShotDecision, Track]] = []
    for dec in segments:
        shot = shots_by_id.get(dec.shot_id)
        track = tracks_by_id.get(dec.primary_track_id) if dec.primary_track_id is not None else None
        if shot is None or track is None:
            continue
        reg_shot = reg_shots_by_id.get(dec.shot_id)
        if shot.sample_fps is None and reg_shot is not None and reg_shot.sample_fps is not None:
            shot = shot.model_copy(update={"sample_fps": reg_shot.sample_fps})
        if should_refine_shot(shot, dec, track, manifest.media, target_aspect, preset, settings):
            targets.append((shot, dec, track))

    if not targets:
        return registry, 0, 0, 0

    video_path = resolve_tracking_video()
    if video_path is None or not video_path.is_file():
        return registry, 0, 0, 0

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        logger.warning(
            "Fast-track refinement could not open %s; keeping coarse tracks.", video_path
        )
        return registry, 0, 0, 0

    fps = manifest.media.target_fps
    client = client_factory()
    total_p = total_c = total_o = 0
    replaced_tracks: dict[int, Track] = {}
    targets.sort(key=lambda item: item[0].start_frame)
    cur_pos = 0

    try:
        for shot, dec, track in targets:
            tile_indices = select_filmstrip_frame_indices(shot, fps, sample_fps=_FILMSTRIP_FPS)
            grays, bgr_tiles, cur_pos = _decode_shot_frames(
                cap, shot.start_frame, shot.end_frame, set(tile_indices), cur_pos
            )
            if len(bgr_tiles) < len(tile_indices) or len(grays) < shot.frame_count:
                logger.warning(
                    "Fast-track decode truncated for %s (%d/%d tiles, %d/%d frames); skip.",
                    shot.shot_id,
                    len(bgr_tiles),
                    len(tile_indices),
                    len(grays),
                    shot.frame_count,
                )
                continue

            coarse_frames = _deduplicate_sorted_frames(track.frames)
            w_crop, h_crop = _crop_size_norm(manifest.media, shot, target_aspect)
            shot_anchors: list[_Anchor] = []
            batch_usage = [0, 0, 0]
            try:
                for offset in range(0, len(tile_indices), _FILMSTRIP_BATCH_SIZE):
                    batch = tile_indices[offset : offset + _FILMSTRIP_BATCH_SIZE]
                    grid_jpeg = render_filmstrip_jpeg(bgr_tiles, batch)
                    if grid_jpeg is None:
                        continue
                    priors = _interpolate_coarse_priors(coarse_frames, batch, fps, w_crop)
                    anchors, _, _, _ = _localize_filmstrip_batch(
                        client,
                        settings,
                        grid_jpeg,
                        batch,
                        track.label,
                        shot_context=dec.rationale,
                        prior_boxes=priors,
                        usage_out=batch_usage,
                    )
                    shot_anchors.extend(anchors)
            except Exception as exc:
                logger.warning(
                    "Fast-track filmstrip refinement failed for %s (%s); keeping coarse track.",
                    shot.shot_id,
                    exc,
                )
                continue
            finally:
                total_p += batch_usage[0]
                total_c += batch_usage[1]
                total_o += batch_usage[2]

            shot_anchors.sort(key=lambda a: a.frame_idx)
            kept_anchors, refined_frames = _prune_and_build_refined_track(shot_anchors, grays, fps)
            accepted, reason = _accept_refined_anchors(
                coarse_frames,
                kept_anchors,
                len(tile_indices),
                w_crop,
                h_crop,
                shot.active_rect,
            )
            if not accepted or not refined_frames:
                logger.info(
                    "Fast-track rejected refinement for %s (%s); keeping coarse track.",
                    shot.shot_id,
                    reason,
                )
                continue

            merged_frames = _merge_coarse_metadata_and_tails(coarse_frames, refined_frames)
            refined_eye_ratio = sum(1 for a in kept_anchors if a.eye is not None) / len(
                kept_anchors
            )
            next_kind = TrackKind.FACE if refined_eye_ratio >= 0.5 else track.kind
            replaced_tracks[track.track_id] = track.model_copy(
                update={"frames": merged_frames, "kind": next_kind}
            )
    finally:
        cap.release()

    if not replaced_tracks:
        return registry, total_p, total_c, total_o

    new_tracks = [replaced_tracks.get(t.track_id, t) for t in registry.tracks]
    return registry.model_copy(update={"tracks": new_tracks}), total_p, total_c, total_o
