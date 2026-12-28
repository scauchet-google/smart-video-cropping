import { useEffect } from "react";
import type {
  FramingMode,
  ManualCropKeyframe,
  NormalizedBox,
  PreviewPathPoint,
  ShotDecision,
  TargetAspect,
  Track,
  TrackFrame,
} from "@/api/schemas";
import { formatTrackLabel } from "@/lib/labels";

export interface ContainedRect {
  offsetX: number;
  offsetY: number;
  drawW: number;
  drawH: number;
}

export interface ClampedManualCrop {
  cx: number;
  cy: number;
  zoom: number;
  wNorm: number;
  hNorm: number;
}

export interface InterpolatedKeyframe {
  cx: number;
  cy: number;
  zoom: number;
}

export interface ManualKeyframeEditPatch {
  cx?: number;
  cy?: number;
  zoom?: number;
}

export const KEYFRAME_SNAP_TOLERANCE_SEC = 0.05;

const FULL_FRAME: NormalizedBox = { x_min: 0, y_min: 0, x_max: 1, y_max: 1 };

/** Returns the center of the active picture rectangle (handles uneven letterbox/pillarbox bars). */
export function activeRectCenter(activeRect: NormalizedBox = FULL_FRAME): {
  cx: number;
  cy: number;
} {
  return {
    cx: (activeRect.x_min + activeRect.x_max) / 2,
    cy: (activeRect.y_min + activeRect.y_max) / 2,
  };
}

/** True ONLY when the AI explicitly marked this frame as an active speaker (legacy null/undefined -> false). */
export function isTrackFrameSpeaking(frame: TrackFrame | null | undefined): boolean {
  return frame?.active_speaker === true;
}

/** True ONLY when at least one frame on this track has active_speaker === true. */
export function isTrackSpeaking(track: Track | null | undefined): boolean {
  if (!track) return false;
  return track.frames.some((frame) => frame.active_speaker === true);
}

/** True when normalized point (x, y) lies inside box. */
export function isPointInNormalizedBox(x: number, y: number, box: NormalizedBox): boolean {
  return x >= box.x_min && x <= box.x_max && y >= box.y_min && y <= box.y_max;
}

export function aspectRatioValue(aspect: TargetAspect): number {
  switch (aspect) {
    case "9:16":
      return 9 / 16;
    case "4:5":
      return 4 / 5;
    case "1:1":
      return 1;
  }
}

/**
 * Computes the exact painted rectangle of an object-contain video inside (containerW, containerH).
 */
export function computeContainedVideoRect(
  containerW: number,
  containerH: number,
  videoW: number,
  videoH: number,
): ContainedRect {
  if (containerW <= 0 || containerH <= 0 || videoW <= 0 || videoH <= 0) {
    return { offsetX: 0, offsetY: 0, drawW: 0, drawH: 0 };
  }
  const containerAr = containerW / containerH;
  const videoAr = videoW / videoH;

  if (videoAr > containerAr) {
    const drawW = containerW;
    const drawH = containerW / videoAr;
    return { offsetX: 0, offsetY: (containerH - drawH) / 2, drawW, drawH };
  }
  const drawH = containerH;
  const drawW = containerH * videoAr;
  return { offsetX: (containerW - drawW) / 2, offsetY: 0, drawW, drawH };
}

export function normalizedBoxToCanvas(box: NormalizedBox, rect: ContainedRect) {
  return {
    x: rect.offsetX + box.x_min * rect.drawW,
    y: rect.offsetY + box.y_min * rect.drawH,
    w: (box.x_max - box.x_min) * rect.drawW,
    h: (box.y_max - box.y_min) * rect.drawH,
  };
}

export function canvasPointToNormalized(
  px: number,
  py: number,
  rect: ContainedRect,
): { x: number; y: number } {
  if (rect.drawW <= 0 || rect.drawH <= 0) return { x: 0.5, y: 0.5 };
  const x = Math.min(1, Math.max(0, (px - rect.offsetX) / rect.drawW));
  const y = Math.min(1, Math.max(0, (py - rect.offsetY) / rect.drawH));
  return { x, y };
}

/** O(log N) binary search returning the active segment index at timeSec, or -1 if empty. */
export function findActiveSegmentIndex(segments: readonly ShotDecision[], timeSec: number): number {
  if (segments.length === 0) return -1;
  let lo = 0;
  let hi = segments.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const seg = segments[mid];
    if (timeSec < seg.start_time) {
      hi = mid - 1;
    } else if (timeSec >= seg.end_time) {
      lo = mid + 1;
    } else {
      return mid;
    }
  }
  return Math.max(0, Math.min(lo, segments.length - 1));
}

/** O(log N) binary search returning the active ShotDecision at timeSec. */
export function findActiveSegment(
  segments: readonly ShotDecision[],
  timeSec: number,
): ShotDecision | null {
  const idx = findActiveSegmentIndex(segments, timeSec);
  return idx >= 0 ? segments[idx] : null;
}

/** O(log N) binary search + linear interpolation across a segment's preview_path. */
export function samplePreviewPath(
  path: readonly PreviewPathPoint[],
  timeSec: number,
): PreviewPathPoint | null {
  if (path.length === 0) return null;
  if (timeSec <= path[0].time_sec) return path[0];
  const last = path[path.length - 1];
  if (timeSec >= last.time_sec) return last;

  let lo = 0;
  let hi = path.length - 1;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >>> 1;
    if (path[mid].time_sec <= timeSec) lo = mid;
    else hi = mid;
  }
  const a = path[lo];
  const b = path[hi];
  const span = b.time_sec - a.time_sec;
  const t = span > 0 ? (timeSec - a.time_sec) / span : 0;

  return {
    frame_idx: Math.round(a.frame_idx + (b.frame_idx - a.frame_idx) * t),
    time_sec: timeSec,
    cx: a.cx + (b.cx - a.cx) * t,
    cy: a.cy + (b.cy - a.cy) * t,
    w_norm: a.w_norm + (b.w_norm - a.w_norm) * t,
    h_norm: a.h_norm + (b.h_norm - a.h_norm) * t,
    top_roi: t < 0.5 ? a.top_roi : b.top_roi,
    bottom_roi: t < 0.5 ? a.bottom_roi : b.bottom_roi,
  };
}

/** O(log N) nearest TrackFrame lookup within maxDeltaSec (default 0.35s). */
export function findTrackFrameAtTime(
  frames: readonly TrackFrame[],
  timeSec: number,
  maxDeltaSec = 0.35,
): TrackFrame | null {
  if (frames.length === 0) return null;
  let lo = 0;
  let hi = frames.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (frames[mid].time_sec < timeSec) lo = mid + 1;
    else hi = mid;
  }
  const candidate = frames[lo];
  const prev = lo > 0 ? frames[lo - 1] : null;
  const best =
    prev && Math.abs(prev.time_sec - timeSec) < Math.abs(candidate.time_sec - timeSec)
      ? prev
      : candidate;
  return Math.abs(best.time_sec - timeSec) <= maxDeltaSec ? best : null;
}

/** Formats seconds into tabular-friendly MM:SS.d (or HH:MM:SS.d when >= 1 hour). */
export function formatTimecode(seconds: number): string {
  const safe = Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
  const totalTenths = Math.floor(safe * 10 + 1e-6);
  const tenths = totalTenths % 10;
  const totalSec = Math.floor(totalTenths / 10);
  const secs = totalSec % 60;
  const totalMin = Math.floor(totalSec / 60);
  const mins = totalMin % 60;
  const hours = Math.floor(totalMin / 60);

  const ss = String(secs).padStart(2, "0");
  const mm = String(mins).padStart(2, "0");
  if (hours > 0) {
    return `${String(hours).padStart(2, "0")}:${mm}:${ss}.${tenths}`;
  }
  return `${mm}:${ss}.${tenths}`;
}

/** Computes clamped crop rectangle inside activeRect for MANUAL_CROP or fallback rendering. */
export function clampManualCrop(
  cx: number,
  cy: number,
  zoom: number,
  targetAspect: TargetAspect,
  videoAspectRatio: number,
  activeRect: NormalizedBox = FULL_FRAME,
): ClampedManualCrop {
  const safeZoom = Math.min(3, Math.max(1, Number.isFinite(zoom) ? zoom : 1));
  const safeVideoAr = videoAspectRatio > 0 ? videoAspectRatio : 16 / 9;
  const targetAr = aspectRatioValue(targetAspect);

  const activeW = activeRect.x_max - activeRect.x_min;
  const activeH = activeRect.y_max - activeRect.y_min;

  let baseH = activeH / safeZoom;
  let baseW = (baseH * targetAr) / safeVideoAr;
  if (baseW > activeW) {
    baseW = activeW / safeZoom;
    baseH = (baseW * safeVideoAr) / targetAr;
  }
  const wNorm = Math.min(activeW, Math.max(0.05, baseW));
  const hNorm = Math.min(activeH, Math.max(0.05, baseH));

  const halfW = wNorm / 2;
  const halfH = hNorm / 2;
  const clampedCx = Math.min(activeRect.x_max - halfW, Math.max(activeRect.x_min + halfW, cx));
  const clampedCy = Math.min(activeRect.y_max - halfH, Math.max(activeRect.y_min + halfH, cy));

  return { cx: clampedCx, cy: clampedCy, zoom: safeZoom, wNorm, hNorm };
}

/** Linearly interpolates a segment's manual keyframes at timeSec (sorted chronologically). */
export function interpolateManualKeyframe(
  segment: ShotDecision,
  timeSec: number,
  fallback?: Partial<InterpolatedKeyframe>,
): InterpolatedKeyframe {
  const defaultCx = fallback?.cx ?? 0.5;
  const defaultCy = fallback?.cy ?? 0.5;
  const defaultZoom = fallback?.zoom ?? 1.0;

  if (segment.manual_keyframes.length === 0) {
    return { cx: defaultCx, cy: defaultCy, zoom: defaultZoom };
  }

  const kfs = [...segment.manual_keyframes].sort((a, b) => a.time_sec - b.time_sec);
  if (kfs.length === 1 || timeSec <= kfs[0].time_sec) {
    return { cx: kfs[0].cx, cy: kfs[0].cy, zoom: kfs[0].zoom };
  }
  const last = kfs[kfs.length - 1];
  if (timeSec >= last.time_sec) {
    return { cx: last.cx, cy: last.cy, zoom: last.zoom };
  }

  for (let i = 0; i < kfs.length - 1; i += 1) {
    const a = kfs[i];
    const b = kfs[i + 1];
    if (timeSec >= a.time_sec && timeSec <= b.time_sec) {
      const span = b.time_sec - a.time_sec;
      const t = span > 0 ? (timeSec - a.time_sec) / span : 0;
      return {
        cx: a.cx + (b.cx - a.cx) * t,
        cy: a.cy + (b.cy - a.cy) * t,
        zoom: a.zoom + (b.zoom - a.zoom) * t,
      };
    }
  }
  return { cx: last.cx, cy: last.cy, zoom: last.zoom };
}

/**
 * Finds the active keyframe index (in chronological order) at timeSec:
 * - Single keyframe -> always returns 0 regardless of playhead.
 * - Multiple keyframes -> returns nearest index within toleranceSec, or -1 if between keyframes.
 */
export function findActiveKeyframeIndex(
  keyframes: readonly ManualCropKeyframe[],
  timeSec: number,
  toleranceSec = KEYFRAME_SNAP_TOLERANCE_SEC,
): number {
  if (keyframes.length === 0) return -1;
  if (keyframes.length === 1) return 0;

  const sorted = [...keyframes].sort((a, b) => a.time_sec - b.time_sec);
  let bestIdx = -1;
  let bestDist = Number.POSITIVE_INFINITY;
  for (let i = 0; i < sorted.length; i += 1) {
    const dist = Math.abs(sorted[i].time_sec - timeSec);
    if (dist < bestDist) {
      bestDist = dist;
      bestIdx = i;
    }
  }
  return bestDist <= toleranceSec ? bestIdx : -1;
}

/**
 * Playhead-aware keyframe mutation following the 3-case rule for both drag and zoom edits:
 * 1. 1 keyframe -> edit it wherever playhead is
 * 2. playhead on a keyframe (within ~1 frame / 0.05s) -> edit that keyframe
 * 3. playhead between keyframes -> insert a new keyframe at playhead seeded from visible state
 */
export function upsertManualKeyframeAtPlayhead(
  segment: ShotDecision,
  timeSec: number,
  fps: number,
  patch: ManualKeyframeEditPatch,
  options?: {
    fallback?: Partial<InterpolatedKeyframe>;
    toleranceSec?: number;
  },
): ManualCropKeyframe[] {
  const safeFps = Number.isFinite(fps) && fps > 0 ? fps : 30;
  const clampedTime = Math.min(segment.end_time, Math.max(segment.start_time, timeSec));
  const frameIdx = Math.max(
    segment.start_frame,
    Math.min(segment.end_frame - 1, Math.round(clampedTime * safeFps)),
  );
  const tolerance = options?.toleranceSec ?? Math.max(KEYFRAME_SNAP_TOLERANCE_SEC, 1 / safeFps);

  const sorted = [...segment.manual_keyframes].sort((a, b) => a.time_sec - b.time_sec);
  if (sorted.length === 0) {
    const base = interpolateManualKeyframe(segment, clampedTime, options?.fallback);
    return [
      {
        frame_idx: segment.start_frame,
        time_sec: Number(segment.start_time.toFixed(3)),
        cx: patch.cx ?? base.cx,
        cy: patch.cy ?? base.cy,
        zoom: patch.zoom ?? base.zoom,
      },
    ];
  }

  const activeIdx = findActiveKeyframeIndex(sorted, clampedTime, tolerance);
  if (activeIdx >= 0) {
    return sorted.map((kf, idx) =>
      idx === activeIdx
        ? {
            ...kf,
            cx: patch.cx ?? kf.cx,
            cy: patch.cy ?? kf.cy,
            zoom: patch.zoom ?? kf.zoom,
          }
        : kf,
    );
  }

  const visible = interpolateManualKeyframe(segment, clampedTime, options?.fallback);
  const inserted: ManualCropKeyframe = {
    frame_idx: frameIdx,
    time_sec: Number(clampedTime.toFixed(3)),
    cx: patch.cx ?? visible.cx,
    cy: patch.cy ?? visible.cy,
    zoom: patch.zoom ?? visible.zoom,
  };
  return [...sorted, inserted].sort((a, b) =>
    a.time_sec !== b.time_sec ? a.time_sec - b.time_sec : a.frame_idx - b.frame_idx,
  );
}

/** Resolves effective PreviewPathPoint for a segment at timeSec (synthesizes MANUAL_CROP / fallback when unsaved). */
export function resolveSegmentPreviewPoint(
  segment: ShotDecision,
  timeSec: number,
  targetAspect: TargetAspect,
  videoAspectRatio: number,
  activeRect: NormalizedBox = FULL_FRAME,
): PreviewPathPoint {
  const center = activeRectCenter(activeRect);

  if (segment.framing_mode === "MANUAL_CROP" && segment.manual_keyframes.length > 0) {
    const interpolated = interpolateManualKeyframe(segment, timeSec, {
      cx: center.cx,
      cy: center.cy,
      zoom: 1.0,
    });
    const clamped = clampManualCrop(
      interpolated.cx,
      interpolated.cy,
      interpolated.zoom,
      targetAspect,
      videoAspectRatio,
      activeRect,
    );
    return {
      frame_idx: segment.start_frame,
      time_sec: timeSec,
      cx: clamped.cx,
      cy: clamped.cy,
      w_norm: clamped.wNorm,
      h_norm: clamped.hNorm,
    };
  }

  const sampled = samplePreviewPath(segment.preview_path, timeSec);
  if (sampled) return sampled;

  const fallback = clampManualCrop(
    center.cx,
    center.cy,
    1.0,
    targetAspect,
    videoAspectRatio,
    activeRect,
  );
  return {
    frame_idx: segment.start_frame,
    time_sec: timeSec,
    cx: fallback.cx,
    cy: fallback.cy,
    w_norm: fallback.wNorm,
    h_norm: fallback.hNorm,
  };
}

export function pointToNormalizedBox(pt: PreviewPathPoint): NormalizedBox {
  const halfW = pt.w_norm / 2;
  const halfH = pt.h_norm / 2;
  const xMin = Math.max(0, Math.min(1 - pt.w_norm, pt.cx - halfW));
  const yMin = Math.max(0, Math.min(1 - pt.h_norm, pt.cy - halfH));
  return {
    x_min: xMin,
    y_min: yMin,
    x_max: Math.min(1, xMin + pt.w_norm),
    y_max: Math.min(1, yMin + pt.h_norm),
  };
}

export interface SourceOverlayOptions {
  segment: ShotDecision | null;
  timeSec: number;
  targetAspect: TargetAspect;
  tracks: readonly Track[];
  showTracks: boolean;
  isDraggingManual?: boolean;
  activeRect?: NormalizedBox;
}

/** Pure Canvas 2D renderer for the 16:9 Source monitor overlay (Lunear tokens). */
export function drawSourceOverlay(
  ctx: CanvasRenderingContext2D,
  canvasW: number,
  canvasH: number,
  videoW: number,
  videoH: number,
  opts: SourceOverlayOptions,
): void {
  ctx.clearRect(0, 0, canvasW, canvasH);
  const rect = computeContainedVideoRect(canvasW, canvasH, videoW, videoH);
  if (rect.drawW <= 0 || rect.drawH <= 0) return;

  const { segment, timeSec, targetAspect, tracks, showTracks, isDraggingManual = false } = opts;
  const activeRect = opts.activeRect ?? FULL_FRAME;
  const videoAr = videoW / videoH;

  if (segment) {
    const pt = resolveSegmentPreviewPoint(segment, timeSec, targetAspect, videoAr, activeRect);

    // 1. Outside-crop dimmed mask & active framing rectangles
    if (segment.framing_mode === "FIT_WIDTH_BLUR_PAD") {
      const boxPx = normalizedBoxToCanvas(activeRect, rect);
      ctx.save();
      ctx.strokeStyle = "#5e6ad2";
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(boxPx.x, boxPx.y, boxPx.w, boxPx.h);
      ctx.restore();
    } else if (segment.framing_mode === "SPLIT_SCREEN_2UP" && pt.top_roi && pt.bottom_roi) {
      const topPx = normalizedBoxToCanvas(pt.top_roi, rect);
      const botPx = normalizedBoxToCanvas(pt.bottom_roi, rect);
      ctx.save();
      ctx.fillStyle = "rgba(8, 9, 10, 0.68)";
      ctx.beginPath();
      ctx.rect(rect.offsetX, rect.offsetY, rect.drawW, rect.drawH);
      ctx.rect(topPx.x, topPx.y, topPx.w, topPx.h);
      ctx.rect(botPx.x, botPx.y, botPx.w, botPx.h);
      ctx.fill("evenodd");

      ctx.lineWidth = 2;
      ctx.strokeStyle = "#83dcdc";
      ctx.strokeRect(topPx.x, topPx.y, topPx.w, topPx.h);
      ctx.strokeStyle = "#f79ce0";
      ctx.strokeRect(botPx.x, botPx.y, botPx.w, botPx.h);
      ctx.restore();
    } else {
      const cropBox = pointToNormalizedBox(pt);
      const cropPx = normalizedBoxToCanvas(cropBox, rect);

      ctx.save();
      ctx.fillStyle = "rgba(8, 9, 10, 0.68)";
      ctx.beginPath();
      ctx.rect(rect.offsetX, rect.offsetY, rect.drawW, rect.drawH);
      ctx.rect(cropPx.x, cropPx.y, cropPx.w, cropPx.h);
      ctx.fill("evenodd");

      ctx.strokeStyle = isDraggingManual ? "#f7f8f8" : "#5e6ad2";
      ctx.lineWidth = 2;
      ctx.strokeRect(cropPx.x, cropPx.y, cropPx.w, cropPx.h);

      if (segment.framing_mode === "MANUAL_CROP") {
        const handleSize = 8;
        ctx.fillStyle = "#f7f8f8";
        const corners = [
          [cropPx.x, cropPx.y],
          [cropPx.x + cropPx.w, cropPx.y],
          [cropPx.x, cropPx.y + cropPx.h],
          [cropPx.x + cropPx.w, cropPx.y + cropPx.h],
        ];
        for (const [cx, cy] of corners) {
          ctx.fillRect(cx - handleSize / 2, cy - handleSize / 2, handleSize, handleSize);
        }
      }
      ctx.restore();
    }

    // 2. Protected text safe-zone boxes (#f0bf00 dashed)
    if (segment.protected_text_boxes.length > 0) {
      ctx.save();
      ctx.strokeStyle = "#f0bf00";
      ctx.fillStyle = "rgba(240, 191, 0, 0.1)";
      ctx.lineWidth = 1.5;
      ctx.setLineDash([4, 3]);
      for (const tBox of segment.protected_text_boxes) {
        const px = normalizedBoxToCanvas(tBox, rect);
        ctx.fillRect(px.x, px.y, px.w, px.h);
        ctx.strokeRect(px.x, px.y, px.w, px.h);
      }
      ctx.restore();
    }
  }

  // 3. Subject tracks overlay (#83dcdc primary, #f79ce0 secondary, #f0bf00 SPK badge)
  if (showTracks && segment) {
    const shotTracks = tracks.filter((t) => t.shot_id === segment.shot_id);
    for (const track of shotTracks) {
      const frame = findTrackFrameAtTime(track.frames, timeSec);
      if (!frame) continue;

      const isPrimary = segment.primary_track_id === track.track_id;
      const isSecondary = segment.secondary_track_id === track.track_id;
      const stroke = isPrimary ? "#83dcdc" : isSecondary ? "#f79ce0" : "rgba(208, 214, 224, 0.55)";

      const px = normalizedBoxToCanvas(frame.bbox, rect);
      ctx.save();
      ctx.strokeStyle = stroke;
      ctx.lineWidth = isPrimary || isSecondary ? 2 : 1;
      ctx.strokeRect(px.x, px.y, px.w, px.h);

      const labelText = `#${track.track_id} ${formatTrackLabel(track.label)}`;
      ctx.font = '500 11px "Geist Mono", ui-monospace, monospace';
      const textWidth = ctx.measureText(labelText).width;
      const badgeW = textWidth + 10;
      const badgeH = 18;
      const badgeY = Math.max(rect.offsetY + 2, px.y - badgeH - 2);

      ctx.fillStyle = isPrimary ? "#83dcdc" : isSecondary ? "#f79ce0" : "#161718";
      ctx.fillRect(px.x, badgeY, badgeW, badgeH);
      ctx.fillStyle = isPrimary || isSecondary ? "#08090a" : "#f7f8f8";
      ctx.fillText(labelText, px.x + 5, badgeY + 13);

      if (isTrackFrameSpeaking(frame)) {
        const speakingText = "Speaking";
        const spkW = ctx.measureText(speakingText).width + 10;
        ctx.fillStyle = "#f0bf00";
        ctx.fillRect(px.x + badgeW + 3, badgeY, spkW, badgeH);
        ctx.fillStyle = "#08090a";
        ctx.fillText(speakingText, px.x + badgeW + 8, badgeY + 13);
      }
      ctx.restore();
    }
  }
}

export interface PortraitPreviewOptions {
  segment: ShotDecision | null;
  timeSec: number;
  targetAspect: TargetAspect;
  showSafeZones: boolean;
  activeRect?: NormalizedBox;
}

function drawCroppedVideoRegion(
  ctx: CanvasRenderingContext2D,
  video: HTMLVideoElement,
  box: NormalizedBox,
  dx: number,
  dy: number,
  dw: number,
  dh: number,
): void {
  const vw = video.videoWidth;
  const vh = video.videoHeight;
  if (vw <= 0 || vh <= 0) return;

  const sx = Math.max(0, box.x_min * vw);
  const sy = Math.max(0, box.y_min * vh);
  const sw = Math.max(1, Math.min(vw - sx, (box.x_max - box.x_min) * vw));
  const sh = Math.max(1, Math.min(vh - sy, (box.y_max - box.y_min) * vh));

  ctx.drawImage(video, sx, sy, sw, sh, dx, dy, dw, dh);
}

/** Pure Canvas 2D renderer for the live 9:16 Preview canvas across all 6 FramingModes. */
export function drawPortraitPreview(
  ctx: CanvasRenderingContext2D,
  canvasW: number,
  canvasH: number,
  video: HTMLVideoElement,
  opts: PortraitPreviewOptions,
): void {
  ctx.save();
  ctx.fillStyle = "#08090a";
  ctx.fillRect(0, 0, canvasW, canvasH);

  const vw = video.videoWidth;
  const vh = video.videoHeight;
  if (vw <= 0 || vh <= 0 || video.readyState < 2) {
    ctx.restore();
    return;
  }

  const { segment, timeSec, targetAspect, showSafeZones } = opts;
  const activeRect = opts.activeRect ?? FULL_FRAME;
  const videoAr = vw / vh;
  const mode: FramingMode = segment?.framing_mode ?? "STATIC_CENTER";

  if (mode === "FIT_WIDTH_BLUR_PAD") {
    const blurIntensity = segment?.blur_intensity ?? 0.7;
    if (blurIntensity > 0.01) {
      ctx.save();
      const blurPx = Math.round(blurIntensity * 20);
      ctx.filter = `blur(${blurPx}px) brightness(0.45)`;
      // Cover-fill background
      const scale = Math.max(canvasW / vw, canvasH / vh);
      const bgW = vw * scale;
      const bgH = vh * scale;
      ctx.drawImage(video, (canvasW - bgW) / 2, (canvasH - bgH) / 2, bgW, bgH);
      ctx.restore();
    }

    const activeW = (activeRect.x_max - activeRect.x_min) * vw;
    const activeH = (activeRect.y_max - activeRect.y_min) * vh;
    const fgH = (canvasW * activeH) / Math.max(1, activeW);
    const fgY = (canvasH - fgH) / 2;
    drawCroppedVideoRegion(ctx, video, activeRect, 0, fgY, canvasW, fgH);
  } else if (mode === "SPLIT_SCREEN_2UP" && segment) {
    const pt = resolveSegmentPreviewPoint(segment, timeSec, targetAspect, videoAr, activeRect);
    const dividerH = Math.max(2, Math.round((4 / 1920) * canvasH));
    const paneH = Math.floor((canvasH - dividerH) / 2);

    const topBox = pt.top_roi ?? { x_min: 0.0, y_min: 0.0, x_max: 0.5, y_max: 1.0 };
    const botBox = pt.bottom_roi ?? { x_min: 0.5, y_min: 0.0, x_max: 1.0, y_max: 1.0 };

    drawCroppedVideoRegion(ctx, video, topBox, 0, 0, canvasW, paneH);
    ctx.fillStyle = "#141414";
    ctx.fillRect(0, paneH, canvasW, dividerH);
    drawCroppedVideoRegion(
      ctx,
      video,
      botBox,
      0,
      paneH + dividerH,
      canvasW,
      canvasH - paneH - dividerH,
    );
  } else if (segment) {
    const pt = resolveSegmentPreviewPoint(segment, timeSec, targetAspect, videoAr, activeRect);
    const cropBox = pointToNormalizedBox(pt);
    drawCroppedVideoRegion(ctx, video, cropBox, 0, 0, canvasW, canvasH);
  } else {
    const center = activeRectCenter(activeRect);
    const fallback = clampManualCrop(center.cx, center.cy, 1, targetAspect, videoAr, activeRect);
    const box = pointToNormalizedBox({
      frame_idx: 0,
      time_sec: timeSec,
      cx: fallback.cx,
      cy: fallback.cy,
      w_norm: fallback.wNorm,
      h_norm: fallback.hNorm,
    });
    drawCroppedVideoRegion(ctx, video, box, 0, 0, canvasW, canvasH);
  }

  // Optional Social Safe Zones overlay (TikTok / Reels / Shorts)
  if (showSafeZones) {
    const topH = Math.round(canvasH * 0.14);
    const botH = Math.round(canvasH * 0.2);
    const rightW = Math.round(canvasW * 0.15);

    ctx.fillStyle = "rgba(240, 191, 0, 0.12)";
    ctx.fillRect(0, 0, canvasW, topH);
    ctx.fillRect(0, canvasH - botH, canvasW, botH);
    ctx.fillRect(canvasW - rightW, topH, rightW, canvasH - topH - botH);

    ctx.strokeStyle = "rgba(240, 191, 0, 0.45)";
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(0, topH);
    ctx.lineTo(canvasW, topH);
    ctx.moveTo(0, canvasH - botH);
    ctx.lineTo(canvasW, canvasH - botH);
    ctx.moveTo(canvasW - rightW, topH);
    ctx.lineTo(canvasW - rightW, canvasH - botH);
    ctx.stroke();
  }

  ctx.restore();
}

/** Frame-accurate render hook using requestVideoFrameCallback with rAF fallback. */
export function useVideoFrameLoop(
  videoRef: React.RefObject<HTMLVideoElement | null>,
  onFrame: (mediaTimeSec: number) => void,
  enabled: boolean,
): void {
  useEffect(() => {
    const video = videoRef.current;
    if (!video || !enabled) return;

    let cancelled = false;
    let handleId = 0;

    if (typeof video.requestVideoFrameCallback === "function") {
      const tick = (_now: DOMHighResTimeStamp, meta: { mediaTime: number }) => {
        if (cancelled) return;
        onFrame(meta.mediaTime);
        handleId = video.requestVideoFrameCallback(tick);
      };
      handleId = video.requestVideoFrameCallback(tick);

      const onSeeked = () => onFrame(video.currentTime);
      video.addEventListener("seeked", onSeeked);
      return () => {
        cancelled = true;
        video.cancelVideoFrameCallback(handleId);
        video.removeEventListener("seeked", onSeeked);
      };
    }

    const rafTick = () => {
      if (cancelled) return;
      onFrame(video.currentTime);
      handleId = requestAnimationFrame(rafTick);
    };
    handleId = requestAnimationFrame(rafTick);
    return () => {
      cancelled = true;
      cancelAnimationFrame(handleId);
    };
  }, [videoRef, onFrame, enabled]);
}
