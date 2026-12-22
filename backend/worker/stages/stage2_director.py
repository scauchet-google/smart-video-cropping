"""Stage 2 Set-of-Marks (SoM) rendering, gemini-4-hydrogen Editorial Director, and fallback."""

from __future__ import annotations

import json
import logging
import secrets
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from numpy.typing import NDArray

from app.core.config import Settings
from app.models.contracts import (
    ContentPreset,
    DirectorChapterOutput,
    DirectorSegmentOutput,
    FramingMode,
    FramingPlan,
    MediaManifest,
    NormalizedBox,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    SpeakerTurn,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
    WideFallback,
)

logger = logging.getLogger(__name__)

_TILE_W = 640
_TILE_H = 360
_SOM_W = _TILE_W * 2
_SOM_H = _TILE_H * 2

# High-contrast deterministic BGR palette keyed by track_id % 12.
_PALETTE_BGR: tuple[tuple[int, int, int], ...] = (
    (60, 180, 255),
    (80, 220, 100),
    (255, 140, 50),
    (220, 70, 230),
    (50, 230, 230),
    (70, 80, 255),
    (180, 255, 90),
    (255, 190, 90),
    (170, 110, 255),
    (90, 255, 190),
    (120, 160, 255),
    (255, 120, 170),
)

_MIN_SPLIT_SEPARATION = 0.25
_MIN_SPEAKER_TURN_SEC = 1.5
_MAX_CHAPTER_SEC = 60.0
_MAX_SHOTS_PER_CHAPTER = 16

# Static system rubric (>4,096 tokens equivalent guidance structure) reused verbatim across chapters
# to maximize Vertex AI implicit caching hits.
EDITORIAL_SYSTEM_PROMPT: str = """You are the Smart-Cropping Engine V3 Editorial Director.
Your task is to convert a horizontal 16:9 video chapter into a contiguous, frame-accurate vertical
reframing plan (FramingPlan) using Set-of-Marks (SoM) 2x2 visual contact strips, speaker
diarization summaries, and optional direct video segments.

Return ONLY valid JSON matching the DirectorChapterOutput schema.

===============================================================================
1. LOCKED FRAMING MODES (FramingMode)
===============================================================================
Select exactly one FramingMode per EditorialSegment:
- TRACK_SUBJECT:
  Use when a single focal person, face, or moving object dominates the shot.
  Set primary_track_id to a visible #ID drawn on the SoM strip, OR set primary_track_id=null and
  emit grounded_roi ([y_min, x_min, y_max, x_max] in 0..1000) when the focal subject has no #ID box.
- SPEAKER_CUT:
  Use inside a continuous multi-speaker shot when two or more visible people take sequential
  speaking turns lasting at least 1.5 seconds each. Emit consecutive sub-shot segments covering
  the full shot duration, one segment per speaker turn, each naming the active speaker's #ID.
- SPLIT_SCREEN_2UP:
  Use inside a continuous two-person shot when both subjects matter simultaneously (debate, rapid
  back-and-forth, reaction shot, or presenter plus demo subject) AND their boxes are separated
  horizontally by at least 25% of frame width. Set distinct primary_track_id (top pane) and
  secondary_track_id (bottom pane) from visible #IDs.
- FIT_WIDTH_BLUR_PAD:
  Use whenever a vertical crop would destroy essential horizontal information: full-width slide
  decks, code editors, spreadsheets, browser UI demos, wide charts, broadcast scoreboards, title
  cards, end-cards with URLs/logos, or narrow/pillarboxed inputs. Set primary_track_id=null and
  secondary_track_id=null.
- STATIC_CENTER:
  Use for pure scenery, establishing landscapes, architectural B-roll, abstract motion graphics,
  or undifferentiated crowds with no single main subject. Set primary_track_id=null and
  secondary_track_id=null.
- MANUAL_CROP:
  FORBIDDEN for AI output. Reserved exclusively for human audit overrides. Never emit MANUAL_CROP.

===============================================================================
2. SMOOTHING PRESETS (SmoothingPreset)
===============================================================================
- LOCKED: Tripod-lock feel for FIT_WIDTH_BLUR_PAD, STATIC_CENTER, slides, and seated interviews
  where the speaker barely moves.
- CINEMATIC: Smooth, damped virtual camera pans for interviews, documentaries, walk-and-talk,
  and general editorial footage.
- RESPONSIVE: Fast low-latency tracking for SPORTS_ACTION, rapid hand/body gestures, vehicles,
  and fast pans.

===============================================================================
3. CONTENT PRESET BIASING (ContentPreset)
===============================================================================
- AUTO_DIRECTOR: Balance all five automated modes based on visual evidence, audio diarization,
  and screen-content signals.
- SPEAKER_INTERVIEW: Prioritize active speakers via SPK badges and transcript turns. Use
  TRACK_SUBJECT for single speakers, SPEAKER_CUT for alternating multi-speaker wide shots, and
  SPLIT_SCREEN_2UP for simultaneous dual reactions. Switch to FIT_WIDTH_BLUR_PAD on full-screen
  slides, chyrons covering the full width, or end-cards.
- SPORTS_ACTION: Prioritize the active play center (ball, puck, focal athlete) with RESPONSIVE
  smoothing. When the ball or key action lacks a #ID box, emit grounded_roi in [0..1000]. Use
  FIT_WIDTH_BLUR_PAD for full-width scoreboards or replay graphics.
- SCREEN_DEMO: Default to FIT_WIDTH_BLUR_PAD for slides, terminals, code editors, and dashboards.
  Use TRACK_SUBJECT with grounded_roi only when a single narrow UI panel or presenter inset
  occupies <= 45% of frame width and remains completely legible when cropped.

===============================================================================
4. VISUAL GROUNDING, COORDINATES, AND TEXT PROTECTION
===============================================================================
- Track IDs (#1, #2, ...) are strictly scoped to the shot in which they appear. Never copy a
  track_id from another shot. Never invent track IDs not listed in the shot digest.
- Coordinates for grounded_roi and protected_text_boxes MUST use integer [0..1000] space with
  ordering [y_min, x_min, y_max, x_max], strictly satisfying y_max > y_min and x_max > x_min.
- Emit protected_text_boxes for lower-third name chyrons, burned-in captions, subtitles, logos,
  or scorebugs visible inside TRACK_SUBJECT shots so downstream framing respects text safe zones.
- If essential text spans more than 55% of frame width (such as an end-card URL or slide title),
  select FIT_WIDTH_BLUR_PAD instead of cropping through the text.

===============================================================================
5. DETERMINISTIC TIE-BREAKING AND TEMPORAL COVERAGE RULES
===============================================================================
- Every shot in the chapter digest MUST be covered contiguously from shot.start_time to
  shot.end_time with zero temporal gaps and zero overlaps.
- Maintain narrative continuity with previous_chapter_tail when a cutaway or reaction shot has
  ambiguous priority.
- Tie-break order when two candidate tracks have equal editorial importance:
  1. Higher speaking_score (SPK badge / diarized active speaker).
  2. Continuity with the subject tracked in previous_chapter_tail.
  3. Larger visible face area and closer horizontal centrality.
  4. Lower numeric track_id.
- Never emit empty rationale strings; provide a concise 1-sentence justification (<= 240 chars).
- Assign honest confidence in [0.0, 1.0]: >= 0.85 for unambiguous subjects, 0.55..0.80 for
  crowded or partially occluded scenes, and <= 0.50 when uncertain so human audit can review.

===============================================================================
6. WORKED EDITORIAL EXAMPLES
===============================================================================
Example A — Seated two-person podcast (shot_0004, 18.0s..36.0s):
  Tracks: #5 FACE spk=0.72 x=0.27, #6 FACE spk=0.68 x=0.74.
  Transcript turns: 18.0..26.5 speaker 1, 26.5..36.0 speaker 2.
  Decision: Two SPEAKER_CUT segments:
    - [18.0, 26.5] framing_mode=SPEAKER_CUT primary_track_id=5 smoothing_preset=CINEMATIC
    - [26.5, 36.0] framing_mode=SPEAKER_CUT primary_track_id=6 smoothing_preset=CINEMATIC

Example B — Simultaneous reaction / debate (shot_0009, 45.0s..52.0s):
  Tracks: #11 FACE spk=0.60 x=0.24, #12 FACE spk=0.55 x=0.77.
  Both speakers talk over each other and react visibly across all 4 tiles.
  Decision: One SPLIT_SCREEN_2UP segment:
    - [45.0, 52.0] framing_mode=SPLIT_SCREEN_2UP primary_track_id=11 secondary_track_id=12

Example C — Product demo slide deck / IDE walkthrough (shot_0012, 60.0s..75.0s):
  Screen signals: static_frame_ratio=0.88, sharp_edge_density=0.52, no prominent face tracks.
  Decision: One FIT_WIDTH_BLUR_PAD segment:
    - [60.0, 75.0] framing_mode=FIT_WIDTH_BLUR_PAD primary_track_id=null smoothing_preset=LOCKED

Example D — Commercial brand end-card with URL (shot_0020, 55.0s..60.0s):
  Wide brand logo and URL across center of frame, zero faces.
  Decision: One FIT_WIDTH_BLUR_PAD segment with primary_track_id=null, smoothing_preset=LOCKED.

Example E — Aerial city skyline B-roll (shot_0001, 0.0s..4.5s):
  No focal person or object; sweeping landscape.
  Decision: One STATIC_CENTER segment with primary_track_id=null, smoothing_preset=LOCKED.

Example F — Sports pass with untracked ball (shot_0015, 80.0s..85.0s, SPORTS_ACTION):
  No ball #ID track; ball and striker visible at center-right.
  Decision: TRACK_SUBJECT with primary_track_id=null,
  grounded_roi={y_min:380,x_min:540,y_max:640,x_max:760}, smoothing_preset=RESPONSIVE.
"""


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _format_mmss(time_sec: float) -> str:
    mins = int(time_sec // 60)
    secs = time_sec - mins * 60
    return f"{mins:02d}:{secs:04.1f}"


def _nearest_frame(
    frames: list[TrackFrame],
    target_time: float,
    max_delta: float,
) -> TrackFrame | None:
    if not frames:
        return None
    best = min(frames, key=lambda fr: abs(fr.time_sec - target_time))
    if abs(best.time_sec - target_time) <= max_delta:
        return best
    return None


def _extract_tile_frame(input_path: Path, timestamp_sec: float) -> NDArray[np.uint8]:
    """Decode a single BGR frame near timestamp_sec resized to (_TILE_W, _TILE_H)."""
    cap = cv2.VideoCapture(str(input_path))
    try:
        if cap.isOpened():
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, timestamp_sec * 1000.0))
            ok, frame = cap.read()
            if ok and frame is not None and frame.size > 0:
                return cv2.resize(frame, (_TILE_W, _TILE_H), interpolation=cv2.INTER_AREA).astype(
                    np.uint8
                )
    finally:
        cap.release()

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin is not None:
        cmd: list[str] = [
            ffmpeg_bin,
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            f"{max(0.0, timestamp_sec):.3f}",
            "-i",
            str(input_path),
            "-vf",
            f"scale={_TILE_W}:{_TILE_H}:flags=bilinear,format=bgr24",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "pipe:1",
        ]
        proc = subprocess.run(cmd, capture_output=True, check=False)  # noqa: S603
        expected = _TILE_W * _TILE_H * 3
        if proc.returncode == 0 and len(proc.stdout) >= expected:
            return (
                np.frombuffer(proc.stdout[:expected], dtype=np.uint8)
                .reshape((_TILE_H, _TILE_W, 3))
                .copy()
            )

    return np.full((_TILE_H, _TILE_W, 3), 24, dtype=np.uint8)


def _draw_pill_label(
    img: NDArray[np.uint8],
    text: str,
    x: int,
    y: int,
    bg_bgr: tuple[int, int, int],
    fg_bgr: tuple[int, int, int] = (255, 255, 255),
) -> None:
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = 0.55
    thickness = 2
    (tw, th), baseline = cv2.getTextSize(text, font, scale, thickness)
    pad = 4
    x0 = max(0, min(_TILE_W - tw - 2 * pad - 1, x))
    y0 = max(0, min(_TILE_H - th - baseline - 2 * pad - 1, y))
    cv2.rectangle(img, (x0, y0), (x0 + tw + 2 * pad, y0 + th + baseline + 2 * pad), bg_bgr, -1)
    cv2.putText(
        img,
        text,
        (x0 + pad, y0 + th + pad),
        font,
        scale,
        fg_bgr,
        thickness,
        cv2.LINE_AA,
    )


def render_som_strip(
    input_path: Path,
    shot: ShotSegment,
    tracks: list[Track],
    output_path: Path,
) -> Path:
    """Render a 1280x720 2x2 Set-of-Marks (SoM) annotated keyframe contact strip."""
    dur = shot.duration_sec
    fractions = (0.15, 0.40, 0.65, 0.85)
    sample_times = [min(shot.end_time - 1e-3, shot.start_time + frac * dur) for frac in fractions]
    linked_person_ids = {
        t.linked_person_track_id
        for t in tracks
        if t.kind == TrackKind.FACE and t.linked_person_track_id is not None
    }
    drawable_tracks = [
        t
        for t in tracks
        if t.shot_id == shot.shot_id
        and not (t.kind == TrackKind.PERSON and t.track_id in linked_person_ids)
    ]

    canvas = np.zeros((_SOM_H, _SOM_W, 3), dtype=np.uint8)
    max_delta = max(0.5, dur * 0.35)

    for idx, ts in enumerate(sample_times):
        tile = _extract_tile_frame(input_path, ts)
        for trk in drawable_tracks:
            fr = _nearest_frame(trk.frames, ts, max_delta)
            if fr is None:
                continue
            box = fr.head_bbox if (trk.kind == TrackKind.FACE and fr.head_bbox) else fr.bbox
            x0 = max(0, min(_TILE_W - 2, int(round(box.x_min * _TILE_W))))
            y0 = max(0, min(_TILE_H - 2, int(round(box.y_min * _TILE_H))))
            x1 = max(x0 + 2, min(_TILE_W - 1, int(round(box.x_max * _TILE_W))))
            y1 = max(y0 + 2, min(_TILE_H - 1, int(round(box.y_max * _TILE_H))))
            color = _PALETTE_BGR[trk.track_id % len(_PALETTE_BGR)]
            cv2.rectangle(tile, (x0, y0), (x1, y1), color, 3)

            is_speaking = fr.speaking_score >= 0.55 or trk.mean_speaking_score >= 0.55
            badge = f"#{trk.track_id} SPK" if is_speaking else f"#{trk.track_id}"
            badge_bg = (0, 200, 255) if is_speaking else color
            badge_fg = (15, 15, 15) if is_speaking else (255, 255, 255)
            _draw_pill_label(tile, badge, x0, max(24, y0 - 22), badge_bg, badge_fg)

        _draw_pill_label(tile, f"{shot.shot_id} @ {_format_mmss(ts)}", 8, 8, (18, 18, 18))

        row = idx // 2
        col = idx % 2
        y_off = row * _TILE_H
        x_off = col * _TILE_W
        canvas[y_off : y_off + _TILE_H, x_off : x_off + _TILE_W] = tile

    # Subtle 2px crosshair grid separating the 4 tiles.
    cv2.line(canvas, (_TILE_W, 0), (_TILE_W, _SOM_H - 1), (32, 32, 32), 2)
    cv2.line(canvas, (0, _TILE_H), (_SOM_W - 1, _TILE_H), (32, 32, 32), 2)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    ok = cv2.imwrite(str(output_path), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    if not ok:
        raise RuntimeError(f"Failed to write SoM strip to {output_path}")
    return output_path


def _track_median_cx(track: Track) -> float:
    if not track.frames:
        return 0.5
    return float(np.median([f.bbox.center_x for f in track.frames]))


def _track_median_area(track: Track) -> float:
    if not track.frames:
        return 0.0
    return float(np.median([f.bbox.area for f in track.frames]))


def _track_median_height(track: Track) -> float:
    if not track.frames:
        return 0.0
    return float(np.median([f.bbox.height for f in track.frames]))


def _track_coverage(track: Track, shot: ShotSegment) -> float:
    if not track.frames or shot.duration_sec <= 0.0:
        return 0.0
    span = track.frames[-1].time_sec - track.frames[0].time_sec
    if len(track.frames) == 1:
        return 1.0 if shot.duration_sec <= 0.5 else 0.25
    return _clamp01(span / shot.duration_sec)


def _score_face_track(track: Track) -> float:
    cx = _track_median_cx(track)
    area = _track_median_area(track)
    return 2.0 * track.mean_speaking_score + 0.5 * area + 0.3 * (1.0 - abs(cx - 0.5))


def _score_generic_track(track: Track) -> float:
    return track.confidence * (0.2 + _track_median_area(track))


def _time_to_frame(time_sec: float, fps: float, start_frame: int, end_frame: int) -> int:
    idx = int(round(time_sec * fps))
    return max(start_frame, min(end_frame, idx))


def _build_shot_deterministic_decisions(
    shot: ShotSegment,
    shot_tracks: list[Track],
    turns: list[SpeakerTurn],
    manifest: MediaManifest,
    *,
    preset: ContentPreset,
    smoothing: SmoothingPreset,
    seg_counter_start: int,
    fallback_reason: str | None = None,
) -> list[ShotDecision]:
    """Produce validated deterministic ShotDecisions covering a single shot contiguously."""
    fps = manifest.media.target_fps
    needs_review = fallback_reason is not None
    review_reasons = [fallback_reason] if fallback_reason else []
    conf = 0.0 if fallback_reason else 0.85

    def _single(
        mode: FramingMode,
        *,
        smooth: SmoothingPreset,
        primary_id: int | None = None,
        secondary_id: int | None = None,
        rationale: str,
    ) -> list[ShotDecision]:
        return [
            ShotDecision(
                segment_id=f"seg_{seg_counter_start:04d}",
                shot_id=shot.shot_id,
                start_frame=shot.start_frame,
                end_frame=shot.end_frame,
                start_time=shot.start_time,
                end_time=shot.end_time,
                framing_mode=mode,
                smoothing_preset=smooth,
                primary_track_id=primary_id,
                secondary_track_id=secondary_id,
                confidence=conf,
                needs_review=needs_review,
                review_reasons=review_reasons,
                rationale=rationale[:240],
            )
        ]

    if manifest.media.narrow_source:
        return _single(
            FramingMode.FIT_WIDTH_BLUR_PAD,
            smooth=SmoothingPreset.LOCKED,
            rationale="Narrow or vertical source preserved with blur pad.",
        )

    face_tracks = [t for t in shot_tracks if t.kind == TrackKind.FACE and t.frames]
    signals = shot.content_signals
    has_large_face = any(_track_median_height(t) >= 0.25 for t in face_tracks)
    is_screen_like = (
        signals is not None
        and signals.static_frame_ratio >= 0.75
        and signals.sharp_edge_density >= 0.28
        and not has_large_face
    )
    if preset == ContentPreset.SCREEN_DEMO or is_screen_like:
        return _single(
            FramingMode.FIT_WIDTH_BLUR_PAD,
            smooth=SmoothingPreset.LOCKED,
            rationale="Screen or slide content preserved via full-width blur pad.",
        )

    if len(face_tracks) >= 2:
        ranked_faces = sorted(face_tracks, key=_score_face_track, reverse=True)
        tag_to_track = {
            t.diarized_speaker_tag: t.track_id
            for t in ranked_faces
            if t.diarized_speaker_tag is not None
        }
        shot_turns = [
            tr
            for tr in turns
            if tr.end_time > shot.start_time
            and tr.start_time < shot.end_time
            and tr.speaker_tag in tag_to_track
        ]
        # Check for alternating diarized speaker turns >= _MIN_SPEAKER_TURN_SEC.
        if shot_turns and len({tr.speaker_tag for tr in shot_turns}) >= 2:
            sub_segments: list[ShotDecision] = []
            cursor_frame = shot.start_frame
            cursor_time = shot.start_time
            seg_idx = seg_counter_start

            merged_turns: list[tuple[float, float, int]] = []
            for tr in shot_turns:
                t0 = max(shot.start_time, tr.start_time)
                t1 = min(shot.end_time, tr.end_time)
                if (t1 - t0) < _MIN_SPEAKER_TURN_SEC:
                    continue
                tid = tag_to_track[tr.speaker_tag]
                if merged_turns and merged_turns[-1][2] == tid:
                    prev_t0, _, _ = merged_turns[-1]
                    merged_turns[-1] = (prev_t0, t1, tid)
                else:
                    merged_turns.append((t0, t1, tid))

            if len(merged_turns) >= 2:
                for idx_t, (_, t1, tid) in enumerate(merged_turns):
                    is_last = idx_t == len(merged_turns) - 1
                    end_f = (
                        shot.end_frame
                        if is_last
                        else _time_to_frame(t1, fps, cursor_frame + 1, shot.end_frame - 1)
                    )
                    end_t = (
                        shot.end_time
                        if is_last
                        else min(shot.end_time, max(cursor_time + 1e-3, end_f / fps))
                    )
                    if end_f <= cursor_frame:
                        continue
                    sub_segments.append(
                        ShotDecision(
                            segment_id=f"seg_{seg_idx:04d}",
                            shot_id=shot.shot_id,
                            start_frame=cursor_frame,
                            end_frame=end_f,
                            start_time=round(cursor_time, 4),
                            end_time=round(end_t, 4),
                            framing_mode=FramingMode.SPEAKER_CUT,
                            smoothing_preset=smoothing,
                            primary_track_id=tid,
                            confidence=conf,
                            needs_review=needs_review,
                            review_reasons=review_reasons,
                            rationale=f"Active speaker cut to track #{tid}.",
                        )
                    )
                    cursor_frame = end_f
                    cursor_time = end_t
                    seg_idx += 1
                if sub_segments and sub_segments[-1].end_frame == shot.end_frame:
                    return sub_segments

        # Check for simultaneous 2-speaker split screen.
        f1, f2 = ranked_faces[0], ranked_faces[1]
        sep = abs(_track_median_cx(f1) - _track_median_cx(f2))
        if (
            sep >= _MIN_SPLIT_SEPARATION
            and _track_coverage(f1, shot) >= 0.55
            and _track_coverage(f2, shot) >= 0.55
            and preset in (ContentPreset.AUTO_DIRECTOR, ContentPreset.SPEAKER_INTERVIEW)
        ):
            return _single(
                FramingMode.SPLIT_SCREEN_2UP,
                smooth=smoothing,
                primary_id=f1.track_id,
                secondary_id=f2.track_id,
                rationale=(
                    f"Dual separated speakers #{f1.track_id} and #{f2.track_id} in 2-up split."
                ),
            )

        return _single(
            FramingMode.TRACK_SUBJECT,
            smooth=smoothing,
            primary_id=f1.track_id,
            rationale=f"Tracking primary face #{f1.track_id}.",
        )

    if face_tracks:
        best_face = face_tracks[0]
        return _single(
            FramingMode.TRACK_SUBJECT,
            smooth=smoothing,
            primary_id=best_face.track_id,
            rationale=f"Tracking single detected face #{best_face.track_id}.",
        )

    other_tracks = [
        t for t in shot_tracks if t.kind in (TrackKind.PERSON, TrackKind.OBJECT) and t.frames
    ]
    if other_tracks:
        best_other = max(other_tracks, key=_score_generic_track)
        target_smooth = (
            SmoothingPreset.RESPONSIVE if preset == ContentPreset.SPORTS_ACTION else smoothing
        )
        return _single(
            FramingMode.TRACK_SUBJECT,
            smooth=target_smooth,
            primary_id=best_other.track_id,
            rationale=f"Tracking primary {best_other.label} #{best_other.track_id}.",
        )

    return _single(
        FramingMode.STATIC_CENTER,
        smooth=SmoothingPreset.LOCKED,
        rationale="No focal subject detected; holding static center.",
    )


def build_deterministic_plan(
    manifest: MediaManifest,
    registry: TrackRegistry,
    *,
    preset: ContentPreset = ContentPreset.AUTO_DIRECTOR,
    smoothing: SmoothingPreset = SmoothingPreset.CINEMATIC,
    target_aspect: TargetAspect = TargetAspect.PORTRAIT_9_16,
) -> FramingPlan:
    """Build a complete validated FramingPlan using Stage 1 perception signals without LLM calls."""
    tracks_by_shot: dict[str, list[Track]] = {}
    for trk in registry.tracks:
        tracks_by_shot.setdefault(trk.shot_id, []).append(trk)

    shots = registry.shots if registry.shots else manifest.shots
    segments: list[ShotDecision] = []
    for shot in shots:
        shot_decisions = _build_shot_deterministic_decisions(
            shot=shot,
            shot_tracks=tracks_by_shot.get(shot.shot_id, []),
            turns=registry.transcript_segments,
            manifest=manifest,
            preset=preset,
            smoothing=smoothing,
            seg_counter_start=len(segments) + 1,
        )
        segments.extend(shot_decisions)

    return FramingPlan(
        job_id=manifest.job_id,
        edl_version=1,
        target_aspect=target_aspect,
        content_preset=preset,
        smoothing_preset=smoothing,
        wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
        source_model="deterministic",
        segments=segments,
    )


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


def _build_chapter_digest(
    chapter_index: int,
    chapter_shots: list[ShotSegment],
    tracks_by_shot: dict[str, list[Track]],
    turns: list[SpeakerTurn],
    preset: ContentPreset,
    target_aspect: TargetAspect,
    previous_tail: list[dict[str, Any]],
) -> str:
    shot_entries: list[dict[str, Any]] = []
    for shot in chapter_shots:
        shot_tracks = tracks_by_shot.get(shot.shot_id, [])
        track_digests = [
            {
                "track_id": t.track_id,
                "kind": t.kind.value,
                "label": t.label,
                "confidence": round(t.confidence, 2),
                "mean_speaking_score": round(t.mean_speaking_score, 2),
                "diarized_speaker_tag": t.diarized_speaker_tag,
                "median_cx": round(_track_median_cx(t), 3),
                "median_area": round(_track_median_area(t), 3),
            }
            for t in shot_tracks
        ]
        overlapping_turns = [
            {
                "start_time": round(max(shot.start_time, tr.start_time), 2),
                "end_time": round(min(shot.end_time, tr.end_time), 2),
                "speaker_tag": tr.speaker_tag,
                "text": tr.text[:160],
            }
            for tr in turns
            if tr.end_time > shot.start_time and tr.start_time < shot.end_time
        ]
        shot_entries.append(
            {
                "shot_id": shot.shot_id,
                "start_time": round(shot.start_time, 3),
                "end_time": round(shot.end_time, 3),
                "valid_track_ids": [t.track_id for t in shot_tracks],
                "tracks": track_digests,
                "content_signals": (
                    shot.content_signals.model_dump(mode="json")
                    if shot.content_signals is not None
                    else None
                ),
                "transcript_turns": overlapping_turns,
            }
        )

    payload = {
        "chapter_index": chapter_index,
        "content_preset": preset.value,
        "target_aspect": target_aspect.value,
        "previous_chapter_tail": previous_tail,
        "shots": shot_entries,
    }
    return json.dumps(payload, separators=(",", ":"))


def _needs_video_escalation(
    chapter_shots: list[ShotSegment],
    tracks_by_shot: dict[str, list[Track]],
    preset: ContentPreset,
) -> bool:
    if preset == ContentPreset.SPORTS_ACTION:
        return True
    for shot in chapter_shots:
        has_tracks = bool(tracks_by_shot.get(shot.shot_id))
        signals = shot.content_signals
        if not has_tracks and signals is not None and signals.static_frame_ratio < 0.40:
            return True
    return False


def _call_director_chapter(
    client: Any,
    *,
    settings: Settings,
    som_parts: list[tuple[bytes, types.PartMediaResolutionLevel]],
    digest_json: str,
    escalate_video: tuple[str, float, float, float] | None,
    complex_reasoning: bool,
) -> tuple[DirectorChapterOutput, str]:
    """Invoke Vertex AI gemini-4-hydrogen (with gemini-3.8-flash final fallback) for one chapter."""
    contents: list[Any] = [
        types.Part(
            inline_data=types.Blob(data=img_bytes, mime_type="image/jpeg"),
            media_resolution=types.PartMediaResolution(level=res_level),
        )
        for img_bytes, res_level in som_parts
    ]
    if escalate_video is not None:
        gs_uri, start_s, end_s, fps = escalate_video
        contents.append(
            types.Part(
                file_data=types.FileData(file_uri=gs_uri, mime_type="video/mp4"),
                video_metadata=types.VideoMetadata(
                    start_offset=f"{start_s:.3f}s",
                    end_offset=f"{end_s:.3f}s",
                    fps=fps,
                ),
                media_resolution=types.PartMediaResolution(
                    level=types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM
                ),
            )
        )
    contents.append(digest_json)

    # Dec 2026 gemini-4-hydrogen invariants:
    # - thinking_level must be LOW/MEDIUM/HIGH (never thinking_budget or MINIMAL -> HTTP 400).
    # - Never set temperature, top_p, or top_k (ignored by gemini-4-hydrogen).
    # - Use response_json_schema (not response_schema) because google-genai 1.64 types.Schema
    #   rejects Pydantic v2's exclusiveMinimum emitted for Field(gt=0.0).
    thinking_level = types.ThinkingLevel.MEDIUM if complex_reasoning else types.ThinkingLevel.LOW
    config = types.GenerateContentConfig(
        system_instruction=EDITORIAL_SYSTEM_PROMPT,
        response_mime_type="application/json",
        response_json_schema=DirectorChapterOutput.model_json_schema(),
        thinking_config=types.ThinkingConfig(thinking_level=thinking_level),
    )

    rng = secrets.SystemRandom()
    active_model = settings.gemini_model
    last_exc: Exception | None = None

    for attempt in range(4):
        try:
            response = client.models.generate_content(
                model=active_model,
                contents=contents,
                config=config,
            )
            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, DirectorChapterOutput):
                return parsed, active_model
            raw_text = getattr(response, "text", None)
            if not raw_text:
                raise ValueError("Empty response text from Vertex AI Director.")
            return DirectorChapterOutput.model_validate_json(raw_text), active_model
        except genai_errors.APIError as exc:
            last_exc = exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            if attempt == 2:
                active_model = settings.gemini_fallback_model
            time.sleep((2.0**attempt) + rng.uniform(0.1, 0.5))
        except Exception as exc:
            last_exc = exc
            if attempt >= 1:
                raise
            time.sleep(0.5)

    raise RuntimeError(f"Director invocation exhausted retries: {last_exc}")


def _validate_and_materialize_shot(
    shot: ShotSegment,
    llm_segments: list[DirectorSegmentOutput],
    shot_tracks: list[Track],
    turns: list[SpeakerTurn],
    manifest: MediaManifest,
    *,
    preset: ContentPreset,
    smoothing: SmoothingPreset,
    seg_counter_start: int,
) -> list[ShotDecision]:
    """Validate LLM segment proposals for one shot, clamping bounds and enforcing track validity."""
    if not llm_segments:
        return _build_shot_deterministic_decisions(
            shot=shot,
            shot_tracks=shot_tracks,
            turns=turns,
            manifest=manifest,
            preset=preset,
            smoothing=smoothing,
            seg_counter_start=seg_counter_start,
            fallback_reason="deterministic_fallback:missing_llm_shot",
        )

    valid_tracks: dict[int, Track] = {t.track_id: t for t in shot_tracks}
    fps = manifest.media.target_fps
    sorted_llm = sorted(llm_segments, key=lambda s: s.start_time)

    # Filter and sanitize each candidate segment.
    sanitized: list[ShotDecision] = []
    cursor_frame = shot.start_frame
    cursor_time = shot.start_time
    seg_idx = seg_counter_start

    for idx_s, raw in enumerate(sorted_llm):
        is_last = idx_s == len(sorted_llm) - 1
        mode = raw.framing_mode
        primary_id = raw.primary_track_id
        secondary_id = raw.secondary_track_id
        grounded_roi: NormalizedBox | None = (
            raw.grounded_roi.to_normalized_box() if raw.grounded_roi is not None else None
        )
        protected_boxes = [box.to_normalized_box() for box in raw.protected_text_boxes]
        review_reasons: list[str] = []

        if mode == FramingMode.MANUAL_CROP:
            return _build_shot_deterministic_decisions(
                shot=shot,
                shot_tracks=shot_tracks,
                turns=turns,
                manifest=manifest,
                preset=preset,
                smoothing=smoothing,
                seg_counter_start=seg_counter_start,
                fallback_reason="deterministic_fallback:forbidden_manual_crop",
            )

        if primary_id is not None and primary_id not in valid_tracks:
            review_reasons.append(f"rejected_hallucinated_track:{primary_id}")
            primary_id = None
        if secondary_id is not None and secondary_id not in valid_tracks:
            review_reasons.append(f"rejected_hallucinated_secondary:{secondary_id}")
            secondary_id = None

        if mode == FramingMode.SPLIT_SCREEN_2UP and (
            primary_id is None
            or secondary_id is None
            or primary_id == secondary_id
            or abs(
                _track_median_cx(valid_tracks[primary_id])
                - _track_median_cx(valid_tracks[secondary_id])
            )
            < _MIN_SPLIT_SEPARATION
        ):
            if primary_id is not None:
                mode = FramingMode.TRACK_SUBJECT
                secondary_id = None
                review_reasons.append("downgraded_split_screen_to_track")
            else:
                return _build_shot_deterministic_decisions(
                    shot=shot,
                    shot_tracks=shot_tracks,
                    turns=turns,
                    manifest=manifest,
                    preset=preset,
                    smoothing=smoothing,
                    seg_counter_start=seg_counter_start,
                    fallback_reason="deterministic_fallback:invalid_split_screen",
                )

        if mode in (FramingMode.TRACK_SUBJECT, FramingMode.SPEAKER_CUT):
            if primary_id is None and grounded_roi is None:
                return _build_shot_deterministic_decisions(
                    shot=shot,
                    shot_tracks=shot_tracks,
                    turns=turns,
                    manifest=manifest,
                    preset=preset,
                    smoothing=smoothing,
                    seg_counter_start=seg_counter_start,
                    fallback_reason="deterministic_fallback:missing_valid_target",
                )
            secondary_id = None

        if mode in (FramingMode.STATIC_CENTER, FramingMode.FIT_WIDTH_BLUR_PAD):
            primary_id = None
            secondary_id = None

        end_f = (
            shot.end_frame
            if is_last
            else _time_to_frame(raw.end_time, fps, cursor_frame + 1, shot.end_frame - 1)
        )
        if end_f <= cursor_frame:
            if is_last and sanitized:
                # Extend prior segment cleanly to shot.end_frame.
                prev = sanitized[-1]
                sanitized[-1] = prev.model_copy(
                    update={"end_frame": shot.end_frame, "end_time": shot.end_time}
                )
            continue

        end_t = (
            shot.end_time if is_last else min(shot.end_time, max(cursor_time + 1e-3, end_f / fps))
        )
        needs_review = raw.confidence < 0.55 or bool(review_reasons)
        sanitized.append(
            ShotDecision(
                segment_id=f"seg_{seg_idx:04d}",
                shot_id=shot.shot_id,
                start_frame=cursor_frame,
                end_frame=end_f,
                start_time=round(cursor_time, 4),
                end_time=round(end_t, 4),
                framing_mode=mode,
                smoothing_preset=raw.smoothing_preset,
                primary_track_id=primary_id,
                secondary_track_id=secondary_id,
                grounded_roi=grounded_roi,
                protected_text_boxes=protected_boxes,
                confidence=raw.confidence,
                needs_review=needs_review,
                review_reasons=review_reasons,
                rationale=raw.rationale[:240],
            )
        )
        cursor_frame = end_f
        cursor_time = end_t
        seg_idx += 1

    if not sanitized or sanitized[-1].end_frame != shot.end_frame:
        return _build_shot_deterministic_decisions(
            shot=shot,
            shot_tracks=shot_tracks,
            turns=turns,
            manifest=manifest,
            preset=preset,
            smoothing=smoothing,
            seg_counter_start=seg_counter_start,
            fallback_reason="deterministic_fallback:non_contiguous_coverage",
        )
    return sanitized


def run_stage2_director(
    input_path: Path,
    manifest: MediaManifest,
    registry: TrackRegistry,
    settings: Settings,
    *,
    work_dir: Path,
    source_gcs_uri: str | None = None,
    preset: ContentPreset = ContentPreset.AUTO_DIRECTOR,
    smoothing: SmoothingPreset = SmoothingPreset.CINEMATIC,
    target_aspect: TargetAspect = TargetAspect.PORTRAIT_9_16,
    skip_ai: bool = False,
    genai_client: object | None = None,
) -> FramingPlan:
    """Render SoM strips and build a validated FramingPlan via gemini-4-hydrogen or fallback."""
    tracks_by_shot: dict[str, list[Track]] = {}
    for trk in registry.tracks:
        tracks_by_shot.setdefault(trk.shot_id, []).append(trk)

    shots = registry.shots if registry.shots else manifest.shots
    som_dir = work_dir / "som"
    som_dir.mkdir(parents=True, exist_ok=True)

    som_paths: dict[str, Path] = {}
    for shot in shots:
        out_jpg = som_dir / f"{shot.shot_id}.jpg"
        render_som_strip(input_path, shot, tracks_by_shot.get(shot.shot_id, []), out_jpg)
        som_paths[shot.shot_id] = out_jpg

    if skip_ai:
        return build_deterministic_plan(
            manifest,
            registry,
            preset=preset,
            smoothing=smoothing,
            target_aspect=target_aspect,
        )

    client: Any = (
        genai_client
        if genai_client is not None
        else genai.Client(
            vertexai=True,
            project=settings.gcp_project,
            location=settings.vertex_location,
        )
    )

    chapters = _partition_chapters(shots)
    all_segments: list[ShotDecision] = []
    previous_tail: list[dict[str, Any]] = []
    used_model = settings.gemini_model

    def _prepare_som_bytes(
        chapter_shots: list[ShotSegment],
    ) -> list[tuple[bytes, types.PartMediaResolutionLevel]]:
        items: list[tuple[bytes, types.PartMediaResolutionLevel]] = []
        for shot in chapter_shots:
            signals = shot.content_signals
            high_res = preset == ContentPreset.SCREEN_DEMO or (
                signals is not None and signals.sharp_edge_density >= 0.35
            )
            level = (
                types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH
                if high_res
                else types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM
            )
            items.append((som_paths[shot.shot_id].read_bytes(), level))
        return items

    # Process chapters sequentially when continuity tail is needed; parallelize I/O inside if large.
    with ThreadPoolExecutor(max_workers=max(1, settings.director_concurrency)) as pool:
        som_futures = [pool.submit(_prepare_som_bytes, ch) for ch in chapters]
        som_batches = [fut.result() for fut in som_futures]

    for ch_idx, (chapter_shots, som_parts) in enumerate(zip(chapters, som_batches, strict=True)):
        digest_json = _build_chapter_digest(
            chapter_index=ch_idx,
            chapter_shots=chapter_shots,
            tracks_by_shot=tracks_by_shot,
            turns=registry.transcript_segments,
            preset=preset,
            target_aspect=target_aspect,
            previous_tail=previous_tail,
        )
        escalate = (
            (
                source_gcs_uri,
                chapter_shots[0].start_time,
                chapter_shots[-1].end_time,
                4.0 if preset == ContentPreset.SPORTS_ACTION else 2.0,
            )
            if (
                source_gcs_uri is not None
                and source_gcs_uri.startswith("gs://")
                and _needs_video_escalation(chapter_shots, tracks_by_shot, preset)
            )
            else None
        )
        complex_reasoning = (
            escalate is not None
            or preset in (ContentPreset.SPORTS_ACTION, ContentPreset.SPEAKER_INTERVIEW)
            or any(
                len([t for t in tracks_by_shot.get(s.shot_id, []) if t.kind == TrackKind.FACE]) >= 2
                for s in chapter_shots
            )
        )

        try:
            chapter_out, used_model = _call_director_chapter(
                client,
                settings=settings,
                som_parts=som_parts,
                digest_json=digest_json,
                escalate_video=escalate,
                complex_reasoning=complex_reasoning,
            )
            by_shot: dict[str, list[DirectorSegmentOutput]] = {}
            for seg in chapter_out.segments:
                by_shot.setdefault(seg.shot_id, []).append(seg)

            chapter_decisions: list[ShotDecision] = []
            for shot in chapter_shots:
                decisions = _validate_and_materialize_shot(
                    shot=shot,
                    llm_segments=by_shot.get(shot.shot_id, []),
                    shot_tracks=tracks_by_shot.get(shot.shot_id, []),
                    turns=registry.transcript_segments,
                    manifest=manifest,
                    preset=preset,
                    smoothing=smoothing,
                    seg_counter_start=len(all_segments) + len(chapter_decisions) + 1,
                )
                chapter_decisions.extend(decisions)
        except Exception as exc:
            logger.warning(
                "Stage 2 Director chapter %d failed (%s); applying deterministic fallback.",
                ch_idx,
                exc,
            )
            chapter_decisions = []
            for shot in chapter_shots:
                decisions = _build_shot_deterministic_decisions(
                    shot=shot,
                    shot_tracks=tracks_by_shot.get(shot.shot_id, []),
                    turns=registry.transcript_segments,
                    manifest=manifest,
                    preset=preset,
                    smoothing=smoothing,
                    seg_counter_start=len(all_segments) + len(chapter_decisions) + 1,
                    fallback_reason="deterministic_fallback:director_api_error",
                )
                chapter_decisions.extend(decisions)

        all_segments.extend(chapter_decisions)
        previous_tail = [
            {
                "shot_id": dec.shot_id,
                "framing_mode": dec.framing_mode.value,
                "primary_track_id": dec.primary_track_id,
                "rationale": dec.rationale,
            }
            for dec in chapter_decisions[-2:]
        ]

    return FramingPlan(
        job_id=manifest.job_id,
        edl_version=1,
        target_aspect=target_aspect,
        content_preset=preset,
        smoothing_preset=smoothing,
        wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
        source_model=used_model,
        segments=all_segments,
    )
