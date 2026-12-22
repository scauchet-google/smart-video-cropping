import type { FramingMode, JobStatus } from "@/api/schemas";
import { cn } from "@/lib/utils";

interface StatusVisual {
  label: string;
  classes: string;
  dotClass: string;
}

const JOB_STATUS_META: Record<JobStatus, StatusVisual> = {
  PENDING_UPLOAD: {
    label: "Pending Upload",
    classes: "bg-surface-elevated text-fg-secondary border-border-strong",
    dotClass: "bg-fg-muted",
  },
  QUEUED_ANALYSIS: {
    label: "Queued Analysis",
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing",
  },
  ANALYZING: {
    label: "Analyzing",
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing animate-pulse",
  },
  AWAITING_AUDIT: {
    label: "Needs Review",
    classes: "bg-status-warning/12 text-status-warning border-status-warning/30",
    dotClass: "bg-status-warning",
  },
  QUEUED_RENDER: {
    label: "Queued Render",
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing",
  },
  RENDERING: {
    label: "Rendering",
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
    dotClass: "bg-status-analyzing animate-pulse",
  },
  COMPLETED: {
    label: "Ready",
    classes: "bg-status-success/12 text-status-success border-status-success/30",
    dotClass: "bg-status-success",
  },
  FAILED: {
    label: "Failed",
    classes: "bg-status-error/12 text-status-error border-status-error/30",
    dotClass: "bg-status-error",
  },
  CANCELLED: {
    label: "Cancelled",
    classes: "bg-surface-elevated text-fg-muted border-border-strong",
    dotClass: "bg-fg-muted",
  },
};

const FRAMING_MODE_META: Record<FramingMode, { label: string; classes: string }> = {
  TRACK_SUBJECT: {
    label: "Track Subject",
    classes: "bg-track-primary/12 text-track-primary border-track-primary/30",
  },
  SPEAKER_CUT: {
    label: "Speaker Cut",
    classes: "bg-status-analyzing/12 text-status-analyzing border-status-analyzing/30",
  },
  SPLIT_SCREEN_2UP: {
    label: "Split 2-Up",
    classes: "bg-track-secondary/12 text-track-secondary border-track-secondary/30",
  },
  FIT_WIDTH_BLUR_PAD: {
    label: "Fit + Blur",
    classes: "bg-status-warning/12 text-status-warning border-status-warning/30",
  },
  STATIC_CENTER: {
    label: "Static Center",
    classes: "bg-surface-elevated text-fg-secondary border-border-strong",
  },
  MANUAL_CROP: {
    label: "Manual Crop",
    classes: "bg-accent/18 text-fg border-accent/50",
  },
};

export function JobStatusPill({ status, className }: { status: JobStatus; className?: string }) {
  const meta = JOB_STATUS_META[status];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium tracking-tight whitespace-nowrap",
        meta.classes,
        className,
      )}
    >
      <span className={cn("h-1.5 w-1.5 rounded-full shrink-0", meta.dotClass)} aria-hidden="true" />
      {meta.label}
    </span>
  );
}

export function FramingModePill({ mode, className }: { mode: FramingMode; className?: string }) {
  const meta = FRAMING_MODE_META[mode];
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-[var(--radius-sm)] border px-2 py-0.5 font-mono text-[11px] font-medium tracking-tight whitespace-nowrap",
        meta.classes,
        className,
      )}
    >
      {meta.label}
    </span>
  );
}
