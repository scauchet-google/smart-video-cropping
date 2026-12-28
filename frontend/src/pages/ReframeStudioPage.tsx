import {
  AlertTriangle,
  ArrowLeft,
  Film,
  Info,
  Loader2,
  Monitor,
  RefreshCw,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ApiError,
  cancelJob,
  getDownload,
  getEdl,
  getJob,
  retryJob,
  solveEdlShot,
  triggerRender,
  updateEdl,
} from "@/api/client";
import {
  type DownloadResponse,
  type JobEventPayload,
  type JobStatus,
  type PreviewPathPoint,
  type ShotDecision,
  toEdlShotPatch,
} from "@/api/schemas";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { JobStatusPill } from "@/components/common/StatusPill";
import { useToastStore } from "@/components/common/ToastRegion";
import {
  AnalysisProgressPanel,
  RenderProgressBar,
} from "@/components/studio/AnalysisProgressPanel";
import { DualStageCanvas } from "@/components/studio/DualStageCanvas";
import { ExportComparePanel } from "@/components/studio/ExportComparePanel";
import {
  buildReviewAlternatives,
  type ReviewAlternative,
  ShotInspector,
} from "@/components/studio/ShotInspector";
import { ShotTimeline } from "@/components/studio/ShotTimeline";
import { TransportBar } from "@/components/studio/TransportBar";
import {
  formatConnectionState,
  formatFriendlyError,
  formatStageLabel,
  formatVersionLabel,
} from "@/lib/labels";
import { type ConnectionState, subscribeJobEvents } from "@/lib/sseClient";
import { cn } from "@/lib/utils";
import { findActiveSegment } from "@/lib/videoSync";
import { useStudioStore } from "@/store/useStudioStore";

type StudioView = "edit" | "export";

const STREAMING_STATUSES: ReadonlySet<JobStatus> = new Set([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "QUEUED_RENDER",
  "RENDERING",
]);

const ANALYSIS_STATUSES: ReadonlySet<JobStatus> = new Set([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
]);

const RENDER_ACTIVE_STATUSES: ReadonlySet<JobStatus> = new Set(["QUEUED_RENDER", "RENDERING"]);

const FORWARD_RATES = [1, 1.5, 2, 4] as const;

function isTextEntryElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable) return true;
  if (tag === "INPUT") {
    const type = (target as HTMLInputElement).type.toLowerCase();
    return (
      type !== "range" &&
      type !== "button" &&
      type !== "checkbox" &&
      type !== "radio" &&
      type !== "submit" &&
      type !== "reset"
    );
  }
  return false;
}

function isRangeInputElement(target: EventTarget | null): boolean {
  return target instanceof HTMLInputElement && target.type.toLowerCase() === "range";
}

function isActivatableControl(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "BUTTON" || tag === "A" || tag === "SUMMARY") return true;
  const role = target.getAttribute("role");
  return role === "button" || role === "link";
}

function segmentNeedsServerSolve(segment: ShotDecision | null): boolean {
  if (!segment || segment.preview_path.length > 0) return false;
  if (
    segment.framing_mode === "MANUAL_CROP" ||
    segment.framing_mode === "FIT_WIDTH_BLUR_PAD" ||
    segment.framing_mode === "STATIC_CENTER"
  ) {
    return false;
  }
  if (segment.framing_mode === "SPLIT_SCREEN_2UP") {
    return (
      segment.primary_track_id !== null &&
      segment.secondary_track_id !== null &&
      segment.primary_track_id !== segment.secondary_track_id
    );
  }
  if (segment.framing_mode === "TRACK_SUBJECT") {
    return segment.primary_track_id !== null;
  }
  return segment.primary_track_id !== null || segment.secondary_track_id !== null;
}

function formatEventClock(iso: string): string {
  const idx = iso.indexOf("T");
  if (idx === -1) return iso;
  return iso.slice(idx + 1, idx + 9);
}

export function ReframeStudioPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const pushToast = useToastStore((s) => s.pushToast);

  const job = useStudioStore((s) => s.job);
  const edl = useStudioStore((s) => s.edl);
  const initialEdl = useStudioStore((s) => s.initialEdl);
  const trackSummaries = useStudioStore((s) => s.trackSummaries);
  const mediaProfile = useStudioStore((s) => s.mediaProfile);
  const signedSourceUrl = useStudioStore((s) => s.signedSourceUrl);
  const signedThumbnails = useStudioStore((s) => s.signedThumbnails);
  const thumbnailSheets = useStudioStore((s) => s.thumbnailSheets);
  const shotThumbnailTiles = useStudioStore((s) => s.shotThumbnailTiles);
  const signedExpiresAt = useStudioStore((s) => s.signedExpiresAt);
  const selectedSegmentId = useStudioStore((s) => s.selectedSegmentId);
  const undoStack = useStudioStore((s) => s.undoStack);
  const redoStack = useStudioStore((s) => s.redoStack);
  const dirty = useStudioStore((s) => s.dirty);
  const conflictBanner = useStudioStore((s) => s.conflictBanner);
  const showSafeZones = useStudioStore((s) => s.showSafeZones);
  const showTracks = useStudioStore((s) => s.showTracks);
  const needsReviewOnly = useStudioStore((s) => s.needsReviewOnly);
  const isSolvingPreview = useStudioStore((s) => s.isSolvingPreview);
  const reviewMode = useStudioStore((s) => s.reviewMode);
  const flaggedSegments = useStudioStore((s) => s.flaggedSegments);
  const unreviewedFlaggedSegments = useStudioStore((s) => s.unreviewedFlaggedSegments);
  const reviewProgress = useStudioStore((s) => s.reviewProgress);

  const setJob = useStudioStore((s) => s.setJob);
  const loadEdlPayload = useStudioStore((s) => s.loadEdlPayload);
  const refreshSignedUrls = useStudioStore((s) => s.refreshSignedUrls);
  const selectSegment = useStudioStore((s) => s.selectSegment);
  const updateSegment = useStudioStore((s) => s.updateSegment);
  const updateSegmentGesture = useStudioStore((s) => s.updateSegmentGesture);
  const beginGesture = useStudioStore((s) => s.beginGesture);
  const endGesture = useStudioStore((s) => s.endGesture);
  const setSegmentPreviewPath = useStudioStore((s) => s.setSegmentPreviewPath);
  const setSegmentSolving = useStudioStore((s) => s.setSegmentSolving);
  const splitSegmentAtTime = useStudioStore((s) => s.splitSegmentAtTime);
  const mergeWithNextSegment = useStudioStore((s) => s.mergeWithNextSegment);
  const editKeyframeAtPlayhead = useStudioStore((s) => s.editKeyframeAtPlayhead);
  const addKeyframeAtPlayhead = useStudioStore((s) => s.addKeyframeAtPlayhead);
  const approveAndNext = useStudioStore((s) => s.approveAndNext);
  const pauseQueueForSegment = useStudioStore((s) => s.pauseQueueForSegment);
  const returnToQueue = useStudioStore((s) => s.returnToQueue);
  const stepQueue = useStudioStore((s) => s.stepQueue);
  const setReviewMode = useStudioStore((s) => s.setReviewMode);
  const undo = useStudioStore((s) => s.undo);
  const redo = useStudioStore((s) => s.redo);
  const resetSegmentToDefault = useStudioStore((s) => s.resetSegmentToDefault);
  const setConflictBanner = useStudioStore((s) => s.setConflictBanner);
  const toggleSafeZones = useStudioStore((s) => s.toggleSafeZones);
  const toggleTracks = useStudioStore((s) => s.toggleTracks);
  const toggleNeedsReviewOnly = useStudioStore((s) => s.toggleNeedsReviewOnly);
  const markSaved = useStudioStore((s) => s.markSaved);
  const buildUpdatePayload = useStudioStore((s) => s.buildUpdatePayload);
  const resetStudio = useStudioStore((s) => s.resetStudio);

  const [activeView, setActiveView] = useState<StudioView>("edit");
  const [loadingJob, setLoadingJob] = useState(true);
  const [fatalError, setFatalError] = useState<{ status: number; message: string } | null>(null);
  const [events, setEvents] = useState<JobEventPayload[]>([]);
  const [connectionState, setConnectionState] = useState<ConnectionState>("closed");

  const [isSaving, setIsSaving] = useState(false);
  const [isRendering, setIsRendering] = useState(false);
  const [isCancelling, setIsCancelling] = useState(false);
  const [isRetrying, setIsRetrying] = useState(false);

  const [downloadInfo, setDownloadInfo] = useState<DownloadResponse | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [isLoadingDownload, setIsLoadingDownload] = useState(false);
  const [isDownloading, setIsDownloading] = useState(false);

  // Queue / modal / details UI state
  const [adjustOpen, setAdjustOpen] = useState(false);
  const [renderWarningOpen, setRenderWarningOpen] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);

  // Video playback state (editor)
  const videoRef = useRef<HTMLVideoElement>(null);
  const lastInputModalityRef = useRef<"pointer" | "keyboard">("pointer");
  const initialQueueSeekPendingRef = useRef(false);
  const baselineBySegRef = useRef<Map<string, ShotDecision>>(new Map());
  const solveAbortRef = useRef<AbortController | null>(null);

  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [muted, setMuted] = useState(true);
  const [volume, setVolume] = useState(0.85);
  const [playbackRate, setPlaybackRate] = useState(1);
  const [loopShot, setLoopShot] = useState(false);

  const fps = mediaProfile ? mediaProfile.target_fps_num / mediaProfile.target_fps_den : 30;
  const duration = mediaProfile?.duration_sec ?? videoRef.current?.duration ?? 0;
  const segments = useMemo(() => edl?.segments ?? [], [edl?.segments]);
  const selectedIndex = segments.findIndex((s) => s.segment_id === selectedSegmentId);
  const selectedSegment = selectedIndex >= 0 ? segments[selectedIndex] : (segments[0] ?? null);
  const resolvedSegmentIndex = selectedIndex >= 0 ? selectedIndex : 0;

  const selectedShotTracks = useMemo(
    () =>
      selectedSegment ? trackSummaries.filter((t) => t.shot_id === selectedSegment.shot_id) : [],
    [selectedSegment, trackSummaries],
  );

  // Stable baseline per segment so review alternatives don't shuffle while toggling 1-3
  const reviewAlternatives = useMemo<ReviewAlternative[]>(() => {
    if (!selectedSegment) return [];
    let baseline = baselineBySegRef.current.get(selectedSegment.segment_id);
    if (!baseline) {
      const fromInitial = initialEdl?.segments.find(
        (s) => s.segment_id === selectedSegment.segment_id,
      );
      baseline = fromInitial ? structuredClone(fromInitial) : structuredClone(selectedSegment);
      baselineBySegRef.current.set(selectedSegment.segment_id, baseline);
    }
    return buildReviewAlternatives(baseline, selectedShotTracks);
  }, [initialEdl, selectedSegment, selectedShotTracks]);

  // Track pointer vs keyboard (Tab) focus navigation globally (Item 10)
  useEffect(() => {
    if (!job) {
      document.title = "Reframe Studio";
      return;
    }
    document.title = STREAMING_STATUSES.has(job.status)
      ? `${job.progress_pct}% · ${job.title}`
      : `${job.title} · Reframe Studio`;
  }, [job]);

  useEffect(() => {
    const onPointerDown = () => {
      lastInputModalityRef.current = "pointer";
    };
    const onKeyDownCapture = (e: KeyboardEvent) => {
      if (e.key === "Tab") {
        lastInputModalityRef.current = "keyboard";
      }
    };
    window.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("keydown", onKeyDownCapture, true);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("keydown", onKeyDownCapture, true);
    };
  }, []);

  const hydrateEdl = useCallback(
    async (id: string, preserveDirty = false, signal?: AbortSignal) => {
      try {
        const res = await getEdl(id, { signal });
        if (preserveDirty) {
          refreshSignedUrls(res.data, res.etag);
        } else {
          baselineBySegRef.current.clear();
          loadEdlPayload(res.data, res.etag);
          const state = useStudioStore.getState();
          const activeSeg = state.edl?.segments.find(
            (s) => s.segment_id === state.selectedSegmentId,
          );
          if (state.reviewMode === "queue" && activeSeg) {
            setLoopShot(true);
            setAdjustOpen(false);
            setCurrentTime(activeSeg.start_time);
            initialQueueSeekPendingRef.current = true;
            if (videoRef.current && videoRef.current.readyState >= 1) {
              videoRef.current.currentTime = activeSeg.start_time;
              initialQueueSeekPendingRef.current = false;
            }
          } else {
            setLoopShot(false);
          }
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (err instanceof ApiError && err.status === 404) return;
        pushToast("error", "Could not load framing plan.");
      }
    },
    [loadEdlPayload, pushToast, refreshSignedUrls],
  );

  const hydrateDownload = useCallback(async (id: string, signal?: AbortSignal) => {
    setIsLoadingDownload(true);
    setDownloadError(null);
    try {
      const info = await getDownload(id, { signal });
      setDownloadInfo(info);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setDownloadError(
        err instanceof Error ? err.message : "Could not fetch the exported video link.",
      );
    } finally {
      setIsLoadingDownload(false);
    }
  }, []);

  // Initial job hydration on jobId change
  useEffect(() => {
    if (!jobId) return;
    resetStudio();
    baselineBySegRef.current.clear();
    setEvents([]);
    setDownloadInfo(null);
    setDownloadError(null);
    setFatalError(null);
    setDetailsOpen(false);
    setRenderWarningOpen(false);
    setAdjustOpen(false);
    setLoadingJob(true);

    const controller = new AbortController();
    void (async () => {
      try {
        const detail = await getJob(jobId, controller.signal);
        setJob(detail);
        setActiveView(detail.status === "COMPLETED" ? "export" : "edit");
        if (detail.active_edl_version >= 1) {
          await hydrateEdl(jobId, false, controller.signal);
        }
        if (detail.status === "COMPLETED" || detail.last_good_render_run) {
          await hydrateDownload(jobId, controller.signal);
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (err instanceof ApiError) {
          setFatalError({ status: err.status, message: err.detail });
        } else {
          setFatalError({ status: 500, message: "Could not open this project." });
        }
      } finally {
        setLoadingJob(false);
      }
    })();

    return () => {
      controller.abort();
      solveAbortRef.current?.abort();
      resetStudio();
    };
  }, [hydrateDownload, hydrateEdl, jobId, resetStudio, setJob]);

  // Subscribe to live job updates while processing
  const jobStatus = job?.status;
  useEffect(() => {
    if (!jobId || !jobStatus || !STREAMING_STATUSES.has(jobStatus)) {
      setConnectionState("closed");
      return;
    }

    const unsubscribe = subscribeJobEvents({
      jobId,
      onStateChange: setConnectionState,
      onEvent: (ev) => {
        setEvents((prev) => (prev.some((p) => p.seq === ev.seq) ? prev : [...prev, ev]));
        const curr = useStudioStore.getState().job;
        if (curr) {
          setJob({
            ...curr,
            status: ev.status,
            progress_pct: ev.progress_pct,
            checkpoint_stage: ev.stage,
            updated_at: ev.created_at,
          });
        }

        if (ev.status === "AWAITING_AUDIT") {
          void getJob(jobId).then((fresh) => {
            setJob(fresh);
            setActiveView("edit");
            void hydrateEdl(jobId);
          });
        } else if (ev.status === "COMPLETED") {
          void getJob(jobId).then((fresh) => {
            setJob(fresh);
            setActiveView("export");
            void hydrateDownload(jobId);
            if (!useStudioStore.getState().edl) void hydrateEdl(jobId);
          });
        } else if (ev.status === "FAILED" || ev.status === "CANCELLED") {
          void getJob(jobId).then((fresh) => setJob(fresh));
        }
      },
      onPolledJob: (fresh) => {
        setJob(fresh);
        if (fresh.status === "AWAITING_AUDIT") {
          setActiveView("edit");
          void hydrateEdl(jobId);
        } else if (fresh.status === "COMPLETED") {
          setActiveView("export");
          void hydrateDownload(jobId);
        }
      },
      onFatalError: (status) => {
        setFatalError({
          status,
          message:
            status === 401
              ? "Your session expired. Reload to sign in again."
              : "Project not found or access denied.",
        });
      },
    });

    return unsubscribe;
  }, [hydrateDownload, hydrateEdl, jobId, jobStatus, setJob]);

  // Auto-refresh 15-minute signed URLs 3 minutes before expiry (preserves dirty edits)
  useEffect(() => {
    if (!jobId || !signedExpiresAt) return;
    const expMs = Date.parse(signedExpiresAt);
    if (!Number.isFinite(expMs)) return;
    const delayMs = Math.max(15_000, expMs - Date.now() - 3 * 60 * 1000);
    const timer = setTimeout(() => {
      void hydrateEdl(jobId, true);
    }, delayMs);
    return () => clearTimeout(timer);
  }, [hydrateEdl, jobId, signedExpiresAt]);

  // Warn before unloading tab when unsaved changes exist
  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  // Item 2: Debounced (250ms) live preview solve with AbortController for unsaved edits
  const needsSolve = segmentNeedsServerSolve(selectedSegment);
  const solveSegmentId = selectedSegment?.segment_id ?? null;
  const solveKey =
    needsSolve && selectedSegment && edl
      ? [
          selectedSegment.segment_id,
          selectedSegment.framing_mode,
          selectedSegment.primary_track_id ?? "",
          selectedSegment.secondary_track_id ?? "",
          selectedSegment.smoothing_preset,
          edl.target_aspect,
        ].join("|")
      : null;

  useEffect(() => {
    solveAbortRef.current?.abort();
    solveAbortRef.current = null;

    if (!solveKey || !jobId || !solveSegmentId) {
      if (solveSegmentId) {
        setSegmentSolving(solveSegmentId, false);
      }
      return;
    }

    const state = useStudioStore.getState();
    const activePlan = state.edl;
    const seg = activePlan?.segments.find((s) => s.segment_id === solveSegmentId);
    if (!activePlan || !seg) return;

    const segId = seg.segment_id;
    const snapshotMode = seg.framing_mode;
    const snapshotPrimary = seg.primary_track_id;
    const snapshotSecondary = seg.secondary_track_id;
    const snapshotSmoothing = seg.smoothing_preset;
    const targetAspect = activePlan.target_aspect;
    const patch = toEdlShotPatch(seg);

    setSegmentSolving(segId, true);
    const controller = new AbortController();
    solveAbortRef.current = controller;

    const timer = window.setTimeout(() => {
      void solveEdlShot(
        jobId,
        {
          target_aspect: targetAspect,
          segment: patch,
        },
        controller.signal,
      )
        .then((res) => {
          if (controller.signal.aborted) return;
          const latest = useStudioStore
            .getState()
            .edl?.segments.find((s) => s.segment_id === segId);
          if (
            latest &&
            latest.framing_mode === snapshotMode &&
            latest.primary_track_id === snapshotPrimary &&
            latest.secondary_track_id === snapshotSecondary &&
            latest.smoothing_preset === snapshotSmoothing
          ) {
            setSegmentPreviewPath(segId, res.preview_path);
          }
          setSegmentSolving(segId, false);
        })
        .catch((err) => {
          if (err instanceof DOMException && err.name === "AbortError") return;
          setSegmentSolving(segId, false);
        });
    }, 250);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
      setSegmentSolving(segId, false);
    };
  }, [jobId, setSegmentPreviewPath, setSegmentSolving, solveKey, solveSegmentId]);

  // Sync audio & playback rate to shared video element
  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    video.muted = !(mediaProfile?.has_audio ?? true) || muted;
    video.volume = volume;
    video.playbackRate = playbackRate;
  }, [mediaProfile?.has_audio, muted, playbackRate, volume]);

  const seekTo = useCallback(
    (timeSec: number) => {
      const clamped = Math.min(duration > 0 ? duration : timeSec, Math.max(0, timeSec));
      if (videoRef.current) {
        videoRef.current.currentTime = clamped;
      }
      setCurrentTime(clamped);
    },
    [duration],
  );

  const handleUserSeek = useCallback(
    (timeSec: number) => {
      seekTo(timeSec);
      const active = findActiveSegment(segments, timeSec);
      if (active && active.segment_id !== selectedSegment?.segment_id) {
        if (
          reviewMode === "queue" &&
          !active.needs_review &&
          unreviewedFlaggedSegments.length > 0
        ) {
          pauseQueueForSegment(active.segment_id);
          setLoopShot(false);
        } else {
          selectSegment(active.segment_id);
        }
      }
    },
    [
      pauseQueueForSegment,
      reviewMode,
      seekTo,
      segments,
      selectSegment,
      selectedSegment?.segment_id,
      unreviewedFlaggedSegments.length,
    ],
  );

  const playVideo = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    const result = video.play();
    if (result && typeof result.then === "function") {
      void result.then(() => setIsPlaying(true)).catch(() => setIsPlaying(false));
    } else {
      setIsPlaying(!video.paused);
    }
  }, []);

  const pauseVideo = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    video.pause();
    setIsPlaying(false);
  }, []);

  const togglePlay = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) {
      playVideo();
    } else {
      pauseVideo();
    }
  }, [pauseVideo, playVideo]);

  const handleTimeTick = useCallback(
    (t: number) => {
      setCurrentTime(t);
      const video = videoRef.current;
      if (!video || video.paused) return;

      if (loopShot && selectedSegment) {
        if (t >= selectedSegment.end_time - 0.02 || t < selectedSegment.start_time - 0.1) {
          video.currentTime = selectedSegment.start_time;
        }
        return;
      }

      const active = findActiveSegment(segments, t);
      if (active && active.segment_id !== selectedSegmentId) {
        selectSegment(active.segment_id);
      }
    },
    [loopShot, segments, selectSegment, selectedSegment, selectedSegmentId],
  );

  const handleLoadedMetadata = useCallback(() => {
    if (initialQueueSeekPendingRef.current && selectedSegment) {
      initialQueueSeekPendingRef.current = false;
      seekTo(selectedSegment.start_time);
    }
  }, [seekTo, selectedSegment]);

  const handleSelectSegment = useCallback(
    (seg: ShotDecision) => {
      if (reviewMode === "queue" && !seg.needs_review && unreviewedFlaggedSegments.length > 0) {
        pauseQueueForSegment(seg.segment_id);
        setLoopShot(false);
      } else {
        selectSegment(seg.segment_id);
      }
      seekTo(seg.start_time);
    },
    [pauseQueueForSegment, reviewMode, seekTo, selectSegment, unreviewedFlaggedSegments.length],
  );

  const handleReturnToQueue = useCallback(() => {
    const target = returnToQueue();
    if (target) {
      setLoopShot(true);
      setAdjustOpen(false);
      seekTo(target.start_time);
    }
  }, [returnToQueue, seekTo]);

  const handleStepShot = useCallback(
    (delta: number) => {
      if (
        (reviewMode === "queue" || needsReviewOnly) &&
        flaggedSegments.length > 0 &&
        (delta === 1 || delta === -1)
      ) {
        const target = stepQueue(delta);
        if (target) {
          seekTo(target.start_time);
        }
        return;
      }
      if (segments.length === 0) return;
      const currIdx = Math.max(
        0,
        segments.findIndex((s) => s.segment_id === selectedSegment?.segment_id),
      );
      const nextIdx = Math.max(0, Math.min(segments.length - 1, currIdx + delta));
      handleSelectSegment(segments[nextIdx]);
    },
    [
      flaggedSegments.length,
      handleSelectSegment,
      needsReviewOnly,
      reviewMode,
      seekTo,
      segments,
      selectedSegment?.segment_id,
      stepQueue,
    ],
  );

  const handleStepFrame = useCallback(
    (deltaFrames: number) => {
      if (videoRef.current && !videoRef.current.paused) {
        pauseVideo();
      }
      seekTo((videoRef.current?.currentTime ?? currentTime) + deltaFrames / fps);
    },
    [currentTime, fps, pauseVideo, seekTo],
  );

  const handleSplit = useCallback(() => {
    if (!selectedSegment) return;
    const t = videoRef.current?.currentTime ?? currentTime;
    const ok = splitSegmentAtTime(selectedSegment.segment_id, t);
    if (!ok) {
      pushToast("warning", "Move the playhead at least 0.25s inside the shot to split.");
    }
  }, [currentTime, pushToast, selectedSegment, splitSegmentAtTime]);

  const handleMerge = useCallback(() => {
    if (!selectedSegment) return;
    const ok = mergeWithNextSegment(selectedSegment.segment_id);
    if (ok) {
      pushToast("info", "Merged shot with the next shot.");
    }
  }, [mergeWithNextSegment, pushToast, selectedSegment]);

  const handleUndo = useCallback(() => {
    const prevSelected = useStudioStore.getState().selectedSegmentId;
    undo();
    const after = useStudioStore.getState();
    if (after.selectedSegmentId && after.selectedSegmentId !== prevSelected) {
      const target = after.edl?.segments.find((s) => s.segment_id === after.selectedSegmentId);
      if (target) {
        if (target.needs_review && !target.reviewed) {
          setReviewMode("queue");
          setLoopShot(true);
        }
        seekTo(target.start_time);
      }
    }
  }, [seekTo, setReviewMode, undo]);

  const handleSaveEdl = useCallback(
    async (options?: { silent?: boolean }): Promise<number | null> => {
      if (!jobId) return edl?.edl_version ?? null;
      const latestState = useStudioStore.getState();
      const activeEtag = latestState.etag;
      if (!activeEtag) return latestState.edl?.edl_version ?? null;
      const payload = buildUpdatePayload();
      if (!payload) return null;

      setIsSaving(true);
      try {
        const saved = await updateEdl(jobId, payload, activeEtag);
        markSaved(saved.data, saved.etag);
        if (!options?.silent) {
          pushToast("success", "Saved");
        }
        return saved.data.edl.edl_version;
      } catch (err) {
        if (err instanceof ApiError && err.status === 409) {
          setConflictBanner(
            "A newer version was saved elsewhere. Load the latest version before saving.",
          );
          pushToast("warning", "A newer version was saved elsewhere.");
        } else {
          pushToast("error", err instanceof Error ? err.message : "Could not save changes.");
        }
        return null;
      } finally {
        setIsSaving(false);
      }
    },
    [buildUpdatePayload, edl?.edl_version, jobId, markSaved, pushToast, setConflictBanner],
  );

  const handleSelectAlternative = useCallback(
    (alt: ReviewAlternative, cachedPath?: PreviewPathPoint[]) => {
      if (!selectedSegment) return;
      const patch: Partial<ShotDecision> = {
        framing_mode: alt.mode,
        primary_track_id: alt.primaryTrackId,
        secondary_track_id: alt.secondaryTrackId,
      };
      if (cachedPath && cachedPath.length > 0) {
        patch.preview_path = cachedPath;
      }
      updateSegment(selectedSegment.segment_id, patch);
    },
    [selectedSegment, updateSegment],
  );

  const handleApproveAndNext = useCallback(() => {
    const result = approveAndNext();
    if (result.nextSegmentId) {
      const nextSeg = useStudioStore
        .getState()
        .edl?.segments.find((s) => s.segment_id === result.nextSegmentId);
      if (nextSeg) {
        setLoopShot(true);
        setAdjustOpen(false);
        seekTo(nextSeg.start_time);
      }
    } else if (result.queueCompleted) {
      setAdjustOpen(false);
      if (useStudioStore.getState().dirty) {
        void handleSaveEdl();
      }
    }
  }, [approveAndNext, handleSaveEdl, seekTo]);

  const handleWatchFromStart = useCallback(() => {
    setLoopShot(false);
    seekTo(0);
    playVideo();
  }, [playVideo, seekTo]);

  const executeRender = useCallback(async () => {
    if (!jobId || !edl) return;
    setIsRendering(true);
    try {
      let versionToRender = edl.edl_version;
      if (useStudioStore.getState().dirty) {
        const savedVersion = await handleSaveEdl({ silent: true });
        if (savedVersion === null) return;
        versionToRender = savedVersion;
      }
      await triggerRender(jobId, {
        edl_version: versionToRender,
        target_aspect: edl.target_aspect,
        smoothing_preset: edl.smoothing_preset,
      });
      const fresh = await getJob(jobId);
      setJob(fresh);
      if (fresh.status === "COMPLETED") {
        setActiveView("export");
        void hydrateDownload(jobId);
      } else {
        setActiveView("edit");
      }
      pushToast("info", "Render started");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Could not start render.");
    } finally {
      setIsRendering(false);
    }
  }, [edl, handleSaveEdl, hydrateDownload, jobId, pushToast, setJob]);

  const handleTriggerRender = useCallback(async () => {
    if (!jobId || !edl) return;
    if (unreviewedFlaggedSegments.length > 0) {
      setRenderWarningOpen(true);
      return;
    }
    await executeRender();
  }, [edl, executeRender, jobId, unreviewedFlaggedSegments.length]);

  const handleCancel = useCallback(async () => {
    if (!jobId) return;
    setIsCancelling(true);
    try {
      await cancelJob(jobId);
      const fresh = await getJob(jobId);
      setJob(fresh);
      pushToast("info", "Job cancelled.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Could not cancel job.");
    } finally {
      setIsCancelling(false);
    }
  }, [jobId, pushToast, setJob]);

  const handleRetry = useCallback(async () => {
    if (!jobId) return;
    setIsRetrying(true);
    try {
      const res = await retryJob(jobId);
      const fresh = await getJob(jobId);
      setJob(fresh);
      if (fresh.status === "COMPLETED") {
        setActiveView("export");
      } else {
        setActiveView("edit");
      }
      pushToast("info", `Retrying from ${formatStageLabel(res.resumed_from_stage).toLowerCase()}.`);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Could not retry job.");
    } finally {
      setIsRetrying(false);
    }
  }, [jobId, pushToast, setJob]);

  const handleFreshDownload = useCallback(async () => {
    if (!jobId) return;
    setIsDownloading(true);
    try {
      const fresh = await getDownload(jobId);
      setDownloadInfo(fresh);
      const anchor = document.createElement("a");
      anchor.href = fresh.download_url;
      anchor.download = fresh.filename;
      anchor.rel = "noopener noreferrer";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      pushToast("success", `Downloading ${fresh.filename}`);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Download failed.");
    } finally {
      setIsDownloading(false);
    }
  }, [jobId, pushToast]);

  const isEditSurfaceVisible = Boolean(
    job &&
      !ANALYSIS_STATUSES.has(job.status) &&
      (activeView === "edit" || RENDER_ACTIVE_STATUSES.has(job.status)) &&
      edl,
  );

  const isQueueInteractive =
    reviewMode === "queue" &&
    reviewProgress.total > 0 &&
    reviewProgress.remaining > 0 &&
    !adjustOpen;

  // Keyboard shortcuts (Item 6 Queue keys + Item 10 Space/Tab & J/K/L)
  useEffect(() => {
    if (!isEditSurfaceVisible || renderWarningOpen || detailsOpen) return;

    const onKeyDown = (e: KeyboardEvent) => {
      if (isTextEntryElement(e.target)) return;

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) redo();
        else handleUndo();
        return;
      }

      if (e.key === " ") {
        if (lastInputModalityRef.current === "keyboard" && isActivatableControl(e.target)) {
          return;
        }
        e.preventDefault();
        togglePlay();
        return;
      }

      if (e.key === "Enter" && isQueueInteractive) {
        if (lastInputModalityRef.current === "keyboard" && isActivatableControl(e.target)) {
          return;
        }
        e.preventDefault();
        handleApproveAndNext();
        return;
      }

      if ((e.key === "e" || e.key === "E") && reviewMode === "queue" && reviewProgress.total > 0) {
        e.preventDefault();
        setAdjustOpen((prev) => !prev);
        return;
      }

      if (e.key === "k" || e.key === "K") {
        e.preventDefault();
        pauseVideo();
        setPlaybackRate(1);
        return;
      }

      if (e.key === "l" || e.key === "L") {
        e.preventDefault();
        const video = videoRef.current;
        if (!video || video.paused) {
          setPlaybackRate(1);
          playVideo();
        } else {
          setPlaybackRate((curr) => {
            const idx = FORWARD_RATES.findIndex((r) => r > curr);
            return idx >= 0 ? FORWARD_RATES[idx] : FORWARD_RATES[FORWARD_RATES.length - 1];
          });
        }
        return;
      }

      if (e.key === "j" || e.key === "J") {
        e.preventDefault();
        pauseVideo();
        setPlaybackRate(1);
        const nowT = videoRef.current?.currentTime ?? currentTime;
        seekTo(Math.max(0, nowT - 1));
        return;
      }

      const targetEl = e.target instanceof HTMLElement ? e.target : null;
      const isSliderOrRuler =
        isRangeInputElement(e.target) || targetEl?.getAttribute("data-timeline-ruler") === "true";

      switch (e.key) {
        case "ArrowLeft":
          if (isSliderOrRuler) return;
          e.preventDefault();
          handleStepFrame(-1);
          break;
        case "ArrowRight":
          if (isSliderOrRuler) return;
          e.preventDefault();
          handleStepFrame(1);
          break;
        case "ArrowUp":
          if (isRangeInputElement(e.target)) return;
          e.preventDefault();
          handleStepShot(-1);
          break;
        case "ArrowDown":
          if (isRangeInputElement(e.target)) return;
          e.preventDefault();
          handleStepShot(1);
          break;
        case "m":
        case "M":
          if (mediaProfile?.has_audio !== false) setMuted((m) => !m);
          break;
        case "s":
        case "S":
          handleSplit();
          break;
        case "r":
        case "R":
          if (selectedSegment) {
            updateSegment(selectedSegment.segment_id, { reviewed: !selectedSegment.reviewed });
          }
          break;
        case "0":
          if (selectedSegment) {
            const nextMode =
              selectedSegment.framing_mode === "FIT_WIDTH_BLUR_PAD"
                ? "STATIC_CENTER"
                : "FIT_WIDTH_BLUR_PAD";
            updateSegment(selectedSegment.segment_id, {
              framing_mode: nextMode,
              primary_track_id: null,
              secondary_track_id: null,
            });
          }
          break;
        default:
          if (isQueueInteractive && /^[1-3]$/.test(e.key)) {
            const idx = Number.parseInt(e.key, 10) - 1;
            const alt = reviewAlternatives[idx];
            if (alt) {
              e.preventDefault();
              handleSelectAlternative(alt, alt.previewPath);
            }
          } else if (!isQueueInteractive && /^[1-9]$/.test(e.key) && selectedSegment) {
            const idx = Number.parseInt(e.key, 10) - 1;
            const target = selectedShotTracks[idx];
            if (target) {
              updateSegment(selectedSegment.segment_id, {
                framing_mode: "TRACK_SUBJECT",
                primary_track_id: target.track_id,
                secondary_track_id: null,
              });
            }
          }
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    currentTime,
    detailsOpen,
    handleApproveAndNext,
    handleSelectAlternative,
    handleSplit,
    handleStepFrame,
    handleStepShot,
    handleUndo,
    isEditSurfaceVisible,
    isQueueInteractive,
    mediaProfile?.has_audio,
    pauseVideo,
    playVideo,
    redo,
    renderWarningOpen,
    reviewAlternatives,
    reviewMode,
    reviewProgress.total,
    seekTo,
    selectedSegment,
    selectedShotTracks,
    togglePlay,
    updateSegment,
  ]);

  if (loadingJob) {
    return (
      <div className="flex h-dvh items-center justify-center bg-bg text-fg-muted gap-2 text-xs">
        <Loader2 className="h-4 w-4 animate-spin text-status-analyzing" aria-hidden="true" />
        <span>Loading studio...</span>
      </div>
    );
  }

  if (fatalError || !job) {
    const friendly = formatFriendlyError({
      status: fatalError?.status,
      message: fatalError?.message,
    });
    return (
      <div className="flex h-dvh items-center justify-center bg-bg p-6">
        <div
          role="alert"
          className="max-w-md w-full rounded-lg border border-status-error/40 bg-surface p-6 space-y-4"
        >
          <div className="flex items-start gap-3">
            <AlertTriangle className="h-5 w-5 text-status-error shrink-0" aria-hidden="true" />
            <div className="space-y-1">
              <h1 className="text-sm font-semibold text-fg">{friendly.summary}</h1>
              <p className="text-xs text-fg-secondary">
                {friendly.reassurance} {friendly.action}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {fatalError?.status === 401 ? (
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="min-h-8 rounded-md bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-fg hover:bg-accent-hover"
              >
                Reload to sign in
              </button>
            ) : null}
            <Link
              to="/"
              className="inline-flex min-h-8 items-center rounded-md border border-border-strong bg-surface-elevated px-3.5 py-1.5 text-xs font-medium text-fg hover:bg-white/10"
            >
              Back to projects
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const isUploadOrAnalysis = ANALYSIS_STATUSES.has(job.status);
  const isRenderActive = RENDER_ACTIVE_STATUSES.has(job.status);
  const isFullPageProgress =
    isUploadOrAnalysis || ((job.status === "FAILED" || job.status === "CANCELLED") && !edl);
  const showViewSwitcher = !isFullPageProgress && Boolean(edl);

  const hasExportReady = job.status === "COMPLETED" || Boolean(job.last_good_render_run);
  const exportDisabled = !hasExportReady || isRenderActive;
  const exportDisabledReason = isRenderActive
    ? "Export will open once the render finishes"
    : "Render the video first to view the export";

  const connectionNotice = formatConnectionState(connectionState);

  const canSplit = Boolean(
    selectedSegment &&
      currentTime - selectedSegment.start_time >= 0.25 &&
      selectedSegment.end_time - currentTime >= 0.25,
  );
  const canMerge = selectedIndex >= 0 && selectedIndex < segments.length - 1;
  const unreviewedCount = unreviewedFlaggedSegments.length;

  const inlineError = job.status === "FAILED" && edl ? formatFriendlyError(job.error) : null;

  return (
    <>
      {/* Item 20: Narrow Screen (<768px) Fallback Card */}
      <div className="flex md:hidden min-h-dvh w-full items-center justify-center bg-bg p-6">
        <div className="w-full max-w-sm rounded-lg border border-border-strong bg-surface p-6 text-center space-y-4">
          <div className="mx-auto flex h-11 w-11 items-center justify-center rounded-md border border-border-strong bg-surface-elevated text-fg-secondary">
            <Monitor className="h-5 w-5" aria-hidden="true" />
          </div>
          <div className="space-y-1.5">
            <p className="text-sm font-semibold text-fg">Open this project on a larger screen</p>
            <p className="text-xs leading-relaxed text-fg-muted">
              Reviewing shots and adjusting framing requires a tablet or desktop screen.
            </p>
          </div>
          <Link
            to="/"
            className="inline-flex min-h-9 w-full items-center justify-center gap-1.5 rounded-md bg-accent px-4 py-2 text-xs font-medium text-accent-fg hover:bg-accent-hover transition-colors"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            Back to projects
          </Link>
        </div>
      </div>

      {/* Desktop / Tablet Studio Shell (>=768px) */}
      <div className="hidden md:flex h-dvh flex-col overflow-hidden bg-bg text-fg">
        {/* Compact Studio Header (no duplicate Progress tab) */}
        <header className="relative flex h-11 shrink-0 items-center justify-between gap-3 border-b border-border bg-surface px-3">
          <div className="flex items-center gap-2.5 min-w-0">
            <Link
              to="/"
              aria-label="Back to Projects Dashboard"
              className="inline-flex min-h-7 items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-fg-muted hover:bg-surface-elevated hover:text-fg transition-colors"
            >
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Projects</span>
            </Link>
            <span className="text-fg-subtle" aria-hidden="true">
              /
            </span>
            <h1 className="truncate text-[13px] font-medium text-fg">{job.title}</h1>
            <JobStatusPill status={job.status} />
            {dirty && (
              <span
                title="Unsaved changes"
                className="h-2 w-2 rounded-full bg-status-warning shrink-0"
              />
            )}
            {connectionNotice && (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-status-warning/40 bg-status-warning/15 px-2 py-0.5 text-xs font-medium text-status-warning">
                <span className="h-1.5 w-1.5 rounded-full bg-status-warning" aria-hidden="true" />
                {connectionNotice}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {showViewSwitcher && (
              <nav aria-label="Studio views" className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setActiveView("edit")}
                  aria-current={activeView === "edit" || isRenderActive ? "page" : undefined}
                  className={cn(
                    "inline-flex min-h-7 items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors",
                    activeView === "edit" || isRenderActive
                      ? "bg-surface-elevated text-fg border border-border-strong"
                      : "text-fg-muted hover:text-fg",
                  )}
                >
                  <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                  Edit
                </button>
                <button
                  type="button"
                  disabled={exportDisabled}
                  title={exportDisabled ? exportDisabledReason : "View exported video"}
                  onClick={() => {
                    setActiveView("export");
                    if (!downloadInfo && jobId) {
                      void hydrateDownload(jobId);
                    }
                  }}
                  aria-current={activeView === "export" && !isRenderActive ? "page" : undefined}
                  className={cn(
                    "inline-flex min-h-7 items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed",
                    activeView === "export" && !isRenderActive
                      ? "bg-surface-elevated text-fg border border-border-strong"
                      : "text-fg-muted hover:text-fg",
                  )}
                >
                  <Film className="h-3.5 w-3.5" aria-hidden="true" />
                  Export
                </button>
              </nav>
            )}

            <button
              type="button"
              onClick={() => setDetailsOpen((open) => !open)}
              aria-expanded={detailsOpen}
              className={cn(
                "inline-flex min-h-7 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors",
                detailsOpen
                  ? "border-accent bg-accent/15 text-fg"
                  : "border-border-strong bg-surface-elevated text-fg-secondary hover:text-fg",
              )}
            >
              <Info className="h-3.5 w-3.5" aria-hidden="true" />
              Details
            </button>
          </div>
        </header>

        {/* Details Drawer (raw event log & technical diagnostics hidden here by default) */}
        {detailsOpen && (
          <section
            aria-label="Project details"
            className="border-b border-border bg-surface-elevated px-4 py-3 space-y-2.5 shrink-0"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-3 text-xs text-fg-secondary">
                <span className="font-mono">ID: {job.job_id}</span>
                <span>{formatVersionLabel(Math.max(1, job.active_edl_version))}</span>
                <span>Aspect: {job.target_aspect}</span>
                {job.checkpoint_stage && (
                  <span className="font-mono text-fg-muted">Stage: {job.checkpoint_stage}</span>
                )}
              </div>
              <button
                type="button"
                onClick={() => setDetailsOpen(false)}
                aria-label="Close details"
                className="inline-flex h-7 w-7 items-center justify-center rounded-md text-fg-muted hover:bg-surface hover:text-fg"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>

            {job.error && (
              <div className="rounded-md border border-status-error/30 bg-bg px-3 py-2 font-mono text-[11px] text-fg-secondary">
                {job.error.code ? `[${job.error.code}] ` : ""}
                {job.error.message}
              </div>
            )}

            <div className="rounded-md border border-border bg-bg p-2.5 max-h-40 overflow-y-auto custom-scrollbar font-mono text-[11px] space-y-1">
              {events.length === 0 ? (
                <p className="text-fg-muted">No technical events recorded in this session.</p>
              ) : (
                events.map((ev) => (
                  <div key={ev.seq} className="flex items-start gap-2.5">
                    <span className="tabular-nums text-fg-muted shrink-0">
                      {formatEventClock(ev.created_at)}
                    </span>
                    <span className="tabular-nums text-status-analyzing shrink-0 w-9 text-right">
                      {ev.progress_pct}%
                    </span>
                    <span className="text-fg-secondary shrink-0">{ev.stage}</span>
                    <span
                      className={cn(
                        "break-words",
                        ev.event_type === "job_error" ? "text-status-error" : "text-fg-muted",
                      )}
                    >
                      {ev.message}
                    </span>
                  </div>
                ))
              )}
            </div>
          </section>
        )}

        {/* Full-Page Analysis / Upload / Early Failure View (no tabs) */}
        {isFullPageProgress ? (
          <AnalysisProgressPanel
            job={job}
            events={events}
            connectionState={connectionState}
            isCancelling={isCancelling}
            isRetrying={isRetrying}
            onCancel={handleCancel}
            onRetry={handleRetry}
            onViewLastGoodRender={
              job.last_good_render_run
                ? () => {
                    setActiveView("export");
                    if (!downloadInfo && jobId) void hydrateDownload(jobId);
                  }
                : undefined
            }
          />
        ) : activeView === "export" && !isRenderActive ? (
          <ExportComparePanel
            job={job}
            edl={edl}
            signedSourceUrl={signedSourceUrl}
            mediaProfile={mediaProfile}
            downloadInfo={downloadInfo}
            downloadError={downloadError}
            isLoadingDownload={isLoadingDownload}
            isDownloading={isDownloading}
            events={events}
            connectionState={connectionState}
            isCancelling={isCancelling}
            isRetrying={isRetrying}
            onRetryDownloadFetch={() => {
              if (jobId) void hydrateDownload(jobId);
            }}
            onFreshDownload={handleFreshDownload}
            onBackToEdit={() => setActiveView("edit")}
            onCancelRender={handleCancel}
            onRetryRender={handleRetry}
          />
        ) : (
          /* Edit Workspace (stays usable during active render with slim top banner!) */
          <div className="flex-1 min-h-0 flex flex-col overflow-hidden">
            {isRenderActive && (
              <RenderProgressBar
                job={job}
                renderVersion={job.latest_render_run?.edl_version ?? job.active_edl_version}
                connectionState={connectionState}
                isCancelling={isCancelling}
                onCancel={handleCancel}
              />
            )}

            {inlineError && (
              <div
                role="alert"
                className="flex flex-wrap items-center justify-between gap-3 border-b border-status-error/40 bg-status-error/10 px-4 py-2.5 shrink-0"
              >
                <div className="flex items-start gap-2.5 min-w-0">
                  <AlertTriangle
                    className="h-4 w-4 text-status-error shrink-0 mt-0.5"
                    aria-hidden="true"
                  />
                  <p className="text-xs text-fg-secondary">
                    <span className="font-medium text-fg">{inlineError.summary}</span>{" "}
                    {inlineError.reassurance} {inlineError.action}
                  </p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    disabled={isRetrying}
                    onClick={() => void handleRetry()}
                    className="inline-flex min-h-7 items-center gap-1.5 rounded-md bg-accent px-3 py-1 text-xs font-medium text-accent-fg hover:bg-accent-hover disabled:opacity-50"
                  >
                    <RefreshCw
                      className={cn("h-3.5 w-3.5", isRetrying && "animate-spin")}
                      aria-hidden="true"
                    />
                    {isRetrying ? "Retrying..." : "Try again"}
                  </button>
                  {job.last_good_render_run && (
                    <button
                      type="button"
                      onClick={() => {
                        setActiveView("export");
                        if (!downloadInfo && jobId) void hydrateDownload(jobId);
                      }}
                      className="min-h-7 rounded-md border border-border-strong bg-surface-elevated px-3 py-1 text-xs font-medium text-fg hover:bg-white/10"
                    >
                      View previous export
                    </button>
                  )}
                </div>
              </div>
            )}

            {job.status === "CANCELLED" && edl && (
              <output className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-surface-elevated px-4 py-2 shrink-0">
                <p className="text-xs text-fg-secondary">
                  The render was cancelled. Your edits are still saved.
                </p>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={isRetrying}
                    onClick={() => void handleRetry()}
                    className="min-h-7 rounded-md border border-border-strong bg-surface px-3 py-1 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-50"
                  >
                    Try again
                  </button>
                  {job.last_good_render_run && (
                    <button
                      type="button"
                      onClick={() => {
                        setActiveView("export");
                        if (!downloadInfo && jobId) void hydrateDownload(jobId);
                      }}
                      className="min-h-7 rounded-md border border-border-strong bg-surface px-3 py-1 text-xs font-medium text-fg hover:bg-white/10"
                    >
                      View previous export
                    </button>
                  )}
                </div>
              </output>
            )}

            <div className="flex-1 min-h-0 flex overflow-hidden">
              <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
                <DualStageCanvas
                  videoRef={videoRef}
                  signedSourceUrl={signedSourceUrl}
                  segments={segments}
                  selectedSegment={selectedSegment}
                  targetAspect={edl?.target_aspect ?? job.target_aspect}
                  tracks={trackSummaries}
                  mediaProfile={mediaProfile}
                  showTracks={showTracks}
                  showSafeZones={showSafeZones}
                  isSolvingPreview={isSolvingPreview}
                  onTimeTick={handleTimeTick}
                  onLoadedMetadata={handleLoadedMetadata}
                  onPlayStateChange={setIsPlaying}
                  onVideoError={() => {
                    if (jobId) void hydrateEdl(jobId, true);
                  }}
                  onBeginGesture={beginGesture}
                  onEndGesture={endGesture}
                  onSelectTrack={(trackId) => {
                    if (!selectedSegment) return;
                    updateSegment(selectedSegment.segment_id, {
                      framing_mode: "TRACK_SUBJECT",
                      primary_track_id: trackId,
                      secondary_track_id: null,
                    });
                  }}
                  onDragManualCrop={(cx, cy, timeSec) => {
                    if (!selectedSegment) return;
                    const t = Number.isFinite(timeSec)
                      ? timeSec
                      : (videoRef.current?.currentTime ?? currentTime);
                    editKeyframeAtPlayhead(selectedSegment.segment_id, t, fps, { cx, cy });
                  }}
                />

                <TransportBar
                  isPlaying={isPlaying}
                  currentTime={currentTime}
                  duration={duration}
                  hasAudio={mediaProfile?.has_audio ?? true}
                  muted={muted}
                  volume={volume}
                  playbackRate={playbackRate}
                  loopShot={loopShot}
                  showSafeZones={showSafeZones}
                  showTracks={showTracks}
                  onTogglePlay={togglePlay}
                  onSeek={handleUserSeek}
                  onStepFrame={handleStepFrame}
                  onStepShot={handleStepShot}
                  onToggleMute={() => setMuted((m) => !m)}
                  onVolumeChange={(v) => {
                    setVolume(v);
                    if (v > 0 && muted) setMuted(false);
                  }}
                  onRateChange={setPlaybackRate}
                  onToggleLoopShot={() => setLoopShot((l) => !l)}
                  onToggleSafeZones={toggleSafeZones}
                  onToggleTracks={toggleTracks}
                />

                <ShotTimeline
                  segments={segments}
                  selectedSegmentId={selectedSegment?.segment_id ?? null}
                  currentTime={currentTime}
                  duration={duration}
                  signedThumbnails={signedThumbnails}
                  thumbnailSheets={thumbnailSheets}
                  shotThumbnailTiles={shotThumbnailTiles}
                  needsReviewOnly={needsReviewOnly}
                  flaggedFirst={reviewMode === "queue"}
                  canSplit={canSplit}
                  canMerge={canMerge}
                  onSelectSegment={handleSelectSegment}
                  onSeek={handleUserSeek}
                  onToggleNeedsReview={toggleNeedsReviewOnly}
                  onSplit={handleSplit}
                  onMerge={handleMerge}
                />
              </div>

              <ShotInspector
                jobId={job.job_id}
                segment={selectedSegment}
                segmentIndex={resolvedSegmentIndex}
                plan={edl}
                tracks={trackSummaries}
                mediaProfile={mediaProfile}
                videoRef={videoRef}
                currentTime={currentTime}
                fps={fps}
                dirty={dirty}
                canUndo={undoStack.length > 0}
                canRedo={redoStack.length > 0}
                isSaving={isSaving}
                isRendering={isRendering}
                isCompletedJob={job.status === "COMPLETED"}
                conflictBanner={conflictBanner}
                reviewMode={reviewMode}
                reviewProgress={reviewProgress}
                alternatives={reviewAlternatives}
                adjustOpen={adjustOpen}
                onToggleAdjust={() => setAdjustOpen((open) => !open)}
                onApproveAndNext={handleApproveAndNext}
                onReturnToQueue={handleReturnToQueue}
                onSelectAlternative={handleSelectAlternative}
                onWatchFromStart={handleWatchFromStart}
                onUpdateSegment={updateSegment}
                onUpdateSegmentGesture={updateSegmentGesture}
                onBeginGesture={beginGesture}
                onEndGesture={endGesture}
                onEditKeyframeAtPlayhead={editKeyframeAtPlayhead}
                onAddKeyframeAtPlayhead={addKeyframeAtPlayhead}
                onSeek={seekTo}
                onResetSegment={resetSegmentToDefault}
                onUndo={handleUndo}
                onRedo={redo}
                onSave={async () => {
                  await handleSaveEdl();
                }}
                onRender={handleTriggerRender}
                onReloadLatest={async () => {
                  if (jobId) await hydrateEdl(jobId, false);
                }}
              />
            </div>
          </div>
        )}
      </div>

      {/* Item 13: Confirm Before Render When Flagged Shots Remain */}
      {renderWarningOpen && (
        <ConfirmDialog
          open
          title={
            unreviewedCount === 1
              ? "1 flagged shot is not reviewed"
              : `${unreviewedCount} flagged shots are not reviewed`
          }
          description="You can render now, or check them first."
          cancelLabel={unreviewedCount === 1 ? "Review 1 shot" : `Review ${unreviewedCount} shots`}
          confirmLabel="Render anyway"
          busy={isRendering}
          onCancel={() => {
            setRenderWarningOpen(false);
            handleReturnToQueue();
          }}
          onConfirm={() => {
            setRenderWarningOpen(false);
            void executeRender();
          }}
        />
      )}
    </>
  );
}
