import { create } from "zustand";
import {
  type EdlResponse,
  type EdlUpdateRequest,
  type FramingPlan,
  FramingPlanSchema,
  type JobDetail,
  type ManualCropKeyframe,
  type MediaProfile,
  type ShotDecision,
  type Track,
  toEdlShotPatch,
} from "@/api/schemas";

const MAX_HISTORY = 50;
const MIN_SPLIT_DURATION_SEC = 0.25;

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

export interface StudioState {
  job: JobDetail | null;
  edl: FramingPlan | null;
  initialEdl: FramingPlan | null;
  etag: string | null;
  trackSummaries: Track[];
  mediaProfile: MediaProfile | null;
  signedSourceUrl: string | null;
  signedThumbnails: Record<string, string>;
  signedExpiresAt: string | null;
  selectedSegmentId: string | null;
  undoStack: FramingPlan[];
  redoStack: FramingPlan[];
  dirty: boolean;
  conflictBanner: string | null;
  showSafeZones: boolean;
  showTracks: boolean;
  needsReviewOnly: boolean;

  setJob: (job: JobDetail | null) => void;
  loadEdlPayload: (payload: EdlResponse, etag: string) => void;
  refreshSignedUrls: (payload: EdlResponse, etag: string) => void;
  selectSegment: (segmentId: string | null) => void;
  updateSegment: (segmentId: string, patch: Partial<ShotDecision>) => void;
  updatePlanSettings: (
    patch: Partial<Pick<FramingPlan, "smoothing_preset" | "wide_fallback" | "target_aspect">>,
  ) => void;
  splitSegmentAtTime: (segmentId: string, timeSec: number) => boolean;
  mergeWithNextSegment: (segmentId: string) => boolean;
  addManualKeyframe: (segmentId: string, keyframe: ManualCropKeyframe) => void;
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
  signedExpiresAt: null,
  selectedSegmentId: null,
  undoStack: [] as FramingPlan[],
  redoStack: [] as FramingPlan[],
  dirty: false,
  conflictBanner: null,
  showSafeZones: false,
  showTracks: true,
  needsReviewOnly: false,
};

export const useStudioStore = create<StudioState>((set, get) => ({
  ...INITIAL_STATE,

  setJob: (job) => set({ job }),

  loadEdlPayload: (payload, etag) => {
    const serverPlan = clonePlan(payload.edl);
    const savedDraft = readDraft(serverPlan.job_id, etag);
    const activePlan = savedDraft ?? serverPlan;
    const prevSelected = get().selectedSegmentId;
    const hasPrev = activePlan.segments.some((s) => s.segment_id === prevSelected);

    set({
      edl: activePlan,
      initialEdl: serverPlan,
      etag,
      trackSummaries: payload.track_summaries,
      mediaProfile: payload.media_profile,
      signedSourceUrl: payload.signed_source_url,
      signedThumbnails: payload.signed_thumbnails,
      signedExpiresAt: payload.expires_at,
      selectedSegmentId: hasPrev ? prevSelected : (activePlan.segments[0]?.segment_id ?? null),
      undoStack: [],
      redoStack: [],
      dirty: savedDraft !== null,
      conflictBanner: null,
    });
  },

  refreshSignedUrls: (payload, etag) => {
    set({
      signedSourceUrl: payload.signed_source_url,
      signedThumbnails: payload.signed_thumbnails,
      signedExpiresAt: payload.expires_at,
      etag: get().dirty ? get().etag : etag,
    });
  },

  selectSegment: (segmentId) => set({ selectedSegmentId: segmentId }),

  updateSegment: (segmentId, patch) => {
    const { edl, etag, undoStack } = get();
    if (!edl) return;

    const idx = edl.segments.findIndex((s) => s.segment_id === segmentId);
    if (idx === -1) return;

    const current = edl.segments[idx];
    const merged: ShotDecision = { ...current, ...patch };

    // Ensure MANUAL_CROP always carries >= 1 valid keyframe for strict backend validation.
    if (merged.framing_mode === "MANUAL_CROP" && merged.manual_keyframes.length === 0) {
      merged.manual_keyframes = [
        {
          frame_idx: merged.start_frame,
          time_sec: merged.start_time,
          cx: 0.5,
          cy: 0.5,
          zoom: 1.0,
        },
      ];
    }

    const nextSegments = edl.segments.map((seg, i) => (i === idx ? merged : seg));
    const nextPlan: FramingPlan = { ...edl, segments: nextSegments };
    const nextUndo = [...undoStack.slice(-(MAX_HISTORY - 1)), clonePlan(edl)];

    if (etag) writeDraft(edl.job_id, etag, nextPlan);

    set({
      edl: nextPlan,
      undoStack: nextUndo,
      redoStack: [],
      dirty: true,
    });
  },

  updatePlanSettings: (patch) => {
    const { edl, etag, undoStack } = get();
    if (!edl) return;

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
    });
    return true;
  },

  mergeWithNextSegment: (segmentId) => {
    const { edl, etag, undoStack } = get();
    if (!edl) return false;

    const idx = edl.segments.findIndex((s) => s.segment_id === segmentId);
    if (idx === -1 || idx >= edl.segments.length - 1) return false;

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
    });
    return true;
  },

  addManualKeyframe: (segmentId, keyframe) => {
    const { edl } = get();
    if (!edl) return;

    const seg = edl.segments.find((s) => s.segment_id === segmentId);
    if (!seg) return;

    const filtered = seg.manual_keyframes.filter(
      (kf) => Math.abs(kf.time_sec - keyframe.time_sec) > 0.05,
    );
    const nextKeyframes = [...filtered, keyframe].sort((a, b) => a.time_sec - b.time_sec);
    get().updateSegment(segmentId, {
      framing_mode: "MANUAL_CROP",
      manual_keyframes: nextKeyframes,
    });
  },

  undo: () => {
    const { edl, etag, undoStack, redoStack } = get();
    if (!edl || undoStack.length === 0) return;

    const previous = undoStack[undoStack.length - 1];
    const nextUndo = undoStack.slice(0, -1);
    const nextRedo = [...redoStack, clonePlan(edl)];

    if (etag) writeDraft(edl.job_id, etag, previous);

    set({
      edl: previous,
      undoStack: nextUndo,
      redoStack: nextRedo,
      dirty: true,
    });
  },

  redo: () => {
    const { edl, etag, undoStack, redoStack } = get();
    if (!edl || redoStack.length === 0) return;

    const next = redoStack[redoStack.length - 1];
    const nextRedo = redoStack.slice(0, -1);
    const nextUndo = [...undoStack, clonePlan(edl)];

    if (etag) writeDraft(edl.job_id, etag, next);

    set({
      edl: next,
      undoStack: nextUndo,
      redoStack: nextRedo,
      dirty: true,
    });
  },

  resetDraft: () => {
    const { initialEdl, etag } = get();
    if (!initialEdl) return;
    if (etag) removeDraft(initialEdl.job_id, etag);
    const restored = clonePlan(initialEdl);

    set({
      edl: restored,
      selectedSegmentId: restored.segments[0]?.segment_id ?? null,
      undoStack: [],
      redoStack: [],
      dirty: false,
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
    const oldEtag = get().etag;
    const oldJobId = get().edl?.job_id;
    if (oldJobId && oldEtag) {
      removeDraft(oldJobId, oldEtag);
    }
    const savedPlan = clonePlan(payload.edl);
    set({
      edl: savedPlan,
      initialEdl: clonePlan(savedPlan),
      etag: newEtag,
      trackSummaries: payload.track_summaries,
      mediaProfile: payload.media_profile,
      signedSourceUrl: payload.signed_source_url,
      signedThumbnails: payload.signed_thumbnails,
      signedExpiresAt: payload.expires_at,
      undoStack: [],
      redoStack: [],
      dirty: false,
      conflictBanner: null,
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

  resetStudio: () => set({ ...INITIAL_STATE }),
}));
