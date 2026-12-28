import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Film,
  Play,
  Plus,
  Redo2,
  RotateCcw,
  Save,
  SlidersHorizontal,
  Trash2,
  Undo2,
} from "lucide-react";
import { type CSSProperties, useCallback, useEffect, useRef, useState } from "react";
import { solveEdlShot } from "@/api/client";
import {
  type FramingMode,
  type FramingPlan,
  type MediaProfile,
  type PreviewPathPoint,
  type ShotDecision,
  type Track,
  toEdlShotPatch,
} from "@/api/schemas";
import {
  FRAMING_MODE_OPTIONS,
  formatReviewReason,
  formatShotTitle,
  formatTrackLabel,
  formatVersionLabel,
  getFramingModeLabel,
  SMOOTHING_PRESET_OPTIONS,
} from "@/lib/labels";
import { cn } from "@/lib/utils";
import {
  drawPortraitPreview,
  findActiveKeyframeIndex,
  findTrackFrameAtTime,
  formatTimecode,
  interpolateManualKeyframe,
  isTrackFrameSpeaking,
  isTrackSpeaking,
  KEYFRAME_SNAP_TOLERANCE_SEC,
  type ManualKeyframeEditPatch,
} from "@/lib/videoSync";
import type { ReviewMode, ReviewProgress, SegmentUpdateOptions } from "@/store/useStudioStore";

const SPLIT_SEPARATION_THRESHOLD = 0.25;

export interface ReviewAlternative {
  id: string;
  keyNumber: 1 | 2 | 3;
  label: string;
  mode: FramingMode;
  primaryTrackId: number | null;
  secondaryTrackId: number | null;
  previewPath?: PreviewPathPoint[];
}

function trackMeanCenterX(track: Track): number | null {
  if (track.frames.length === 0) return null;
  let sum = 0;
  for (const frame of track.frames) {
    sum += (frame.bbox.x_min + frame.bbox.x_max) / 2;
  }
  return sum / track.frames.length;
}

function findWellSeparatedPair(tracks: readonly Track[]): [Track, Track] | null {
  if (tracks.length < 2) return null;
  let bestPair: [Track, Track] | null = null;
  let bestDist = SPLIT_SEPARATION_THRESHOLD;
  for (let i = 0; i < tracks.length; i += 1) {
    const cxA = trackMeanCenterX(tracks[i]);
    if (cxA === null) continue;
    for (let j = i + 1; j < tracks.length; j += 1) {
      const cxB = trackMeanCenterX(tracks[j]);
      if (cxB === null) continue;
      const dist = Math.abs(cxA - cxB);
      if (dist >= bestDist) {
        bestDist = dist;
        bestPair = [tracks[i], tracks[j]];
      }
    }
  }
  return bestPair;
}

function isTrackActiveSpeakerAtTime(track: Track, timeSec: number): boolean {
  const frame = findTrackFrameAtTime(track.frames, timeSec);
  if (frame) return isTrackFrameSpeaking(frame);
  return isTrackSpeaking(track);
}

/**
 * Builds 2 to 3 review queue alternative crops for a shot following the UX spec:
 * 1. Current crop (always)
 * 2. Show full width (when baseline mode is not blur pad)
 * 3. Follow the other person (when shot has a second track)
 * 4. Split in two (when shot has two tracks far apart)
 * 5. Center (when fewer than two other alternatives exist)
 */
export function buildReviewAlternatives(
  baseline: ShotDecision,
  shotTracks: readonly Track[],
): ReviewAlternative[] {
  const others: Array<Omit<ReviewAlternative, "keyNumber">> = [];

  if (baseline.framing_mode !== "FIT_WIDTH_BLUR_PAD") {
    others.push({
      id: "full-width",
      label: "Show full width",
      mode: "FIT_WIDTH_BLUR_PAD",
      primaryTrackId: null,
      secondaryTrackId: null,
    });
  }

  const otherTrack =
    baseline.primary_track_id !== null
      ? shotTracks.find((t) => t.track_id !== baseline.primary_track_id)
      : shotTracks.length >= 2
        ? shotTracks[1]
        : (shotTracks[0] ?? null);

  if (
    otherTrack &&
    !(
      baseline.framing_mode === "TRACK_SUBJECT" && baseline.primary_track_id === otherTrack.track_id
    )
  ) {
    const isSecondPerson = baseline.primary_track_id !== null || shotTracks.length >= 2;
    others.push({
      id: `track-${otherTrack.track_id}`,
      label: isSecondPerson
        ? "Follow the other person"
        : `Follow ${formatTrackLabel(otherTrack.label)}`,
      mode: "TRACK_SUBJECT",
      primaryTrackId: otherTrack.track_id,
      secondaryTrackId: null,
    });
  }

  const splitPair = findWellSeparatedPair(shotTracks);
  if (splitPair && baseline.framing_mode !== "SPLIT_SCREEN_2UP") {
    others.push({
      id: `split-${splitPair[0].track_id}-${splitPair[1].track_id}`,
      label: "Split in two",
      mode: "SPLIT_SCREEN_2UP",
      primaryTrackId: splitPair[0].track_id,
      secondaryTrackId: splitPair[1].track_id,
    });
  }

  if (others.length < 2 && baseline.framing_mode !== "STATIC_CENTER") {
    others.push({
      id: "center",
      label: "Center",
      mode: "STATIC_CENTER",
      primaryTrackId: null,
      secondaryTrackId: null,
    });
  }

  const combined: Array<Omit<ReviewAlternative, "keyNumber">> = [
    {
      id: "current",
      label: "Current crop",
      mode: baseline.framing_mode,
      primaryTrackId: baseline.primary_track_id,
      secondaryTrackId: baseline.secondary_track_id,
      previewPath: baseline.preview_path.length > 0 ? baseline.preview_path : undefined,
    },
    ...others.slice(0, 2),
  ];

  return combined.map((item, idx) => ({
    ...item,
    keyNumber: (idx + 1) as 1 | 2 | 3,
  }));
}

export function isAlternativeSelected(segment: ShotDecision, alt: ReviewAlternative): boolean {
  if (segment.framing_mode !== alt.mode) return false;
  if (alt.mode === "FIT_WIDTH_BLUR_PAD" || alt.mode === "STATIC_CENTER") return true;
  if (alt.mode === "MANUAL_CROP") return true;
  if (alt.mode === "TRACK_SUBJECT") {
    return segment.primary_track_id === alt.primaryTrackId;
  }
  return (
    segment.primary_track_id === alt.primaryTrackId &&
    segment.secondary_track_id === alt.secondaryTrackId
  );
}

function buildAlternativeCacheKey(
  jobId: string,
  segment: ShotDecision,
  alt: ReviewAlternative,
  targetAspect: string,
): string {
  return [
    jobId,
    segment.segment_id,
    alt.mode,
    alt.primaryTrackId ?? "",
    alt.secondaryTrackId ?? "",
    segment.smoothing_preset,
    targetAspect,
  ].join("|");
}

function alternativeNeedsServerSolve(alt: ReviewAlternative): boolean {
  if (
    alt.mode === "FIT_WIDTH_BLUR_PAD" ||
    alt.mode === "STATIC_CENTER" ||
    alt.mode === "MANUAL_CROP"
  ) {
    return false;
  }
  if (alt.mode === "SPLIT_SCREEN_2UP") {
    return (
      alt.primaryTrackId !== null &&
      alt.secondaryTrackId !== null &&
      alt.primaryTrackId !== alt.secondaryTrackId
    );
  }
  if (alt.mode === "TRACK_SUBJECT") {
    return alt.primaryTrackId !== null;
  }
  return alt.primaryTrackId !== null || alt.secondaryTrackId !== null;
}

export interface ShotInspectorProps {
  jobId: string;
  segment: ShotDecision | null;
  segmentIndex: number;
  plan: FramingPlan | null;
  tracks: readonly Track[];
  mediaProfile: MediaProfile | null;
  videoRef: React.RefObject<HTMLVideoElement | null>;
  currentTime: number;
  fps: number;
  dirty: boolean;
  canUndo: boolean;
  canRedo: boolean;
  isSaving: boolean;
  isRendering: boolean;
  isCompletedJob: boolean;
  conflictBanner: string | null;
  reviewMode: ReviewMode;
  reviewProgress: ReviewProgress;
  alternatives: readonly ReviewAlternative[];
  adjustOpen: boolean;
  onToggleAdjust: () => void;
  onApproveAndNext: () => void;
  onReturnToQueue: () => void;
  onSelectAlternative: (alt: ReviewAlternative, cachedPath?: PreviewPathPoint[]) => void;
  onWatchFromStart: () => void;
  onUpdateSegment: (
    segmentId: string,
    patch: Partial<ShotDecision>,
    options?: SegmentUpdateOptions,
  ) => void;
  onUpdateSegmentGesture: (segmentId: string, patch: Partial<ShotDecision>) => void;
  onBeginGesture: () => void;
  onEndGesture: () => void;
  onEditKeyframeAtPlayhead: (
    segmentId: string,
    timeSec: number,
    fps: number,
    patch: ManualKeyframeEditPatch,
    options?: SegmentUpdateOptions,
  ) => void;
  onAddKeyframeAtPlayhead: (segmentId: string, timeSec: number, fps: number) => void;
  onSeek: (timeSec: number) => void;
  onResetSegment: (segmentId: string) => void;
  onUndo: () => void;
  onRedo: () => void;
  onSave: () => Promise<void>;
  onRender: () => Promise<void>;
  onReloadLatest: () => Promise<void>;
}

export function ShotInspector({
  jobId,
  segment,
  segmentIndex,
  plan,
  tracks,
  mediaProfile,
  videoRef,
  currentTime,
  fps,
  dirty,
  canUndo,
  canRedo,
  isSaving,
  isRendering,
  isCompletedJob,
  conflictBanner,
  reviewMode,
  reviewProgress,
  alternatives,
  adjustOpen,
  onToggleAdjust,
  onApproveAndNext,
  onReturnToQueue,
  onSelectAlternative,
  onWatchFromStart,
  onUpdateSegment,
  onUpdateSegmentGesture,
  onBeginGesture,
  onEndGesture,
  onEditKeyframeAtPlayhead,
  onAddKeyframeAtPlayhead,
  onSeek,
  onResetSegment,
  onUndo,
  onRedo,
  onSave,
  onRender,
  onReloadLatest,
}: ShotInspectorProps) {
  const shotTracks = segment ? tracks.filter((t) => t.shot_id === segment.shot_id) : [];
  const pointerSliderRef = useRef<"blur" | "zoom" | null>(null);
  const altPathCacheRef = useRef<Map<string, PreviewPathPoint[]>>(new Map());
  const miniCanvasRefs = useRef<Record<string, HTMLCanvasElement | null>>({});
  const [altCacheTick, setAltCacheTick] = useState(0);

  const hasFlaggedShots = reviewProgress.total > 0;
  const allFlaggedReviewed = hasFlaggedShots && reviewProgress.remaining === 0;
  const isQueuePaused = hasFlaggedShots && reviewProgress.remaining > 0 && reviewMode === "browse";
  const isActiveQueueCard =
    hasFlaggedShots && reviewProgress.remaining > 0 && reviewMode === "queue" && segment !== null;
  const showFullControls = !isActiveQueueCard || adjustOpen;

  const segmentRef = useRef(segment);
  segmentRef.current = segment;
  const activeSegmentId = segment?.segment_id ?? null;
  const activeSmoothing = segment?.smoothing_preset ?? null;
  const targetAspect = plan?.target_aspect ?? null;

  // Solve preview paths for queue alternative cards (cached + abortable)
  useEffect(() => {
    const seg = segmentRef.current;
    if (!isActiveQueueCard || !seg || !activeSegmentId || !activeSmoothing || !targetAspect) return;

    const controller = new AbortController();

    for (const alt of alternatives) {
      const candidate: ShotDecision = {
        ...seg,
        smoothing_preset: activeSmoothing,
        framing_mode: alt.mode,
        primary_track_id: alt.primaryTrackId,
        secondary_track_id: alt.secondaryTrackId,
        preview_path: [],
      };
      const cacheKey = buildAlternativeCacheKey(jobId, candidate, alt, targetAspect);
      if (alt.previewPath && alt.previewPath.length > 0 && !altPathCacheRef.current.has(cacheKey)) {
        altPathCacheRef.current.set(cacheKey, alt.previewPath);
      }
      if (!alternativeNeedsServerSolve(alt) || altPathCacheRef.current.has(cacheKey)) {
        continue;
      }

      void solveEdlShot(
        jobId,
        {
          target_aspect: targetAspect,
          segment: toEdlShotPatch(candidate),
        },
        controller.signal,
      )
        .then((res) => {
          if (controller.signal.aborted) return;
          altPathCacheRef.current.set(cacheKey, res.preview_path);
          setAltCacheTick((n) => n + 1);
        })
        .catch(() => {
          // Ignore aborted or failed mini-preview solves; fallback renders gracefully.
        });
    }

    return () => controller.abort();
  }, [activeSegmentId, activeSmoothing, alternatives, isActiveQueueCard, jobId, targetAspect]);

  // Paint mini 9:16 alternative canvases immediately + at ~5 Hz during playback
  const paintMiniPreviews = useCallback(() => {
    const video = videoRef.current;
    if (!video || !segment || !plan || !isActiveQueueCard) return;

    const rawT = video.currentTime;
    const t =
      Number.isFinite(rawT) && rawT >= segment.start_time && rawT <= segment.end_time
        ? rawT
        : segment.start_time;

    for (const alt of alternatives) {
      const canvas = miniCanvasRefs.current[alt.id];
      if (!canvas) continue;
      const dpr = window.devicePixelRatio || 1;
      const cssW = canvas.clientWidth || 72;
      const cssH = canvas.clientHeight || 128;
      if (cssW <= 0 || cssH <= 0) continue;

      const targetW = Math.round(cssW * dpr);
      const targetH = Math.round(cssH * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }

      const ctx = canvas.getContext("2d");
      if (!ctx) continue;

      const cacheKey = buildAlternativeCacheKey(jobId, segment, alt, plan.target_aspect);
      const cachedPath =
        altPathCacheRef.current.get(cacheKey) ??
        alt.previewPath ??
        (isAlternativeSelected(segment, alt) ? segment.preview_path : []);

      const candidateSeg: ShotDecision = {
        ...segment,
        framing_mode: alt.mode,
        primary_track_id: alt.primaryTrackId,
        secondary_track_id: alt.secondaryTrackId,
        preview_path: cachedPath,
      };

      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      drawPortraitPreview(ctx, cssW, cssH, video, {
        segment: candidateSeg,
        timeSec: t,
        targetAspect: plan.target_aspect,
        showSafeZones: false,
        activeRect: mediaProfile?.global_active_rect,
      });
      ctx.restore();
    }
  }, [alternatives, isActiveQueueCard, jobId, mediaProfile, plan, segment, videoRef]);

  useEffect(() => {
    if (!isActiveQueueCard) return;
    // Reference altCacheTick & currentTime so mini canvases refresh on solve arrival & scrub.
    void altCacheTick;
    void currentTime;
    paintMiniPreviews();

    const video = videoRef.current;
    const onVideoFrameReady = () => paintMiniPreviews();
    if (video) {
      video.addEventListener("loadeddata", onVideoFrameReady);
      video.addEventListener("seeked", onVideoFrameReady);
    }
    const timer = window.setInterval(() => {
      if (videoRef.current && !videoRef.current.paused) {
        paintMiniPreviews();
      }
    }, 200);

    return () => {
      window.clearInterval(timer);
      if (video) {
        video.removeEventListener("loadeddata", onVideoFrameReady);
        video.removeEventListener("seeked", onVideoFrameReady);
      }
    };
  }, [altCacheTick, currentTime, isActiveQueueCard, paintMiniPreviews, videoRef]);

  const handleModeChange = (mode: FramingMode) => {
    if (!segment) return;

    if (mode === "TRACK_SUBJECT") {
      const firstId = segment.primary_track_id ?? shotTracks[0]?.track_id ?? null;
      onUpdateSegment(segment.segment_id, {
        framing_mode: mode,
        primary_track_id: firstId,
        secondary_track_id: null,
      });
      return;
    }

    if (mode === "SPEAKER_CUT" || mode === "SPLIT_SCREEN_2UP") {
      const firstId = segment.primary_track_id ?? shotTracks[0]?.track_id ?? null;
      const secondId =
        segment.secondary_track_id && segment.secondary_track_id !== firstId
          ? segment.secondary_track_id
          : (shotTracks.find((t) => t.track_id !== firstId)?.track_id ?? null);
      onUpdateSegment(segment.segment_id, {
        framing_mode: mode,
        primary_track_id: firstId,
        secondary_track_id: secondId,
      });
      return;
    }

    if (mode === "STATIC_CENTER" || mode === "FIT_WIDTH_BLUR_PAD") {
      onUpdateSegment(segment.segment_id, {
        framing_mode: mode,
        primary_track_id: null,
        secondary_track_id: null,
      });
      return;
    }

    onUpdateSegment(segment.segment_id, { framing_mode: mode });
  };

  const splitInvalid =
    segment?.framing_mode === "SPLIT_SCREEN_2UP" &&
    (segment.primary_track_id === null ||
      segment.secondary_track_id === null ||
      segment.primary_track_id === segment.secondary_track_id);

  const sortedKeyframes = segment
    ? [...segment.manual_keyframes].sort((a, b) => a.time_sec - b.time_sec)
    : [];
  const keyframeTolerance = Math.max(KEYFRAME_SNAP_TOLERANCE_SEC, 1 / Math.max(1, fps));
  const activeKeyframeIdx = findActiveKeyframeIndex(
    sortedKeyframes,
    currentTime,
    keyframeTolerance,
  );
  const activeManualZoom = segment ? interpolateManualKeyframe(segment, currentTime).zoom : 1.0;

  const plainReasons = segment
    ? Array.from(new Set(segment.review_reasons.map(formatReviewReason)))
    : [];
  if (segment?.needs_review && plainReasons.length === 0) {
    plainReasons.push("Check this shot");
  }

  const endPointerSlider = () => {
    if (pointerSliderRef.current !== null) {
      pointerSliderRef.current = null;
      onEndGesture();
    }
  };

  return (
    <aside className="w-[308px] shrink-0 border-l border-border bg-surface flex flex-col min-h-0">
      {/* Header: Title + History + Reset (28px targets) */}
      <div className="flex items-center justify-between border-b border-border px-3 py-2 shrink-0">
        <span className="text-[13px] font-medium text-fg">
          {isActiveQueueCard ? "Review queue" : "Shot inspector"}
        </span>
        <div className="flex items-center gap-1">
          <button
            type="button"
            disabled={!canUndo}
            onClick={onUndo}
            aria-label="Undo"
            title="Undo (Cmd/Ctrl+Z)"
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg disabled:opacity-35 transition-colors"
          >
            <Undo2 className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          <button
            type="button"
            disabled={!canRedo}
            onClick={onRedo}
            aria-label="Redo"
            title="Redo (Cmd/Ctrl+Shift+Z)"
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg disabled:opacity-35 transition-colors"
          >
            <Redo2 className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
          {segment && (
            <button
              type="button"
              onClick={() => onResetSegment(segment.segment_id)}
              aria-label="Reset shot to AI default"
              title="Reset shot to AI default"
              className="inline-flex h-7 w-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg transition-colors"
            >
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* Save Conflict Banner */}
      {conflictBanner && (
        <div
          role="alert"
          className="border-b border-status-error/40 bg-status-error/10 p-3 space-y-2 shrink-0"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle
              className="h-4 w-4 text-status-error shrink-0 mt-0.5"
              aria-hidden="true"
            />
            <p className="text-xs leading-snug text-fg-secondary">{conflictBanner}</p>
          </div>
          <button
            type="button"
            onClick={() => void onReloadLatest()}
            className="w-full min-h-8 rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1.5 text-xs font-medium text-fg hover:bg-white/10 transition-colors"
          >
            Load the latest version
          </button>
        </div>
      )}

      {/* Scrollable Inspector Body */}
      <div className="flex-1 overflow-y-auto custom-scrollbar p-3 space-y-3.5">
        {/* State: No flagged shots */}
        {!hasFlaggedShots && (
          <div className="rounded-md border border-border bg-bg p-3 space-y-2.5">
            <p className="text-xs leading-relaxed text-fg-secondary">
              The AI flagged nothing. Watch once, or render.
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={onWatchFromStart}
                className="inline-flex flex-1 min-h-7 items-center justify-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1 text-xs font-medium text-fg hover:bg-white/10 transition-colors"
              >
                <Play className="h-3.5 w-3.5" aria-hidden="true" />
                Watch once
              </button>
            </div>
          </div>
        )}

        {/* State: All flagged shots reviewed */}
        {allFlaggedReviewed && (
          <div className="rounded-md border border-status-success/40 bg-status-success/10 p-3 space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-[13px] font-medium text-status-success">
                <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
                <span>All flagged shots reviewed</span>
              </div>
            </div>
            <p className="text-xs text-fg-secondary tabular-nums">
              {reviewProgress.reviewed} of {reviewProgress.total} reviewed
            </p>
          </div>
        )}

        {/* State: Queue paused (user opened an unflagged shot) */}
        {isQueuePaused && (
          <div className="rounded-md border border-status-warning/40 bg-status-warning/10 p-2.5 flex items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="text-xs font-medium text-fg">Queue paused</p>
              <p className="text-xs text-fg-muted tabular-nums">
                {reviewProgress.reviewed} of {reviewProgress.total} reviewed
              </p>
            </div>
            <button
              type="button"
              onClick={onReturnToQueue}
              className="shrink-0 min-h-7 rounded-md border border-status-warning/50 bg-surface-elevated px-2.5 py-1 text-xs font-medium text-fg hover:bg-white/10 transition-colors"
            >
              Back to queue
            </button>
          </div>
        )}

        {!segment ? (
          <p className="text-xs text-fg-muted">Select a shot on the timeline to edit framing.</p>
        ) : (
          <>
            {/* Shot Title + Progress / Approve Header */}
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="text-sm font-medium text-fg truncate">
                  {formatShotTitle(segment.shot_id, segmentIndex)}
                </p>
                <p className="font-mono text-[11px] tabular-nums text-fg-muted">
                  {formatTimecode(segment.start_time)}–{formatTimecode(segment.end_time)}
                </p>
              </div>
              {isActiveQueueCard ? (
                <span className="shrink-0 rounded-full border border-border-strong bg-surface-elevated px-2.5 py-1 text-xs font-medium tabular-nums text-fg-secondary">
                  {reviewProgress.reviewed} of {reviewProgress.total} reviewed
                </span>
              ) : (
                <button
                  type="button"
                  onClick={() =>
                    onUpdateSegment(segment.segment_id, { reviewed: !segment.reviewed })
                  }
                  aria-pressed={segment.reviewed}
                  className={cn(
                    "inline-flex min-h-7 items-center gap-1 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors",
                    segment.reviewed
                      ? "border-status-success/50 bg-status-success/15 text-status-success"
                      : "border-border-strong bg-surface-elevated text-fg-secondary hover:text-fg",
                  )}
                >
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  {segment.reviewed ? "Approved" : "Approve"}
                </button>
              )}
            </div>

            {/* Plain-word Review Reasons & AI Note */}
            {(plainReasons.length > 0 || segment.rationale) && (
              <div className="rounded-md border border-border bg-bg p-2.5 space-y-1.5">
                {plainReasons.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {plainReasons.map((reason) => (
                      <span
                        key={reason}
                        className="rounded-sm border border-status-warning/40 bg-status-warning/15 px-2 py-0.5 text-xs font-medium text-status-warning"
                      >
                        {reason}
                      </span>
                    ))}
                  </div>
                )}
                {segment.rationale && (
                  <p className="text-xs leading-relaxed text-fg-secondary">{segment.rationale}</p>
                )}
              </div>
            )}

            {/* Review Queue Panel: Alternative Crop Previews + Approve and next + Adjust */}
            {isActiveQueueCard && (
              <div className="space-y-3">
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between">
                    <p className="text-xs font-medium text-fg-muted">Choose a crop</p>
                    <span className="text-[11px] text-fg-muted">Keys 1–{alternatives.length}</span>
                  </div>
                  <div
                    className={cn(
                      "grid gap-2",
                      alternatives.length === 2 ? "grid-cols-2" : "grid-cols-3",
                    )}
                  >
                    {alternatives.map((alt) => {
                      const active = isAlternativeSelected(segment, alt);
                      const cacheKey = plan
                        ? buildAlternativeCacheKey(jobId, segment, alt, plan.target_aspect)
                        : "";
                      return (
                        <button
                          key={alt.id}
                          type="button"
                          aria-pressed={active}
                          onClick={() => {
                            const cached = cacheKey
                              ? (altPathCacheRef.current.get(cacheKey) ?? alt.previewPath)
                              : alt.previewPath;
                            onSelectAlternative(alt, cached);
                          }}
                          className={cn(
                            "group relative flex flex-col items-center rounded-md border p-1.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-accent",
                            active
                              ? "border-accent bg-accent/15"
                              : "border-border-strong bg-bg hover:border-fg-muted",
                          )}
                        >
                          <div className="relative w-full aspect-[9/16] overflow-hidden rounded-sm border border-border bg-bg">
                            <canvas
                              ref={(el) => {
                                miniCanvasRefs.current[alt.id] = el;
                              }}
                              aria-label={`Preview: ${alt.label}`}
                              className="h-full w-full block"
                            />
                            <span
                              className="absolute top-1 left-1 rounded bg-bg/85 px-1.5 py-0.5 font-mono text-[11px] font-medium text-fg"
                              aria-hidden="true"
                            >
                              {alt.keyNumber}
                            </span>
                            {active && (
                              <span
                                className="absolute top-1 right-1 inline-flex h-5 w-5 items-center justify-center rounded-full bg-accent text-accent-fg"
                                aria-hidden="true"
                              >
                                <Check className="h-3 w-3" aria-hidden="true" />
                              </span>
                            )}
                          </div>
                          <span className="mt-1.5 w-full text-center text-xs font-medium leading-tight text-fg">
                            {alt.label}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* Queue Primary + Secondary Actions */}
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={onApproveAndNext}
                    className="inline-flex flex-1 min-h-9 items-center justify-center gap-1.5 rounded-md bg-accent px-3 py-1.5 text-[13px] font-medium text-accent-fg hover:bg-accent-hover transition-colors"
                  >
                    <Check className="h-4 w-4" aria-hidden="true" />
                    Approve and next
                  </button>
                  <button
                    type="button"
                    onClick={onToggleAdjust}
                    aria-expanded={adjustOpen}
                    className={cn(
                      "inline-flex min-h-9 items-center justify-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-colors",
                      adjustOpen
                        ? "border-accent bg-accent/15 text-fg"
                        : "border-border-strong bg-surface-elevated text-fg-secondary hover:text-fg",
                    )}
                  >
                    <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                    Adjust
                  </button>
                </div>
              </div>
            )}

            {/* Full Editing Controls (shown outside active queue, or when Adjust is expanded) */}
            {showFullControls && (
              <div className={cn("space-y-4", isActiveQueueCard && "border-t border-border pt-3")}>
                {/* 6 Framing Modes */}
                <div className="space-y-1.5">
                  <p className="text-xs font-medium text-fg-muted">Framing</p>
                  <div className="grid grid-cols-2 gap-1.5">
                    {FRAMING_MODE_OPTIONS.map((m) => (
                      <button
                        key={m.value}
                        type="button"
                        onClick={() => handleModeChange(m.value)}
                        aria-pressed={segment.framing_mode === m.value}
                        className={cn(
                          "min-h-8 rounded-md border px-2.5 py-1.5 text-left text-xs font-medium transition-colors",
                          segment.framing_mode === m.value
                            ? "border-accent bg-accent/20 text-fg"
                            : "border-border-strong bg-surface-elevated text-fg-secondary hover:text-fg",
                        )}
                      >
                        {m.label}
                      </button>
                    ))}
                  </div>
                </div>

                {/* Mode-Specific Controls */}
                {segment.framing_mode === "TRACK_SUBJECT" && (
                  <div className="space-y-1.5">
                    <p className="text-xs font-medium text-fg-muted">
                      Subject ({shotTracks.length})
                    </p>
                    {shotTracks.length === 0 ? (
                      <p className="text-xs text-fg-muted">
                        No subjects found in this shot. Switch to Full width, Center, or Manual
                        crop.
                      </p>
                    ) : (
                      <div className="space-y-1.5">
                        {shotTracks.map((tr) => {
                          const active = segment.primary_track_id === tr.track_id;
                          const speaking = isTrackActiveSpeakerAtTime(tr, currentTime);
                          return (
                            <button
                              key={tr.track_id}
                              type="button"
                              onClick={() =>
                                onUpdateSegment(segment.segment_id, {
                                  primary_track_id: tr.track_id,
                                })
                              }
                              aria-pressed={active}
                              className={cn(
                                "flex w-full min-h-8 items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-xs transition-colors",
                                active
                                  ? "border-track-primary bg-track-primary/15 text-fg"
                                  : "border-border bg-bg text-fg-secondary hover:border-border-strong",
                              )}
                            >
                              <span className="truncate text-left">
                                <span className="font-mono text-track-primary mr-1.5">
                                  #{tr.track_id}
                                </span>
                                {formatTrackLabel(tr.label)}
                              </span>
                              {speaking && (
                                <span className="shrink-0 rounded-sm border border-status-warning/40 bg-status-warning/15 px-1.5 py-0.5 text-xs font-medium text-status-warning">
                                  Speaking
                                </span>
                              )}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                {(segment.framing_mode === "SPEAKER_CUT" ||
                  segment.framing_mode === "SPLIT_SCREEN_2UP") && (
                  <div className="space-y-2.5">
                    <label className="block space-y-1">
                      <span className="text-xs font-medium text-track-primary">
                        {segment.framing_mode === "SPLIT_SCREEN_2UP"
                          ? "Top subject"
                          : "Primary speaker"}
                      </span>
                      <select
                        value={segment.primary_track_id ?? ""}
                        onChange={(e) =>
                          onUpdateSegment(segment.segment_id, {
                            primary_track_id: e.target.value ? Number(e.target.value) : null,
                          })
                        }
                        className="w-full min-h-8 rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1.5 text-xs text-fg"
                      >
                        <option value="">Choose a subject...</option>
                        {shotTracks.map((tr) => {
                          const speaking = isTrackActiveSpeakerAtTime(tr, currentTime);
                          return (
                            <option key={tr.track_id} value={tr.track_id}>
                              #{tr.track_id} {formatTrackLabel(tr.label)}
                              {speaking ? " (Speaking)" : ""}
                            </option>
                          );
                        })}
                      </select>
                    </label>

                    <label className="block space-y-1">
                      <span className="text-xs font-medium text-track-secondary">
                        {segment.framing_mode === "SPLIT_SCREEN_2UP"
                          ? "Bottom subject"
                          : "Secondary speaker"}
                      </span>
                      <select
                        value={segment.secondary_track_id ?? ""}
                        onChange={(e) =>
                          onUpdateSegment(segment.segment_id, {
                            secondary_track_id: e.target.value ? Number(e.target.value) : null,
                          })
                        }
                        aria-invalid={splitInvalid}
                        className="w-full min-h-8 rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1.5 text-xs text-fg"
                      >
                        <option value="">Choose a subject...</option>
                        {shotTracks.map((tr) => {
                          const speaking = isTrackActiveSpeakerAtTime(tr, currentTime);
                          return (
                            <option key={tr.track_id} value={tr.track_id}>
                              #{tr.track_id} {formatTrackLabel(tr.label)}
                              {speaking ? " (Speaking)" : ""}
                            </option>
                          );
                        })}
                      </select>
                    </label>

                    {splitInvalid && (
                      <p role="alert" className="text-xs text-status-error">
                        Split screen needs two different subjects.
                      </p>
                    )}
                  </div>
                )}

                {segment.framing_mode === "FIT_WIDTH_BLUR_PAD" && (
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs">
                      <label htmlFor="blur-intensity-slider" className="text-fg-secondary">
                        Background blur
                      </label>
                      <span className="font-mono text-xs tabular-nums text-fg">
                        {Math.round(segment.blur_intensity * 100)}%
                      </span>
                    </div>
                    <input
                      id="blur-intensity-slider"
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      value={segment.blur_intensity}
                      style={
                        {
                          "--range-pct": `${Math.max(0, Math.min(100, segment.blur_intensity * 100))}%`,
                        } as CSSProperties
                      }
                      onPointerDown={() => {
                        pointerSliderRef.current = "blur";
                        onBeginGesture();
                      }}
                      onPointerUp={endPointerSlider}
                      onPointerCancel={endPointerSlider}
                      onBlur={endPointerSlider}
                      onChange={(e) => {
                        const val = Number.parseFloat(e.target.value);
                        if (pointerSliderRef.current === "blur") {
                          onUpdateSegmentGesture(segment.segment_id, { blur_intensity: val });
                        } else {
                          onUpdateSegment(
                            segment.segment_id,
                            { blur_intensity: val },
                            {
                              coalesceKey: `blur:${segment.segment_id}`,
                              coalesceWindowMs: 500,
                            },
                          );
                        }
                      }}
                      className="w-full"
                    />
                    <p className="text-xs text-fg-muted">
                      Set 0% for a dark background behind wide shots or slides.
                    </p>
                  </div>
                )}

                {segment.framing_mode === "STATIC_CENTER" && (
                  <p className="rounded-md border border-border bg-bg p-2.5 text-xs text-fg-muted">
                    Crop stays centered on the picture with no camera movement.
                  </p>
                )}

                {segment.framing_mode === "MANUAL_CROP" && (
                  <div className="space-y-3">
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between text-xs">
                        <label htmlFor="manual-zoom-slider" className="text-fg-secondary">
                          Crop zoom
                        </label>
                        <span className="font-mono text-xs tabular-nums text-fg">
                          {activeManualZoom.toFixed(2)}x
                        </span>
                      </div>
                      <input
                        id="manual-zoom-slider"
                        type="range"
                        min={1}
                        max={2.5}
                        step={0.05}
                        value={activeManualZoom}
                        style={
                          {
                            "--range-pct": `${Math.max(0, Math.min(100, ((activeManualZoom - 1) / 1.5) * 100))}%`,
                          } as CSSProperties
                        }
                        onPointerDown={() => {
                          pointerSliderRef.current = "zoom";
                          onBeginGesture();
                        }}
                        onPointerUp={endPointerSlider}
                        onPointerCancel={endPointerSlider}
                        onBlur={endPointerSlider}
                        onChange={(e) => {
                          const nextZoom = Number.parseFloat(e.target.value);
                          if (pointerSliderRef.current === "zoom") {
                            onEditKeyframeAtPlayhead(segment.segment_id, currentTime, fps, {
                              zoom: nextZoom,
                            });
                          } else {
                            onEditKeyframeAtPlayhead(
                              segment.segment_id,
                              currentTime,
                              fps,
                              { zoom: nextZoom },
                              {
                                coalesceKey: `zoom:${segment.segment_id}`,
                                coalesceWindowMs: 500,
                              },
                            );
                          }
                        }}
                        className="w-full"
                      />
                      <p className="text-xs text-fg-muted">
                        Drag the crop on the source monitor to move it at the playhead.
                      </p>
                    </div>

                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-medium text-fg-muted">
                          Keyframes ({sortedKeyframes.length})
                        </span>
                        <button
                          type="button"
                          onClick={() =>
                            onAddKeyframeAtPlayhead(segment.segment_id, currentTime, fps)
                          }
                          className="inline-flex min-h-7 items-center gap-1 rounded-md border border-border-strong bg-surface-elevated px-2.5 py-1 text-xs font-medium text-fg hover:bg-white/10 transition-colors"
                        >
                          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                          Add at playhead
                        </button>
                      </div>

                      <div className="space-y-1">
                        {sortedKeyframes.map((kf, idx) => {
                          const isActive = idx === activeKeyframeIdx;
                          return (
                            <div
                              key={`${kf.frame_idx}-${kf.time_sec}`}
                              className={cn(
                                "flex items-center justify-between gap-1 rounded-md border px-1.5 py-0.5 transition-colors",
                                isActive
                                  ? "border-accent bg-accent/15"
                                  : "border-border bg-bg hover:border-border-strong",
                              )}
                            >
                              <button
                                type="button"
                                onClick={() => onSeek(kf.time_sec)}
                                aria-current={isActive ? "true" : undefined}
                                className="flex flex-1 min-h-7 items-center justify-between gap-2 px-1.5 text-left"
                              >
                                <span className="text-xs font-medium text-fg">
                                  Keyframe {idx + 1}
                                </span>
                                <span className="font-mono text-[11px] tabular-nums text-fg-muted">
                                  {formatTimecode(kf.time_sec)}
                                </span>
                              </button>
                              <button
                                type="button"
                                disabled={sortedKeyframes.length <= 1}
                                onClick={() =>
                                  onUpdateSegment(segment.segment_id, {
                                    manual_keyframes: sortedKeyframes.filter((item) => item !== kf),
                                  })
                                }
                                aria-label={`Remove Keyframe ${idx + 1}`}
                                className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded text-fg-muted hover:text-status-error disabled:opacity-30 transition-colors"
                              >
                                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  </div>
                )}

                {/* Camera Movement / Smoothing Override */}
                <div className="space-y-1.5">
                  <p className="text-xs font-medium text-fg-muted">Camera movement</p>
                  <div className="grid grid-cols-3 gap-1.5">
                    {SMOOTHING_PRESET_OPTIONS.map((preset) => (
                      <button
                        key={preset.value}
                        type="button"
                        onClick={() =>
                          onUpdateSegment(segment.segment_id, { smoothing_preset: preset.value })
                        }
                        aria-pressed={segment.smoothing_preset === preset.value}
                        className={cn(
                          "min-h-8 rounded-md border px-2 py-1 text-xs font-medium transition-colors",
                          segment.smoothing_preset === preset.value
                            ? "border-accent bg-accent/20 text-fg"
                            : "border-border-strong bg-surface-elevated text-fg-secondary hover:text-fg",
                        )}
                      >
                        {preset.label}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* Sticky Save + Primary Render Footer */}
      <div className="border-t border-border p-3 space-y-2 bg-surface shrink-0">
        <div className="flex items-center justify-between text-xs text-fg-muted">
          <span className="font-medium tabular-nums">
            {formatVersionLabel(plan?.edl_version ?? 1)}
          </span>
          <span className={cn(dirty ? "text-status-warning" : "text-fg-muted")}>
            {dirty ? "Unsaved changes" : "Saved"}
          </span>
        </div>
        <div className="grid grid-cols-2 gap-2">
          <button
            type="button"
            disabled={!dirty || isSaving || splitInvalid}
            onClick={() => void onSave()}
            className="flex min-h-8 items-center justify-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-3 py-1.5 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-40 transition-colors"
          >
            <Save className="h-3.5 w-3.5" aria-hidden="true" />
            {isSaving ? "Saving..." : "Save"}
          </button>
          <button
            type="button"
            disabled={!plan || isRendering || isSaving || splitInvalid}
            onClick={() => void onRender()}
            className="flex min-h-8 items-center justify-center gap-1.5 rounded-md bg-accent px-3 py-1.5 text-[13px] font-medium text-accent-fg hover:bg-accent-hover disabled:opacity-50 transition-colors"
          >
            <Film className="h-3.5 w-3.5" aria-hidden="true" />
            {isRendering ? "Starting..." : isCompletedJob ? "Render again" : "Render"}
          </button>
        </div>
        {segment && (
          <p className="sr-only">Current mode: {getFramingModeLabel(segment.framing_mode)}</p>
        )}
      </div>
    </aside>
  );
}
