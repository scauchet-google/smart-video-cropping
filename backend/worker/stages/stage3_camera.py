from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy.signal import butter, sosfiltfilt

from app.models.contracts import (
    EdlShotPatch,
    FramingMode,
    FramingPlan,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    PreviewPathPoint,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
)

SUBJECT_CLIPPED_REASON: str = "subject_clipped"
DEFAULT_SUBJECT_CLIPPED_THRESHOLD: float = 0.70


@dataclass(frozen=True)
class SolverParams:
    deadzone_ratio: float
    hold_frames_30fps: int
    cutoff_hz: float
    max_vel_wc_per_s: float
    max_accel_wc_per_s2: float
    nose_room_ratio: float
    motion_lead_sec: float


PRESET_PARAMS: dict[SmoothingPreset, SolverParams] = {
    SmoothingPreset.LOCKED: SolverParams(0.14, 8, 0.45, 0.30, 0.80, 0.06, 0.00),
    SmoothingPreset.CINEMATIC: SolverParams(0.10, 5, 0.85, 0.65, 1.80, 0.05, 0.12),
    SmoothingPreset.RESPONSIVE: SolverParams(0.02, 1, 2.20, 3.00, 12.00, 0.00, 0.20),
}


def apply_deadzone_hysteresis(
    raw: NDArray[np.float64],
    half_band: float,
    hold_frames: int,
) -> NDArray[np.float64]:
    """Hold virtual tripod anchor stationary while target remains inside deadzone."""
    out = np.empty_like(raw, dtype=np.float64)
    if len(raw) == 0:
        return out
    anchor = float(raw[0])
    outside_count = 0
    for k in range(len(raw)):
        val = float(raw[k])
        delta = val - anchor
        if abs(delta) <= half_band:
            outside_count = 0
        else:
            outside_count += 1
            if outside_count >= hold_frames:
                anchor = val - float(np.sign(delta)) * half_band
        out[k] = anchor
    return out


def clamp_slew(arr: NDArray[np.float64], max_step: float) -> NDArray[np.float64]:
    """Zero-phase symmetric velocity clamp via averaged forward and backward passes."""
    if len(arr) <= 1 or max_step <= 0.0:
        return arr.copy()
    fwd = arr.copy()
    for i in range(1, len(fwd)):
        fwd[i] = float(np.clip(fwd[i], fwd[i - 1] - max_step, fwd[i - 1] + max_step))
    bwd = arr.copy()
    for i in range(len(bwd) - 2, -1, -1):
        bwd[i] = float(np.clip(bwd[i], bwd[i + 1] - max_step, bwd[i + 1] + max_step))
    return np.asarray(0.5 * (fwd + bwd), dtype=np.float64)


def _clamp_acceleration(arr: NDArray[np.float64], max_accel_step: float) -> NDArray[np.float64]:
    """Gentle symmetric acceleration bound to avoid jerky pan starts/stops."""
    if len(arr) <= 2 or max_accel_step <= 0.0:
        return arr.copy()
    out = arr.copy()
    for _ in range(2):
        for i in range(1, len(out) - 1):
            midpoint = 0.5 * (out[i - 1] + out[i + 1])
            accel = out[i] - midpoint
            if abs(accel) > max_accel_step:
                out[i] = midpoint + float(np.sign(accel)) * max_accel_step
    return out


def solve_shot_axis(
    raw_centers: NDArray[np.float64],
    crop_span: float,
    active_min: float,
    active_max: float,
    fps: float,
    preset: SmoothingPreset,
) -> NDArray[np.float64]:
    """Solve one shot axis in strict isolation (Respect the Cut) in [0.0, 1.0] space."""
    if len(raw_centers) == 0:
        return raw_centers.copy()

    lo = active_min + 0.5 * crop_span
    hi = active_max - 0.5 * crop_span
    bound_lo, bound_hi = (min(lo, hi), max(lo, hi))

    p = PRESET_PARAMS[preset]
    hold = max(1, round(p.hold_frames_30fps * (fps / 30.0)))
    locked = apply_deadzone_hysteresis(raw_centers, p.deadzone_ratio * crop_span, hold)

    # Zero-phase 2nd-order Butterworth smoothing (zero phase lag)
    nyq = 0.5 * max(fps, 1.0)
    wn = min(0.95, max(0.01, p.cutoff_hz / nyq))
    if len(locked) >= 12 and float(np.ptp(locked)) > 1e-9:
        sos = butter(2, wn, btype="low", output="sos")
        smoothed = np.asarray(sosfiltfilt(sos, locked), dtype=np.float64)
    else:
        smoothed = locked

    max_step = (p.max_vel_wc_per_s * crop_span) / max(fps, 1.0)
    clamped = clamp_slew(smoothed, max_step)
    max_accel_step = (p.max_accel_wc_per_s2 * crop_span) / (max(fps, 1.0) ** 2)
    if float(np.ptp(clamped)) > 1e-9:
        clamped = _clamp_acceleration(clamped, max_accel_step)

    return np.asarray(np.clip(clamped, bound_lo, bound_hi), dtype=np.float64)


def _compute_crop_size(
    active: NormalizedBox,
    profile: MediaProfile,
    target_ar: float,
) -> tuple[float, float]:
    """Compute base normalized crop (w_norm, h_norm) fitting inside active_rect."""
    source_ar = profile.display_width / profile.display_height
    h_base = active.height
    w_base = h_base * (target_ar / source_ar)
    if w_base > active.width:
        w_base = active.width
        h_base = min(active.height, w_base * (source_ar / target_ar))
    return (
        float(np.clip(w_base, 1e-4, 1.0)),
        float(np.clip(h_base, 1e-4, 1.0)),
    )


def _extract_anchor_from_track_frame(
    tf: TrackFrame,
    track_kind: TrackKind,
    w_crop: float,
    h_crop: float,
    nose_room_ratio: float,
) -> tuple[float, float]:
    """Compute cinematography-anchored (tx, ty) for a single TrackFrame."""
    fl = tf.face_landmarks
    eye = tf.eye_anchor or (fl.eye_anchor if fl is not None else None)
    head = tf.head_bbox or (fl.head_bbox if fl is not None else None)
    gaze_x = (
        tf.gaze_dir_x if abs(tf.gaze_dir_x) > 1e-6 else (fl.gaze_dir_x if fl is not None else 0.0)
    )

    if eye is not None:
        x_base = eye.x
        ty = eye.y + 0.17 * h_crop  # Place eye-line at ~33% from top
        if head is not None:
            min_ty_headroom = head.y_min + 0.42 * h_crop  # >=8% top clearance
            max_ty_chin = head.y_max - 0.08 * h_crop
            if min_ty_headroom <= max_ty_chin:
                ty = float(np.clip(ty, min_ty_headroom, max_ty_chin))
            else:
                ty = max(ty, min_ty_headroom)
    elif head is not None:
        x_base = head.center_x
        y_eye_est = head.y_min + 0.42 * head.height
        ty = y_eye_est + 0.17 * h_crop
        ty = max(ty, head.y_min + 0.42 * h_crop)
    elif track_kind in (TrackKind.PERSON, TrackKind.FACE):
        x_base = tf.bbox.center_x
        y_anchor = tf.bbox.y_min + 0.28 * tf.bbox.height
        ty = y_anchor + 0.17 * h_crop
    else:
        x_base = tf.bbox.center_x
        ty = tf.bbox.center_y

    dx_nose = nose_room_ratio * w_crop * float(np.clip(gaze_x, -1.0, 1.0))
    tx = x_base + dx_nose
    return (tx, ty)


def _interpolate_track_targets(
    track: Track,
    start_frame: int,
    end_frame: int,
    w_crop: float,
    h_crop: float,
    active: NormalizedBox,
    fps: float,
    preset: SmoothingPreset,
    protected_text_boxes: list[NormalizedBox],
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Sample/interpolate cinematography targets across [start_frame, end_frame)."""
    n_frames = end_frame - start_frame
    p = PRESET_PARAMS[preset]

    sorted_frames = sorted(track.frames, key=lambda f: f.frame_idx)
    if not sorted_frames:
        return (
            np.full(n_frames, active.center_x, dtype=np.float64),
            np.full(n_frames, active.center_y, dtype=np.float64),
        )

    # Prefer frames inside the segment; fall back to full track if sparse.
    in_seg = [f for f in sorted_frames if start_frame <= f.frame_idx < end_frame]
    sample_frames = in_seg if in_seg else sorted_frames

    key_idx = np.array([f.frame_idx for f in sample_frames], dtype=np.float64)
    key_x = np.empty(len(sample_frames), dtype=np.float64)
    key_y = np.empty(len(sample_frames), dtype=np.float64)
    key_x_raw = np.empty(len(sample_frames), dtype=np.float64)

    for i, tf in enumerate(sample_frames):
        tx, ty = _extract_anchor_from_track_frame(tf, track.kind, w_crop, h_crop, p.nose_room_ratio)
        key_x[i] = tx
        key_y[i] = ty
        key_x_raw[i] = tf.eye_anchor.x if tf.eye_anchor is not None else tf.bbox.center_x

    grid = np.arange(start_frame, end_frame, dtype=np.float64)
    raw_x = np.interp(grid, key_idx, key_x)
    raw_y = np.interp(grid, key_idx, key_y)
    base_x = np.interp(grid, key_idx, key_x_raw)

    # Non-causal motion look-ahead lead using central difference over +/- 0.25 s.
    if p.motion_lead_sec > 0.0 and n_frames >= 3:
        half_win = max(1, int(round(0.25 * fps)))
        vx = np.zeros(n_frames, dtype=np.float64)
        for k in range(n_frames):
            lo_k = max(0, k - half_win)
            hi_k = min(n_frames - 1, k + half_win)
            dt = (hi_k - lo_k) / max(fps, 1.0)
            if dt > 0.0:
                vx[k] = (base_x[hi_k] - base_x[lo_k]) / dt
        dx_lead = np.clip(p.motion_lead_sec * vx, -0.10 * w_crop, 0.10 * w_crop)
        raw_x = raw_x + dx_lead

    # Soft horizontal bias toward protected text boxes while keeping subject inside inner 75%.
    if protected_text_boxes:
        valid_text = [b for b in protected_text_boxes if b.width < 0.65 * active.width]
        if valid_text:
            text_cx = float(np.mean([b.center_x for b in valid_text]))
            slack = 0.375 * w_crop
            for k in range(n_frames):
                lo_s = base_x[k] - slack
                hi_s = base_x[k] + slack
                desired = float(np.clip(text_cx, lo_s, hi_s))
                raw_x[k] = 0.7 * raw_x[k] + 0.3 * desired

    return (
        np.asarray(raw_x, dtype=np.float64),
        np.asarray(raw_y, dtype=np.float64),
    )


def _center_to_box(
    cx: float,
    cy: float,
    w_norm: float,
    h_norm: float,
    active: NormalizedBox,
) -> NormalizedBox:
    """Convert (cx, cy, w_norm, h_norm) to a valid NormalizedBox clamped in active."""
    half_w = 0.5 * w_norm
    half_h = 0.5 * h_norm
    lo_x = active.x_min + half_w
    hi_x = active.x_max - half_w
    lo_y = active.y_min + half_h
    hi_y = active.y_max - half_h

    clamped_cx = float(np.clip(cx, min(lo_x, hi_x), max(lo_x, hi_x)))
    clamped_cy = float(np.clip(cy, min(lo_y, hi_y), max(lo_y, hi_y)))

    x_min = float(np.clip(clamped_cx - half_w, 0.0, 1.0 - 1e-4))
    y_min = float(np.clip(clamped_cy - half_h, 0.0, 1.0 - 1e-4))
    x_max = float(np.clip(clamped_cx + half_w, x_min + 1e-4, 1.0))
    y_max = float(np.clip(clamped_cy + half_h, y_min + 1e-4, 1.0))
    return NormalizedBox(x_min=x_min, y_min=y_min, x_max=x_max, y_max=y_max)


def _solve_speaker_cut_partitions(
    decision: ShotDecision | EdlShotPatch,
    tracks: list[Track],
    active: NormalizedBox,
    fps: float,
) -> list[tuple[int, int, Track | None]]:
    """Partition SPEAKER_CUT into virtual-cut sub-segments on speaker switches."""
    start_f = decision.start_frame
    end_f = decision.end_frame
    min_hold = max(1, int(round(1.5 * fps)))

    candidates = [
        t
        for t in tracks
        if t.frames
        and (
            t.track_id in (decision.primary_track_id, decision.secondary_track_id)
            or t.mean_speaking_score >= 0.25
        )
    ]
    by_id = {t.track_id: t for t in tracks}
    primary = (
        by_id.get(decision.primary_track_id) if decision.primary_track_id is not None else None
    )

    if len(candidates) < 2 or (end_f - start_f) < (2 * min_hold):
        return [(start_f, end_f, primary)]

    # Build per-frame speaking score & x-position table for candidate tracks.
    grid = np.arange(start_f, end_f, dtype=np.float64)
    scores: list[NDArray[np.float64]] = []
    xs: list[NDArray[np.float64]] = []
    for tr in candidates:
        sf = sorted(tr.frames, key=lambda f: f.frame_idx)
        f_idx = np.array([f.frame_idx for f in sf], dtype=np.float64)
        f_score = np.array(
            [
                f.speaking_score
                if f.speaking_score > 0.0
                else (
                    f.face_landmarks.speaking_score if f.face_landmarks else tr.mean_speaking_score
                )
                for f in sf
            ],
            dtype=np.float64,
        )
        f_x = np.array([f.bbox.center_x for f in sf], dtype=np.float64)
        scores.append(np.interp(grid, f_idx, f_score))
        xs.append(np.interp(grid, f_idx, f_x))

    # Hysteresis state machine: switch only if another speaker leads clearly & far away for >=1.5s.
    active_idx = 0
    if primary is not None:
        for i, tr in enumerate(candidates):
            if tr.track_id == primary.track_id:
                active_idx = i
                break

    partitions: list[tuple[int, int, Track | None]] = []
    seg_start = start_f
    challenger_idx: int | None = None
    challenger_count = 0

    for offset in range(end_f - start_f):
        best_idx = max(range(len(candidates)), key=lambda i: float(scores[i][offset]))
        best_score = float(scores[best_idx][offset])
        curr_score = float(scores[active_idx][offset])
        dist = abs(float(xs[best_idx][offset]) - float(xs[active_idx][offset]))

        if (
            best_idx != active_idx
            and (best_score - curr_score) >= 0.15
            and dist >= 0.35 * active.width
        ):
            if challenger_idx == best_idx:
                challenger_count += 1
            else:
                challenger_idx = best_idx
                challenger_count = 1
            if challenger_count >= min_hold:
                cut_f = start_f + offset - min_hold + 1
                if cut_f > seg_start:
                    partitions.append((seg_start, cut_f, candidates[active_idx]))
                    seg_start = cut_f
                active_idx = best_idx
                challenger_idx = None
                challenger_count = 0
        else:
            challenger_idx = None
            challenger_count = 0

    if seg_start < end_f:
        partitions.append((seg_start, end_f, candidates[active_idx]))

    return partitions if partitions else [(start_f, end_f, primary)]


def solve_shot_camera(
    shot: ShotSegment,
    decision: ShotDecision | EdlShotPatch,
    tracks: list[Track],
    profile: MediaProfile,
    smoothing: SmoothingPreset = SmoothingPreset.CINEMATIC,
    *,
    target_aspect: TargetAspect = TargetAspect.PORTRAIT_9_16,
) -> list[PreviewPathPoint]:
    """Solve normalized per-frame virtual camera path for one shot decision."""
    fps = profile.target_fps
    start_f = decision.start_frame
    end_f = decision.end_frame
    n_frames = end_f - start_f
    active = shot.active_rect
    w_base, h_base = _compute_crop_size(active, profile, target_aspect.ratio)
    mode = decision.framing_mode

    # 1. FIT_WIDTH_BLUR_PAD: preserve entire active picture
    if mode == FramingMode.FIT_WIDTH_BLUR_PAD:
        return [
            PreviewPathPoint(
                frame_idx=start_f + k,
                time_sec=round((start_f + k) / fps, 6),
                cx=active.center_x,
                cy=active.center_y,
                w_norm=active.width,
                h_norm=active.height,
            )
            for k in range(n_frames)
        ]

    # 2. STATIC_CENTER: locked active-picture center, zero jitter
    if mode == FramingMode.STATIC_CENTER:
        return [
            PreviewPathPoint(
                frame_idx=start_f + k,
                time_sec=round((start_f + k) / fps, 6),
                cx=active.center_x,
                cy=active.center_y,
                w_norm=w_base,
                h_norm=h_base,
            )
            for k in range(n_frames)
        ]

    # 3. MANUAL_CROP: interpolate HITL keyframes linearly, clamped to active_rect
    if mode == FramingMode.MANUAL_CROP:
        kfs = sorted(decision.manual_keyframes, key=lambda kf: kf.frame_idx)
        kf_idx = np.array([kf.frame_idx for kf in kfs], dtype=np.float64)
        kf_cx = np.array([kf.cx for kf in kfs], dtype=np.float64)
        kf_cy = np.array([kf.cy for kf in kfs], dtype=np.float64)
        kf_zoom = np.array([kf.zoom for kf in kfs], dtype=np.float64)
        grid = np.arange(start_f, end_f, dtype=np.float64)
        cx_arr = np.interp(grid, kf_idx, kf_cx)
        cy_arr = np.interp(grid, kf_idx, kf_cy)
        zoom_arr = np.interp(grid, kf_idx, kf_zoom)

        points: list[PreviewPathPoint] = []
        for k in range(n_frames):
            z = max(1.0, float(zoom_arr[k]))
            wc = max(1e-4, w_base / z)
            hc = max(1e-4, h_base / z)
            lo_x, hi_x = active.x_min + 0.5 * wc, active.x_max - 0.5 * wc
            lo_y, hi_y = active.y_min + 0.5 * hc, active.y_max - 0.5 * hc
            cx = float(np.clip(cx_arr[k], min(lo_x, hi_x), max(lo_x, hi_x)))
            cy = float(np.clip(cy_arr[k], min(lo_y, hi_y), max(lo_y, hi_y)))
            points.append(
                PreviewPathPoint(
                    frame_idx=start_f + k,
                    time_sec=round((start_f + k) / fps, 6),
                    cx=cx,
                    cy=cy,
                    w_norm=wc,
                    h_norm=hc,
                )
            )
        return points

    by_id = {t.track_id: t for t in tracks}

    # 4. SPLIT_SCREEN_2UP: dual independently solved panes
    if mode == FramingMode.SPLIT_SCREEN_2UP:
        out_w, out_h = target_aspect.canvas_size(low_res=(profile.display_height < 720))
        half_h = (out_h - 4) // 2
        pane_ar = out_w / max(1, half_h)
        w_pane, h_pane = _compute_crop_size(active, profile, pane_ar)

        top_track = (
            by_id.get(decision.primary_track_id) if decision.primary_track_id is not None else None
        )
        bot_track = (
            by_id.get(decision.secondary_track_id)
            if decision.secondary_track_id is not None
            else None
        )

        if top_track is not None:
            raw_tx, raw_ty = _interpolate_track_targets(
                top_track, start_f, end_f, w_pane, h_pane, active, fps, smoothing, []
            )
        else:
            raw_tx = np.full(n_frames, active.x_min + 0.30 * active.width, dtype=np.float64)
            raw_ty = np.full(n_frames, active.center_y, dtype=np.float64)

        if bot_track is not None:
            raw_bx, raw_by = _interpolate_track_targets(
                bot_track, start_f, end_f, w_pane, h_pane, active, fps, smoothing, []
            )
        else:
            raw_bx = np.full(n_frames, active.x_min + 0.70 * active.width, dtype=np.float64)
            raw_by = np.full(n_frames, active.center_y, dtype=np.float64)

        sol_tx = solve_shot_axis(raw_tx, w_pane, active.x_min, active.x_max, fps, smoothing)
        sol_ty = solve_shot_axis(raw_ty, h_pane, active.y_min, active.y_max, fps, smoothing)
        sol_bx = solve_shot_axis(raw_bx, w_pane, active.x_min, active.x_max, fps, smoothing)
        sol_by = solve_shot_axis(raw_by, h_pane, active.y_min, active.y_max, fps, smoothing)

        return [
            PreviewPathPoint(
                frame_idx=start_f + k,
                time_sec=round((start_f + k) / fps, 6),
                cx=active.center_x,
                cy=active.center_y,
                w_norm=w_base,
                h_norm=h_base,
                top_roi=_center_to_box(float(sol_tx[k]), float(sol_ty[k]), w_pane, h_pane, active),
                bottom_roi=_center_to_box(
                    float(sol_bx[k]), float(sol_by[k]), w_pane, h_pane, active
                ),
            )
            for k in range(n_frames)
        ]

    # 5. TRACK_SUBJECT & SPEAKER_CUT
    if mode == FramingMode.SPEAKER_CUT:
        partitions = _solve_speaker_cut_partitions(decision, tracks, active, fps)
    else:
        primary_track = (
            by_id.get(decision.primary_track_id) if decision.primary_track_id is not None else None
        )
        partitions = [(start_f, end_f, primary_track)]

    out_points: list[PreviewPathPoint] = []
    for part_sf, part_ef, part_track in partitions:
        part_n = part_ef - part_sf
        if part_n <= 0:
            continue

        if part_track is not None and part_track.frames:
            raw_x, raw_y = _interpolate_track_targets(
                part_track,
                part_sf,
                part_ef,
                w_base,
                h_base,
                active,
                fps,
                smoothing,
                decision.protected_text_boxes,
            )
        elif decision.grounded_roi is not None:
            raw_x = np.full(part_n, decision.grounded_roi.center_x, dtype=np.float64)
            raw_y = np.full(part_n, decision.grounded_roi.center_y, dtype=np.float64)
        else:
            raw_x = np.full(part_n, active.center_x, dtype=np.float64)
            raw_y = np.full(part_n, active.center_y, dtype=np.float64)

        sol_x = solve_shot_axis(raw_x, w_base, active.x_min, active.x_max, fps, smoothing)
        sol_y = solve_shot_axis(raw_y, h_base, active.y_min, active.y_max, fps, smoothing)

        for k in range(part_n):
            f_idx = part_sf + k
            out_points.append(
                PreviewPathPoint(
                    frame_idx=f_idx,
                    time_sec=round(f_idx / fps, 6),
                    cx=float(sol_x[k]),
                    cy=float(sol_y[k]),
                    w_norm=w_base,
                    h_norm=h_base,
                )
            )

    return out_points


_SYNTHETIC_BLEND_MODES: frozenset[FramingMode] = frozenset(
    {
        FramingMode.TRACK_SUBJECT,
        FramingMode.SPEAKER_CUT,
        FramingMode.SPLIT_SCREEN_2UP,
    }
)


def _blend_synthetic_boundary(
    prev_decision: ShotDecision,
    path_points: list[PreviewPathPoint],
    active: NormalizedBox,
    fps: float,
    mode: FramingMode,
) -> list[PreviewPathPoint]:
    """Smoothly carry over ending camera state across a 0.5 s Hermite blend on synthetic splits."""
    if not path_points or not prev_decision.preview_path:
        return path_points

    prev_pt = prev_decision.preview_path[-1]
    blend_n = min(len(path_points), max(2, int(round(0.5 * fps))))
    if blend_n <= 1:
        return path_points

    blended = list(path_points)
    for k in range(blend_n):
        u = k / float(blend_n - 1)
        w = (3.0 * u * u) - (2.0 * u * u * u)  # Smoothstep Hermite: h(0)=0, h(1)=1, h'(0)=h'(1)=0
        pt = blended[k]
        if mode == FramingMode.SPLIT_SCREEN_2UP:
            if (
                prev_pt.top_roi is not None
                and prev_pt.bottom_roi is not None
                and pt.top_roi is not None
                and pt.bottom_roi is not None
            ):
                top_cx = (1.0 - w) * prev_pt.top_roi.center_x + w * pt.top_roi.center_x
                top_cy = (1.0 - w) * prev_pt.top_roi.center_y + w * pt.top_roi.center_y
                top_w = (1.0 - w) * prev_pt.top_roi.width + w * pt.top_roi.width
                top_h = (1.0 - w) * prev_pt.top_roi.height + w * pt.top_roi.height

                bot_cx = (1.0 - w) * prev_pt.bottom_roi.center_x + w * pt.bottom_roi.center_x
                bot_cy = (1.0 - w) * prev_pt.bottom_roi.center_y + w * pt.bottom_roi.center_y
                bot_w = (1.0 - w) * prev_pt.bottom_roi.width + w * pt.bottom_roi.width
                bot_h = (1.0 - w) * prev_pt.bottom_roi.height + w * pt.bottom_roi.height

                blended[k] = pt.model_copy(
                    update={
                        "top_roi": _center_to_box(top_cx, top_cy, top_w, top_h, active),
                        "bottom_roi": _center_to_box(bot_cx, bot_cy, bot_w, bot_h, active),
                    }
                )
        else:
            raw_cx = (1.0 - w) * prev_pt.cx + w * pt.cx
            raw_cy = (1.0 - w) * prev_pt.cy + w * pt.cy
            lo_x = active.x_min + 0.5 * pt.w_norm
            hi_x = active.x_max - 0.5 * pt.w_norm
            lo_y = active.y_min + 0.5 * pt.h_norm
            hi_y = active.y_max - 0.5 * pt.h_norm
            clamped_cx = float(np.clip(raw_cx, min(lo_x, hi_x), max(lo_x, hi_x)))
            clamped_cy = float(np.clip(raw_cy, min(lo_y, hi_y), max(lo_y, hi_y)))
            blended[k] = pt.model_copy(update={"cx": clamped_cx, "cy": clamped_cy})

    return blended


def solve_framing_plan(
    manifest: MediaManifest,
    registry: TrackRegistry,
    plan: FramingPlan,
) -> FramingPlan:
    """Populate per-frame preview_path on every ShotDecision with synthetic-split continuity."""
    shots_by_id = {shot.shot_id: shot for shot in manifest.shots}
    tracks_by_shot: dict[str, list[Track]] = {}
    for track in registry.tracks:
        tracks_by_shot.setdefault(track.shot_id, []).append(track)

    solved_segments: list[ShotDecision] = []
    prev_decision: ShotDecision | None = None
    prev_shot: ShotSegment | None = None
    fps = manifest.media.target_fps

    for decision in plan.segments:
        shot = shots_by_id.get(decision.shot_id)
        if shot is None:
            shot = ShotSegment(
                shot_id=decision.shot_id,
                start_frame=decision.start_frame,
                end_frame=decision.end_frame,
                start_time=decision.start_time,
                end_time=decision.end_time,
                active_rect=manifest.media.global_active_rect,
            )
        shot_tracks = tracks_by_shot.get(decision.shot_id, registry.tracks)
        path_points = solve_shot_camera(
            shot=shot,
            decision=decision,
            tracks=shot_tracks,
            profile=manifest.media,
            smoothing=decision.smoothing_preset,
            target_aspect=plan.target_aspect,
        )

        if (
            shot.is_synthetic_boundary
            and prev_decision is not None
            and prev_shot is not None
            and decision.start_frame == prev_decision.end_frame
            and prev_decision.framing_mode == decision.framing_mode
            and decision.framing_mode in _SYNTHETIC_BLEND_MODES
        ):
            path_points = _blend_synthetic_boundary(
                prev_decision,
                path_points,
                shot.active_rect,
                fps,
                decision.framing_mode,
            )

        solved_decision = decision.model_copy(update={"preview_path": path_points})
        solved_segments.append(solved_decision)
        prev_decision = solved_decision
        prev_shot = shot

    return plan.model_copy(update={"segments": solved_segments})


def _average_visible_width_fraction(
    decision: ShotDecision,
    shot_tracks: list[Track],
    tracks_by_id: dict[int, Track],
    active: NormalizedBox,
    fps: float,
) -> float | None:
    """Compute average share of the tracked subject box width visible inside the crop."""
    if (
        decision.framing_mode not in (FramingMode.TRACK_SUBJECT, FramingMode.SPEAKER_CUT)
        or not decision.preview_path
    ):
        return None

    if decision.framing_mode == FramingMode.SPEAKER_CUT:
        partitions = _solve_speaker_cut_partitions(decision, shot_tracks, active, fps)
    else:
        primary_track = (
            tracks_by_id.get(decision.primary_track_id)
            if decision.primary_track_id is not None
            else None
        )
        partitions = [(decision.start_frame, decision.end_frame, primary_track)]

    frac_chunks: list[NDArray[np.float64]] = []
    for part_sf, part_ef, part_track in partitions:
        if part_track is None or not part_track.frames:
            continue
        part_points = [pt for pt in decision.preview_path if part_sf <= pt.frame_idx < part_ef]
        if not part_points:
            continue

        sorted_frames = sorted(part_track.frames, key=lambda f: f.frame_idx)
        in_seg = [f for f in sorted_frames if part_sf <= f.frame_idx < part_ef]
        sample_frames = in_seg if in_seg else sorted_frames

        key_idx = np.array([f.frame_idx for f in sample_frames], dtype=np.float64)
        key_xmin = np.array([f.bbox.x_min for f in sample_frames], dtype=np.float64)
        key_xmax = np.array([f.bbox.x_max for f in sample_frames], dtype=np.float64)

        pts_idx = np.array([pt.frame_idx for pt in part_points], dtype=np.float64)
        crop_lo = np.array([pt.cx - 0.5 * pt.w_norm for pt in part_points], dtype=np.float64)
        crop_hi = np.array([pt.cx + 0.5 * pt.w_norm for pt in part_points], dtype=np.float64)

        bx_min = np.interp(pts_idx, key_idx, key_xmin)
        bx_max = np.interp(pts_idx, key_idx, key_xmax)
        box_w = bx_max - bx_min
        valid = box_w > 1e-6
        if not bool(np.any(valid)):
            continue

        overlap = np.maximum(
            0.0,
            np.minimum(bx_max[valid], crop_hi[valid]) - np.maximum(bx_min[valid], crop_lo[valid]),
        )
        frac_chunks.append(np.asarray(overlap / box_w[valid], dtype=np.float64))

    if not frac_chunks:
        return None
    all_fracs = np.concatenate(frac_chunks)
    if all_fracs.size == 0:
        return None
    return float(np.mean(all_fracs))


def apply_subject_clipping_flags(
    plan: FramingPlan,
    registry: TrackRegistry,
    manifest: MediaManifest,
    *,
    threshold: float = DEFAULT_SUBJECT_CLIPPED_THRESHOLD,
    clear_if_resolved: bool = False,
) -> FramingPlan:
    """Flag tracked shots whose solved crop hides too much of the subject width.

    When ``clear_if_resolved`` is True, removes ``"subject_clipped"`` from shots that are
    no longer clipped (including shots switched to non-tracked framing modes). Preserves
    ``needs_review`` when ``reviewed`` is True so review-queue progress totals survive.
    """
    shots_by_id = {shot.shot_id: shot for shot in manifest.shots}
    tracks_by_id = {track.track_id: track for track in registry.tracks}
    tracks_by_shot: dict[str, list[Track]] = {}
    for track in registry.tracks:
        tracks_by_shot.setdefault(track.shot_id, []).append(track)

    fps = manifest.media.target_fps
    default_active = manifest.media.global_active_rect

    updated_segments: list[ShotDecision] = []
    for decision in plan.segments:
        shot = shots_by_id.get(decision.shot_id)
        active = shot.active_rect if shot is not None else default_active
        shot_tracks = tracks_by_shot.get(decision.shot_id, registry.tracks)

        avg_visible = _average_visible_width_fraction(
            decision, shot_tracks, tracks_by_id, active, fps
        )
        is_clipped = avg_visible is not None and avg_visible < threshold

        if is_clipped:
            reasons = list(decision.review_reasons)
            if SUBJECT_CLIPPED_REASON not in reasons:
                reasons.append(SUBJECT_CLIPPED_REASON)
            updated_segments.append(
                decision.model_copy(
                    update={
                        "needs_review": True,
                        "review_reasons": reasons,
                    }
                )
            )
        elif clear_if_resolved and SUBJECT_CLIPPED_REASON in decision.review_reasons:
            new_reasons = [r for r in decision.review_reasons if r != SUBJECT_CLIPPED_REASON]
            next_needs_review = (
                decision.needs_review if (decision.reviewed or new_reasons) else False
            )
            updated_segments.append(
                decision.model_copy(
                    update={
                        "needs_review": next_needs_review,
                        "review_reasons": new_reasons,
                    }
                )
            )
        else:
            updated_segments.append(decision)

    return plan.model_copy(update={"segments": updated_segments})
