import { create } from "zustand";
import {
  type EdlResponse,
  type EdlUpdateRequest,
  type FramingPlan,
  FramingPlanSchema,
  type JobDetail,
  type ManualCropKeyframe,
  type MediaProfile,
  type PreviewPathPoint,
  type ShotDecision,
  type ShotThumbnailTile,
  type SignedContactSheet,
  type Track,
  toEdlShotPatch,
} from "@/api/schemas";
import {
  activeRectCenter,
  interpolateManualKeyframe,
  KEYFRAME_SNAP_TOLERANCE_SEC,
  type ManualKeyframeEditPatch,
  resolveSegmentPreviewPoint,
  upsertManualKeyframeAtPlayhead,
} from "@/lib/videoSync";

const MAX_HISTORY = 50;
const MIN_SPLIT_DURATION_SEC = 0.25;
const DEFAULT_COALESCE_WINDOW_MS = 500;

export type ReviewMode = "queue" | "browse";

export interface ReviewProgress {
  reviewed: number;
  total: number;
  remaining: number;
}

export interface SegmentUpdateOptions {
  /** Groups repeated edits (e.g. keyboard slider steps) with the same key within 500ms into 1 undo step. */
  coalesceKey?: string;
  coalesceWindowMs?: number;
}

export interface ApproveAndNextResult {
  approvedSegmentId: string | null;
  nextSegmentId: string | null;
  queueCompleted: boolean;
}

const PREVIEW_INVALIDATING_KEYS: ReadonlyArray<
  "framing_mode" | "primary_track_id" | "secondary_track_id" | "smoothing_preset"
> = ["framing_mode", "primary_track_id", "secondary_track_id", "smoothing_preset"];

function shouldClearPreviewPath(current: ShotDecision, patch: Partial<ShotDecision>): boolean {
  if ("preview_path" in patch && patch.preview_path !== undefined) {
    return false;
  }
  return PREVIEW_INVALIDATING_KEYS.some((key) => key in patch && patch[key] !== current[key]);
}

function draftStorageKey(jobId: string, etag: string): string {
  return `smartcrop:edl-draft:${jobId}:${etag}`;
}

function readDraft(jobId: string, etag: string): FramingPlan | null {
  try {
    const raw = window.sessionStorage.getItem(draftStorageKey(jobId, etag));
    if (!raw) return null;
    const parsed = FramingPlanSchema.safeParse(JSON.parse(raw));
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

function writeDraft(jobId: string, etag: string, plan: FramingPlan): void {
  try {
    // Store ONLY non-sensitive EDL framing edits (never auth tokens or signed URLs).
    window.sessionStorage.setItem(draftStorageKey(jobId, etag), JSON.stringify(plan));
  } catch {
    // Ignore storage quota errors cleanly.
  }
}

function removeDraft(jobId: string, etag: string): void {
  try {
    window.sessionStorage.removeItem(draftStorageKey(jobId, etag));
  } catch {
    // Ignore storage errors.
  }
}

function clonePlan(plan: FramingPlan): FramingPlan {
  return structuredClone(plan);
}

/** All segments flagged for review (needs_review persists after approval so totals survive). */
export function selectFlaggedSegments(edl: FramingPlan | null): ShotDecision[] {
  if (!edl) return [];
  return edl.segments.filter((s) => s.needs_review);
}

/** Flagged segments not yet approved by the editor. */
export function selectUnreviewedFlaggedSegments(edl: FramingPlan | null): ShotDecision[] {
  if (!edl) return [];
  return edl.segments.filter((s) => s.needs_review && !s.reviewed);
}

/** Progress counters for the review queue ("X of Y reviewed"). */
export function selectReviewProgress(edl: FramingPlan | null): ReviewProgress {
  if (!edl) return { reviewed: 0, total: 0, remaining: 0 };
  let total = 0;
  let reviewed = 0;
  for (const seg of edl.segments) {
    if (seg.needs_review) {
      total += 1;
      if (seg.reviewed) reviewed += 1;
    }
  }
  return { reviewed, total, remaining: total - reviewed };
}

function deriveReviewFields(edl: FramingPlan | null) {
  const flaggedSegments = selectFlaggedSegments(edl);
  const unreviewedFlaggedSegments = flaggedSegments.filter((s) => !s.reviewed);
  const total = flaggedSegments.length;
  const reviewed = total - unreviewedFlaggedSegments.length;
  return {
    flaggedSegments,
    unreviewedFlaggedSegments,
    reviewProgress: {
      reviewed,
      total,
      remaining: unreviewedFlaggedSegments.length,
    },
  };
}

// Non-reactive gesture and keyboard-coalescing bookkeeping (always cleared on reset/load/save/undo).
interface EphemeralEditTracking {
  gestureSnapshot: FramingPlan | null;
  gestureWasDirty: boolean;
  gestureMutated: boolean;
  lastCoalesceKey: string | null;
  lastCoalesceAt: number;
}

const editTracking: EphemeralEditTracking = {
  gestureSnapshot: null,
  gestureWasDirty: false,
  gestureMutated: false,
  lastCoalesceKey: null,
  lastCoalesceAt: 0,
};

function clearEphemeralTracking(): void {
  editTracking.gestureSnapshot = null;
  editTracking.gestureWasDirty = false;
  editTracking.gestureMutated = false;
  editTracking.lastCoalesceKey = null;
  editTracking.lastCoalesceAt = 0;
}

function clearCoalesceWindow(): void {
  editTracking.lastCoalesceKey = null;
  editTracking.lastCoalesceAt = 0;
}

function videoAspectFromProfile(profile: MediaProfile | null): number {
  if (!profile || profile.display_height <= 0) return 16 / 9;
  return profile.display_width / profile.display_height;
}

export interface StudioState {
  job: JobDetail | null;
  edl: FramingPlan | null;
  initialEdl: FramingPlan | null;
  etag: string | null;
  trackSummaries: Track[];
  mediaProfile: MediaProfile | null;
  signedSourceUrl: string | null;
  signedThumbnails: Record<string, string>;
  thumbnailSheets: SignedContactSheet[];
  shotThumbnailTiles: Record<string, ShotThumbnailTile>;
  signedExpiresAt: string | null;
  selectedSegmentId: string | null;
  undoStack: FramingPlan[];
  redoStack: FramingPlan[];
  dirty: boolean;
  conflictBanner: string | null;
  showSafeZones: boolean;
  showTracks: boolean;
  needsReviewOnly: boolean;

  // Live preview solving state (Item 2A/2B)
  solvingSegmentIds: Record<string, boolean>;
  isSolvingPreview: boolean;

  // Gesture mode (Item 4)
  gestureActive: boolean;

  // Review queue state & derived slices (Item 6)
  reviewMode: ReviewMode;
  flaggedSegments: ShotDecision[];
  unreviewedFlaggedSegments: ShotDecision[];
  reviewProgress: ReviewProgress;

  setJob: (job: JobDetail | null) => void;
  loadEdlPayload: (payload: EdlResponse, etag: string) => void;
  refreshSignedUrls: (payload: EdlResponse, etag: string) => void;
  selectSegment: (segmentId: string | null) => void;
  updateSegment: (
    segmentId: string,
    patch: Partial<ShotDecision>,
    options?: SegmentUpdateOptions,
  ) => void;
  updateSegmentGesture: (segmentId: string, patch: Partial<ShotDecision>) => void;
  beginGesture: () => void;
  endGesture: () => void;
  setSegmentPreviewPath: (segmentId: string, previewPath: PreviewPathPoint[]) => void;
  setSegmentSolving: (segmentId: string, solving: boolean) => void;
  updatePlanSettings: (
    patch: Partial<Pick<FramingPlan, "smoothing_preset" | "wide_fallback" | "target_aspect">>,
  ) => void;
  splitSegmentAtTime: (segmentId: string, timeSec: number) => boolean;
  mergeWithNextSegment: (segmentId: string) => boolean;
  addManualKeyframe: (segmentId: string, keyframe: ManualCropKeyframe) => void;
  editKeyframeAtPlayhead: (
    segmentId: string,
    timeSec: number,
    fps: number,
    patch: ManualKeyframeEditPatch,
    options?: SegmentUpdateOptions,
  ) => void;
  addKeyframeAtPlayhead: (segmentId: string, timeSec: number, fps: number) => void;
  approveAndNext: () => ApproveAndNextResult;
  pauseQueueForSegment: (segmentId: string) => void;
  returnToQueue: () => ShotDecision | null;
  stepQueue: (delta: 1 | -1) => ShotDecision | null;
  setReviewMode: (mode: ReviewMode) => void;
  setNeedsReviewOnly: (value: boolean) => void;
  undo: () => void;
  redo: () => void;
  resetDraft: () => void;
  resetSegmentToDefault: (segmentId: string) => void;
  setConflictBanner: (message: string | null) => void;
  toggleSafeZones: () => void;
  toggleTracks: () => void;
  toggleNeedsReviewOnly: () => void;
  markSaved: (payload: EdlResponse, newEtag: string) => void;
  buildUpdatePayload: () => EdlUpdateRequest | null;
  resetStudio: () => void;
}

const INITIAL_STATE = {
  job: null,
  edl: null,
  initialEdl: null,
  etag: null,
  trackSummaries: [] as Track[],
  mediaProfile: null,
  signedSourceUrl: null,
  signedThumbnails: {} as Record<string, string>,
  thumbnailSheets: [] as SignedContactSheet[],
  shotThumbnailTiles: {} as Record<string, ShotThumbnailTile>,
  signedExpiresAt: null,
  selectedSegmentId: null,
  undoStack: [] as FramingPlan[],
  redoStack: [] as FramingPlan[],
  dirty: false,
  conflictBanner: null,
  showSafeZones: false,
  showTracks: true,
  needsReviewOnly: false,
  solvingSegmentIds: {} as Record<string, boolean>,
  isSolvingPreview: false,
  gestureActive: false,
  reviewMode: "browse" as ReviewMode,
  flaggedSegments: [] as ShotDecision[],
  unreviewedFlaggedSegments: [] as ShotDecision[],
  reviewProgress: { reviewed: 0, total: 0, remaining: 0 } as ReviewProgress,
};

export const useStudioStore = create<StudioState>((set, get) => ({
  ...INITIAL_STATE,

  setJob: (job) => set({ job }),

  loadEdlPayload: (payload, etag) => {
    clearEphemeralTracking();
    const serverPlan = clonePlan(payload.edl);
    const savedDraft = readDraft(serverPlan.job_id, etag);
    const activePlan = savedDraft ?? serverPlan;
    const prevSelected = get().selectedSegmentId;
    const hasPrev = activePlan.segments.some((s) => s.segment_id === prevSelected);

    const reviewFields = deriveReviewFields(activePlan);
    const hasUnreviewedFlagged = reviewFields.unreviewedFlaggedSegments.length > 0;
    const initialSelected = hasPrev
      ? prevSelected
      : hasUnreviewedFlagged
        ? reviewFields.unreviewedFlaggedSegments[0].segment_id
        : (activePlan.segments[0]?.segment_id ?? null);

    set({
      edl: activePlan,
      initialEdl: serverPlan,
      etag,
      trackSummaries: payload.track_summaries,
      mediaProfile: payload.media_profile,
      signedSourceUrl: payload.signed_source_url,
      signedThumbnails: payload.signed_thumbnails ?? {},
      thumbnailSheets: payload.thumbnail_sheets ?? [],
      shotThumbnailTiles: payload.shot_thumbnail_tiles ?? {},
      signedExpiresAt: payload.expires_at,
      selectedSegmentId: initialSelected,
      undoStack: [],
      redoStack: [],
      dirty: savedDraft !== null,
      conflictBanner: null,
      solvingSegmentIds: {},
      isSolvingPreview: false,
      gestureActive: false,
      reviewMode: hasUnreviewedFlagged ? "queue" : "browse",
      needsReviewOnly: hasUnreviewedFlagged,
      ...reviewFields,
    });
  },

  refreshSignedUrls: (payload, etag) => {
    set({
      signedSourceUrl: payload.signed_source_url,
      signedThumbnails: payload.signed_thumbnails ?? {},
      thumbnailSheets: payload.thumbnail_sheets ?? [],
      shotThumbnailTiles: payload.shot_thumbnail_tiles ?? {},
      signedExpiresAt: payload.expires_at,
      etag: get().dirty ? get().etag : etag,
    });
  },

  selectSegment: (segmentId) =>
    set((state) => ({
      selectedSegmentId: segmentId,
      isSolvingPreview: Boolean(segmentId && state.solvingSegmentIds[segmentId]),
    })),

  beginGesture: () => {
    const { edl, dirty, gestureActive } = get();
    if (gestureActive || !edl) return;
    clearCoalesceWindow();
    editTracking.gestureSnapshot = clonePlan(edl);
    editTracking.gestureWasDirty = dirty;
    editTracking.gestureMutated = false;
    set({ gestureActive: true });
  },

  endGesture: () => {
    const { edl, etag, undoStack, gestureActive } = get();
    if (!gestureActive) return;

    const snapshot = editTracking.gestureSnapshot;
    const wasDirty = editTracking.gestureWasDirty;
    const mutated = editTracking.gestureMutated;
    editTracking.gestureSnapshot = null;
    editTracking.gestureWasDirty = false;
    editTracking.gestureMutated = false;

    if (!edl || !snapshot || !mutated || JSON.stringify(edl) === JSON.stringify(snapshot)) {
      set({ gestureActive: false, dirty: wasDirty });
      return;
    }

    const nextUndo = [...undoStack.slice(-(MAX_HISTORY - 1)), snapshot];
    if (etag) writeDraft(edl.job_id, etag, edl);

    set({
      gestureActive: false,
      undoStack: nextUndo,
      redoStack: [],
      dirty: true,
    });
  },

  updateSegment: (segmentId, patch, options) => {
    const { edl, etag, mediaProfile, undoStack, gestureActive } = get();
    if (!edl) return;

    const idx = edl.segments.findIndex((s) => s.segment_id === segmentId);
    if (idx === -1) return;

    const current = edl.segments[idx];
    const merged: ShotDecision = { ...current, ...patch };

    if (shouldClearPreviewPath(current, patch)) {
      merged.preview_path = [];
    }

    // Ensure MANUAL_CROP always carries >= 1 valid keyframe for strict backend validation.
    if (merged.framing_mode === "MANUAL_CROP" && merged.manual_keyframes.length === 0) {
      const activeRect = mediaProfile?.global_active_rect;
      const fallbackPoint = resolveSegmentPreviewPoint(
        current,
        current.start_time,
        edl.target_aspect,
        videoAspectFromProfile(mediaProfile),
        activeRect,
      );
      const center = activeRectCenter(activeRect);
      merged.manual_keyframes = [
        {
          frame_idx: merged.start_frame,
          time_sec: merged.start_time,
          cx: current.preview_path.length > 0 ? fallbackPoint.cx : center.cx,
          cy: current.preview_path.length > 0 ? fallbackPoint.cy : center.cy,
          zoom: 1.0,
        },
      ];
    }

    if (JSON.stringify(merged) === JSON.stringify(current)) {
      return;
    }

    const nextSegments = edl.segments.map((seg, i) => (i === idx ? merged : seg));
    const nextPlan: FramingPlan = { ...edl, segments: nextSegments };
    const reviewFields = deriveReviewFields(nextPlan);

    if (gestureActive) {
      editTracking.gestureMutated = true;
      set({
        edl: nextPlan,
        dirty: true,
        ...reviewFields,
      });
      return;
    }

    const coalesceKey = options?.coalesceKey;
    const coalesceWindowMs = options?.coalesceWindowMs ?? DEFAULT_COALESCE_WINDOW_MS;
    const now = Date.now();
    const shouldCoalesce =
      typeof coalesceKey === "string" &&
      coalesceKey.length > 0 &&
      editTracking.lastCoalesceKey === coalesceKey &&
      now - editTracking.lastCoalesceAt <= coalesceWindowMs &&
      undoStack.length > 0;

    let nextUndo = undoStack;
    if (shouldCoalesce) {
      editTracking.lastCoalesceAt = now;
    } else {
      nextUndo = [...undoStack.slice(-(MAX_HISTORY - 1)), clonePlan(edl)];
      if (typeof coalesceKey === "string" && coalesceKey.length > 0) {
        editTracking.lastCoalesceKey = coalesceKey;
        editTracking.lastCoalesceAt = now;
      } else {
        clearCoalesceWindow();
      }
    }

    if (etag) writeDraft(edl.job_id, etag, nextPlan);

    set({
      edl: nextPlan,
      undoStack: nextUndo,
      redoStack: [],
      dirty: true,
      ...reviewFields,
    });
  },

  updateSegmentGesture: (segmentId, patch) => {
    get().updateSegment(segmentId, patch);
  },

  setSegmentPreviewPath: (segmentId, previewPath) => {
    const { edl } = get();
    if (!edl) return;

    const idx = edl.segments.findIndex((s) => s.segment_id === segmentId);
    if (idx === -1) return;

    const nextSegments = edl.segments.map((seg, i) =>
      i === idx ? { ...seg, preview_path: previewPath } : seg,
    );
    const nextPlan: FramingPlan = { ...edl, segments: nextSegments };
    set({
      edl: nextPlan,
      ...deriveReviewFields(nextPlan),
    });
  },

  setSegmentSolving: (segmentId, solving) =>
    set((state) => {
      const nextMap = { ...state.solvingSegmentIds };
      if (solving) {
        nextMap[segmentId] = true;
      } else {
        delete nextMap[segmentId];
      }
      return {
        solvingSegmentIds: nextMap,
        isSolvingPreview: Boolean(state.selectedSegmentId && nextMap[state.selectedSegmentId]),
      };
    }),

  updatePlanSettings: (patch) => {
    const { edl, etag, undoStack } = get();
    if (!edl) return;

    clearCoalesceWindow();
    const nextPlan: FramingPlan = { ...edl, ...patch };
    const nextUndo = [...undoStack.slice(-(MAX_HISTORY - 1)), clonePlan(edl)];
    if (etag) writeDraft(edl.job_id, etag, nextPlan);

    set({
      edl: nextPlan,
      undoStack: nextUndo,
      redoStack: [],
      dirty: true,
    });
  },

  splitSegmentAtTime: (segmentId, timeSec) => {
    const { edl, etag, mediaProfile, undoStack } = get();
    if (!edl) return false;

    const idx = edl.segments.findIndex((s) => s.segment_id === segmentId);
    if (idx === -1) return false;

    const seg = edl.segments[idx];
    if (
      timeSec - seg.start_time < MIN_SPLIT_DURATION_SEC ||
      seg.end_time - timeSec < MIN_SPLIT_DURATION_SEC
    ) {
      return false;
    }

    const fps = mediaProfile ? mediaProfile.target_fps_num / mediaProfile.target_fps_den : 30;
    const rawSplitFrame = Math.round(timeSec * fps);
    const splitFrame = Math.max(seg.start_frame + 1, Math.min(seg.end_frame - 1, rawSplitFrame));
    if (splitFrame <= seg.start_frame || splitFrame >= seg.end_frame) {
      return false;
    }

    clearCoalesceWindow();
    const exactSplitTime = Number((splitFrame / fps).toFixed(4));
    const leftKeyframes = seg.manual_keyframes.filter((kf) => kf.time_sec < exactSplitTime);
    const rightKeyframes = seg.manual_keyframes.filter((kf) => kf.time_sec >= exactSplitTime);

    const ensureKf = (kfs: ManualCropKeyframe[], frameIdx: number, t: number) =>
      seg.framing_mode === "MANUAL_CROP" && kfs.length === 0
        ? [{ frame_idx: frameIdx, time_sec: t, cx: 0.5, cy: 0.5, zoom: 1.0 }]
        : kfs;

    const left: ShotDecision = {
      ...structuredClone(seg),
      end_frame: splitFrame,
      end_time: exactSplitTime,
      manual_keyframes: ensureKf(leftKeyframes, seg.start_frame, seg.start_time),
      preview_path: seg.preview_path.filter((p) => p.frame_idx < splitFrame),
    };

    const rightId = `${seg.segment_id}_s${splitFrame}`;
    const right: ShotDecision = {
      ...structuredClone(seg),
      segment_id: rightId,
      start_frame: splitFrame,
      start_time: exactSplitTime,
      manual_keyframes: ensureKf(rightKeyframes, splitFrame, exactSplitTime),
      preview_path: seg.preview_path.filter((p) => p.frame_idx >= splitFrame),
    };

    const nextSegments = [
      ...edl.segments.slice(0, idx),
      left,
      right,
      ...edl.segments.slice(idx + 1),
    ];
    const nextPlan: FramingPlan = { ...edl, segments: nextSegments };
    const nextUndo = [...undoStack.slice(-(MAX_HISTORY - 1)), clonePlan(edl)];

    if (etag) writeDraft(edl.job_id, etag, nextPlan);

    set({
      edl: nextPlan,
      selectedSegmentId: rightId,
      undoStack: nextUndo,
      redoStack: [],
      dirty: true,
      ...deriveReviewFields(nextPlan),
    });
    return true;
  },

  mergeWithNextSegment: (segmentId) => {
    const { edl, etag, undoStack } = get();
    if (!edl) return false;

    const idx = edl.segments.findIndex((s) => s.segment_id === segmentId);
    if (idx === -1 || idx >= edl.segments.length - 1) return false;

    clearCoalesceWindow();
    const current = edl.segments[idx];
    const next = edl.segments[idx + 1];

    const merged: ShotDecision = {
      ...structuredClone(current),
      end_frame: next.end_frame,
      end_time: next.end_time,
      manual_keyframes: [...current.manual_keyframes, ...next.manual_keyframes].sort(
        (a, b) => a.time_sec - b.time_sec,
      ),
      preview_path: [...current.preview_path, ...next.preview_path],
      needs_review: current.needs_review || next.needs_review,
      reviewed: current.reviewed && next.reviewed,
    };

    const nextSegments = [...edl.segments.slice(0, idx), merged, ...edl.segments.slice(idx + 2)];
    const nextPlan: FramingPlan = { ...edl, segments: nextSegments };
    const nextUndo = [...undoStack.slice(-(MAX_HISTORY - 1)), clonePlan(edl)];

    if (etag) writeDraft(edl.job_id, etag, nextPlan);

    set({
      edl: nextPlan,
      selectedSegmentId: merged.segment_id,
      undoStack: nextUndo,
      redoStack: [],
      dirty: true,
      ...deriveReviewFields(nextPlan),
    });
    return true;
  },

  addManualKeyframe: (segmentId, keyframe) => {
    const { edl } = get();
    if (!edl) return;

    const seg = edl.segments.find((s) => s.segment_id === segmentId);
    if (!seg) return;

    const filtered = seg.manual_keyframes.filter(
      (kf) => Math.abs(kf.time_sec - keyframe.time_sec) > KEYFRAME_SNAP_TOLERANCE_SEC,
    );
    const nextKeyframes = [...filtered, keyframe].sort((a, b) => a.time_sec - b.time_sec);
    get().updateSegment(segmentId, {
      framing_mode: "MANUAL_CROP",
      manual_keyframes: nextKeyframes,
    });
  },

  editKeyframeAtPlayhead: (segmentId, timeSec, fps, patch, options) => {
    const { edl, mediaProfile } = get();
    if (!edl) return;

    const seg = edl.segments.find((s) => s.segment_id === segmentId);
    if (!seg) return;

    const activeRect = mediaProfile?.global_active_rect;
    const fallbackPoint = resolveSegmentPreviewPoint(
      seg,
      timeSec,
      edl.target_aspect,
      videoAspectFromProfile(mediaProfile),
      activeRect,
    );
    const nextKeyframes = upsertManualKeyframeAtPlayhead(seg, timeSec, fps, patch, {
      fallback: { cx: fallbackPoint.cx, cy: fallbackPoint.cy, zoom: 1.0 },
    });

    get().updateSegment(
      segmentId,
      {
        framing_mode: "MANUAL_CROP",
        manual_keyframes: nextKeyframes,
      },
      options,
    );
  },

  addKeyframeAtPlayhead: (segmentId, timeSec, fps) => {
    const { edl, mediaProfile } = get();
    if (!edl) return;

    const seg = edl.segments.find((s) => s.segment_id === segmentId);
    if (!seg) return;

    const safeFps = Number.isFinite(fps) && fps > 0 ? fps : 30;
    const clampedTime = Math.min(seg.end_time, Math.max(seg.start_time, timeSec));
    const frameIdx = Math.max(
      seg.start_frame,
      Math.min(seg.end_frame - 1, Math.round(clampedTime * safeFps)),
    );
    const activeRect = mediaProfile?.global_active_rect;

    let visible: { cx: number; cy: number; zoom: number };
    if (seg.framing_mode === "MANUAL_CROP" && seg.manual_keyframes.length > 0) {
      visible = interpolateManualKeyframe(seg, clampedTime);
    } else {
      const pt = resolveSegmentPreviewPoint(
        seg,
        clampedTime,
        edl.target_aspect,
        videoAspectFromProfile(mediaProfile),
        activeRect,
      );
      visible = { cx: pt.cx, cy: pt.cy, zoom: 1.0 };
    }

    const tolerance = Math.max(KEYFRAME_SNAP_TOLERANCE_SEC, 1 / safeFps);
    const filtered = seg.manual_keyframes.filter(
      (kf) => Math.abs(kf.time_sec - clampedTime) > tolerance,
    );
    const nextKeyframes: ManualCropKeyframe[] = [
      ...filtered,
      {
        frame_idx: frameIdx,
        time_sec: Number(clampedTime.toFixed(3)),
        cx: visible.cx,
        cy: visible.cy,
        zoom: visible.zoom,
      },
    ].sort((a, b) =>
      a.time_sec !== b.time_sec ? a.time_sec - b.time_sec : a.frame_idx - b.frame_idx,
    );

    get().updateSegment(segmentId, {
      framing_mode: "MANUAL_CROP",
      manual_keyframes: nextKeyframes,
    });
  },

  approveAndNext: () => {
    const { edl, selectedSegmentId } = get();
    if (!edl || edl.segments.length === 0) {
      return { approvedSegmentId: null, nextSegmentId: null, queueCompleted: false };
    }

    const currIdx = Math.max(
      0,
      edl.segments.findIndex((s) => s.segment_id === selectedSegmentId),
    );
    const curr = edl.segments[currIdx];
    if (!curr) {
      return { approvedSegmentId: null, nextSegmentId: null, queueCompleted: false };
    }

    if (!curr.reviewed) {
      get().updateSegment(curr.segment_id, { reviewed: true });
    }

    const updatedEdl = get().edl;
    if (!updatedEdl) {
      return { approvedSegmentId: curr.segment_id, nextSegmentId: null, queueCompleted: true };
    }

    const after = updatedEdl.segments.slice(currIdx + 1).find((s) => s.needs_review && !s.reviewed);
    const before = updatedEdl.segments.slice(0, currIdx).find((s) => s.needs_review && !s.reviewed);
    const nextSeg = after ?? before ?? null;

    if (nextSeg) {
      set((state) => ({
        selectedSegmentId: nextSeg.segment_id,
        reviewMode: "queue",
        isSolvingPreview: Boolean(state.solvingSegmentIds[nextSeg.segment_id]),
      }));
      return {
        approvedSegmentId: curr.segment_id,
        nextSegmentId: nextSeg.segment_id,
        queueCompleted: false,
      };
    }

    set({ reviewMode: "queue" });
    return {
      approvedSegmentId: curr.segment_id,
      nextSegmentId: null,
      queueCompleted: true,
    };
  },

  pauseQueueForSegment: (segmentId) =>
    set((state) => ({
      selectedSegmentId: segmentId,
      reviewMode: "browse",
      needsReviewOnly: false,
      isSolvingPreview: Boolean(state.solvingSegmentIds[segmentId]),
    })),

  returnToQueue: () => {
    const { unreviewedFlaggedSegments, flaggedSegments, solvingSegmentIds } = get();
    const target = unreviewedFlaggedSegments[0] ?? flaggedSegments[0] ?? null;
    if (!target) {
      set({ reviewMode: "browse", needsReviewOnly: false });
      return null;
    }
    set({
      reviewMode: "queue",
      needsReviewOnly: true,
      selectedSegmentId: target.segment_id,
      isSolvingPreview: Boolean(solvingSegmentIds[target.segment_id]),
    });
    return target;
  },

  stepQueue: (delta) => {
    const { flaggedSegments, unreviewedFlaggedSegments, selectedSegmentId, solvingSegmentIds } =
      get();
    if (flaggedSegments.length === 0) return null;

    const currentIdx = flaggedSegments.findIndex((s) => s.segment_id === selectedSegmentId);
    let target: ShotDecision;
    if (currentIdx === -1) {
      target = unreviewedFlaggedSegments[0] ?? flaggedSegments[0];
    } else {
      const nextIdx = Math.max(0, Math.min(flaggedSegments.length - 1, currentIdx + delta));
      target = flaggedSegments[nextIdx];
    }

    set({
      selectedSegmentId: target.segment_id,
      reviewMode: "queue",
      isSolvingPreview: Boolean(solvingSegmentIds[target.segment_id]),
    });
    return target;
  },

  setReviewMode: (mode) => set({ reviewMode: mode }),

  setNeedsReviewOnly: (value) => set({ needsReviewOnly: value }),

  undo: () => {
    const { edl, etag, undoStack, redoStack, selectedSegmentId, solvingSegmentIds } = get();
    if (!edl || undoStack.length === 0) return;

    clearEphemeralTracking();
    const previous = undoStack[undoStack.length - 1];
    const nextUndo = undoStack.slice(0, -1);
    const nextRedo = [...redoStack, clonePlan(edl)];

    // If undoing an approval of a flagged shot, restore selection to that shot in its queue position.
    const currById = new Map(edl.segments.map((s) => [s.segment_id, s]));
    const unapprovedFlagged = previous.segments.find((prevSeg) => {
      const currSeg = currById.get(prevSeg.segment_id);
      return Boolean(currSeg && prevSeg.needs_review && currSeg.reviewed && !prevSeg.reviewed);
    });

    const selectedStillExists = previous.segments.some((s) => s.segment_id === selectedSegmentId);
    const nextSelected = unapprovedFlagged
      ? unapprovedFlagged.segment_id
      : selectedStillExists
        ? selectedSegmentId
        : (previous.segments[0]?.segment_id ?? null);

    if (etag) writeDraft(edl.job_id, etag, previous);

    set({
      edl: previous,
      selectedSegmentId: nextSelected,
      undoStack: nextUndo,
      redoStack: nextRedo,
      dirty: true,
      gestureActive: false,
      isSolvingPreview: Boolean(nextSelected && solvingSegmentIds[nextSelected]),
      ...deriveReviewFields(previous),
    });
  },

  redo: () => {
    const { edl, etag, undoStack, redoStack, selectedSegmentId, solvingSegmentIds } = get();
    if (!edl || redoStack.length === 0) return;

    clearEphemeralTracking();
    const next = redoStack[redoStack.length - 1];
    const nextRedo = redoStack.slice(0, -1);
    const nextUndo = [...undoStack, clonePlan(edl)];

    const selectedStillExists = next.segments.some((s) => s.segment_id === selectedSegmentId);
    const nextSelected = selectedStillExists
      ? selectedSegmentId
      : (next.segments[0]?.segment_id ?? null);

    if (etag) writeDraft(edl.job_id, etag, next);

    set({
      edl: next,
      selectedSegmentId: nextSelected,
      undoStack: nextUndo,
      redoStack: nextRedo,
      dirty: true,
      gestureActive: false,
      isSolvingPreview: Boolean(nextSelected && solvingSegmentIds[nextSelected]),
      ...deriveReviewFields(next),
    });
  },

  resetDraft: () => {
    const { initialEdl, etag } = get();
    if (!initialEdl) return;
    clearEphemeralTracking();
    if (etag) removeDraft(initialEdl.job_id, etag);
    const restored = clonePlan(initialEdl);
    const reviewFields = deriveReviewFields(restored);
    const hasUnreviewedFlagged = reviewFields.unreviewedFlaggedSegments.length > 0;

    set({
      edl: restored,
      selectedSegmentId: hasUnreviewedFlagged
        ? reviewFields.unreviewedFlaggedSegments[0].segment_id
        : (restored.segments[0]?.segment_id ?? null),
      undoStack: [],
      redoStack: [],
      dirty: false,
      gestureActive: false,
      reviewMode: hasUnreviewedFlagged ? "queue" : "browse",
      needsReviewOnly: hasUnreviewedFlagged,
      ...reviewFields,
    });
  },

  resetSegmentToDefault: (segmentId) => {
    const { initialEdl } = get();
    if (!initialEdl) return;
    const original = initialEdl.segments.find((s) => s.segment_id === segmentId);
    if (!original) return;
    get().updateSegment(segmentId, structuredClone(original));
  },

  setConflictBanner: (message) => set({ conflictBanner: message }),

  toggleSafeZones: () => set((s) => ({ showSafeZones: !s.showSafeZones })),
  toggleTracks: () => set((s) => ({ showTracks: !s.showTracks })),
  toggleNeedsReviewOnly: () => set((s) => ({ needsReviewOnly: !s.needsReviewOnly })),

  markSaved: (payload, newEtag) => {
    clearEphemeralTracking();
    const state = get();
    const oldEtag = state.etag;
    const oldJobId = state.edl?.job_id;
    if (oldJobId && oldEtag) {
      removeDraft(oldJobId, oldEtag);
    }
    const savedPlan = clonePlan(payload.edl);
    const reviewFields = deriveReviewFields(savedPlan);
    const prevSelected = state.selectedSegmentId;
    const selectedStillExists = savedPlan.segments.some((s) => s.segment_id === prevSelected);

    // Item 3: Keep existing signedSourceUrl & signedExpiresAt on save so <video> never reloads.
    set({
      edl: savedPlan,
      initialEdl: clonePlan(savedPlan),
      etag: newEtag,
      trackSummaries: payload.track_summaries,
      mediaProfile: payload.media_profile,
      signedSourceUrl: state.signedSourceUrl ?? payload.signed_source_url,
      signedExpiresAt: state.signedExpiresAt ?? payload.expires_at,
      signedThumbnails:
        Object.keys(state.signedThumbnails).length > 0
          ? state.signedThumbnails
          : (payload.signed_thumbnails ?? {}),
      thumbnailSheets:
        state.thumbnailSheets.length > 0 ? state.thumbnailSheets : (payload.thumbnail_sheets ?? []),
      shotThumbnailTiles:
        Object.keys(state.shotThumbnailTiles).length > 0
          ? state.shotThumbnailTiles
          : (payload.shot_thumbnail_tiles ?? {}),
      selectedSegmentId: selectedStillExists
        ? prevSelected
        : (savedPlan.segments[0]?.segment_id ?? null),
      undoStack: [],
      redoStack: [],
      dirty: false,
      conflictBanner: null,
      solvingSegmentIds: {},
      isSolvingPreview: false,
      gestureActive: false,
      ...reviewFields,
    });
  },

  buildUpdatePayload: () => {
    const { edl } = get();
    if (!edl) return null;
    return {
      smoothing_preset: edl.smoothing_preset,
      wide_fallback: edl.wide_fallback,
      target_aspect: edl.target_aspect,
      segments: edl.segments.map(toEdlShotPatch),
    };
  },

  resetStudio: () => {
    clearEphemeralTracking();
    set({ ...INITIAL_STATE });
  },
}));
