import { AlertTriangle, ArrowLeft, Film, Loader2, SlidersHorizontal, Sparkles } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ApiError,
  cancelJob,
  getDownload,
  getEdl,
  getJob,
  retryJob,
  triggerRender,
  updateEdl,
} from "@/api/client";
import type { DownloadResponse, JobEventPayload, JobStatus, ShotDecision } from "@/api/schemas";
import { JobStatusPill } from "@/components/common/StatusPill";
import { useToastStore } from "@/components/common/ToastRegion";
import { AnalysisProgressPanel } from "@/components/studio/AnalysisProgressPanel";
import { DualStageCanvas } from "@/components/studio/DualStageCanvas";
import { ExportComparePanel } from "@/components/studio/ExportComparePanel";
import { ShotInspector } from "@/components/studio/ShotInspector";
import { ShotTimeline } from "@/components/studio/ShotTimeline";
import { TransportBar } from "@/components/studio/TransportBar";
import { type ConnectionState, subscribeJobEvents } from "@/lib/sseClient";
import { cn } from "@/lib/utils";
import { findActiveSegment } from "@/lib/videoSync";
import { useStudioStore } from "@/store/useStudioStore";

type StudioTab = "progress" | "edit" | "export";

const STREAMING_STATUSES: ReadonlySet<JobStatus> = new Set([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "QUEUED_RENDER",
  "RENDERING",
]);

function defaultTabForStatus(status: JobStatus): StudioTab {
  if (status === "AWAITING_AUDIT") return "edit";
  if (status === "COMPLETED") return "export";
  return "progress";
}

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export function ReframeStudioPage() {
  const { jobId } = useParams<{ jobId: string }>();
  const pushToast = useToastStore((s) => s.pushToast);

  const job = useStudioStore((s) => s.job);
  const edl = useStudioStore((s) => s.edl);
  const etag = useStudioStore((s) => s.etag);
  const trackSummaries = useStudioStore((s) => s.trackSummaries);
  const mediaProfile = useStudioStore((s) => s.mediaProfile);
  const signedSourceUrl = useStudioStore((s) => s.signedSourceUrl);
  const signedThumbnails = useStudioStore((s) => s.signedThumbnails);
  const signedExpiresAt = useStudioStore((s) => s.signedExpiresAt);
  const selectedSegmentId = useStudioStore((s) => s.selectedSegmentId);
  const undoStack = useStudioStore((s) => s.undoStack);
  const redoStack = useStudioStore((s) => s.redoStack);
  const dirty = useStudioStore((s) => s.dirty);
  const conflictBanner = useStudioStore((s) => s.conflictBanner);
  const showSafeZones = useStudioStore((s) => s.showSafeZones);
  const showTracks = useStudioStore((s) => s.showTracks);
  const needsReviewOnly = useStudioStore((s) => s.needsReviewOnly);

  const setJob = useStudioStore((s) => s.setJob);
  const loadEdlPayload = useStudioStore((s) => s.loadEdlPayload);
  const refreshSignedUrls = useStudioStore((s) => s.refreshSignedUrls);
  const selectSegment = useStudioStore((s) => s.selectSegment);
  const updateSegment = useStudioStore((s) => s.updateSegment);
  const splitSegmentAtTime = useStudioStore((s) => s.splitSegmentAtTime);
  const mergeWithNextSegment = useStudioStore((s) => s.mergeWithNextSegment);
  const addManualKeyframe = useStudioStore((s) => s.addManualKeyframe);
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

  const [activeTab, setActiveTab] = useState<StudioTab>("progress");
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

  // Video playback state (editor)
  const videoRef = useRef<HTMLVideoElement>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [muted, setMuted] = useState(true);
  const [volume, setVolume] = useState(0.85);
  const [playbackRate, setPlaybackRate] = useState(1);
  const [loopShot, setLoopShot] = useState(false);

  const fps = mediaProfile ? mediaProfile.target_fps_num / mediaProfile.target_fps_den : 30;
  const duration = mediaProfile?.duration_sec ?? videoRef.current?.duration ?? 0;
  const segments = edl?.segments ?? [];
  const selectedSegment =
    segments.find((s) => s.segment_id === selectedSegmentId) ?? segments[0] ?? null;

  const hydrateEdl = useCallback(
    async (id: string, preserveDirty = false, signal?: AbortSignal) => {
      try {
        const res = await getEdl(id, { signal });
        if (preserveDirty) {
          refreshSignedUrls(res.data, res.etag);
        } else {
          loadEdlPayload(res.data, res.etag);
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (err instanceof ApiError && err.status === 404) return;
        pushToast("error", "Failed to load Reframe Studio EDL.");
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
      setDownloadError(err instanceof Error ? err.message : "Failed to fetch rendered video URL.");
    } finally {
      setIsLoadingDownload(false);
    }
  }, []);

  // Initial job hydration on jobId change
  useEffect(() => {
    if (!jobId) return;
    resetStudio();
    setEvents([]);
    setDownloadInfo(null);
    setDownloadError(null);
    setFatalError(null);
    setLoadingJob(true);

    const controller = new AbortController();
    void (async () => {
      try {
        const detail = await getJob(jobId, controller.signal);
        setJob(detail);
        setActiveTab(defaultTabForStatus(detail.status));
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
          setFatalError({ status: 500, message: "Unable to load job details." });
        }
      } finally {
        setLoadingJob(false);
      }
    })();

    return () => {
      controller.abort();
      resetStudio();
    };
  }, [hydrateDownload, hydrateEdl, jobId, resetStudio, setJob]);

  // Subscribe to SSE telemetry while job is in an active processing state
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
            setActiveTab("edit");
            void hydrateEdl(jobId);
          });
        } else if (ev.status === "COMPLETED") {
          void getJob(jobId).then((fresh) => {
            setJob(fresh);
            setActiveTab("export");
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
          setActiveTab("edit");
          void hydrateEdl(jobId);
        } else if (fresh.status === "COMPLETED") {
          setActiveTab("export");
          void hydrateDownload(jobId);
        }
      },
      onFatalError: (status) => {
        setFatalError({
          status,
          message:
            status === 401
              ? "Your session has expired. Reload to sign in again."
              : "Job not found or access denied.",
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

  // Warn before unloading tab when unsaved EDL edits exist
  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [dirty]);

  // Sync audio properties to shared video element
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

  const togglePlay = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) {
      void video
        .play()
        .then(() => setIsPlaying(true))
        .catch(() => setIsPlaying(false));
    } else {
      video.pause();
      setIsPlaying(false);
    }
  }, []);

  const handleTimeTick = useCallback(
    (t: number) => {
      setCurrentTime(t);
      const video = videoRef.current;
      if (video && !video.paused && loopShot && selectedSegment && t >= selectedSegment.end_time) {
        video.currentTime = selectedSegment.start_time;
        return;
      }
      if (!loopShot) {
        const active = findActiveSegment(segments, t);
        if (active && active.segment_id !== selectedSegmentId) {
          selectSegment(active.segment_id);
        }
      }
    },
    [loopShot, segments, selectSegment, selectedSegment, selectedSegmentId],
  );

  const handleSelectSegment = useCallback(
    (seg: ShotDecision) => {
      selectSegment(seg.segment_id);
      seekTo(seg.start_time);
    },
    [seekTo, selectSegment],
  );

  const handleStepShot = useCallback(
    (delta: number) => {
      if (segments.length === 0) return;
      const currIdx = Math.max(
        0,
        segments.findIndex((s) => s.segment_id === selectedSegment?.segment_id),
      );
      const nextIdx = Math.max(0, Math.min(segments.length - 1, currIdx + delta));
      handleSelectSegment(segments[nextIdx]);
    },
    [handleSelectSegment, segments, selectedSegment?.segment_id],
  );

  const handleStepFrame = useCallback(
    (deltaFrames: number) => {
      if (videoRef.current && !videoRef.current.paused) {
        videoRef.current.pause();
        setIsPlaying(false);
      }
      seekTo((videoRef.current?.currentTime ?? currentTime) + deltaFrames / fps);
    },
    [currentTime, fps, seekTo],
  );

  const handleSplit = useCallback(() => {
    if (!selectedSegment) return;
    const t = videoRef.current?.currentTime ?? currentTime;
    const ok = splitSegmentAtTime(selectedSegment.segment_id, t);
    if (!ok) {
      pushToast("warning", "Move playhead at least 0.25s inside the shot to split.");
    }
  }, [currentTime, pushToast, selectedSegment, splitSegmentAtTime]);

  const handleMerge = useCallback(() => {
    if (!selectedSegment) return;
    const ok = mergeWithNextSegment(selectedSegment.segment_id);
    if (ok) {
      pushToast("info", "Merged shot with next segment.");
    }
  }, [mergeWithNextSegment, pushToast, selectedSegment]);

  // Keyboard shortcuts (active only on Edit tab and never inside form inputs)
  useEffect(() => {
    if (activeTab !== "edit") return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (isEditableElement(e.target)) return;

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return;
      }

      switch (e.key) {
        case " ":
          e.preventDefault();
          togglePlay();
          break;
        case "ArrowLeft":
          e.preventDefault();
          handleStepFrame(-1);
          break;
        case "ArrowRight":
          e.preventDefault();
          handleStepFrame(1);
          break;
        case "ArrowUp":
          e.preventDefault();
          handleStepShot(-1);
          break;
        case "ArrowDown":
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
          if (/^[1-9]$/.test(e.key) && selectedSegment) {
            const idx = Number.parseInt(e.key, 10) - 1;
            const shotTracks = trackSummaries.filter((t) => t.shot_id === selectedSegment.shot_id);
            const target = shotTracks[idx];
            if (target) {
              updateSegment(selectedSegment.segment_id, {
                framing_mode: "TRACK_SUBJECT",
                primary_track_id: target.track_id,
              });
            }
          }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    activeTab,
    handleSplit,
    handleStepFrame,
    handleStepShot,
    mediaProfile?.has_audio,
    redo,
    selectedSegment,
    togglePlay,
    trackSummaries,
    undo,
    updateSegment,
  ]);

  const handleSaveEdl = async (): Promise<number | null> => {
    if (!jobId || !etag) return edl?.edl_version ?? null;
    const payload = buildUpdatePayload();
    if (!payload) return null;

    setIsSaving(true);
    try {
      const saved = await updateEdl(jobId, payload, etag);
      markSaved(saved.data, saved.etag);
      pushToast("success", `Saved EDL v${saved.data.edl.edl_version}.`);
      return saved.data.edl.edl_version;
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setConflictBanner(
          "A newer EDL version was saved elsewhere (HTTP 409). Reload the latest version before saving.",
        );
        pushToast("warning", "EDL version conflict detected.");
      } else {
        pushToast("error", err instanceof Error ? err.message : "Failed to save EDL.");
      }
      return null;
    } finally {
      setIsSaving(false);
    }
  };

  const handleTriggerRender = async () => {
    if (!jobId || !edl) return;
    setIsRendering(true);
    try {
      let versionToRender = edl.edl_version;
      if (dirty) {
        const savedVersion = await handleSaveEdl();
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
      setActiveTab("export");
      pushToast("info", "Render started over Air Gap.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to start render.");
    } finally {
      setIsRendering(false);
    }
  };

  const handleCancel = async () => {
    if (!jobId) return;
    setIsCancelling(true);
    try {
      await cancelJob(jobId);
      const fresh = await getJob(jobId);
      setJob(fresh);
      pushToast("info", "Job cancelled.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to cancel job.");
    } finally {
      setIsCancelling(false);
    }
  };

  const handleRetry = async () => {
    if (!jobId) return;
    setIsRetrying(true);
    try {
      const res = await retryJob(jobId);
      const fresh = await getJob(jobId);
      setJob(fresh);
      setActiveTab("progress");
      pushToast("info", `Retrying from ${res.resumed_from_stage}.`);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Failed to retry job.");
    } finally {
      setIsRetrying(false);
    }
  };

  const handleFreshDownload = async () => {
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
  };

  if (loadingJob) {
    return (
      <div className="flex h-dvh items-center justify-center bg-bg text-fg-muted gap-2 text-xs">
        <Loader2 className="h-4 w-4 animate-spin text-status-analyzing" aria-hidden="true" />
        <span>Loading Reframe Studio...</span>
      </div>
    );
  }

  if (fatalError || !job) {
    return (
      <div className="flex h-dvh items-center justify-center bg-bg p-6">
        <div
          role="alert"
          className="max-w-md w-full rounded-lg border border-status-error/40 bg-surface p-6 space-y-4"
        >
          <div className="flex items-start gap-3">
            <AlertTriangle className="h-5 w-5 text-status-error shrink-0" aria-hidden="true" />
            <div className="space-y-1">
              <h1 className="text-sm font-semibold text-fg">
                {fatalError?.status === 401 ? "Session Expired" : "Unable to open job"}
              </h1>
              <p className="text-xs text-fg-secondary">
                {fatalError?.message ?? "The requested job could not be found."}
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {fatalError?.status === 401 ? (
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="rounded-md bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-fg hover:bg-accent-hover"
              >
                Reload to Sign In
              </button>
            ) : null}
            <Link
              to="/"
              className="rounded-md border border-border-strong bg-surface-elevated px-3.5 py-1.5 text-xs font-medium text-fg hover:bg-white/10"
            >
              Back to Projects
            </Link>
          </div>
        </div>
      </div>
    );
  }

  const canEdit = Boolean(edl);
  const canExport =
    job.status === "QUEUED_RENDER" ||
    job.status === "RENDERING" ||
    job.status === "COMPLETED" ||
    Boolean(job.last_good_render_run);

  const selectedIndex = segments.findIndex((s) => s.segment_id === selectedSegment?.segment_id);
  const canSplit = Boolean(
    selectedSegment &&
      currentTime - selectedSegment.start_time >= 0.25 &&
      selectedSegment.end_time - currentTime >= 0.25,
  );
  const canMerge = selectedIndex >= 0 && selectedIndex < segments.length - 1;

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-bg text-fg">
      {/* Compact 40px Studio Top Bar */}
      <header className="flex h-10 shrink-0 items-center justify-between gap-3 border-b border-border bg-surface px-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <Link
            to="/"
            aria-label="Back to Projects Dashboard"
            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-fg-muted hover:bg-surface-elevated hover:text-fg"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            <span className="hidden sm:inline">Projects</span>
          </Link>
          <span className="text-fg-subtle" aria-hidden="true">
            /
          </span>
          <h1 className="truncate text-xs font-medium text-fg">{job.title}</h1>
          <JobStatusPill status={job.status} />
          {dirty && (
            <span
              title="Unsaved EDL draft"
              className="h-2 w-2 rounded-full bg-status-warning shrink-0"
            />
          )}
        </div>

        {/* Studio Mode Tabs */}
        <nav aria-label="Studio workspace views" className="flex items-center gap-1">
          <button
            type="button"
            onClick={() => setActiveTab("progress")}
            aria-current={activeTab === "progress" ? "page" : undefined}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors",
              activeTab === "progress"
                ? "bg-surface-elevated text-fg border border-border-strong"
                : "text-fg-muted hover:text-fg",
            )}
          >
            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            Progress
          </button>
          <button
            type="button"
            disabled={!canEdit}
            onClick={() => setActiveTab("edit")}
            aria-current={activeTab === "edit" ? "page" : undefined}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors disabled:opacity-40",
              activeTab === "edit"
                ? "bg-surface-elevated text-fg border border-border-strong"
                : "text-fg-muted hover:text-fg",
            )}
          >
            <SlidersHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
            Edit
          </button>
          <button
            type="button"
            disabled={!canExport}
            onClick={() => {
              setActiveTab("export");
              if (!downloadInfo && job.status === "COMPLETED" && jobId) {
                void hydrateDownload(jobId);
              }
            }}
            aria-current={activeTab === "export" ? "page" : undefined}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors disabled:opacity-40",
              activeTab === "export"
                ? "bg-surface-elevated text-fg border border-border-strong"
                : "text-fg-muted hover:text-fg",
            )}
          >
            <Film className="h-3.5 w-3.5" aria-hidden="true" />
            Export
          </button>
        </nav>
      </header>

      {/* Active Studio Surface */}
      {activeTab === "progress" && (
        <AnalysisProgressPanel
          job={job}
          events={events}
          connectionState={connectionState}
          isCancelling={isCancelling}
          isRetrying={isRetrying}
          onCancel={handleCancel}
          onRetry={handleRetry}
          onViewLastGoodRender={job.last_good_render_run ? () => setActiveTab("export") : undefined}
        />
      )}

      {activeTab === "edit" && (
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
              onTimeTick={handleTimeTick}
              onVideoError={() => {
                if (jobId) void hydrateEdl(jobId, true);
              }}
              onSelectTrack={(trackId) => {
                if (!selectedSegment) return;
                updateSegment(selectedSegment.segment_id, {
                  framing_mode: "TRACK_SUBJECT",
                  primary_track_id: trackId,
                });
              }}
              onDragManualCrop={(cx, cy) => {
                if (!selectedSegment) return;
                const zoom = selectedSegment.manual_keyframes[0]?.zoom ?? 1.0;
                const updated =
                  selectedSegment.manual_keyframes.length > 0
                    ? selectedSegment.manual_keyframes.map((kf, i) =>
                        i === 0 ? { ...kf, cx, cy } : kf,
                      )
                    : [
                        {
                          frame_idx: selectedSegment.start_frame,
                          time_sec: selectedSegment.start_time,
                          cx,
                          cy,
                          zoom,
                        },
                      ];
                updateSegment(selectedSegment.segment_id, {
                  framing_mode: "MANUAL_CROP",
                  manual_keyframes: updated,
                });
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
              onSeek={seekTo}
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
              needsReviewOnly={needsReviewOnly}
              canSplit={canSplit}
              canMerge={canMerge}
              onSelectSegment={handleSelectSegment}
              onSeek={seekTo}
              onToggleNeedsReview={toggleNeedsReviewOnly}
              onSplit={handleSplit}
              onMerge={handleMerge}
            />
          </div>

          <ShotInspector
            segment={selectedSegment}
            plan={edl}
            tracks={trackSummaries}
            currentTime={currentTime}
            fps={fps}
            dirty={dirty}
            canUndo={undoStack.length > 0}
            canRedo={redoStack.length > 0}
            isSaving={isSaving}
            isRendering={isRendering}
            isCompletedJob={job.status === "COMPLETED"}
            conflictBanner={conflictBanner}
            onUpdateSegment={updateSegment}
            onAddKeyframe={addManualKeyframe}
            onResetSegment={resetSegmentToDefault}
            onUndo={undo}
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
      )}

      {activeTab === "export" && (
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
          onBackToEdit={() => setActiveTab("edit")}
          onCancelRender={handleCancel}
          onRetryRender={handleRetry}
        />
      )}
    </div>
  );
}
