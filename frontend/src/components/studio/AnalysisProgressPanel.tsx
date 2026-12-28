import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Loader2,
  RefreshCw,
  XCircle,
} from "lucide-react";
import { type CSSProperties, useEffect, useState } from "react";
import { apiUrl } from "@/api/client";
import type { JobDetail, JobEventPayload, JobStatus } from "@/api/schemas";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { FrameGlyph } from "@/components/common/FrameGlyph";
import {
  ANALYSIS_STAGE_MILESTONES,
  formatConnectionState,
  formatEventMessage,
  formatFriendlyError,
  formatStageLabel,
  RENDER_STAGE_MILESTONES,
} from "@/lib/labels";
import type { ConnectionState } from "@/lib/sseClient";
import { cn } from "@/lib/utils";

function resolveMilestoneIndex(job: JobDetail, isRenderPhase: boolean): number {
  const stage = (job.checkpoint_stage ?? "").toUpperCase();
  if (isRenderPhase) {
    if (job.status === "COMPLETED") return 4;
    if (job.status === "QUEUED_RENDER") return 0;
    if (stage.includes("SOLV") || job.progress_pct < 20) return 1;
    return 2;
  }
  if (job.status === "AWAITING_AUDIT" || job.status === "COMPLETED") return 4;
  if (job.status === "PENDING_UPLOAD" || job.status === "QUEUED_ANALYSIS") return 0;
  if (stage.includes("STAGE0") || stage.includes("STAGE_0") || job.progress_pct < 35) return 0;
  if (stage.includes("STAGE2") || stage.includes("STAGE_2") || stage.includes("DIRECTOR")) {
    return job.progress_pct >= 80 ? 2 : 1;
  }
  if (job.progress_pct >= 80) return 2;
  return 1;
}

function parseUtcTimestampMs(iso: string | null | undefined): number {
  if (!iso) return Number.NaN;
  const trimmed = iso.trim();
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(trimmed) ? trimmed : `${trimmed}Z`;
  return Date.parse(normalized);
}

function resolveTimerStartIso(
  job: JobDetail,
  events: readonly JobEventPayload[],
  isRenderPhase: boolean,
): string {
  if (isRenderPhase) {
    if (job.latest_render_run?.created_at) return job.latest_render_run.created_at;
    for (let i = events.length - 1; i >= 0; i -= 1) {
      if (events[i].status === "QUEUED_RENDER") return events[i].created_at;
    }
    return job.updated_at;
  }
  for (let i = events.length - 1; i >= 0; i -= 1) {
    if (events[i].status === "QUEUED_ANALYSIS") return events[i].created_at;
  }
  return job.created_at;
}

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (hours > 0) {
    return `${hours}:${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function formatServerTime(iso: string): string {
  const idx = iso.indexOf("T");
  if (idx === -1) return iso;
  return iso.slice(idx + 1, idx + 9);
}

function sanitizeVisibleMessage(message: string | null | undefined, stage?: string): string {
  const formatted = formatEventMessage(message, stage);
  if (/[a-z0-9]_[a-z0-9]/i.test(formatted)) {
    return formatStageLabel(stage);
  }
  return formatted;
}

const ACTIVE_STATUSES: ReadonlySet<JobStatus> = new Set([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "QUEUED_RENDER",
  "RENDERING",
]);

export interface RenderProgressBarProps {
  job: JobDetail;
  renderVersion?: number;
  connectionState?: ConnectionState;
  isCancelling: boolean;
  onCancel: () => Promise<void>;
}

/** Slim inline render progress banner so the editor stays usable while rendering. */
export function RenderProgressBar({
  job,
  renderVersion,
  connectionState = "open",
  isCancelling,
  onCancel,
}: RenderProgressBarProps) {
  const [confirmCancelOpen, setConfirmCancelOpen] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);

  const activeVersion =
    renderVersion ?? job.latest_render_run?.edl_version ?? Math.max(1, job.active_edl_version);
  const startIso = job.latest_render_run?.created_at ?? job.updated_at;
  const connNotice = formatConnectionState(connectionState);

  useEffect(() => {
    const startMs = parseUtcTimestampMs(startIso);
    const updateElapsed = () => {
      if (!Number.isFinite(startMs)) return;
      setElapsedSec(Math.max(0, Math.floor((Date.now() - startMs) / 1000)));
    };
    updateElapsed();
    const id = setInterval(updateElapsed, 1000);
    return () => clearInterval(id);
  }, [startIso]);

  return (
    <>
      <output
        aria-live="polite"
        className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-surface px-3 py-2 shrink-0"
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <Loader2
            className="h-4 w-4 shrink-0 animate-spin text-status-analyzing"
            aria-hidden="true"
          />
          <span className="text-xs font-medium text-fg truncate">
            Rendering version {activeVersion}. New edits go into version {activeVersion + 1}.
          </span>
          {connNotice && (
            <span className="inline-flex items-center gap-1.5 rounded-md border border-status-warning/40 bg-status-warning/10 px-2 py-0.5 text-xs text-status-warning shrink-0">
              <span className="h-1.5 w-1.5 rounded-full bg-status-warning" aria-hidden="true" />
              {connNotice}
            </span>
          )}
        </div>

        <div className="flex items-center gap-3 shrink-0">
          <div className="flex items-center gap-2 w-36 sm:w-44">
            <progress
              className="lunear-progress"
              max={100}
              value={job.progress_pct}
              aria-label="Render progress"
            />
            <span className="font-mono text-xs font-medium tabular-nums text-fg shrink-0">
              {job.progress_pct}%
            </span>
          </div>
          <span className="font-mono text-xs tabular-nums text-fg-muted shrink-0">
            {formatElapsed(elapsedSec)}
          </span>
          <button
            type="button"
            onClick={() => setConfirmCancelOpen(true)}
            disabled={isCancelling}
            className="inline-flex h-7 min-h-7 items-center justify-center rounded-md border border-border-strong bg-surface-elevated px-2.5 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-50 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
          >
            {isCancelling ? "Cancelling..." : "Cancel"}
          </button>
        </div>
      </output>

      <ConfirmDialog
        open={confirmCancelOpen}
        title="Cancel render?"
        description="This stops the active render. Your framing edits remain saved."
        confirmLabel="Cancel render"
        cancelLabel="Keep rendering"
        destructive
        busy={isCancelling}
        onConfirm={() => {
          setConfirmCancelOpen(false);
          void onCancel();
        }}
        onCancel={() => setConfirmCancelOpen(false)}
      />
    </>
  );
}

export interface AnalysisProgressPanelProps {
  job: JobDetail;
  events: readonly JobEventPayload[];
  connectionState: ConnectionState;
  isCancelling: boolean;
  isRetrying: boolean;
  onCancel: () => Promise<void>;
  onRetry: () => Promise<void>;
  onViewLastGoodRender?: () => void;
}

export function AnalysisProgressPanel({
  job,
  events,
  connectionState,
  isCancelling,
  isRetrying,
  onCancel,
  onRetry,
  onViewLastGoodRender,
}: AnalysisProgressPanelProps) {
  const [confirmCancelOpen, setConfirmCancelOpen] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [failedPosterUrl, setFailedPosterUrl] = useState<string | null>(null);

  const jobThumbUrl = job.thumbnail_url ?? null;

  const isActive = ACTIVE_STATUSES.has(job.status);
  const isFailed = job.status === "FAILED";
  const isCancelled = job.status === "CANCELLED";
  const isRenderPhase =
    job.status === "QUEUED_RENDER" ||
    job.status === "RENDERING" ||
    (isFailed && job.active_edl_version >= 1);

  const timerStartIso = resolveTimerStartIso(job, events, isRenderPhase);
  const timerEndIso = isRenderPhase
    ? (job.latest_render_run?.completed_at ?? job.updated_at)
    : job.updated_at;

  useEffect(() => {
    const startMs = parseUtcTimestampMs(timerStartIso);
    const updateElapsed = () => {
      if (!Number.isFinite(startMs)) return;
      const endMs = isActive ? Date.now() : parseUtcTimestampMs(timerEndIso);
      setElapsedSec(
        Math.max(0, Math.floor(((Number.isFinite(endMs) ? endMs : Date.now()) - startMs) / 1000)),
      );
    };
    updateElapsed();
    if (!isActive) return;
    const id = setInterval(updateElapsed, 1000);
    return () => clearInterval(id);
  }, [isActive, timerEndIso, timerStartIso]);

  const milestones = isRenderPhase ? RENDER_STAGE_MILESTONES : ANALYSIS_STAGE_MILESTONES;
  const activeIndex = resolveMilestoneIndex(job, isRenderPhase);
  const latestEvent = events.length > 0 ? events[events.length - 1] : null;
  const completedChapters =
    typeof latestEvent?.payload.completed_chapters === "number"
      ? latestEvent.payload.completed_chapters
      : null;
  const totalChapters =
    typeof latestEvent?.payload.total_chapters === "number"
      ? latestEvent.payload.total_chapters
      : null;
  const completedShots =
    typeof latestEvent?.payload.completed_shots === "number"
      ? latestEvent.payload.completed_shots
      : null;
  const totalShots =
    typeof latestEvent?.payload.total_shots === "number" ? latestEvent.payload.total_shots : null;
  const taskCount = job.latest_render_run?.task_count ?? 1;

  const hasChapterProgress = completedChapters !== null && totalChapters !== null;
  const hasShotProgress = completedShots !== null && totalShots !== null;
  const progressLabel =
    hasChapterProgress && hasShotProgress
      ? `Chapter ${completedChapters} / ${totalChapters} · ${completedShots} / ${totalShots} shots processed`
      : hasChapterProgress
        ? `Chapter ${completedChapters} / ${totalChapters} processed`
        : hasShotProgress
          ? `${completedShots} / ${totalShots} shots processed`
          : isRenderPhase && taskCount > 1
            ? `Rendering across ${taskCount} parallel segments`
            : formatStageLabel(job.checkpoint_stage ?? job.status);

  const connNotice = isActive ? formatConnectionState(connectionState) : null;
  const friendlyError = isFailed ? formatFriendlyError(job.error) : null;

  const heading = isFailed
    ? isRenderPhase
      ? "Render stopped"
      : "Analysis stopped"
    : isCancelled
      ? isRenderPhase
        ? "Render cancelled"
        : "Analysis cancelled"
      : isRenderPhase
        ? `Rendering ${job.target_aspect} video`
        : "Preparing your video";

  const rawSubtitle = latestEvent
    ? sanitizeVisibleMessage(latestEvent.message, latestEvent.stage)
    : isRenderPhase
      ? "Applying your framing edits and rendering vertical video."
      : "Finding shots and choosing the best vertical framing.";
  const hideSubtitle =
    isFailed ||
    isCancelled ||
    (hasChapterProgress && latestEvent !== null && /chapter\s+\d+\s*\/\s*\d+/i.test(rawSubtitle));

  const showPosterImage = Boolean(jobThumbUrl) && failedPosterUrl !== jobThumbUrl;

  return (
    <div className="flex-1 overflow-y-auto custom-scrollbar p-6">
      <div className="max-w-3xl mx-auto space-y-5">
        <div className="rounded-lg border border-border bg-surface p-5 space-y-5">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex min-w-0 items-center gap-4">
              <div className="relative flex aspect-video w-36 shrink-0 items-center justify-center overflow-hidden rounded-[var(--radius-md)] border border-border bg-bg sm:w-48">
                {showPosterImage && jobThumbUrl ? (
                  <img
                    src={jobThumbUrl.startsWith("/") ? apiUrl(jobThumbUrl) : jobThumbUrl}
                    alt={`Preview frame for ${job.title}`}
                    className="h-full w-full object-cover"
                    onError={() => setFailedPosterUrl(jobThumbUrl)}
                  />
                ) : (
                  <FrameGlyph className="h-8 w-16 text-fg-muted" />
                )}
              </div>

              <div className="min-w-0 space-y-1">
                <h2 className="text-base font-medium tracking-tight text-fg">{heading}</h2>
                {!hideSubtitle && <p className="text-xs text-fg-muted">{rawSubtitle}</p>}
              </div>
            </div>

            <div className="flex items-center gap-3">
              {connNotice && (
                <div className="flex items-center gap-2 rounded-md border border-status-warning/40 bg-status-warning/10 px-2.5 py-1 text-xs text-status-warning">
                  <span className="h-2 w-2 rounded-full bg-status-warning" aria-hidden="true" />
                  <span>{connNotice}</span>
                </div>
              )}
              <span className="font-mono text-xs tabular-nums text-fg-muted">
                {formatElapsed(elapsedSec)}
              </span>
              {isActive && (
                <button
                  type="button"
                  onClick={() => setConfirmCancelOpen(true)}
                  disabled={isCancelling}
                  className="inline-flex h-7 min-h-7 items-center justify-center rounded-md border border-border-strong bg-surface-elevated px-3 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-50 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
                >
                  {isCancelling ? "Cancelling..." : "Cancel"}
                </button>
              )}
            </div>
          </div>

          {/* Determinate native progress bar */}
          <div className="space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="text-fg-secondary tabular-nums">{progressLabel}</span>
              <span className="font-mono text-xs font-medium tabular-nums text-fg">
                {job.progress_pct}%
              </span>
            </div>
            <progress
              className="lunear-progress"
              max={100}
              value={job.progress_pct}
              style={
                isFailed
                  ? ({ "--progress-bar-fill": "var(--color-status-error)" } as CSSProperties)
                  : undefined
              }
              aria-label="Job progress"
            />
          </div>

          {/* 4-Milestone Stepper */}
          <ol className="grid grid-cols-1 sm:grid-cols-4 gap-3 pt-1">
            {milestones.map((step, index) => {
              const isDone = activeIndex > index;
              const isCurrent = activeIndex === index && isActive;
              const isErrored = isFailed && activeIndex === index;

              return (
                <li
                  key={step.id}
                  className={cn(
                    "rounded-md border p-3 space-y-1.5 transition-colors",
                    isErrored
                      ? "border-status-error/40 bg-status-error/10"
                      : isCurrent
                        ? "border-accent/60 bg-surface-elevated"
                        : isDone
                          ? "border-status-success/30 bg-surface-elevated/60"
                          : "border-border bg-bg/50",
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-medium text-fg">{step.label}</span>
                    {isDone ? (
                      <CheckCircle2
                        className="h-4 w-4 text-status-success shrink-0"
                        aria-hidden="true"
                      />
                    ) : isErrored ? (
                      <XCircle className="h-4 w-4 text-status-error shrink-0" aria-hidden="true" />
                    ) : isCurrent ? (
                      <Loader2
                        className="h-4 w-4 animate-spin text-status-analyzing shrink-0"
                        aria-hidden="true"
                      />
                    ) : (
                      <span
                        className="h-2 w-2 rounded-full bg-fg-subtle shrink-0"
                        aria-hidden="true"
                      />
                    )}
                  </div>
                  <p className="text-xs leading-snug text-fg-muted">{step.description}</p>
                </li>
              );
            })}
          </ol>
        </div>

        {/* Human-Friendly Error Recovery Banner */}
        {isFailed && friendlyError && (
          <div
            role="alert"
            className="rounded-lg border border-status-error/40 bg-status-error/10 p-4 space-y-3"
          >
            <div className="flex items-start gap-3">
              <AlertTriangle
                className="h-5 w-5 text-status-error shrink-0 mt-0.5"
                aria-hidden="true"
              />
              <div className="space-y-1 flex-1 min-w-0">
                <h3 className="text-sm font-medium text-fg">{friendlyError.summary}</h3>
                <p className="text-xs text-fg-secondary">
                  {friendlyError.reassurance} {friendlyError.action}
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2.5 pl-8">
              <button
                type="button"
                onClick={() => void onRetry()}
                disabled={isRetrying}
                className="inline-flex h-8 min-h-7 items-center gap-1.5 rounded-md bg-accent px-3.5 text-xs font-medium text-accent-fg hover:bg-accent-hover disabled:opacity-50 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
              >
                <RefreshCw
                  className={cn("h-3.5 w-3.5", isRetrying && "animate-spin")}
                  aria-hidden="true"
                />
                {isRetrying ? "Trying again..." : "Try again"}
              </button>
              {job.last_good_render_run && onViewLastGoodRender && (
                <button
                  type="button"
                  onClick={onViewLastGoodRender}
                  className="inline-flex h-8 min-h-7 items-center rounded-md border border-border-strong bg-surface-elevated px-3.5 text-xs font-medium text-fg hover:bg-white/10 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
                >
                  View previous export
                </button>
              )}
            </div>
          </div>
        )}

        {isCancelled && (
          <output className="block rounded-lg border border-border-strong bg-surface p-4">
            <div className="flex flex-wrap items-center justify-between gap-4">
              <p className="text-xs text-fg-secondary">
                This job was cancelled. Finished steps are kept.
              </p>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => void onRetry()}
                  disabled={isRetrying}
                  className="inline-flex h-8 min-h-7 items-center gap-1.5 rounded-md bg-accent px-3.5 text-xs font-medium text-accent-fg hover:bg-accent-hover disabled:opacity-50 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
                >
                  <RefreshCw
                    className={cn("h-3.5 w-3.5", isRetrying && "animate-spin")}
                    aria-hidden="true"
                  />
                  {isRetrying ? "Starting..." : "Try again"}
                </button>
                {job.last_good_render_run && onViewLastGoodRender && (
                  <button
                    type="button"
                    onClick={onViewLastGoodRender}
                    className="inline-flex h-8 min-h-7 items-center rounded-md border border-border-strong bg-surface-elevated px-3.5 text-xs font-medium text-fg hover:bg-white/10 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
                  >
                    View previous export
                  </button>
                )}
              </div>
            </div>
          </output>
        )}

        {/* Collapsible Technical Details Disclosure (raw error + event log) */}
        <details className="rounded-lg border border-border bg-surface group">
          <summary className="flex cursor-pointer list-none items-center justify-between px-4 py-3 text-xs font-medium text-fg-secondary hover:text-fg">
            <span>Details</span>
            <ChevronDown
              className="h-4 w-4 text-fg-muted transition-transform group-open:rotate-180"
              aria-hidden="true"
            />
          </summary>
          <div className="border-t border-border px-4 py-3 space-y-3">
            {friendlyError && (
              <div className="rounded-md border border-border bg-bg p-3 font-mono text-xs text-fg-secondary break-words space-y-1">
                <p className="text-fg font-medium">Error details</p>
                <p className="text-fg-muted">{friendlyError.details}</p>
              </div>
            )}
            <div className="max-h-56 overflow-y-auto custom-scrollbar font-mono text-xs space-y-1.5">
              {events.length === 0 ? (
                <p className="text-fg-muted">No status updates recorded yet.</p>
              ) : (
                events.map((ev) => (
                  <div key={ev.seq} className="flex items-start gap-3">
                    <span className="tabular-nums text-fg-muted shrink-0">
                      {formatServerTime(ev.created_at)}
                    </span>
                    <span className="tabular-nums text-status-analyzing shrink-0 w-10 text-right">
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
          </div>
        </details>
      </div>

      <ConfirmDialog
        open={confirmCancelOpen}
        title="Cancel this job?"
        description="This stops the current run immediately. Completed steps remain saved."
        confirmLabel="Cancel job"
        cancelLabel="Keep running"
        destructive
        busy={isCancelling}
        onConfirm={() => {
          setConfirmCancelOpen(false);
          void onCancel();
        }}
        onCancel={() => setConfirmCancelOpen(false)}
      />
    </div>
  );
}
