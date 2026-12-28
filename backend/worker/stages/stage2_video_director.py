"""Option B: Native Vertex AI Gemini Video Understanding Director.

Uses Vertex AI `gemini-helium` (fallback `gemini-4-hydrogen`) direct video+audio chapter
reasoning with `google-genai 3.x` `content_layers` slicing, `MediaProcessing.STATIC`,
zero-download `midpoints.zip` anchor grids, optional `TRANSCRIPT` global context pre-pass,
per-chapter resumable checkpointing, live progress callbacks, and real `CostMetrics`.
"""

from __future__ import annotations

import json
import logging
import math
import mimetypes
import secrets
import threading
import time
import zipfile
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from numpy.typing import NDArray
from pydantic import Field

from app.core.config import Settings
from app.models.contracts import (
    ChapterCheckpoint,
    ContentPreset,
    CostMetrics,
    FaceLandmarks,
    FramingMode,
    FramingPlan,
    GlobalContextBrief,
    MediaManifest,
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
    WideFallback,
)
from worker.stages.stage2_fast_track import refine_fast_tracks

logger = logging.getLogger(__name__)

_MAX_INLINE_BYTES = 20 * 1024 * 1024  # 20 MiB Vertex AI inline Part cap
_MAX_CHAPTER_SEC = 60.0
_MAX_SHOTS_PER_CHAPTER = 12
_MIN_SPLIT_SEPARATION = 0.20
_MAX_SPLIT_IOU = 0.35
_MIN_BOX_SPAN = 1e-3

_ANCHOR_COLS = 4
_ANCHOR_ROWS = 3
_ANCHOR_TILE_W = 320
_ANCHOR_TILE_H = 180
_REQUEST_TIMEOUT_MS = 120_000
_MAX_OUTPUT_TOKENS = 16384
_PREPASS_MAX_OUTPUT_TOKENS = 2048

# Global Gemini Helium / Gemini 4 Hydrogen pricing (USD per 1M tokens).
_USD_PER_M_UNCACHED_INPUT = 1.50
_USD_PER_M_CACHED_INPUT = 0.15
_USD_PER_M_OUTPUT = 7.50


# ---------------------------------------------------------------------------
# Public Progress Event & Structured Output Schemas
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChapterProgressEvent:
    """Real-time per-chapter progress update emitted during Stage 2 direction."""

    chapter_index: int
    completed_chapters: int
    total_chapters: int
    completed_shots: int
    total_shots: int
    resumed: bool
    model_name: str


class VideoBox1000(StrictModel):
    """Gemini native [0..1000] [y_min, x_min, y_max, x_max] bounding box."""

    y_min: int = Field(ge=0, le=1000)
    x_min: int = Field(ge=0, le=1000)
    y_max: int = Field(ge=0, le=1000)
    x_max: int = Field(ge=0, le=1000)


class VideoKeyframeOutput(StrictModel):
    """Single sampled-frame spatial keyframe returned by the Video Director."""

    frame_index: int = Field(ge=0)
    primary_box: VideoBox1000
    eye_x: int | None = Field(default=None, ge=0, le=1000)
    eye_y: int | None = Field(default=None, ge=0, le=1000)
    gaze_dir_x: float = Field(default=0.0, ge=-1.0, le=1.0)
    secondary_box: VideoBox1000 | None = None
    active_speaker_slot: Literal["primary", "secondary"] | None = None


class VideoShotDirectorOutput(StrictModel):
    """Per-shot framing policy and spatial keyframes aligned to Stage 0 cuts."""

    shot_id: str = Field(min_length=1)
    framing_mode: FramingMode
    smoothing_preset: SmoothingPreset
    subject_label: str = Field(min_length=1, max_length=64)
    secondary_label: str = Field(max_length=64)
    keyframes: list[VideoKeyframeOutput]
    text_safe_zones: list[VideoBox1000]
    confidence: float = Field(ge=0.0, le=1.0)
    needs_review: bool
    rationale: str = Field(min_length=5, max_length=240)


class VideoDirectorChapterOutput(StrictModel):
    """Chapter-level Structured Output emitted by Vertex AI Gemini Video Director."""

    chapter_index: int = Field(ge=0)
    shots: list[VideoShotDirectorOutput] = Field(min_length=1)


# ---------------------------------------------------------------------------
# System Prompts (Static Prefixes for Vertex AI Implicit Caching)
# ---------------------------------------------------------------------------

_TRANSCRIPT_PREPASS_SYSTEM_PROMPT: str = """You summarize the full audio transcript of a long 16:9
video into a compact GlobalContextBrief JSON object (<= 300 words total) to guide downstream
vertical video reframing chapters.
Return ONLY valid JSON conforming to GlobalContextBrief:
- speakers: up to 8 concise speaker names or roles mentioned in the transcript.
- topic_summary: 2-3 concise sentences describing the overall show, topic, and format.
- visual_cues: up to 8 concise hints about demos, slides, lower-thirds, or key visual segments.
- primary_speaker_hint: name or role of the main host/narrator if clear, else null.
"""

VIDEO_DIRECTOR_SYSTEM_PROMPT: str = """You are the Smart-Cropping Engine V3 Video Director.
You receive:
1. A 16:9 video chapter (clip clock starts at 0.0s, corresponding to video_start_offset_sec in
   the source video), with native audio when relevant.
2. A labeled 4x3 Shot-Index Reference Grid image (when attached) showing the exact visual
   midpoint frame of EVERY shot_id in this chapter, stamped with `shot_id [clip_start-clip_end]`.
3. A JSON chapter digest listing every shot's exact clip-relative interval
   [clip_start_sec, clip_end_sec] and absolute interval [start_time, end_time].

CRITICAL VISUAL ALIGNMENT RULE:
ALWAYS verify what is actually inside each `shot_id` against its labeled tile in the Shot-Index
Reference Grid FIRST before choosing a framing_mode or drawing boxes! Never assign a previous
or next shot's subjects to the wrong shot_id. Use the video+audio stream for motion trajectories
within each shot and for active-speaker listening.

Return ONLY valid JSON conforming to VideoDirectorChapterOutput.

===============================================================================
1. LOCKED FRAMING MODES (FramingMode)
===============================================================================
Choose the single best FramingMode for every shot_id:
- TRACK_SUBJECT:
  Use when one primary person, face, animal, vehicle, or action focal point leads the shot.
  YOU MUST populate `keyframes` with at least 1 keyframe using exact integer `frame_index` values
  from that shot's `sampled_frame_indices` list (cover the full shot; never invent timestamps or
  interpolate indices). NEVER return empty `keyframes` for TRACK_SUBJECT.
  Draw a tight, accurate `primary_box` around the subject's head+shoulders or focal object.
  Always provide `eye_x` and `eye_y` when a human face is visible, plus `gaze_dir_x` (-1.0 left,
  +1.0 right). Set `secondary_label` to "".
- SPEAKER_CUT:
  Use in a continuous multi-speaker shot (>= 3.0s) where two visible people talk in turns
  (listen to the audio track and watch lips). YOU MUST populate `keyframes` with BOTH
  `primary_box` (Speaker A), `secondary_box` (Speaker B), and `active_speaker_slot`
  ("primary" or "secondary") at each timestamp.
- SPLIT_SCREEN_2UP:
  Use ONLY when the shot genuinely shows TWO DISTINCT people/subjects on opposite sides of the
  frame (horizontal centers separated by >= 200 units, non-overlapping) who are BOTH important
  simultaneously (couch two-shot, debate, reaction). NEVER use SPLIT_SCREEN_2UP for a single
  person, baby, or solo performer! YOU MUST populate `keyframes` with distinct non-overlapping
  `primary_box` (top pane) and `secondary_box` (bottom pane).
- FIT_WIDTH_BLUR_PAD:
  Use whenever cropping horizontally to 9:16 would mutilate essential wide content:
  * Brand end-cards, product taglines, URLs, legal disclaimers, title cards, full-width logos.
  * Screen recordings, slide decks, code editors, spreadsheets, dashboards, UI demos.
  * Wide group shots (>= 3 subjects spanning the full width) or wide graphics/scoreboards.
  Set `keyframes: []`, `subject_label: "wide_graphic"`, `secondary_label: ""`.
- STATIC_CENTER:
  Use for pure scenery, landscapes, establishing exteriors, empty rooms, or crowds with no
  single focal subject and no wide text/graphics to protect.
  Set `keyframes: []`, `subject_label: "scenery"`, `secondary_label: ""`.
- MANUAL_CROP:
  FORBIDDEN for AI output. Never emit MANUAL_CROP.

===============================================================================
2. SMOOTHING PRESETS (SmoothingPreset)
===============================================================================
- LOCKED: Tripod-lock feel for FIT_WIDTH_BLUR_PAD, STATIC_CENTER, slides, and seated interviews.
- CINEMATIC: Smooth damped pans for interviews, lifestyle, commercials, and general video.
- RESPONSIVE: Low-latency tracking for SPORTS_ACTION, rapid jumps/running, or fast camera pans.

===============================================================================
3. COORDINATE CONVENTION, TIMESTAMPS & CINEMATOGRAPHY RULES
===============================================================================
- ALL bounding boxes use integer [0..1000] coordinates ordered [y_min, x_min, y_max, x_max],
  where (0, 0) is top-left and (1000, 1000) is bottom-right.
- The video clip has `sampled_frame_count` frames sampled at `sample_fps`, indexed 0 .. N-1.
  Set every keyframe's `frame_index` to an exact integer from that shot's `sampled_frame_indices`
  list; NEVER invent floating-point timestamps or shift indices between frames.
- NEVER slice human faces! Place `primary_box` tightly around the person's head and upper torso
  and ALWAYS set `eye_x`, `eye_y` when visible so headroom keeps eyes near the upper third.
- For title cards, end-cards, URLs, and full-width text overlays (e.g. brand logo + URL),
  ALWAYS select FIT_WIDTH_BLUR_PAD so zero characters are truncated.
- For lower-third name chyrons, captions, or scorebugs inside a TRACK_SUBJECT shot, emit their
  [y_min, x_min, y_max, x_max] boxes in `text_safe_zones` (or `[]` if none).
- Emit exactly ONE VideoShotDirectorOutput entry for EVERY `shot_id` in the chapter digest.
- Every `rationale` MUST be a concise non-empty sentence (5..240 chars) describing what is
  actually visible in that specific shot's reference tile and video clip.

===============================================================================
4. CONTENT PRESET GUIDANCE
===============================================================================
- AUTO_DIRECTOR: Balance all 5 automated modes using video, audio, and text legibility cues.
- SPEAKER_INTERVIEW: Listen closely to the audio track; favor TRACK_SUBJECT on the active
  speaker, SPEAKER_CUT for alternating wide shots, SPLIT_SCREEN_2UP for simultaneous two-shots,
  and FIT_WIDTH_BLUR_PAD for full-width slides or end-cards.
- SPORTS_ACTION: Track the ball or active play with RESPONSIVE smoothing and emit a keyframe for
  every integer `frame_index` in the shot's `sampled_frame_indices` list. Use FIT_WIDTH_BLUR_PAD
  only for full-width scoreboards/graphics.
- SCREEN_DEMO: Default to FIT_WIDTH_BLUR_PAD for slides, terminals, and full-screen UI. Use
  TRACK_SUBJECT only when a narrow UI panel or presenter fills <= 45% of width cleanly.
"""


# ---------------------------------------------------------------------------
# Geometry, Token Metering, and Slicing Helpers
# ---------------------------------------------------------------------------


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _box_iou(a: NormalizedBox, b: NormalizedBox) -> float:
    ix0 = max(a.x_min, b.x_min)
    iy0 = max(a.y_min, b.y_min)
    ix1 = min(a.x_max, b.x_max)
    iy1 = min(a.y_max, b.y_max)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = a.area + b.area - inter
    return inter / union if union > 0.0 else 0.0


def _box1000_to_normalized(box: VideoBox1000) -> NormalizedBox | None:
    """Convert Gemini native [0..1000] [y_min, x_min, y_max, x_max] to NormalizedBox."""
    x0 = _clamp01(min(box.x_min, box.x_max) / 1000.0)
    x1 = _clamp01(max(box.x_min, box.x_max) / 1000.0)
    y0 = _clamp01(min(box.y_min, box.y_max) / 1000.0)
    y1 = _clamp01(max(box.y_min, box.y_max) / 1000.0)
    if (x1 - x0) < _MIN_BOX_SPAN or (y1 - y0) < _MIN_BOX_SPAN:
        return None
    return NormalizedBox(x_min=x0, y_min=y0, x_max=x1, y_max=y1)


def _derive_head_bbox(
    primary_box: NormalizedBox,
    eye_anchor: NormalizedPoint | None,
) -> NormalizedBox | None:
    """Derive a head bounding box so Stage 3 headroom rules never misread a full-body box."""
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


def _infer_track_kind(label: str, has_eye: bool) -> TrackKind:
    if has_eye:
        return TrackKind.FACE
    lower = label.lower()
    if any(tok in lower for tok in ("face", "head", "speaker", "host", "guest")):
        return TrackKind.FACE
    if any(
        tok in lower
        for tok in ("person", "man", "woman", "child", "girl", "boy", "player", "athlete", "people")
    ):
        return TrackKind.PERSON
    return TrackKind.OBJECT


def _guess_video_mime_type(input_path: Path | None, source_gcs_uri: str | None) -> str:
    candidate = source_gcs_uri or (str(input_path) if input_path is not None else "")
    mime, _ = mimetypes.guess_type(candidate)
    if mime and mime.startswith("video/"):
        return mime
    return "video/mp4"


def _resolve_content_layers(
    preset: ContentPreset,
    has_audio: bool,
    settings: Settings,
) -> list[types.VideoMetadataContentLayer] | None:
    """Select optimal Vertex AI content_layers to avoid paying audio tokens when unneeded."""
    if not settings.enable_content_layers:
        return None
    if preset in (ContentPreset.SCREEN_DEMO, ContentPreset.SPORTS_ACTION) or not has_audio:
        return [types.VideoMetadataContentLayer.FRAMES]
    return None


def _extract_usage_tokens(response: Any) -> tuple[int, int, int]:
    """Return (prompt_tokens, cached_tokens, output_tokens) including thoughts_token_count."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return (0, 0, 0)
    prompt = int(getattr(usage, "prompt_token_count", 0) or 0)
    cached = int(getattr(usage, "cached_content_token_count", 0) or 0)
    candidates = int(getattr(usage, "candidates_token_count", 0) or 0)
    thoughts = int(getattr(usage, "thoughts_token_count", 0) or 0)
    return (max(0, prompt), max(0, cached), max(0, candidates + thoughts))


def _estimate_usd(prompt_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    """Compute USD cost using global Gemini Helium / Hydrogen rates."""
    uncached = max(0, prompt_tokens - cached_tokens)
    usd = (
        uncached * _USD_PER_M_UNCACHED_INPUT
        + cached_tokens * _USD_PER_M_CACHED_INPUT
        + output_tokens * _USD_PER_M_OUTPUT
    ) / 1_000_000.0
    return round(usd, 6)


def _format_global_context_prefix(brief: GlobalContextBrief | None) -> str:
    """Format a compact <=400-token global context block appended to static system_instruction."""
    if brief is None:
        return VIDEO_DIRECTOR_SYSTEM_PROMPT
    speakers = ", ".join(s.strip()[:48] for s in brief.speakers[:8] if s.strip())
    cues = "; ".join(c.strip()[:80] for c in brief.visual_cues[:8] if c.strip())
    summary = brief.topic_summary.strip()[:480]
    hint = brief.primary_speaker_hint.strip()[:64] if brief.primary_speaker_hint else "none"
    block = (
        "\n\n===============================================================================\n"
        "5. GLOBAL VIDEO CONTEXT BRIEF (WHOLE-VIDEO TRANSCRIPT PRE-PASS)\n"
        "===============================================================================\n"
        f"- Speakers: {speakers or 'unspecified'}\n"
        f"- Primary Speaker Hint: {hint}\n"
        f"- Topic Summary: {summary or 'unspecified'}\n"
        f"- Visual Cues: {cues or 'none'}\n"
    )
    return f"{VIDEO_DIRECTOR_SYSTEM_PROMPT}{block}"


# ---------------------------------------------------------------------------
# Defensive >60s Legacy Shot Virtual Sub-Windowing & Chapter Partitioning
# ---------------------------------------------------------------------------


def _expand_long_shots_for_analysis(
    shots: list[ShotSegment],
    fps: float,
) -> tuple[list[ShotSegment], dict[str, str]]:
    """Defensively split any legacy >60s shot into <=60s virtual windows for bounded slicing."""
    analysis_shots: list[ShotSegment] = []
    virtual_to_parent: dict[str, str] = {}

    for shot in shots:
        if shot.duration_sec <= _MAX_CHAPTER_SEC:
            analysis_shots.append(shot)
            continue

        num_windows = max(2, int(math.ceil(shot.duration_sec / _MAX_CHAPTER_SEC)))
        total_frames = shot.frame_count
        for win_idx in range(num_windows):
            sf = shot.start_frame + (win_idx * total_frames) // num_windows
            ef = shot.start_frame + ((win_idx + 1) * total_frames) // num_windows
            if ef <= sf:
                ef = min(shot.end_frame, sf + 1)
            st = shot.start_time + (win_idx * shot.duration_sec) / num_windows
            et = shot.start_time + ((win_idx + 1) * shot.duration_sec) / num_windows
            if et <= st:
                et = min(shot.end_time, st + (1.0 / max(fps, 1.0)))
            vid = f"{shot.shot_id}__win{win_idx:03d}"
            virtual_to_parent[vid] = shot.shot_id
            analysis_shots.append(
                shot.model_copy(
                    update={
                        "shot_id": vid,
                        "start_frame": sf,
                        "end_frame": ef,
                        "start_time": round(st, 4),
                        "end_time": round(et, 4),
                        "is_synthetic_boundary": win_idx > 0 or shot.is_synthetic_boundary,
                    }
                )
            )
    return analysis_shots, virtual_to_parent


def _partition_chapters(shots: list[ShotSegment]) -> list[list[ShotSegment]]:
    chapters: list[list[ShotSegment]] = []
    current: list[ShotSegment] = []
    for shot in shots:
        if not current:
            current.append(shot)
            continue
        span = shot.end_time - current[0].start_time
        if span > _MAX_CHAPTER_SEC or len(current) >= _MAX_SHOTS_PER_CHAPTER:
            chapters.append(current)
            current = [shot]
        else:
            current.append(shot)
    if current:
        chapters.append(current)
    return chapters


def _select_chapter_fps(
    chapter_shots: list[ShotSegment],
    preset: ContentPreset,
    explicit_fps: float | None,
) -> float:
    """Choose adaptive sampling FPS so rapid <1.5s cuts never starve for video frames."""
    if explicit_fps is not None:
        return max(0.1, min(24.0, float(explicit_fps)))

    durations = sorted(s.duration_sec for s in chapter_shots)
    min_dur = durations[0]
    p25_dur = durations[max(0, (len(durations) - 1) // 4)]

    if preset == ContentPreset.SPORTS_ACTION:
        return 3.0 if p25_dur < 1.2 else 2.0
    if p25_dur < 1.2 or min_dur < 0.8:
        return 3.0
    if p25_dur < 2.0:
        return 2.0
    return 1.0


def _compute_integer_clip_bounds(
    chapter_shots: list[ShotSegment],
    total_duration_sec: float,
) -> tuple[int, int]:
    """Align VideoMetadata offsets to integer seconds to prevent fractional-second drift."""
    start_sec = max(0, int(math.floor(chapter_shots[0].start_time)))
    end_sec = max(
        start_sec + 1,
        min(int(math.ceil(total_duration_sec)), int(math.ceil(chapter_shots[-1].end_time))),
    )
    return start_sec, end_sec


# ---------------------------------------------------------------------------
# Shot-Index Reference Grid Rendering (Archive-First, Zero Video Download)
# ---------------------------------------------------------------------------


def _stamp_anchor_tile(
    frame: NDArray[np.uint8],
    shot: ShotSegment,
    video_start_offset: int,
) -> NDArray[np.uint8]:
    tile: NDArray[np.uint8] = (
        cv2.resize(frame, (_ANCHOR_TILE_W, _ANCHOR_TILE_H), interpolation=cv2.INTER_AREA).astype(
            np.uint8
        )
        if frame.shape[:2] != (_ANCHOR_TILE_H, _ANCHOR_TILE_W)
        else frame.copy()
    )
    clip_s = max(0.0, shot.start_time - video_start_offset)
    clip_e = max(clip_s + 0.05, shot.end_time - video_start_offset)
    label = f"{shot.shot_id} [{clip_s:.1f}-{clip_e:.1f}s]"
    font = cv2.FONT_HERSHEY_SIMPLEX
    (tw, th), baseline = cv2.getTextSize(label, font, 0.45, 1)
    cv2.rectangle(
        tile,
        (4, 4),
        (min(_ANCHOR_TILE_W - 2, 12 + tw), 12 + th + baseline),
        (0, 0, 0),
        -1,
    )
    cv2.putText(tile, label, (8, 8 + th), font, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
    return tile


def _render_chapter_anchor_grid_from_archive(
    midpoints_zip_path: Path,
    chapter_shots: list[ShotSegment],
    video_start_offset: int,
    *,
    virtual_to_parent: dict[str, str] | None = None,
) -> bytes | None:
    """Stitch a 4x3 labeled midpoint grid directly from Stage 0's midpoints.zip archive."""
    if not midpoints_zip_path.is_file():
        return None
    try:
        with zipfile.ZipFile(midpoints_zip_path, "r") as zf:
            names = set(zf.namelist())
            rows = max(1, min(_ANCHOR_ROWS, math.ceil(len(chapter_shots) / _ANCHOR_COLS)))
            cols = min(_ANCHOR_COLS, len(chapter_shots))
            canvas: NDArray[np.uint8] = np.full(
                (rows * _ANCHOR_TILE_H, cols * _ANCHOR_TILE_W, 3), 18, dtype=np.uint8
            )
            decoded_any = False

            for idx, shot in enumerate(chapter_shots[: _ANCHOR_COLS * _ANCHOR_ROWS]):
                member = f"{shot.shot_id}.jpg"
                if member not in names and virtual_to_parent and shot.shot_id in virtual_to_parent:
                    member = f"{virtual_to_parent[shot.shot_id]}.jpg"
                if member not in names:
                    continue
                raw = zf.read(member)
                arr = np.frombuffer(raw, dtype=np.uint8)
                frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if frame is None or frame.size == 0:
                    continue
                decoded_any = True
                tile = _stamp_anchor_tile(
                    np.asarray(frame, dtype=np.uint8), shot, video_start_offset
                )
                r = idx // cols
                c = idx % cols
                y0 = r * _ANCHOR_TILE_H
                x0 = c * _ANCHOR_TILE_W
                canvas[y0 : y0 + _ANCHOR_TILE_H, x0 : x0 + _ANCHOR_TILE_W] = tile

            if not decoded_any:
                return None
            ok_enc, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok_enc:
                return None
            return bytes(buf.tobytes())
    except (OSError, zipfile.BadZipFile) as exc:
        logger.warning("Failed to read midpoints archive %s (%s).", midpoints_zip_path, exc)
        return None


def _render_chapter_anchor_grid_jpeg(
    input_path: Path | None,
    chapter_shots: list[ShotSegment],
    video_start_offset: int,
) -> bytes | None:
    """Fallback: render a 4x3 labeled midpoint grid by seeking a local video file."""
    if input_path is None or not input_path.is_file():
        return None
    cap = cv2.VideoCapture(str(input_path))
    if not cap.isOpened():
        cap.release()
        return None

    try:
        rows = max(1, min(_ANCHOR_ROWS, math.ceil(len(chapter_shots) / _ANCHOR_COLS)))
        cols = min(_ANCHOR_COLS, len(chapter_shots))
        grid_h = rows * _ANCHOR_TILE_H
        grid_w = cols * _ANCHOR_TILE_W
        canvas: NDArray[np.uint8] = np.full((grid_h, grid_w, 3), 18, dtype=np.uint8)
        decoded_any = False

        for idx, shot in enumerate(chapter_shots[: _ANCHOR_COLS * _ANCHOR_ROWS]):
            mid_frame = (shot.start_frame + shot.end_frame) // 2
            cap.set(cv2.CAP_PROP_POS_FRAMES, float(mid_frame))
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                mid_ms = 0.5 * (shot.start_time + shot.end_time) * 1000.0
                cap.set(cv2.CAP_PROP_POS_MSEC, mid_ms)
                ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                continue

            decoded_any = True
            tile = _stamp_anchor_tile(np.asarray(frame, dtype=np.uint8), shot, video_start_offset)
            r = idx // cols
            c = idx % cols
            y0 = r * _ANCHOR_TILE_H
            x0 = c * _ANCHOR_TILE_W
            canvas[y0 : y0 + _ANCHOR_TILE_H, x0 : x0 + _ANCHOR_TILE_W] = tile

        if not decoded_any:
            return None

        ok_enc, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if not ok_enc:
            return None
        return bytes(buf.tobytes())
    finally:
        cap.release()


# ---------------------------------------------------------------------------
# Vertex AI Payloads, Transcript Pre-Pass, and Chapter Execution
# ---------------------------------------------------------------------------


def _shot_sampled_frame_indices(
    shot: ShotSegment,
    video_start_offset: int,
    sample_fps: float,
    sampled_frame_count: int,
) -> list[int]:
    """Return sampled frame indices whose bin midpoint (k + 0.5) / fps falls inside the shot."""
    safe_fps = max(1e-3, sample_fps)
    indices: list[int] = []
    for k in range(sampled_frame_count):
        t_mid = video_start_offset + (k + 0.5) / safe_fps
        if (shot.start_time - 1e-6) <= t_mid <= (shot.end_time + 1e-6):
            indices.append(k)
    if indices:
        return indices
    shot_mid = 0.5 * (shot.start_time + shot.end_time)
    nearest = int(round((shot_mid - video_start_offset) * safe_fps - 0.5))
    return [max(0, min(sampled_frame_count - 1, nearest))]


def _build_chapter_prompt(
    chapter_index: int,
    chapter_shots: list[ShotSegment],
    manifest: MediaManifest,
    preset: ContentPreset,
    target_aspect: TargetAspect,
    video_start_offset: int,
    video_end_offset: int,
    sample_fps: float,
    has_anchor_grid: bool,
) -> str:
    sampled_frame_count = max(
        1, int(round(max(1, video_end_offset - video_start_offset) * sample_fps))
    )
    shot_rows = [
        {
            "shot_id": s.shot_id,
            "clip_start_sec": round(max(0.0, s.start_time - video_start_offset), 3),
            "clip_end_sec": round(max(0.05, s.end_time - video_start_offset), 3),
            "abs_start_time": round(s.start_time, 3),
            "abs_end_time": round(s.end_time, 3),
            "duration_sec": round(s.duration_sec, 3),
            "sampled_frame_indices": _shot_sampled_frame_indices(
                s, video_start_offset, sample_fps, sampled_frame_count
            ),
            "active_rect": {
                "x_min": round(s.active_rect.x_min, 4),
                "y_min": round(s.active_rect.y_min, 4),
                "x_max": round(s.active_rect.x_max, 4),
                "y_max": round(s.active_rect.y_max, 4),
            },
        }
        for s in chapter_shots
    ]
    payload = {
        "chapter_index": chapter_index,
        "video_start_offset_sec": video_start_offset,
        "video_end_offset_sec": video_end_offset,
        "sample_fps": sample_fps,
        "sampled_frame_count": sampled_frame_count,
        "anchor_grid_attached": has_anchor_grid,
        "timestamp_mode": "sampled_frame_index_0_to_N_minus_1",
        "content_preset": preset.value,
        "target_aspect": target_aspect.value,
        "source_resolution": f"{manifest.media.display_width}x{manifest.media.display_height}",
        "has_audio": manifest.media.has_audio,
        "narrow_source": manifest.media.narrow_source,
        "shots": shot_rows,
    }
    return json.dumps(payload, separators=(",", ":"))


def _build_video_part(
    input_path: Path | None,
    source_gcs_uri: str | None,
    video_start_offset: int,
    video_end_offset: int,
    effective_fps: float,
    res_level: types.PartMediaResolutionLevel,
    *,
    content_layers: list[types.VideoMetadataContentLayer] | None = None,
) -> types.Part | None:
    mime_type = _guess_video_mime_type(input_path, source_gcs_uri)
    video_meta = types.VideoMetadata(
        start_offset=f"{video_start_offset}s",
        end_offset=f"{video_end_offset}s",
        fps=effective_fps,
        content_layers=content_layers,
    )
    media_res = types.PartMediaResolution(level=res_level)

    if source_gcs_uri is not None and source_gcs_uri.startswith("gs://"):
        return types.Part(
            file_data=types.FileData(file_uri=source_gcs_uri, mime_type=mime_type),
            video_metadata=video_meta,
            media_resolution=media_res,
            media_processing=types.MediaProcessing.STATIC,
        )

    if input_path is not None and input_path.is_file():
        size_bytes = input_path.stat().st_size
        if size_bytes <= _MAX_INLINE_BYTES:
            return types.Part(
                inline_data=types.Blob(data=input_path.read_bytes(), mime_type=mime_type),
                video_metadata=video_meta,
                media_resolution=media_res,
                media_processing=types.MediaProcessing.STATIC,
            )
        logger.warning(
            "Local video %s is %.1f MiB (>20 MiB inline cap) and source_gcs_uri is unset; "
            "cannot send inline video bytes to Vertex AI.",
            input_path,
            size_bytes / (1024 * 1024),
        )
    return None


def _is_timeout_error(exc: BaseException) -> bool:
    """Detect stdlib, httpx, or transport timeout exceptions without hard httpx import."""
    return isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower()


def _run_transcript_prepass(
    client: Any,
    *,
    source_gcs_uri: str,
    input_path: Path | None,
    settings: Settings,
) -> tuple[GlobalContextBrief | None, int, int, int]:
    """Run one whole-video TRANSCRIPT pre-pass for long videos (>=300s) to ground chapters."""
    mime_type = _guess_video_mime_type(input_path, source_gcs_uri)
    transcript_part = types.Part(
        file_data=types.FileData(file_uri=source_gcs_uri, mime_type=mime_type),
        video_metadata=types.VideoMetadata(
            content_layers=[types.VideoMetadataContentLayer.TRANSCRIPT],
        ),
        media_processing=types.MediaProcessing.STATIC,
    )
    config = types.GenerateContentConfig(
        system_instruction=_TRANSCRIPT_PREPASS_SYSTEM_PROMPT,
        response_mime_type="application/json",
        response_json_schema=GlobalContextBrief.model_json_schema(),
        max_output_tokens=_PREPASS_MAX_OUTPUT_TOKENS,
        http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
    )

    active_model = settings.gemini_model
    for attempt in range(2):
        try:
            response = client.models.generate_content(
                model=active_model,
                contents=[
                    transcript_part,
                    "Summarize the speakers, overall topic, and key visual cues for reframing.",
                ],
                config=config,
            )
            p_tok, c_tok, o_tok = _extract_usage_tokens(response)
            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, GlobalContextBrief):
                return parsed, p_tok, c_tok, o_tok
            raw_text = getattr(response, "text", None)
            if not raw_text:
                raise ValueError("Empty response text from transcript pre-pass.")
            brief = GlobalContextBrief.model_validate_json(raw_text)
            return brief, p_tok, c_tok, o_tok
        except Exception as exc:
            if attempt == 0:
                logger.warning(
                    "Transcript pre-pass failed on %s (%s); retrying with fallback %s.",
                    active_model,
                    exc,
                    settings.gemini_fallback_model,
                )
                active_model = settings.gemini_fallback_model
            else:
                logger.warning(
                    "Transcript pre-pass failed non-fatally (%s); proceeding without brief.", exc
                )
    return None, 0, 0, 0


def _find_missing_keyframe_shots(
    chapter_out: VideoDirectorChapterOutput,
    expected_shot_ids: list[str],
) -> list[str]:
    by_id = {s.shot_id: s for s in chapter_out.shots}
    bad: list[str] = []
    for sid in expected_shot_ids:
        item = by_id.get(sid)
        if item is None:
            bad.append(sid)
            continue
        if (
            item.framing_mode
            in (FramingMode.TRACK_SUBJECT, FramingMode.SPEAKER_CUT, FramingMode.SPLIT_SCREEN_2UP)
            and not item.keyframes
        ):
            bad.append(sid)
    return bad


def _call_video_director_chapter(
    client: Any,
    *,
    settings: Settings,
    system_instruction: str,
    video_part: types.Part,
    anchor_grid_jpeg: bytes | None,
    prompt_json: str,
    expected_shot_ids: list[str],
) -> tuple[VideoDirectorChapterOutput, str, int, int, int]:
    """Invoke Vertex AI gemini-helium (fallback gemini-4-hydrogen) for one chapter."""
    # Gemini Helium / Gemini 4 Hydrogen invariants:
    # - thinking_level must be LOW/MEDIUM/HIGH (never thinking_budget or MINIMAL -> HTTP 400).
    # - Never pass temperature, top_p, or top_k (ignored by Gemini 4+ models).
    # - Use response_json_schema (not response_schema) to avoid SDK Schema strictness errors.
    # - Cap max_output_tokens and enforce 120s HTTP timeout to prevent runaway hangs.
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        response_mime_type="application/json",
        response_json_schema=VideoDirectorChapterOutput.model_json_schema(),
        max_output_tokens=_MAX_OUTPUT_TOKENS,
        http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
    )

    base_contents: list[Any] = [video_part]
    if anchor_grid_jpeg is not None:
        base_contents.append(
            types.Part(
                inline_data=types.Blob(data=anchor_grid_jpeg, mime_type="image/jpeg"),
                media_resolution=types.PartMediaResolution(
                    level=types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH
                ),
            )
        )

    rng = secrets.SystemRandom()
    active_model = settings.gemini_model
    last_exc: Exception | None = None
    correction_note = ""
    best_output: VideoDirectorChapterOutput | None = None
    best_model = active_model
    total_prompt = 0
    total_cached = 0
    total_output = 0

    for attempt in range(4):
        contents = (
            [*base_contents, f"{prompt_json}\n{correction_note}"]
            if correction_note
            else [*base_contents, prompt_json]
        )
        try:
            response = client.models.generate_content(
                model=active_model,
                contents=contents,
                config=config,
            )
            p_tok, c_tok, o_tok = _extract_usage_tokens(response)
            total_prompt += p_tok
            total_cached += c_tok
            total_output += o_tok
            if p_tok or o_tok:
                logger.info(
                    "gemini-video chapter usage (model=%s): prompt=%s cached=%s output=%s",
                    active_model,
                    p_tok,
                    c_tok,
                    o_tok,
                )
            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, VideoDirectorChapterOutput):
                chapter_out = parsed
            else:
                raw_text = getattr(response, "text", None)
                if not raw_text:
                    raise ValueError("Empty response text from Vertex AI Video Director.")
                chapter_out = VideoDirectorChapterOutput.model_validate_json(raw_text)

            best_output = chapter_out
            best_model = active_model
            missing = _find_missing_keyframe_shots(chapter_out, expected_shot_ids)
            if not missing or attempt >= 1:
                return chapter_out, active_model, total_prompt, total_cached, total_output

            logger.warning(
                "gemini-video chapter returned missing/empty keyframes for %s; retrying once.",
                missing,
            )
            correction_note = (
                "CORRECTION REQUIRED: You omitted required keyframes for these shot_ids: "
                f"{missing}. Re-emit the full chapter JSON with >=1 valid [0..1000] keyframe "
                "for every TRACK_SUBJECT/SPEAKER_CUT/SPLIT_SCREEN_2UP shot."
            )
        except genai_errors.APIError as exc:
            last_exc = exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 3:
                if best_output is not None:
                    return best_output, best_model, total_prompt, total_cached, total_output
                raise
            if attempt == 2:
                active_model = settings.gemini_fallback_model
            time.sleep((2.0**attempt) + rng.uniform(0.1, 0.5))
        except Exception as exc:
            last_exc = exc
            if best_output is not None:
                return best_output, best_model, total_prompt, total_cached, total_output
            if _is_timeout_error(exc):
                logger.warning(
                    "gemini-video chapter timed out (attempt=%d, model=%s): %s",
                    attempt + 1,
                    active_model,
                    exc,
                )
                if attempt >= 2:
                    raise
                if attempt == 1:
                    active_model = settings.gemini_fallback_model
                time.sleep(1.0 + rng.uniform(0.1, 0.4))
                continue
            if attempt >= 1:
                raise
            time.sleep(0.5)

    if best_output is not None:
        return best_output, best_model, total_prompt, total_cached, total_output
    raise RuntimeError(f"Video director invocation exhausted retries: {last_exc}")


# ---------------------------------------------------------------------------
# Checkpoint I/O & Virtual Sub-Window Merge
# ---------------------------------------------------------------------------


def _load_valid_checkpoint(
    checkpoint_path: Path,
    expected_shot_ids: list[str],
) -> tuple[ChapterCheckpoint, VideoDirectorChapterOutput] | None:
    if not checkpoint_path.is_file():
        return None
    try:
        ckpt = ChapterCheckpoint.model_validate_json(checkpoint_path.read_text(encoding="utf-8"))
        if ckpt.shot_ids != expected_shot_ids or ckpt.chapter_output is None:
            return None
        parsed_out = VideoDirectorChapterOutput.model_validate(ckpt.chapter_output)
        return ckpt, parsed_out
    except Exception as exc:
        logger.warning("Ignoring corrupt/mismatched checkpoint %s (%s).", checkpoint_path, exc)
        return None


def _write_checkpoint_atomic(checkpoint_path: Path, ckpt: ChapterCheckpoint) -> None:
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = checkpoint_path.with_suffix(".json.tmp")
    tmp_path.write_text(ckpt.model_dump_json(indent=2), encoding="utf-8")
    tmp_path.replace(checkpoint_path)


def _normalize_keyframe_times(
    keyframes: list[VideoKeyframeOutput],
    shot: ShotSegment,
    video_start_offset: int,
    sample_fps: float,
) -> list[tuple[float, VideoKeyframeOutput]]:
    """Map sampled frame_index to bin-midpoint absolute time clamped to [start_time, end_time]."""
    if not keyframes:
        return []

    safe_fps = max(1e-3, sample_fps)
    normalized: list[tuple[float, VideoKeyframeOutput]] = []
    for kf in keyframes:
        # Vertex AI VideoMetadata(fps=f) samples at bin midpoints (k + 0.5) / f (ffmpeg round=near).
        t_raw = video_start_offset + (kf.frame_index + 0.5) / safe_fps
        t_abs = max(shot.start_time, min(shot.end_time, t_raw))
        normalized.append((t_abs, kf))
    normalized.sort(key=lambda item: item[0])
    return normalized


def _merge_virtual_shot_outputs(
    parent_shot: ShotSegment,
    window_results: list[tuple[ShotSegment, VideoShotDirectorOutput | None, int, float]],
) -> tuple[VideoShotDirectorOutput | None, list[tuple[float, VideoKeyframeOutput]]]:
    """Merge <=60s virtual window outputs back into one shot output with exact absolute times."""
    valid_entries = [
        (w_shot, w_out, v_start, s_fps)
        for w_shot, w_out, v_start, s_fps in window_results
        if w_out is not None
    ]
    if not valid_entries:
        return None, []

    mode_counts = Counter(w_out.framing_mode for _, w_out, _, _ in valid_entries)
    dominant_mode = mode_counts.most_common(1)[0][0]
    smooth_counts = Counter(w_out.smoothing_preset for _, w_out, _, _ in valid_entries)
    dominant_smooth = smooth_counts.most_common(1)[0][0]

    merged_timed: list[tuple[float, VideoKeyframeOutput]] = []
    merged_text: list[VideoBox1000] = []
    for w_shot, w_out, v_start, s_fps in valid_entries:
        merged_timed.extend(_normalize_keyframe_times(w_out.keyframes, w_shot, v_start, s_fps))
        merged_text.extend(w_out.text_safe_zones)
    merged_timed.sort(key=lambda item: item[0])

    first_out = valid_entries[0][1]
    avg_conf = sum(w_out.confidence for _, w_out, _, _ in valid_entries) / len(valid_entries)
    any_review = any(w_out.needs_review for _, w_out, _, _ in valid_entries) or (
        len(valid_entries) < len(window_results)
    )
    merged_out = VideoShotDirectorOutput(
        shot_id=parent_shot.shot_id,
        framing_mode=dominant_mode,
        smoothing_preset=dominant_smooth,
        subject_label=first_out.subject_label,
        secondary_label=first_out.secondary_label,
        keyframes=[kf for _, kf in merged_timed],
        text_safe_zones=merged_text,
        confidence=round(_clamp01(avg_conf), 4),
        needs_review=any_review,
        rationale=first_out.rationale[:240],
    )
    return merged_out, merged_timed


# ---------------------------------------------------------------------------
# Shot Materialization & Fallback
# ---------------------------------------------------------------------------


def _fallback_shot_decision(
    shot: ShotSegment,
    manifest: MediaManifest,
    *,
    preset: ContentPreset,
    seg_index: int,
    reason: str | None,
) -> ShotDecision:
    if manifest.media.narrow_source or preset == ContentPreset.SCREEN_DEMO:
        mode = FramingMode.FIT_WIDTH_BLUR_PAD
        rationale = "Narrow or screen-demo source preserved with full-width blur pad."
    else:
        mode = FramingMode.STATIC_CENTER
        rationale = "Holding static center frame."
    return ShotDecision(
        segment_id=f"seg_{seg_index:04d}",
        shot_id=shot.shot_id,
        start_frame=shot.start_frame,
        end_frame=shot.end_frame,
        start_time=shot.start_time,
        end_time=shot.end_time,
        framing_mode=mode,
        smoothing_preset=SmoothingPreset.LOCKED,
        primary_track_id=None,
        secondary_track_id=None,
        confidence=0.0 if reason else 0.85,
        needs_review=reason is not None,
        review_reasons=[reason] if reason else [],
        rationale=rationale,
    )


def _materialize_shot(
    shot: ShotSegment,
    llm_shot: VideoShotDirectorOutput | None,
    manifest: MediaManifest,
    *,
    video_start_offset: int,
    sample_fps: float,
    preset: ContentPreset,
    default_smoothing: SmoothingPreset,
    next_track_id: int,
    seg_index: int,
    precomputed_keyframes: list[tuple[float, VideoKeyframeOutput]] | None = None,
) -> tuple[ShotSegment, list[Track], ShotDecision, int]:
    """Convert one Gemini VideoShotDirectorOutput into TrackRegistry tracks and a ShotDecision."""
    if llm_shot is None:
        decision = _fallback_shot_decision(
            shot,
            manifest,
            preset=preset,
            seg_index=seg_index,
            reason="deterministic_fallback:missing_shot_output",
        )
        return shot.model_copy(update={"track_ids": []}), [], decision, next_track_id

    mode = llm_shot.framing_mode
    review_reasons: list[str] = []
    if llm_shot.needs_review:
        review_reasons.append("director_flagged_review")

    if mode == FramingMode.MANUAL_CROP:
        decision = _fallback_shot_decision(
            shot,
            manifest,
            preset=preset,
            seg_index=seg_index,
            reason="deterministic_fallback:forbidden_manual_crop",
        )
        return shot.model_copy(update={"track_ids": []}), [], decision, next_track_id

    protected_boxes: list[NormalizedBox] = []
    for raw_tb in llm_shot.text_safe_zones:
        nb = _box1000_to_normalized(raw_tb)
        if nb is not None:
            protected_boxes.append(nb)

    if mode in (FramingMode.FIT_WIDTH_BLUR_PAD, FramingMode.STATIC_CENTER):
        decision = ShotDecision(
            segment_id=f"seg_{seg_index:04d}",
            shot_id=shot.shot_id,
            start_frame=shot.start_frame,
            end_frame=shot.end_frame,
            start_time=shot.start_time,
            end_time=shot.end_time,
            framing_mode=mode,
            smoothing_preset=SmoothingPreset.LOCKED,
            primary_track_id=None,
            secondary_track_id=None,
            protected_text_boxes=protected_boxes,
            confidence=llm_shot.confidence,
            needs_review=llm_shot.needs_review or llm_shot.confidence < 0.55,
            review_reasons=review_reasons,
            rationale=(llm_shot.rationale or f"{mode.value} selected.")[:240],
        )
        return shot.model_copy(update={"track_ids": []}), [], decision, next_track_id

    fps = manifest.media.target_fps
    norm_kfs = (
        precomputed_keyframes
        if precomputed_keyframes is not None
        else _normalize_keyframe_times(llm_shot.keyframes, shot, video_start_offset, sample_fps)
    )

    primary_frames: list[TrackFrame] = []
    secondary_frames: list[TrackFrame] = []
    primary_has_eye = False

    for t_abs, kf in norm_kfs:
        pbox = _box1000_to_normalized(kf.primary_box)
        if pbox is None:
            continue
        f_idx = max(shot.start_frame, min(shot.end_frame - 1, int(round(t_abs * fps))))
        eye: NormalizedPoint | None = None
        if kf.eye_x is not None and kf.eye_y is not None:
            eye = NormalizedPoint(x=_clamp01(kf.eye_x / 1000.0), y=_clamp01(kf.eye_y / 1000.0))
            primary_has_eye = True
        head_bbox = _derive_head_bbox(pbox, eye)

        if kf.active_speaker_slot == "primary":
            p_spk, s_spk = 0.95, 0.05
            p_active_speaker, s_active_speaker = True, False
        elif kf.active_speaker_slot == "secondary":
            p_spk, s_spk = 0.05, 0.95
            p_active_speaker, s_active_speaker = False, True
        else:
            p_spk, s_spk = 0.80, 0.50
            p_active_speaker, s_active_speaker = False, False

        fl = (
            FaceLandmarks(
                head_bbox=head_bbox,
                eye_anchor=eye,
                gaze_dir_x=kf.gaze_dir_x,
                lip_activity=p_spk,
                speaking_score=p_spk,
            )
            if eye is not None
            else None
        )
        primary_frames.append(
            TrackFrame(
                frame_idx=f_idx,
                time_sec=round(t_abs, 4),
                bbox=pbox,
                head_bbox=head_bbox,
                eye_anchor=eye,
                gaze_dir_x=kf.gaze_dir_x,
                lip_activity=p_spk,
                speaking_score=p_spk,
                active_speaker=p_active_speaker,
                face_landmarks=fl,
            )
        )

        if kf.secondary_box is not None:
            sbox = _box1000_to_normalized(kf.secondary_box)
            if sbox is not None:
                secondary_frames.append(
                    TrackFrame(
                        frame_idx=f_idx,
                        time_sec=round(t_abs, 4),
                        bbox=sbox,
                        lip_activity=s_spk,
                        speaking_score=s_spk,
                        active_speaker=s_active_speaker,
                    )
                )

    if not primary_frames:
        decision = _fallback_shot_decision(
            shot,
            manifest,
            preset=preset,
            seg_index=seg_index,
            reason="deterministic_fallback:no_valid_keyframes",
        )
        return shot.model_copy(update={"track_ids": []}), [], decision, next_track_id

    shot_tracks: list[Track] = []
    primary_id = next_track_id
    next_track_id += 1
    p_kind = _infer_track_kind(llm_shot.subject_label, primary_has_eye)
    p_mean_spk = sum(f.speaking_score for f in primary_frames) / len(primary_frames)
    primary_track = Track(
        track_id=primary_id,
        shot_id=shot.shot_id,
        kind=p_kind,
        label=llm_shot.subject_label or "subject",
        confidence=llm_shot.confidence,
        diarized_speaker_tag=(
            "1" if mode in (FramingMode.SPEAKER_CUT, FramingMode.SPLIT_SCREEN_2UP) else None
        ),
        mean_speaking_score=_clamp01(p_mean_spk),
        frames=primary_frames,
    )
    shot_tracks.append(primary_track)

    secondary_id: int | None = None
    if secondary_frames:
        secondary_id = next_track_id
        next_track_id += 1
        s_kind = _infer_track_kind(llm_shot.secondary_label, False)
        s_mean_spk = sum(f.speaking_score for f in secondary_frames) / len(secondary_frames)
        shot_tracks.append(
            Track(
                track_id=secondary_id,
                shot_id=shot.shot_id,
                kind=s_kind,
                label=llm_shot.secondary_label or "secondary",
                confidence=llm_shot.confidence,
                diarized_speaker_tag=(
                    "2" if mode in (FramingMode.SPEAKER_CUT, FramingMode.SPLIT_SCREEN_2UP) else None
                ),
                mean_speaking_score=_clamp01(s_mean_spk),
                frames=secondary_frames,
            )
        )

    if mode == FramingMode.SPLIT_SCREEN_2UP:
        if secondary_id is None:
            mode = FramingMode.TRACK_SUBJECT
            review_reasons.append("downgraded_split_missing_secondary")
        else:
            p_cx = sum(f.bbox.center_x for f in primary_frames) / len(primary_frames)
            s_cx = sum(f.bbox.center_x for f in secondary_frames) / len(secondary_frames)
            mean_iou = sum(
                _box_iou(pf.bbox, sf.bbox)
                for pf, sf in zip(primary_frames, secondary_frames, strict=False)
            ) / max(1, min(len(primary_frames), len(secondary_frames)))
            if abs(p_cx - s_cx) < _MIN_SPLIT_SEPARATION or mean_iou > _MAX_SPLIT_IOU:
                mode = FramingMode.TRACK_SUBJECT
                secondary_id = None
                review_reasons.append("downgraded_split_insufficient_separation")
    elif mode == FramingMode.SPEAKER_CUT and secondary_id is None:
        mode = FramingMode.TRACK_SUBJECT
        review_reasons.append("downgraded_speaker_cut_single_track")
    elif mode == FramingMode.TRACK_SUBJECT:
        secondary_id = None

    smooth = llm_shot.smoothing_preset or default_smoothing
    needs_review = llm_shot.needs_review or llm_shot.confidence < 0.55 or bool(review_reasons)
    decision = ShotDecision(
        segment_id=f"seg_{seg_index:04d}",
        shot_id=shot.shot_id,
        start_frame=shot.start_frame,
        end_frame=shot.end_frame,
        start_time=shot.start_time,
        end_time=shot.end_time,
        framing_mode=mode,
        smoothing_preset=smooth,
        primary_track_id=primary_id,
        secondary_track_id=secondary_id,
        protected_text_boxes=protected_boxes,
        confidence=llm_shot.confidence,
        needs_review=needs_review,
        review_reasons=review_reasons,
        rationale=(llm_shot.rationale or f"{mode.value} selected.")[:240],
    )
    updated_shot = shot.model_copy(update={"track_ids": [t.track_id for t in shot_tracks]})
    return updated_shot, shot_tracks, decision, next_track_id


# ---------------------------------------------------------------------------
# Public Entrypoints
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _ChapterResult:
    chapter_index: int
    video_start_offset: int
    sample_fps: float
    chapter_output: VideoDirectorChapterOutput | None
    model_name: str
    prompt_tokens: int
    cached_tokens: int
    output_tokens: int
    error_reason: str | None
    resumed: bool


def run_gemini_video_director_with_metrics(
    input_path: Path | None,
    manifest: MediaManifest,
    settings: Settings,
    *,
    source_gcs_uri: str | None = None,
    preset: ContentPreset = ContentPreset.AUTO_DIRECTOR,
    smoothing: SmoothingPreset = SmoothingPreset.CINEMATIC,
    target_aspect: TargetAspect = TargetAspect.PORTRAIT_9_16,
    fps: float | None = None,
    skip_ai: bool = False,
    genai_client: object | None = None,
    midpoints_zip_path: Path | None = None,
    checkpoint_dir: Path | None = None,
    resolve_tracking_video: Callable[[], Path | None] | None = None,
    on_chapter_done: Callable[[ChapterProgressEvent], None] | None = None,
    on_checkpoint_written: Callable[[int, Path], None] | None = None,
) -> tuple[TrackRegistry, FramingPlan, CostMetrics]:
    """Run Option B native Gemini Video Understanding with checkpointing and CostMetrics."""
    original_shots = sorted(manifest.shots, key=lambda s: s.start_frame)

    if skip_ai:
        fallback_shots = [s.model_copy(update={"track_ids": []}) for s in original_shots]
        fallback_segments = [
            _fallback_shot_decision(s, manifest, preset=preset, seg_index=idx + 1, reason=None)
            for idx, s in enumerate(fallback_shots)
        ]
        registry = TrackRegistry(
            job_id=manifest.job_id,
            media=manifest.media,
            shots=fallback_shots,
            tracks=[],
            transcript_segments=[],
        )
        plan = FramingPlan(
            job_id=manifest.job_id,
            edl_version=1,
            target_aspect=target_aspect,
            content_preset=preset,
            smoothing_preset=smoothing,
            wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
            source_model="deterministic",
            segments=fallback_segments,
        )
        return registry, plan, CostMetrics(model="deterministic")

    analysis_shots, virtual_to_parent = _expand_long_shots_for_analysis(
        original_shots, manifest.media.target_fps
    )
    chapters = _partition_chapters(analysis_shots)
    total_chapters = len(chapters)
    total_analysis_shots = len(analysis_shots)

    res_level = (
        types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH
        if preset in (ContentPreset.SCREEN_DEMO, ContentPreset.SPORTS_ACTION)
        else types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM
    )
    content_layers = _resolve_content_layers(preset, manifest.media.has_audio, settings)

    # Whole-video TRANSCRIPT pre-pass for long videos (>=300s) with audio on GCS.
    prepass_prompt = 0
    prepass_cached = 0
    prepass_output = 0
    global_brief: GlobalContextBrief | None = None
    if (
        manifest.media.duration_sec >= settings.transcript_prepass_min_duration_sec
        and manifest.media.has_audio
        and source_gcs_uri is not None
        and source_gcs_uri.startswith("gs://")
        and settings.enable_content_layers
    ):
        prepass_client: Any = (
            genai_client
            if genai_client is not None
            else genai.Client(
                vertexai=True,
                project=settings.gcp_project,
                location=settings.vertex_location,
                http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
            )
        )
        global_brief, prepass_prompt, prepass_cached, prepass_output = _run_transcript_prepass(
            prepass_client,
            source_gcs_uri=source_gcs_uri,
            input_path=input_path,
            settings=settings,
        )

    chapter_system_prompt = _format_global_context_prefix(global_brief)

    if checkpoint_dir is not None:
        checkpoint_dir.mkdir(parents=True, exist_ok=True)

    results_by_idx: dict[int, _ChapterResult] = {}
    pending_indices: list[int] = []
    progress_lock = threading.Lock()
    completed_chapters = 0
    completed_shots = 0

    def _emit_progress(res: _ChapterResult, shot_count: int) -> None:
        nonlocal completed_chapters, completed_shots
        with progress_lock:
            completed_chapters += 1
            completed_shots += shot_count
            event = ChapterProgressEvent(
                chapter_index=res.chapter_index,
                completed_chapters=completed_chapters,
                total_chapters=total_chapters,
                completed_shots=completed_shots,
                total_shots=total_analysis_shots,
                resumed=res.resumed,
                model_name=res.model_name,
            )
        if on_chapter_done is not None:
            on_chapter_done(event)

    # 1. Check resumable checkpoints before dispatching to Vertex AI.
    for ch_idx, chapter_shots in enumerate(chapters):
        expected_ids = [s.shot_id for s in chapter_shots]
        if checkpoint_dir is not None:
            loaded = _load_valid_checkpoint(
                checkpoint_dir / f"ch_{ch_idx:04d}.json",
                expected_ids,
            )
            if loaded is not None:
                ckpt, parsed_out = loaded
                res = _ChapterResult(
                    chapter_index=ch_idx,
                    video_start_offset=ckpt.video_start_offset,
                    sample_fps=ckpt.sample_fps,
                    chapter_output=parsed_out,
                    model_name=ckpt.model_name,
                    prompt_tokens=ckpt.prompt_tokens,
                    cached_tokens=ckpt.cached_tokens,
                    output_tokens=ckpt.output_tokens,
                    error_reason=ckpt.error_reason,
                    resumed=True,
                )
                results_by_idx[ch_idx] = res
                _emit_progress(res, len(chapter_shots))
                continue
        pending_indices.append(ch_idx)

    # 2. Execute remaining chapters concurrently and report via as_completed.
    def _run_chapter(ch_idx: int) -> _ChapterResult:
        chapter_shots = chapters[ch_idx]
        v_start, v_end = _compute_integer_clip_bounds(chapter_shots, manifest.media.duration_sec)
        ch_fps = _select_chapter_fps(chapter_shots, preset, fps)
        video_part = _build_video_part(
            input_path=input_path,
            source_gcs_uri=source_gcs_uri,
            video_start_offset=v_start,
            video_end_offset=v_end,
            effective_fps=ch_fps,
            res_level=res_level,
            content_layers=content_layers,
        )
        if video_part is None:
            return _ChapterResult(
                chapter_index=ch_idx,
                video_start_offset=v_start,
                sample_fps=ch_fps,
                chapter_output=None,
                model_name=settings.gemini_model,
                prompt_tokens=0,
                cached_tokens=0,
                output_tokens=0,
                error_reason="deterministic_fallback:video_too_large_for_inline",
                resumed=False,
            )

        anchor_jpeg: bytes | None = None
        if midpoints_zip_path is not None:
            anchor_jpeg = _render_chapter_anchor_grid_from_archive(
                midpoints_zip_path,
                chapter_shots,
                v_start,
                virtual_to_parent=virtual_to_parent,
            )
        if anchor_jpeg is None:
            anchor_jpeg = _render_chapter_anchor_grid_jpeg(input_path, chapter_shots, v_start)

        prompt_json = _build_chapter_prompt(
            chapter_index=ch_idx,
            chapter_shots=chapter_shots,
            manifest=manifest,
            preset=preset,
            target_aspect=target_aspect,
            video_start_offset=v_start,
            video_end_offset=v_end,
            sample_fps=ch_fps,
            has_anchor_grid=anchor_jpeg is not None,
        )
        chapter_client: Any = (
            genai_client
            if genai_client is not None
            else genai.Client(
                vertexai=True,
                project=settings.gcp_project,
                location=settings.vertex_location,
                http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
            )
        )
        try:
            chapter_out, model_name, p_tok, c_tok, o_tok = _call_video_director_chapter(
                chapter_client,
                settings=settings,
                system_instruction=chapter_system_prompt,
                video_part=video_part,
                anchor_grid_jpeg=anchor_jpeg,
                prompt_json=prompt_json,
                expected_shot_ids=[s.shot_id for s in chapter_shots],
            )
            return _ChapterResult(
                chapter_index=ch_idx,
                video_start_offset=v_start,
                sample_fps=ch_fps,
                chapter_output=chapter_out,
                model_name=model_name,
                prompt_tokens=p_tok,
                cached_tokens=c_tok,
                output_tokens=o_tok,
                error_reason=None,
                resumed=False,
            )
        except Exception as exc:
            logger.warning(
                "Option B Video Director chapter %d failed (%s); applying deterministic fallback.",
                ch_idx,
                exc,
            )
            return _ChapterResult(
                chapter_index=ch_idx,
                video_start_offset=v_start,
                sample_fps=ch_fps,
                chapter_output=None,
                model_name=settings.gemini_model,
                prompt_tokens=0,
                cached_tokens=0,
                output_tokens=0,
                error_reason="deterministic_fallback:video_director_api_error",
                resumed=False,
            )

    def _record_completed_chapter(res: _ChapterResult) -> None:
        results_by_idx[res.chapter_index] = res
        ch_shots = chapters[res.chapter_index]
        if checkpoint_dir is not None:
            ckpt_path = checkpoint_dir / f"ch_{res.chapter_index:04d}.json"
            ckpt = ChapterCheckpoint(
                chapter_index=res.chapter_index,
                shot_ids=[s.shot_id for s in ch_shots],
                video_start_offset=res.video_start_offset,
                sample_fps=res.sample_fps,
                model_name=res.model_name,
                prompt_tokens=res.prompt_tokens,
                cached_tokens=res.cached_tokens,
                output_tokens=res.output_tokens,
                chapter_output=(
                    res.chapter_output.model_dump(mode="json")
                    if res.chapter_output is not None
                    else None
                ),
                error_reason=res.error_reason,
            )
            _write_checkpoint_atomic(ckpt_path, ckpt)
            if on_checkpoint_written is not None:
                on_checkpoint_written(res.chapter_index, ckpt_path)
        _emit_progress(res, len(ch_shots))

    if pending_indices:
        if len(pending_indices) == 1 or settings.director_concurrency <= 1:
            for ch_idx in pending_indices:
                _record_completed_chapter(_run_chapter(ch_idx))
        else:
            max_workers = min(len(pending_indices), max(1, settings.director_concurrency))
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                future_map = {pool.submit(_run_chapter, idx): idx for idx in pending_indices}
                for fut in as_completed(future_map):
                    _record_completed_chapter(fut.result())

    # 3. Assemble shot outputs in chronological order (merging any virtual >60s windows).
    per_analysis_shot: dict[
        str, tuple[ShotSegment, VideoShotDirectorOutput | None, int, float, str | None]
    ] = {}
    used_model = settings.gemini_model
    total_prompt = prepass_prompt
    total_cached = prepass_cached
    total_output = prepass_output

    for ch_idx, chapter_shots in enumerate(chapters):
        res = results_by_idx[ch_idx]
        total_prompt += res.prompt_tokens
        total_cached += res.cached_tokens
        total_output += res.output_tokens
        if res.chapter_output is not None:
            used_model = res.model_name
        by_shot = (
            {item.shot_id: item for item in res.chapter_output.shots}
            if res.chapter_output is not None
            else {}
        )
        for shot in chapter_shots:
            per_analysis_shot[shot.shot_id] = (
                shot,
                by_shot.get(shot.shot_id),
                res.video_start_offset,
                res.sample_fps,
                res.error_reason,
            )

    parent_to_windows: dict[str, list[str]] = {}
    for v_id, parent_id in virtual_to_parent.items():
        parent_to_windows.setdefault(parent_id, []).append(v_id)

    updated_shots: list[ShotSegment] = []
    all_tracks: list[Track] = []
    all_segments: list[ShotDecision] = []
    next_track_id = 1

    for orig_shot in original_shots:
        win_ids = parent_to_windows.get(orig_shot.shot_id)
        precomputed_kfs: list[tuple[float, VideoKeyframeOutput]] | None = None
        if win_ids:
            win_entries = [
                (
                    per_analysis_shot[wid][0],
                    per_analysis_shot[wid][1],
                    per_analysis_shot[wid][2],
                    per_analysis_shot[wid][3],
                )
                for wid in win_ids
            ]
            merged_out, precomputed_kfs = _merge_virtual_shot_outputs(orig_shot, win_entries)
            sample_fps = per_analysis_shot[win_ids[0]][3]
            err_reason = next(
                (per_analysis_shot[wid][4] for wid in win_ids if per_analysis_shot[wid][4]),
                None,
            )
            v_start_for_mat = 0
            llm_out = merged_out
        else:
            _, llm_out, v_start_for_mat, sample_fps, err_reason = per_analysis_shot[
                orig_shot.shot_id
            ]

        if llm_out is None and err_reason is not None:
            updated_shots.append(
                orig_shot.model_copy(update={"track_ids": [], "sample_fps": sample_fps})
            )
            all_segments.append(
                _fallback_shot_decision(
                    orig_shot,
                    manifest,
                    preset=preset,
                    seg_index=len(all_segments) + 1,
                    reason=err_reason,
                )
            )
            continue

        upd_shot, shot_tracks, decision, next_track_id = _materialize_shot(
            shot=orig_shot,
            llm_shot=llm_out,
            manifest=manifest,
            video_start_offset=v_start_for_mat,
            sample_fps=sample_fps,
            preset=preset,
            default_smoothing=smoothing,
            next_track_id=next_track_id,
            seg_index=len(all_segments) + 1,
            precomputed_keyframes=precomputed_kfs,
        )
        updated_shots.append(upd_shot.model_copy(update={"sample_fps": sample_fps}))
        all_tracks.extend(shot_tracks)
        all_segments.append(decision)

    registry = TrackRegistry(
        job_id=manifest.job_id,
        media=manifest.media,
        shots=updated_shots,
        tracks=all_tracks,
        transcript_segments=[],
    )

    if settings.enable_fast_track_refinement and all_tracks:

        def _default_resolve_video() -> Path | None:
            if resolve_tracking_video is not None:
                resolved = resolve_tracking_video()
                if resolved is not None and resolved.is_file():
                    return resolved
            return input_path if (input_path is not None and input_path.is_file()) else None

        def _make_refine_client() -> Any:
            return (
                genai_client
                if genai_client is not None
                else genai.Client(
                    vertexai=True,
                    project=settings.gcp_project,
                    location=settings.vertex_location,
                    http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
                )
            )

        registry, ref_p, ref_c, ref_o = refine_fast_tracks(
            manifest,
            registry,
            all_segments,
            settings,
            preset=preset,
            target_aspect=target_aspect,
            resolve_tracking_video=_default_resolve_video,
            client_factory=_make_refine_client,
        )
        total_prompt += ref_p
        total_cached += ref_c
        total_output += ref_o
    plan = FramingPlan(
        job_id=manifest.job_id,
        edl_version=1,
        target_aspect=target_aspect,
        content_preset=preset,
        smoothing_preset=smoothing,
        wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
        source_model=used_model,
        segments=all_segments,
    )
    cost_metrics = CostMetrics(
        prompt_tokens=total_prompt,
        cached_tokens=total_cached,
        output_tokens=total_output,
        estimated_usd=_estimate_usd(total_prompt, total_cached, total_output),
        model=used_model,
    )
    return registry, plan, cost_metrics


def run_gemini_video_director(
    input_path: Path | None,
    manifest: MediaManifest,
    settings: Settings,
    *,
    source_gcs_uri: str | None = None,
    preset: ContentPreset = ContentPreset.AUTO_DIRECTOR,
    smoothing: SmoothingPreset = SmoothingPreset.CINEMATIC,
    target_aspect: TargetAspect = TargetAspect.PORTRAIT_9_16,
    fps: float | None = None,
    skip_ai: bool = False,
    genai_client: object | None = None,
    midpoints_zip_path: Path | None = None,
    checkpoint_dir: Path | None = None,
    resolve_tracking_video: Callable[[], Path | None] | None = None,
    on_chapter_done: Callable[[ChapterProgressEvent], None] | None = None,
    on_checkpoint_written: Callable[[int, Path], None] | None = None,
) -> tuple[TrackRegistry, FramingPlan]:
    """Thin backward-compatible wrapper returning (TrackRegistry, FramingPlan)."""
    registry, plan, _ = run_gemini_video_director_with_metrics(
        input_path,
        manifest,
        settings,
        source_gcs_uri=source_gcs_uri,
        preset=preset,
        smoothing=smoothing,
        target_aspect=target_aspect,
        fps=fps,
        skip_ai=skip_ai,
        genai_client=genai_client,
        midpoints_zip_path=midpoints_zip_path,
        checkpoint_dir=checkpoint_dir,
        resolve_tracking_video=resolve_tracking_video,
        on_chapter_done=on_chapter_done,
        on_checkpoint_written=on_checkpoint_written,
    )
    return registry, plan
