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
import { useCallback, useEffect, useId, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ApiError, deleteJob, listJobs } from "@/api/client";
import type { ContentPreset, JobStatus, JobSummary } from "@/api/schemas";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { JobStatusPill } from "@/components/common/StatusPill";
import { useToastStore } from "@/components/common/ToastRegion";
import type { PresetConfig } from "@/components/ingest/PresetSelector";
import { formatTimecode } from "@/lib/videoSync";

const STATUS_OPTIONS: readonly { value: "" | JobStatus; label: string }[] = [
  { value: "", label: "All statuses" },
  { value: "AWAITING_AUDIT", label: "Needs Review" },
  { value: "ANALYZING", label: "Analyzing" },
  { value: "RENDERING", label: "Rendering" },
  { value: "COMPLETED", label: "Ready" },
  { value: "FAILED", label: "Failed" },
  { value: "QUEUED_ANALYSIS", label: "Queued Analysis" },
  { value: "QUEUED_RENDER", label: "Queued Render" },
  { value: "PENDING_UPLOAD", label: "Pending Upload" },
  { value: "CANCELLED", label: "Cancelled" },
];

const PRESET_LABELS: Record<ContentPreset, string> = {
  AUTO_DIRECTOR: "Auto-Director",
  SPEAKER_INTERVIEW: "Speaker / Interview",
  SPORTS_ACTION: "Sports / Action",
  SCREEN_DEMO: "Screen Demo",
};

const ACTIVE_STATUSES = new Set<JobStatus>([
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "QUEUED_RENDER",
  "RENDERING",
]);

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
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<"" | JobStatus>("");
  const [presetFilter, setPresetFilter] = useState<"" | ContentPreset>("");

  const [deleteTarget, setDeleteTarget] = useState<JobSummary | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [failedThumbs, setFailedThumbs] = useState<ReadonlySet<string>>(() => new Set());

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(searchQuery.trim());
    }, 250);
    return () => clearTimeout(timer);
  }, [searchQuery]);

  const fetchPage = useCallback(
    async (cursor: string | null, append: boolean, signal?: AbortSignal) => {
      if (append) {
        setLoadingMore(true);
      } else {
        setLoading(true);
      }
      setError(null);

      try {
        const res = await listJobs(
          {
            cursor,
            limit: 24,
            status: statusFilter || null,
            contentPreset: presetFilter || null,
            q: debouncedQuery || null,
          },
          signal,
        );
        setJobs((prev) => (append ? [...prev, ...res.items] : res.items));
        setNextCursor(res.next_cursor ?? null);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (err instanceof ApiError && err.status === 401) {
          setError("Authentication required. Sign in through Cloud IAP or OIDC and retry.");
        } else {
          setError(err instanceof Error ? err.message : "Failed to load projects.");
        }
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [statusFilter, presetFilter, debouncedQuery],
  );

  useEffect(() => {
    const controller = new AbortController();
    void fetchPage(null, false, controller.signal);
    return () => controller.abort();
  }, [fetchPage]);

  const handleDuplicate = (job: JobSummary) => {
    const presetDefaults: PresetConfig = {
      contentPreset: job.content_preset,
      smoothingPreset: job.smoothing_preset,
      wideFallback: job.wide_fallback,
      targetAspect: job.target_aspect,
      billingTier: job.billing_tier,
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
        err instanceof Error ? err.message : "Unable to delete this job right now.",
      );
    } finally {
      setDeleting(false);
    }
  };

  const hasFilters = Boolean(debouncedQuery || statusFilter || presetFilter);

  return (
    <div className="mx-auto w-full max-w-[1344px] space-y-6">
      {/* Header */}
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-[-0.02em] text-fg">Projects</h1>
          <p className="mt-1 text-sm text-fg-muted">
            Reframe 16:9 broadcast and digital footage into vertical 9:16 deliverables with Air Gap
            re-rendering.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => void fetchPage(null, false)}
            disabled={loading}
            aria-label="Refresh projects list"
            className="inline-flex items-center gap-1.5 rounded-[var(--radius-md)] border border-border-strong bg-surface px-3 py-2 text-sm font-medium text-fg-secondary transition-colors duration-100 hover:bg-surface-elevated hover:text-fg disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            Refresh
          </button>
          <Link
            to="/new"
            className="inline-flex items-center gap-1.5 rounded-[var(--radius-md)] bg-accent px-3.5 py-2 text-sm font-medium text-accent-fg transition-colors duration-150 hover:bg-accent-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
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
            {STATUS_OPTIONS.map((opt) => (
              <option key={opt.value || "all"} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="sm:col-span-3">
          <label htmlFor={presetId} className="sr-only">
            Filter by content preset
          </label>
          <select
            id={presetId}
            value={presetFilter}
            onChange={(e) => setPresetFilter(e.target.value as "" | ContentPreset)}
            className="w-full rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3 py-2 text-sm text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          >
            <option value="">All presets</option>
            {(Object.entries(PRESET_LABELS) as [ContentPreset, string][]).map(([val, label]) => (
              <option key={val} value={val}>
                {label}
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
            onClick={() => void fetchPage(null, false)}
            className="rounded-[var(--radius-md)] border border-status-error/40 px-3 py-1 text-xs font-medium text-fg hover:bg-surface-elevated"
          >
            Retry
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
              ? "Clear or adjust your search and status filters to view other projects."
              : "Upload a 16:9 broadcast clip or launch a sample clip to generate an editable 9:16 framing plan."}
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
                className="rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3.5 py-2 text-sm font-medium text-fg hover:bg-surface"
              >
                Reset Filters
              </button>
            ) : (
              <>
                <Link
                  to="/new"
                  className="inline-flex items-center gap-1.5 rounded-[var(--radius-md)] bg-accent px-4 py-2 text-sm font-medium text-accent-fg hover:bg-accent-hover"
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  Upload Video
                </Link>
                <Link
                  to="/new?samples=1"
                  className="inline-flex items-center gap-1.5 rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-4 py-2 text-sm font-medium text-fg hover:bg-surface"
                >
                  <Sparkles className="h-4 w-4 text-status-analyzing" aria-hidden="true" />
                  Try Sample Clip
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
              const isRunning = ACTIVE_STATUSES.has(job.status);
              const primaryActionLabel =
                job.status === "AWAITING_AUDIT"
                  ? "Resume Audit"
                  : job.status === "COMPLETED"
                    ? "Open & Export"
                    : "Open Studio";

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
                        src={job.thumbnail_url}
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
                    <div className="absolute right-2.5 bottom-2.5 rounded-[var(--radius-sm)] border border-border-strong bg-bg/90 px-1.5 py-0.5 font-mono text-[11px] tabular-nums text-fg">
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
                        <span className="shrink-0 font-mono text-[11px] tabular-nums text-fg-muted">
                          {job.active_edl_version > 0 ? `v${job.active_edl_version}` : "—"}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5 text-xs text-fg-muted">
                        <span className="rounded-[var(--radius-sm)] border border-border bg-surface-elevated px-1.5 py-0.5 text-[11px] text-fg-secondary">
                          {PRESET_LABELS[job.content_preset]}
                        </span>
                        <span className="rounded-[var(--radius-sm)] border border-border bg-bg px-1.5 py-0.5 font-mono text-[11px] tabular-nums text-fg-muted">
                          {job.target_aspect}
                        </span>
                        <span className="ml-auto font-mono text-[11px] tabular-nums text-fg-muted">
                          {formatRelativeTime(job.updated_at)}
                        </span>
                      </div>

                      {isRunning && (
                        <div className="space-y-1 pt-1">
                          <div className="flex items-center justify-between font-mono text-[11px] tabular-nums text-status-analyzing">
                            <span>{job.status === "RENDERING" ? "Rendering" : "Analyzing"}</span>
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
                        className="rounded-[var(--radius-md)] border border-border-strong bg-surface-elevated px-3 py-1.5 text-xs font-medium text-fg transition-colors duration-100 hover:border-accent hover:bg-accent hover:text-accent-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                      >
                        {primaryActionLabel}
                      </Link>

                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => handleDuplicate(job)}
                          title="Duplicate preset settings for a new job"
                          aria-label={`Duplicate settings from ${job.title}`}
                          className="rounded-[var(--radius-md)] border border-border bg-bg p-1.5 text-fg-muted transition-colors duration-100 hover:border-border-strong hover:text-fg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                        >
                          <Copy className="h-3.5 w-3.5" aria-hidden="true" />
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
                          className="rounded-[var(--radius-md)] border border-border bg-bg p-1.5 text-fg-muted transition-colors duration-100 hover:border-status-error/40 hover:text-status-error disabled:cursor-not-allowed disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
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
                className="inline-flex items-center gap-2 rounded-[var(--radius-md)] border border-border-strong bg-surface px-4 py-2 text-sm font-medium text-fg hover:bg-surface-elevated disabled:opacity-50"
              >
                {loadingMore && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
                Load More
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
            ? `Soft-delete "${deleteTarget.title}" and schedule its artifacts for cleanup. This removes it from the dashboard.`
            : ""
        }
        confirmLabel="Delete Project"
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
