import {
  AlertCircle,
  Copy,
  Film,
  Loader2,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
} from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, apiUrl, deleteJob, listJobs } from "@/api/client";
import type { ContentPreset, JobStatus, JobSummary } from "@/api/schemas";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { JobStatusPill } from "@/components/common/StatusPill";
import { useToastStore } from "@/components/common/ToastRegion";
import type { PresetConfig } from "@/components/ingest/PresetSelector";
import {
  CONTENT_PRESET_OPTIONS,
  formatVersionLabel,
  getContentPresetLabel,
  getJobPrimaryActionLabel,
  getJobStatusLabel,
} from "@/lib/labels";
import { formatTimecode } from "@/lib/videoSync";

const STATUS_FILTER_ORDER: readonly JobStatus[] = [
  "AWAITING_AUDIT",
  "ANALYZING",
  "RENDERING",
  "COMPLETED",
  "FAILED",
  "QUEUED_ANALYSIS",
  "QUEUED_RENDER",
  "PENDING_UPLOAD",
  "CANCELLED",
];

const ACTIVE_POLL_STATUSES = new Set<JobStatus>([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "QUEUED_RENDER",
  "RENDERING",
]);

const RUNNING_STATUSES = new Set<JobStatus>([
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "QUEUED_RENDER",
  "RENDERING",
]);

const DEFAULT_PAGE_LIMIT = 24;
const MAX_API_LIMIT = 100;
const AUTO_REFRESH_INTERVAL_MS = 10_000;

function formatRelativeTime(iso: string): string {
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return iso;
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "Just now";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDays = Math.floor(diffHr / 24);
  if (diffDays < 30) return `${diffDays}d ago`;
  return new Date(ts).toLocaleDateString();
}

export function ProjectsDashboard() {
  const navigate = useNavigate();
  const pushToast = useToastStore((s) => s.pushToast);
  const searchId = useId();
  const statusId = useId();
  const presetId = useId();

  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<"" | JobStatus>("");
  const [presetFilter, setPresetFilter] = useState<"" | ContentPreset>("");

  const [deleteTarget, setDeleteTarget] = useState<JobSummary | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [failedThumbs, setFailedThumbs] = useState<ReadonlySet<string>>(() => new Set());

  const loadedCountRef = useRef(0);
  loadedCountRef.current = jobs.length;

  const silentAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchQuery.trim());
    }, 250);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  const fetchPage = useCallback(
    async (
      cursor: string | null,
      append: boolean,
      signal?: AbortSignal,
      options?: { silent?: boolean; limit?: number },
    ) => {
      const silent = options?.silent ?? false;
      const limit = options?.limit ?? DEFAULT_PAGE_LIMIT;

      if (!silent) {
        if (append) {
          setLoadingMore(true);
        } else if (loadedCountRef.current > 0) {
          setRefreshing(true);
        } else {
          setLoading(true);
        }
        setError(null);
      }

      try {
        const res = await listJobs(
          {
            cursor,
            limit,
            status: statusFilter || null,
            contentPreset: presetFilter || null,
            q: debouncedQuery || null,
          },
          signal,
        );
        setJobs((prev) => (append ? [...prev, ...res.items] : res.items));
        setNextCursor(res.next_cursor ?? null);
        if (silent) {
          setError(null);
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (!silent) {
          if (err instanceof ApiError && err.status === 401) {
            setError("Your session expired. Reload the page to sign in again.");
          } else {
            setError(err instanceof Error ? err.message : "Could not load projects.");
          }
        }
      } finally {
        if (!silent) {
          setLoading(false);
          setRefreshing(false);
          setLoadingMore(false);
        }
      }
    },
    [statusFilter, presetFilter, debouncedQuery],
  );

  // Initial load and filter changes
  useEffect(() => {
    const controller = new AbortController();
    void fetchPage(null, false, controller.signal);
    return () => controller.abort();
  }, [fetchPage]);

  const silentRefresh = useCallback(() => {
    silentAbortRef.current?.abort();
    const controller = new AbortController();
    silentAbortRef.current = controller;
    const limit = Math.min(MAX_API_LIMIT, Math.max(DEFAULT_PAGE_LIMIT, loadedCountRef.current));
    void fetchPage(null, false, controller.signal, { silent: true, limit });
  }, [fetchPage]);

  const hasActiveJobs = useMemo(
    () => jobs.some((job) => ACTIVE_POLL_STATUSES.has(job.status)),
    [jobs],
  );

  // Auto-refresh every 10s while any visible job is active and tab is visible;
  // also silently refresh once whenever the browser tab becomes visible again.
  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | null = null;

    const clearPoll = () => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };

    const startPollIfNeeded = () => {
      clearPoll();
      if (hasActiveJobs && document.visibilityState === "visible") {
        timer = setInterval(() => {
          if (document.visibilityState === "visible") {
            silentRefresh();
          }
        }, AUTO_REFRESH_INTERVAL_MS);
      }
    };

    startPollIfNeeded();

    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        silentRefresh();
        startPollIfNeeded();
      } else {
        clearPoll();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      clearPoll();
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      silentAbortRef.current?.abort();
    };
  }, [hasActiveJobs, silentRefresh]);

  const handleManualRefresh = () => {
    const limit = Math.min(MAX_API_LIMIT, Math.max(DEFAULT_PAGE_LIMIT, loadedCountRef.current));
    void fetchPage(null, false, undefined, { limit });
  };

  const handleDuplicate = (job: JobSummary) => {
    const presetDefaults: PresetConfig = {
      contentPreset: job.content_preset,
      smoothingPreset: job.smoothing_preset,
      wideFallback: "FIT_WIDTH_BLUR_PAD",
      targetAspect: "9:16",
      billingTier: "INTERACTIVE",
    };
    navigate("/new", { state: { presetDefaults } });
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await deleteJob(deleteTarget.job_id);
      setJobs((prev) => prev.filter((item) => item.job_id !== deleteTarget.job_id));
      pushToast("success", `Deleted "${deleteTarget.title}".`);
      setDeleteTarget(null);
    } catch (err) {
      pushToast(
        "error",
        err instanceof Error ? err.message : "Could not delete this project right now.",
      );
    } finally {
      setDeleting(false);
    }
  };

  const hasFilters = Boolean(debouncedQuery || statusFilter || presetFilter);

  return (
    <div className="mx-auto w-full max-w-[1344px] space-y-5">
      {/* Header */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-[-0.02em] text-fg">Projects</h1>
          <p className="mt-1 text-sm text-fg-muted">
            Turn 16:9 videos into vertical 9:16 clips, review shots, and re-render anytime.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleManualRefresh}
            disabled={loading || refreshing}
            title="Refresh projects"
            aria-label="Refresh projects"
            className="inline-flex h-9 w-9 items-center justify-center rounded-[var(--radius-md)] border border-border-strong bg-surface text-fg-secondary transition-colors duration-100 hover:bg-surface-elevated hover:text-fg disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            <RefreshCw
              className={`h-4 w-4 ${loading || refreshing ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
          </button>
          <Link
            to="/new"
            className="inline-flex min-h-9 items-center gap-1.5 rounded-[var(--radius-md)] bg-accent px-3.5 py-2 text-sm font-medium text-accent-fg transition-colors duration-150 hover:bg-accent-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            <Plus className="h-4 w-4" aria-hidden="true" />
            New Reframe
          </Link>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="grid grid-cols-1 gap-3 rounded-[var(--radius-lg)] border border-border bg-surface p-3 sm:grid-cols-12">
        <div className="relative sm:col-span-6">
          <label htmlFor={searchId} className="sr-only">
            Search projects
          </label>
          <Search
            className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-fg-muted"
            aria-hidden="true"
          />
          <input
            id={searchId}
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search by project title…"
            className="w-full rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated py-2 pr-3 pl-9 text-sm text-fg placeholder:text-fg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          />
        </div>

        <div className="sm:col-span-3">
          <label htmlFor={statusId} className="sr-only">
            Filter by status
          </label>
          <select
            id={statusId}
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as "" | JobStatus)}
            className="w-full rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3 py-2 text-sm text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            <option value="">All statuses</option>
            {STATUS_FILTER_ORDER.map((status) => (
              <option key={status} value={status}>
                {getJobStatusLabel(status)}
              </option>
            ))}
          </select>
        </div>

        <div className="sm:col-span-3">
          <label htmlFor={presetId} className="sr-only">
            Filter by video type
          </label>
          <select
            id={presetId}
            value={presetFilter}
            onChange={(e) => setPresetFilter(e.target.value as "" | ContentPreset)}
            className="w-full rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3 py-2 text-sm text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            <option value="">All video types</option>
            {CONTENT_PRESET_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Error State */}
      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-lg)] border border-status-error/35 bg-status-error/10 px-4 py-3 text-sm text-status-error"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{error}</span>
          </div>
          <button
            type="button"
            onClick={handleManualRefresh}
            className="inline-flex min-h-8 items-center rounded-[var(--radius-md)] border border-status-error/40 px-3 py-1 text-xs font-medium text-fg hover:bg-surface-elevated"
          >
            Try again
          </button>
        </div>
      )}

      {/* Loading Skeleton */}
      {loading && jobs.length === 0 ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {["sk-1", "sk-2", "sk-3", "sk-4", "sk-5", "sk-6"].map((key) => (
            <div
              key={key}
              className="h-52 animate-pulse rounded-[var(--radius-lg)] border border-border bg-surface"
            />
          ))}
        </div>
      ) : jobs.length === 0 ? (
        /* Empty State */
        <div className="flex flex-col items-center justify-center rounded-[var(--radius-lg)] border border-border bg-surface px-6 py-16 text-center">
          <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated text-fg-secondary">
            <Film className="h-6 w-6" aria-hidden="true" />
          </div>
          <h2 className="text-base font-semibold text-fg">
            {hasFilters ? "No matching projects" : "No reframing projects yet"}
          </h2>
          <p className="mt-1.5 max-w-md text-sm text-fg-muted">
            {hasFilters
              ? "Clear or adjust your search and filters to see other projects."
              : "Upload a 16:9 video or try a sample clip to create a vertical 9:16 version."}
          </p>
          <div className="mt-6 flex flex-wrap items-center justify-center gap-2.5">
            {hasFilters ? (
              <button
                type="button"
                onClick={() => {
                  setSearchQuery("");
                  setStatusFilter("");
                  setPresetFilter("");
                }}
                className="min-h-9 rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3.5 py-2 text-sm font-medium text-fg hover:bg-surface"
              >
                Reset filters
              </button>
            ) : (
              <>
                <Link
                  to="/new"
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-[var(--radius-md)] bg-accent px-4 py-2 text-sm font-medium text-accent-fg hover:bg-accent-hover"
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Upload video
                </Link>
                <Link
                  to="/new?samples=1"
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-4 py-2 text-sm font-medium text-fg hover:bg-surface"
                >
                  <Sparkles className="h-4 w-4 text-status-analyzing" aria-hidden="true" />
                  Try sample clip
                </Link>
              </>
            )}
          </div>
        </div>
      ) : (
        /* Jobs Grid */
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
            {jobs.map((job) => {
              const isRunning = RUNNING_STATUSES.has(job.status);
              const primaryActionLabel = getJobPrimaryActionLabel(job.status);

              return (
                <article
                  key={job.job_id}
                  className="flex flex-col overflow-hidden rounded-[var(--radius-lg)] border border-border bg-surface transition-colors duration-100 hover:border-border-strong"
                >
                  {/* Thumbnail Header */}
                  <Link
                    to={`/job/${encodeURIComponent(job.job_id)}`}
                    className="relative flex aspect-video items-center justify-center overflow-hidden border-b border-border bg-bg focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-accent"
                  >
                    {job.thumbnail_url && !failedThumbs.has(job.job_id) ? (
                      <img
                        src={
                          job.thumbnail_url.startsWith("/")
                            ? apiUrl(job.thumbnail_url)
                            : job.thumbnail_url
                        }
                        alt={`Thumbnail for ${job.title}`}
                        className="h-full w-full object-cover"
                        loading="lazy"
                        onError={() =>
                          setFailedThumbs((prev) => {
                            if (prev.has(job.job_id)) return prev;
                            const next = new Set(prev);
                            next.add(job.job_id);
                            return next;
                          })
                        }
                      />
                    ) : (
                      <Film className="h-7 w-7 text-fg-muted" aria-hidden="true" />
                    )}
                    <div className="absolute top-2.5 left-2.5">
                      <JobStatusPill status={job.status} />
                    </div>
                    <div className="absolute right-2.5 bottom-2.5 rounded-[var(--radius-sm)] border border-border-strong bg-bg/90 px-1.5 py-0.5 font-mono text-xs tabular-nums text-fg">
                      {job.duration_sec !== null && job.duration_sec !== undefined
                        ? formatTimecode(job.duration_sec)
                        : job.target_aspect}
                    </div>
                  </Link>

                  {/* Body */}
                  <div className="flex flex-1 flex-col justify-between gap-3 p-4">
                    <div className="space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <Link
                          to={`/job/${encodeURIComponent(job.job_id)}`}
                          className="truncate text-sm font-medium text-fg hover:text-status-analyzing"
                          title={job.title}
                        >
                          {job.title}
                        </Link>
                        <span className="shrink-0 font-mono text-xs tabular-nums text-fg-muted">
                          {job.active_edl_version > 0
                            ? formatVersionLabel(job.active_edl_version)
                            : "—"}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 text-xs text-fg-muted">
                        <span className="rounded-[var(--radius-sm)] border border-border bg-surface-elevated px-2 py-0.5 text-xs text-fg-secondary">
                          {getContentPresetLabel(job.content_preset)}
                        </span>
                        <span className="rounded-[var(--radius-sm)] border border-border bg-bg px-2 py-0.5 font-mono text-xs tabular-nums text-fg-muted">
                          {job.target_aspect}
                        </span>
                        <span className="ml-auto font-mono text-xs tabular-nums text-fg-muted">
                          {formatRelativeTime(job.updated_at)}
                        </span>
                      </div>

                      {isRunning && (
                        <div className="space-y-1 pt-1">
                          <div className="flex items-center justify-between font-mono text-xs tabular-nums text-status-analyzing">
                            <span>{getJobStatusLabel(job.status)}</span>
                            <span>{job.progress_pct}%</span>
                          </div>
                          <progress
                            className="lunear-progress"
                            value={job.progress_pct}
                            max={100}
                            aria-label={`${job.title} progress`}
                          />
                        </div>
                      )}
                    </div>

                    {/* Footer Actions */}
                    <div className="flex items-center justify-between gap-2 border-t border-border pt-3">
                      <Link
                        to={`/job/${encodeURIComponent(job.job_id)}`}
                        className="inline-flex min-h-8 items-center rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3 py-1.5 text-xs font-medium text-fg transition-colors duration-100 hover:border-accent hover:bg-accent hover:text-accent-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                      >
                        {primaryActionLabel}
                      </Link>

                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => handleDuplicate(job)}
                          title="Use these settings for a new project"
                          aria-label={`Duplicate settings from ${job.title}`}
                          className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-md)] border border-border bg-bg text-fg-muted transition-colors duration-100 hover:border-border-strong hover:text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                        >
                          <Copy className="h-4 w-4" aria-hidden="true" />
                        </button>
                        <button
                          type="button"
                          disabled={isRunning}
                          onClick={() => setDeleteTarget(job)}
                          title={
                            isRunning
                              ? "Cancel running job in Studio before deleting"
                              : "Delete project"
                          }
                          aria-label={`Delete ${job.title}`}
                          className="inline-flex h-8 w-8 items-center justify-center rounded-[var(--radius-md)] border border-border bg-bg text-fg-muted transition-colors duration-100 hover:border-status-error/40 hover:text-status-error disabled:cursor-not-allowed disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                        >
                          <Trash2 className="h-4 w-4" aria-hidden="true" />
                        </button>
                      </div>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>

          {nextCursor && (
            <div className="flex justify-center pt-2">
              <button
                type="button"
                disabled={loadingMore}
                onClick={() => void fetchPage(nextCursor, true)}
                className="inline-flex min-h-9 items-center gap-2 rounded-[var(--radius-md)] border border-border-strong bg-surface px-4 py-2 text-sm font-medium text-fg hover:bg-surface-elevated disabled:opacity-50"
              >
                {loadingMore && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
                Load more
              </button>
            </div>
          )}
        </div>
      )}

      <ConfirmDialog
        open={deleteTarget !== null}
        title="Delete project?"
        description={
          deleteTarget
            ? `Remove "${deleteTarget.title}" and its files from your projects? This cannot be undone.`
            : ""
        }
        confirmLabel="Delete project"
        destructive
        busy={deleting}
        onConfirm={() => void handleConfirmDelete()}
        onCancel={() => {
          if (!deleting) setDeleteTarget(null);
        }}
      />
    </div>
  );
}
