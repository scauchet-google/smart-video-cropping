import type { FramingMode, JobStatus } from "@/api/schemas";
import { getFramingModeLabel, getJobStatusLabel } from "@/lib/labels";
import { cn } from "@/lib/utils";

interface StatusStyle {
  classes: string;
  dotClass: string;
}

const JOB_STATUS_STYLES: Record<JobStatus, StatusStyle> = {
  PENDING_UPLOAD: {
    classes: "bg-surface-elevated text-fg-secondary border-border-strong",
    dotClass: "bg-fg-muted",
  },
  QUEUED_ANALYSIS: {
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing",
  },
  ANALYZING: {
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing animate-pulse",
  },
  AWAITING_AUDIT: {
    classes: "bg-status-warning/12 text-status-warning border-status-warning/30",
    dotClass: "bg-status-warning",
  },
  QUEUED_RENDER: {
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing",
  },
  RENDERING: {
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing animate-pulse",
  },
  COMPLETED: {
    classes: "bg-status-success/12 text-status-success border-status-success/30",
    dotClass: "bg-status-success",
  },
  FAILED: {
    classes: "bg-status-error/12 text-status-error border-status-error/30",
    dotClass: "bg-status-error",
  },
  CANCELLED: {
    classes: "bg-surface-elevated text-fg-muted border-border-strong",
    dotClass: "bg-fg-muted",
  },
};

const FRAMING_MODE_STYLES: Record<FramingMode, string> = {
  TRACK_SUBJECT: "bg-track-primary/12 text-track-primary border-track-primary/30",
  SPEAKER_CUT: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
  SPLIT_SCREEN_2UP: "bg-track-secondary/12 text-track-secondary border-track-secondary/30",
  FIT_WIDTH_BLUR_PAD: "bg-status-warning/12 text-status-warning border-status-warning/30",
  STATIC_CENTER: "bg-surface-elevated text-fg-secondary border-border-strong",
  MANUAL_CROP: "bg-accent/18 text-fg border-accent/50",
};

export function JobStatusPill({ status, className }: { status: JobStatus; className?: string }) {
  const style = JOB_STATUS_STYLES[status];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium tracking-tight whitespace-nowrap",
        style.classes,
        className,
      )}
    >
      <span
        className={cn("h-1.5 w-1.5 shrink-0 rounded-full", style.dotClass)}
        aria-hidden="true"
      />
      {getJobStatusLabel(status)}
    </span>
  );
}

export function FramingModePill({ mode, className }: { mode: FramingMode; className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-[var(--radius-sm)] border px-2 py-0.5 text-xs font-medium tracking-tight whitespace-nowrap",
        FRAMING_MODE_STYLES[mode],
        className,
      )}
    >
      {getFramingModeLabel(mode)}
    </span>
  );
}
