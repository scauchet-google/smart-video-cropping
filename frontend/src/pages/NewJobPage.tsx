import { AlertCircle, ArrowLeft, ArrowRight, Loader2, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, cancelJob, completeUpload, createJob } from "@/api/client";
import type { ContentPreset, DemoItem, SmoothingPreset } from "@/api/schemas";
import { useToastStore } from "@/components/common/ToastRegion";
import { type PresetConfig, PresetSelector } from "@/components/ingest/PresetSelector";
import { SampleClipsDrawer } from "@/components/ingest/SampleClipsDrawer";
import { resolveUploadContentType, UploadDropzone } from "@/components/ingest/UploadDropzone";
import {
  formatBytes,
  VideoPreflightCard,
  type VideoPreflightResult,
} from "@/components/ingest/VideoPreflightCard";
import { getDefaultSmoothingForPreset } from "@/lib/labels";
import { type UploadProgress, uploadFileResumable } from "@/lib/uploader";

interface LocationState {
  presetDefaults?: Partial<PresetConfig>;
}

const DEFAULT_BILLING_TIER = "INTERACTIVE" as const;
const DEFAULT_WIDE_FALLBACK = "FIT_WIDTH_BLUR_PAD" as const;
const DEFAULT_TARGET_ASPECT = "9:16" as const;

function defaultTitleFromFilename(name: string): string {
  const withoutExt = name.replace(/\.[^.]+$/, "");
  return withoutExt.trim().slice(0, 200) || "Untitled Reframe";
}

function formatEta(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds)) return "calculating…";
  if (seconds < 60) return `~${seconds}s left`;
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `~${mins}m ${secs}s left`;
}

export function NewJobPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const prioritizeSamples = searchParams.get("samples") === "1";
  const pushToast = useToastStore((s) => s.pushToast);
  const titleId = useId();
  const sampleHeaderRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    document.title = "New Reframe · Reframe Studio";
  }, []);

  useEffect(() => {
    if (prioritizeSamples) {
      setSamplesOpen(true);
      sampleHeaderRef.current?.focus();
    }
  }, [prioritizeSamples]);

  const initialDefaults = (location.state as LocationState | null)?.presetDefaults;
  const initialContentPreset: ContentPreset = initialDefaults?.contentPreset ?? "AUTO_DIRECTOR";
  const defaultSmoothingForInitial = getDefaultSmoothingForPreset(initialContentPreset);
  const initialSmoothingPreset: SmoothingPreset =
    initialDefaults?.smoothingPreset ?? defaultSmoothingForInitial;

  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [samplesOpen, setSamplesOpen] = useState(true);
  const [title, setTitle] = useState("");
  const [titleTouched, setTitleTouched] = useState(false);
  const [titleManuallyEdited, setTitleManuallyEdited] = useState(false);
  const [preflight, setPreflight] = useState<VideoPreflightResult | null>(null);
  const [verticalConfirmed, setVerticalConfirmed] = useState(false);

  const [contentPreset, setContentPreset] = useState<ContentPreset>(initialContentPreset);
  const [smoothingPreset, setSmoothingPreset] = useState<SmoothingPreset>(initialSmoothingPreset);
  const [smoothingManuallyEdited, setSmoothingManuallyEdited] = useState(
    initialDefaults?.smoothingPreset !== undefined &&
      initialDefaults.smoothingPreset !== defaultSmoothingForInitial,
  );

  const [submitting, setSubmitting] = useState(false);
  const [launchingDemoId, setLaunchingDemoId] = useState<string | null>(null);
  const [uploadProgress, setUploadProgress] = useState<UploadProgress | null>(null);
  const [phaseLabel, setPhaseLabel] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const activeJobIdRef = useRef<string | null>(null);

  const handleFileSelect = useCallback(
    (file: File) => {
      setSelectedFile(file);
      setSamplesOpen(false);
      setVerticalConfirmed(false);
      setSubmitError(null);
      if (!titleManuallyEdited) {
        setTitle(defaultTitleFromFilename(file.name));
      }
    },
    [titleManuallyEdited],
  );

  const handleRemoveFile = useCallback(() => {
    setSelectedFile(null);
    setSamplesOpen(true);
    setPreflight(null);
    setVerticalConfirmed(false);
    setUploadProgress(null);
    setSubmitError(null);
    if (!titleManuallyEdited) {
      setTitle("");
    }
  }, [titleManuallyEdited]);

  const handlePreflightChange = useCallback((next: VideoPreflightResult) => {
    setPreflight(next);
  }, []);

  const handleContentPresetChange = useCallback(
    (nextPreset: ContentPreset) => {
      setContentPreset(nextPreset);
      if (!smoothingManuallyEdited) {
        setSmoothingPreset(getDefaultSmoothingForPreset(nextPreset));
      }
    },
    [smoothingManuallyEdited],
  );

  const handleSmoothingPresetChange = useCallback((nextSmoothing: SmoothingPreset) => {
    setSmoothingPreset(nextSmoothing);
    setSmoothingManuallyEdited(true);
  }, []);

  const handleCancelUpload = async () => {
    abortRef.current?.abort();
    const pendingJobId = activeJobIdRef.current;
    activeJobIdRef.current = null;
    if (pendingJobId) {
      try {
        await cancelJob(pendingJobId);
      } catch {
        // Best-effort cancellation on server
      }
    }
    setSubmitting(false);
    setUploadProgress(null);
    setPhaseLabel(null);
    pushToast("info", "Upload cancelled.");
  };

  const handleSubmitUpload = async (e: React.FormEvent) => {
    e.preventDefault();
    setTitleTouched(true);
    setSubmitError(null);

    if (!selectedFile) return;
    const trimmedTitle = title.trim();
    if (!trimmedTitle) {
      setSubmitError("Enter a title before starting.");
      return;
    }
    if (preflight?.status === "error") {
      setSubmitError("Replace the video file before starting.");
      return;
    }
    if (preflight?.isVertical && !verticalConfirmed) {
      setSubmitError("Confirm vertical video handling above to continue.");
      return;
    }

    const resolvedMime = resolveUploadContentType(selectedFile);
    if (!resolvedMime) {
      setSubmitError("Unsupported video format. Choose MP4, MOV, WebM, or MKV.");
      return;
    }

    const controller = new AbortController();
    abortRef.current = controller;
    activeJobIdRef.current = null;
    setSubmitting(true);
    setUploadProgress(null);
    setPhaseLabel("Starting upload…");

    try {
      const created = await createJob(
        {
          source_type: "UPLOAD",
          title: trimmedTitle,
          filename: selectedFile.name,
          content_type: resolvedMime,
          size_bytes: selectedFile.size,
          content_preset: contentPreset,
          smoothing_preset: smoothingPreset,
          wide_fallback: DEFAULT_WIDE_FALLBACK,
          target_aspect: DEFAULT_TARGET_ASPECT,
          billing_tier: DEFAULT_BILLING_TIER,
        },
        controller.signal,
      );
      activeJobIdRef.current = created.job_id;

      if (!created.upload_url || !created.upload_headers) {
        throw new Error("Upload could not be started. Try again.");
      }

      setPhaseLabel("Uploading video…");
      await uploadFileResumable({
        file: selectedFile,
        signedUploadUrl: created.upload_url,
        uploadHeaders: created.upload_headers,
        signal: controller.signal,
        onProgress: (p) => setUploadProgress(p),
      });

      setPhaseLabel("Starting analysis…");
      await completeUpload(created.job_id, controller.signal);

      activeJobIdRef.current = null;
      pushToast("success", `Uploaded "${trimmedTitle}". Analysis started.`);
      navigate(`/job/${encodeURIComponent(created.job_id)}`);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      if (err instanceof ApiError) {
        if (err.status === 413) {
          setSubmitError("Upload rejected: file exceeds the 10 GiB limit.");
        } else if (err.status === 429) {
          setSubmitError("Too many active jobs right now. Wait for one to finish and try again.");
        } else if (err.status === 401) {
          setSubmitError("Your session expired. Reload the page to sign in again.");
        } else {
          setSubmitError(err.detail);
        }
      } else {
        setSubmitError(
          err instanceof Error
            ? err.message
            : "Upload failed. Check your connection and try again.",
        );
      }
    } finally {
      setSubmitting(false);
      setPhaseLabel(null);
      abortRef.current = null;
    }
  };

  const handleLaunchDemo = async (demo: DemoItem) => {
    setSubmitError(null);
    setLaunchingDemoId(demo.demo_id);
    try {
      const created = await createJob({
        source_type: "DEMO",
        title: demo.title,
        demo_id: demo.demo_id,
        content_preset: contentPreset,
        smoothing_preset: smoothingPreset,
        wide_fallback: DEFAULT_WIDE_FALLBACK,
        target_aspect: DEFAULT_TARGET_ASPECT,
        billing_tier: DEFAULT_BILLING_TIER,
      });
      pushToast("success", `Started sample clip "${demo.title}".`);
      navigate(`/job/${encodeURIComponent(created.job_id)}`);
    } catch (err) {
      setSubmitError(
        err instanceof ApiError
          ? err.detail
          : err instanceof Error
            ? err.message
            : "Could not start the sample clip. Try again.",
      );
    } finally {
      setLaunchingDemoId(null);
    }
  };

  const isTitleInvalid = titleTouched && title.trim().length === 0;
  const canSubmit =
    selectedFile !== null &&
    title.trim().length > 0 &&
    preflight?.status !== "loading" &&
    preflight?.status !== "error" &&
    (!preflight?.isVertical || verticalConfirmed) &&
    !submitting &&
    launchingDemoId === null;

  return (
    <div className="mx-auto flex w-full max-w-[1344px] flex-1 flex-col gap-5 py-1">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <Link
            to="/"
            className="mb-1.5 inline-flex items-center gap-1.5 text-xs font-medium text-fg-muted transition-colors duration-100 hover:text-fg"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            Back to Projects
          </Link>
          <h1 className="text-2xl font-semibold tracking-[-0.02em] text-fg">New Reframe</h1>
          <p className="mt-1 text-sm text-fg-muted">
            Upload a 16:9 video or launch a sample clip, choose the video type, and start reframing.
          </p>
        </div>
      </div>

      {submitError && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-[var(--radius-lg)] border border-status-error/35 bg-status-error/10 px-4 py-3 text-sm text-status-error"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{submitError}</span>
        </div>
      )}

      <form
        onSubmit={(e) => void handleSubmitUpload(e)}
        noValidate
        className="grid flex-1 grid-cols-1 items-start gap-6 lg:grid-cols-12"
      >
        {/* Left column: Upload / Selected Video + Full-height Sample Clips gallery */}
        <div className="flex min-w-0 flex-col gap-5 lg:col-span-7 xl:col-span-8">
          {selectedFile ? (
            <section className="space-y-4 rounded-[var(--radius-lg)] border border-border bg-surface p-5">
              <VideoPreflightCard
                file={selectedFile}
                disabled={submitting}
                verticalConfirmed={verticalConfirmed}
                onVerticalConfirmChange={setVerticalConfirmed}
                onPreflightChange={handlePreflightChange}
                onReplaceFile={handleFileSelect}
                onRemove={handleRemoveFile}
              />

              <div className="space-y-1.5">
                <label htmlFor={titleId} className="block text-xs font-medium text-fg-secondary">
                  Title
                </label>
                <input
                  id={titleId}
                  type="text"
                  required
                  maxLength={200}
                  disabled={submitting}
                  value={title}
                  aria-invalid={isTitleInvalid || undefined}
                  onBlur={() => setTitleTouched(true)}
                  onChange={(e) => {
                    setTitleManuallyEdited(true);
                    setTitle(e.target.value);
                  }}
                  placeholder="e.g. Keynote Q&A — Main Stage"
                  className="w-full rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3.5 py-2.5 text-sm text-fg placeholder:text-fg-muted disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                />
                {isTitleInvalid && <p className="text-xs text-status-error">Title is required.</p>}
              </div>

              {/* Active Upload Progress */}
              {submitting && (
                <div
                  aria-live="polite"
                  className="space-y-2.5 rounded-[var(--radius-md)] border border-status-analyzing/30 bg-bg p-3.5"
                >
                  <div className="flex items-center justify-between gap-2 text-xs">
                    <span className="font-medium text-fg">{phaseLabel ?? "Uploading…"}</span>
                    <span className="font-mono tabular-nums text-status-analyzing">
                      {uploadProgress ? `${uploadProgress.percent}%` : "Starting…"}
                    </span>
                  </div>

                  <progress
                    className="lunear-progress"
                    value={uploadProgress?.percent}
                    max={100}
                    aria-label="Video upload progress"
                  />

                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-fg-muted">
                    <span className="font-mono tabular-nums">
                      {uploadProgress
                        ? `${formatBytes(uploadProgress.bytesUploaded)} / ${formatBytes(uploadProgress.totalBytes)} · ${formatBytes(uploadProgress.bytesPerSec)}/s · ${formatEta(uploadProgress.etaSeconds)}`
                        : "Preparing upload…"}
                    </span>
                    <button
                      type="button"
                      onClick={() => void handleCancelUpload()}
                      className="inline-flex min-h-7 items-center gap-1 rounded-[var(--radius-sm)] border border-border-strong bg-surface-elevated px-2.5 py-1 text-xs font-medium text-fg hover:border-status-error/50 hover:text-status-error"
                    >
                      <X className="h-3.5 w-3.5" aria-hidden="true" />
                      Cancel upload
                    </button>
                  </div>
                </div>
              )}
            </section>
          ) : prioritizeSamples ? (
            <>
              <SampleClipsDrawer
                open={samplesOpen}
                onOpenChange={setSamplesOpen}
                disabled={submitting}
                launchingDemoId={launchingDemoId}
                highlighted
                headerButtonRef={sampleHeaderRef}
                onLaunchDemo={(demo) => void handleLaunchDemo(demo)}
              />
              <UploadDropzone disabled={submitting} onFileSelect={handleFileSelect} />
            </>
          ) : (
            <>
              <UploadDropzone disabled={submitting} onFileSelect={handleFileSelect} />
              <SampleClipsDrawer
                open={samplesOpen}
                onOpenChange={setSamplesOpen}
                disabled={submitting}
                launchingDemoId={launchingDemoId}
                onLaunchDemo={(demo) => void handleLaunchDemo(demo)}
              />
            </>
          )}
        </div>

        {/* Right column: Video Type decision, Start CTA, and Collapsed Advanced */}
        <div className="min-w-0 lg:sticky lg:top-0 lg:col-span-5 xl:col-span-4">
          <PresetSelector
            contentPreset={contentPreset}
            smoothingPreset={smoothingPreset}
            disabled={submitting}
            onContentPresetChange={handleContentPresetChange}
            onSmoothingPresetChange={handleSmoothingPresetChange}
            actionSlot={
              <button
                type="submit"
                disabled={!canSubmit}
                className="flex min-h-11 w-full items-center justify-center gap-2 rounded-[var(--radius-md)] bg-accent px-4 py-2.5 text-sm font-medium text-accent-fg transition-colors duration-150 hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-45 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
              >
                {submitting ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Starting…
                  </>
                ) : (
                  <>
                    Start
                    <ArrowRight className="h-4 w-4" aria-hidden="true" />
                  </>
                )}
              </button>
            }
          />
        </div>
      </form>
    </div>
  );
}
