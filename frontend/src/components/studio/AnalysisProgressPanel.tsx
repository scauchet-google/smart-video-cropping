import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Loader2,
  RefreshCw,
  XCircle,
} from "lucide-react";
import { useEffect, useState } from "react";
import type { JobDetail, JobEventPayload, JobStatus } from "@/api/schemas";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { JobStatusPill } from "@/components/common/StatusPill";
import type { ConnectionState } from "@/lib/sseClient";
import { cn } from "@/lib/utils";

interface Milestone {
  id: string;
  label: string;
  description: string;
}

const ANALYSIS_MILESTONES: readonly Milestone[] = [
  {
    id: "probing",
    label: "Probing",
    description: "Inspecting video geometry, scenes & active frame",
  },
  {
    id: "director",
    label: "Director",
    description: "Tracking subjects, speech diarization & framing intent",
  },
  { id: "solving", label: "Solving", description: "Computing per-shot camera trajectories" },
  { id: "ready", label: "Ready", description: "Reframe Studio ready for editorial review" },
];

const RENDER_MILESTONES: readonly Milestone[] = [
  { id: "queued", label: "Queued", description: "Preparing Air Gap render execution" },
  { id: "solving", label: "Solving", description: "Validating per-shot camera paths" },
  { id: "rendering", label: "Rendering", description: "Compositing & mastering vertical video" },
  { id: "ready", label: "Ready", description: "Mastered 9:16 MP4 ready for export" },
];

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

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function formatServerTime(iso: string): string {
  const idx = iso.indexOf("T");
  if (idx === -1) return iso;
  return iso.slice(idx + 1, idx + 9);
}

const ACTIVE_STATUSES: ReadonlySet<JobStatus> = new Set([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "QUEUED_RENDER",
  "RENDERING",
]);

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

  const isActive = ACTIVE_STATUSES.has(job.status);
  const isFailed = job.status === "FAILED";
  const isCancelled = job.status === "CANCELLED";
  const isRenderPhase =
    job.status === "QUEUED_RENDER" ||
    job.status === "RENDERING" ||
    (isFailed && job.active_edl_version >= 1);

  useEffect(() => {
    const startMs = Date.parse(job.created_at);
    const updateElapsed = () => {
      if (!Number.isFinite(startMs)) return;
      const endMs = isActive ? Date.now() : Date.parse(job.updated_at);
      setElapsedSec(
        Math.max(0, Math.floor(((Number.isFinite(endMs) ? endMs : Date.now()) - startMs) / 1000)),
      );
    };
    updateElapsed();
    if (!isActive) return;
    const id = setInterval(updateElapsed, 1000);
    return () => clearInterval(id);
  }, [isActive, job.created_at, job.updated_at]);

  const milestones = isRenderPhase ? RENDER_MILESTONES : ANALYSIS_MILESTONES;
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
            ? `Map-Reduce across ${taskCount} parallel segments`
            : (job.checkpoint_stage ?? job.status);

  const connColor =
    connectionState === "open"
      ? "bg-status-success"
      : connectionState === "polling"
        ? "bg-status-analyzing"
        : connectionState === "reconnecting" || connectionState === "connecting"
          ? "bg-status-warning"
          : "bg-fg-muted";
  const connLabel =
    connectionState === "open"
      ? "Live SSE"
      : connectionState === "polling"
        ? "Polling"
        : connectionState === "reconnecting"
          ? "Reconnecting"
          : connectionState === "connecting"
            ? "Connecting"
            : "Disconnected";

  return (
    <div className="flex-1 overflow-y-auto custom-scrollbar p-6">
      <div className="max-w-3xl mx-auto space-y-5">
        <div className="rounded-lg border border-border bg-surface p-5 space-y-5">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="space-y-1">
              <div className="flex items-center gap-2.5">
                <h2 className="text-base font-medium tracking-tight text-fg">
                  {isRenderPhase ? "Rendering 9:16 Master" : "Analyzing 16:9 Source"}
                </h2>
                <JobStatusPill status={job.status} />
              </div>
              <p className="text-xs text-fg-muted">
                {latestEvent?.message ??
                  (isRenderPhase
                    ? "Running shot-isolated camera solver and video compositor."
                    : "Running Gemini Helium video analysis and editorial direction.")}
              </p>
            </div>

            <div className="flex items-center gap-3">
              <div className="flex items-center gap-2 rounded-md border border-border bg-surface-elevated px-2.5 py-1 text-xs text-fg-muted">
                <span className={cn("h-2 w-2 rounded-full", connColor)} aria-hidden="true" />
                <span>{connLabel}</span>
              </div>
              <span className="font-mono text-xs tabular-nums text-fg-muted">
                {formatElapsed(elapsedSec)}
              </span>
              {isActive && (
                <button
                  type="button"
                  onClick={() => setConfirmCancelOpen(true)}
                  disabled={isCancelling}
                  className="rounded-md border border-border-strong bg-surface-elevated px-3 py-1.5 text-xs font-medium text-fg hover:bg-white/10 disabled:opacity-50 transition-colors"
                >
                  {isCancelling ? "Cancelling..." : "Cancel Job"}
                </button>
              )}
            </div>
          </div>

          {/* Determinate native progress bar */}
          <div className="space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="text-fg-secondary tabular-nums">{progressLabel}</span>
              <span className="font-mono font-medium tabular-nums text-fg">
                {job.progress_pct}%
              </span>
            </div>
            <progress
              className="lunear-progress"
              max={100}
              value={job.progress_pct}
              aria-label="Job pipeline progress"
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
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium text-fg">{step.label}</span>
                    {isDone ? (
                      <CheckCircle2 className="h-4 w-4 text-status-success" aria-hidden="true" />
                    ) : isErrored ? (
                      <XCircle className="h-4 w-4 text-status-error" aria-hidden="true" />
                    ) : isCurrent ? (
                      <Loader2
                        className="h-4 w-4 animate-spin text-status-analyzing"
                        aria-hidden="true"
                      />
                    ) : (
                      <span className="h-2 w-2 rounded-full bg-fg-subtle" aria-hidden="true" />
                    )}
                  </div>
                  <p className="text-[11px] leading-snug text-fg-muted">{step.description}</p>
                </li>
              );
            })}
          </ol>
        </div>

        {/* Error Recovery Banner */}
        {isFailed && (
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
                <h3 className="text-sm font-medium text-fg">
                  Pipeline failed{job.error?.stage ? ` during ${job.error.stage}` : ""}
                </h3>
                <p className="text-xs text-fg-secondary break-words">
                  {job.error?.message ?? "An unexpected error occurred during media processing."}
                </p>
                {job.error?.code && (
                  <p className="font-mono text-[11px] text-fg-muted">Code: {job.error.code}</p>
                )}
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2.5 pl-8">
              <button
                type="button"
                onClick={() => void onRetry()}
                disabled={isRetrying}
                className="inline-flex items-center gap-1.5 rounded-md bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-fg hover:bg-accent-hover disabled:opacity-50 transition-colors"
              >
                <RefreshCw
                  className={cn("h-3.5 w-3.5", isRetrying && "animate-spin")}
                  aria-hidden="true"
                />
                {isRetrying ? "Retrying..." : "Retry from Failed Stage"}
              </button>
              {job.last_good_render_run && onViewLastGoodRender && (
                <button
                  type="button"
                  onClick={onViewLastGoodRender}
                  className="rounded-md border border-border-strong bg-surface-elevated px-3.5 py-1.5 text-xs font-medium text-fg hover:bg-white/10 transition-colors"
                >
                  View Previous Render
                </button>
              )}
            </div>
          </div>
        )}

        {isCancelled && (
          <output className="block rounded-lg border border-border-strong bg-surface p-4">
            <div className="flex items-center justify-between gap-4">
              <p className="text-xs text-fg-secondary">
                This job was cancelled. No further compute is running.
              </p>
              {job.last_good_render_run && onViewLastGoodRender && (
                <button
                  type="button"
                  onClick={onViewLastGoodRender}
                  className="rounded-md border border-border-strong bg-surface-elevated px-3 py-1.5 text-xs font-medium text-fg hover:bg-white/10 transition-colors"
                >
                  View Previous Render
                </button>
              )}
            </div>
          </output>
        )}

        {/* Collapsible Technical Event Disclosure */}
        <details className="rounded-lg border border-border bg-surface group">
          <summary className="flex cursor-pointer list-none items-center justify-between px-4 py-3 text-xs font-medium text-fg-secondary hover:text-fg">
            <span>Technical Event Log ({events.length})</span>
            <ChevronDown
              className="h-4 w-4 text-fg-muted transition-transform group-open:rotate-180"
              aria-hidden="true"
            />
          </summary>
          <div className="border-t border-border px-4 py-3 max-h-56 overflow-y-auto custom-scrollbar font-mono text-[11px] space-y-1.5">
            {events.length === 0 ? (
              <p className="text-fg-muted">Waiting for pipeline telemetry events...</p>
            ) : (
              events.map((ev) => (
                <div key={ev.seq} className="flex items-start gap-3">
                  <span className="tabular-nums text-fg-muted shrink-0">
                    {formatServerTime(ev.created_at)}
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
        </details>
      </div>

      <ConfirmDialog
        open={confirmCancelOpen}
        title="Cancel active job?"
        description="This stops the active processing workflow immediately. Completed stage checkpoints remain saved."
        confirmLabel="Cancel Job"
        cancelLabel="Keep Running"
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
