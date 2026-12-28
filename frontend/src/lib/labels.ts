import type {
  CodecSummary,
  ContentPreset,
  FramingMode,
  JobStatus,
  SmoothingPreset,
} from "@/api/schemas";
import type { ConnectionState } from "@/lib/sseClient";

// ---------------------------------------------------------------------------
// Framing Modes (single source of truth, editor language)
// ---------------------------------------------------------------------------

export const FRAMING_MODE_LABELS: Record<FramingMode, string> = {
  TRACK_SUBJECT: "Track subject",
  SPEAKER_CUT: "Follow speaker",
  SPLIT_SCREEN_2UP: "Split screen",
  FIT_WIDTH_BLUR_PAD: "Full width",
  STATIC_CENTER: "Center",
  MANUAL_CROP: "Manual crop",
};

export const FRAMING_MODE_OPTIONS: ReadonlyArray<{ value: FramingMode; label: string }> = [
  { value: "TRACK_SUBJECT", label: FRAMING_MODE_LABELS.TRACK_SUBJECT },
  { value: "SPEAKER_CUT", label: FRAMING_MODE_LABELS.SPEAKER_CUT },
  { value: "SPLIT_SCREEN_2UP", label: FRAMING_MODE_LABELS.SPLIT_SCREEN_2UP },
  { value: "FIT_WIDTH_BLUR_PAD", label: FRAMING_MODE_LABELS.FIT_WIDTH_BLUR_PAD },
  { value: "STATIC_CENTER", label: FRAMING_MODE_LABELS.STATIC_CENTER },
  { value: "MANUAL_CROP", label: FRAMING_MODE_LABELS.MANUAL_CROP },
];

export function getFramingModeLabel(mode: FramingMode): string {
  return FRAMING_MODE_LABELS[mode];
}

// ---------------------------------------------------------------------------
// Camera Movement / Smoothing Presets
// ---------------------------------------------------------------------------

export const SMOOTHING_PRESET_LABELS: Record<SmoothingPreset, string> = {
  LOCKED: "Still",
  CINEMATIC: "Smooth",
  RESPONSIVE: "Fast",
};

export const SMOOTHING_PRESET_OPTIONS: ReadonlyArray<{
  value: SmoothingPreset;
  label: string;
  description: string;
}> = [
  {
    value: "LOCKED",
    label: SMOOTHING_PRESET_LABELS.LOCKED,
    description: "Steady frame for talking heads and slides.",
  },
  {
    value: "CINEMATIC",
    label: SMOOTHING_PRESET_LABELS.CINEMATIC,
    description: "Gentle glide that follows movement.",
  },
  {
    value: "RESPONSIVE",
    label: SMOOTHING_PRESET_LABELS.RESPONSIVE,
    description: "Quick tracking for sports and rapid action.",
  },
];

export function getSmoothingLabel(preset: SmoothingPreset): string {
  return SMOOTHING_PRESET_LABELS[preset];
}

// ---------------------------------------------------------------------------
// Content Presets & Default Smoothing Mapping
// ---------------------------------------------------------------------------

export const CONTENT_PRESET_LABELS: Record<ContentPreset, string> = {
  AUTO_DIRECTOR: "Auto",
  SPEAKER_INTERVIEW: "People talking",
  SPORTS_ACTION: "Sports or action",
  SCREEN_DEMO: "Screen or slides",
};

export const CONTENT_PRESET_OPTIONS: ReadonlyArray<{
  value: ContentPreset;
  label: string;
  description: string;
}> = [
  {
    value: "AUTO_DIRECTOR",
    label: CONTENT_PRESET_LABELS.AUTO_DIRECTOR,
    description: "Picks the best framing for each shot automatically.",
  },
  {
    value: "SPEAKER_INTERVIEW",
    label: CONTENT_PRESET_LABELS.SPEAKER_INTERVIEW,
    description: "Follows active speakers with steady interview framing.",
  },
  {
    value: "SPORTS_ACTION",
    label: CONTENT_PRESET_LABELS.SPORTS_ACTION,
    description: "Fast tracking for athletes, plays, and quick motion.",
  },
  {
    value: "SCREEN_DEMO",
    label: CONTENT_PRESET_LABELS.SCREEN_DEMO,
    description: "Keeps slides, screens, and text readable at full width.",
  },
];

export function getContentPresetLabel(preset: ContentPreset): string {
  return CONTENT_PRESET_LABELS[preset];
}

export function getDefaultSmoothingForPreset(preset: ContentPreset): SmoothingPreset {
  switch (preset) {
    case "AUTO_DIRECTOR":
      return "CINEMATIC";
    case "SPEAKER_INTERVIEW":
      return "LOCKED";
    case "SCREEN_DEMO":
      return "LOCKED";
    case "SPORTS_ACTION":
      return "RESPONSIVE";
  }
}

// ---------------------------------------------------------------------------
// Job Statuses & Pipeline Stages
// ---------------------------------------------------------------------------

export const JOB_STATUS_LABELS: Record<JobStatus, string> = {
  PENDING_UPLOAD: "Uploading",
  QUEUED_ANALYSIS: "Starting",
  ANALYZING: "Analyzing",
  AWAITING_AUDIT: "Needs review",
  QUEUED_RENDER: "Starting render",
  RENDERING: "Rendering",
  COMPLETED: "Ready",
  FAILED: "Failed",
  CANCELLED: "Cancelled",
};

export function getJobStatusLabel(status: JobStatus): string {
  return JOB_STATUS_LABELS[status];
}

export function getJobPrimaryActionLabel(status: JobStatus): string {
  switch (status) {
    case "AWAITING_AUDIT":
      return "Review";
    case "COMPLETED":
      return "Export";
    default:
      return "Open";
  }
}

export interface StageMilestone {
  id: string;
  label: string;
  description: string;
}

export const ANALYSIS_STAGE_MILESTONES: readonly StageMilestone[] = [
  {
    id: "probing",
    label: "Finding shots",
    description: "Detecting cuts and frame boundaries",
  },
  {
    id: "director",
    label: "Choosing framing",
    description: "Identifying subjects, speakers, and best crop",
  },
  {
    id: "solving",
    label: "Smoothing camera",
    description: "Calculating steady camera motion for each shot",
  },
  {
    id: "ready",
    label: "Ready to review",
    description: "Ready for your review",
  },
];

export const RENDER_STAGE_MILESTONES: readonly StageMilestone[] = [
  {
    id: "queued",
    label: "Starting",
    description: "Preparing the render job",
  },
  {
    id: "solving",
    label: "Smoothing camera",
    description: "Finalizing camera paths for every shot",
  },
  {
    id: "rendering",
    label: "Rendering video",
    description: "Exporting your vertical video",
  },
  {
    id: "ready",
    label: "Ready",
    description: "Video ready to download",
  },
];

export function formatStageLabel(stage: string | null | undefined): string {
  if (!stage) return "Working";
  const upper = stage.trim().toUpperCase();
  if (upper.includes("UPLOAD")) return "Uploading";
  if (upper.includes("PROBE") || upper.includes("STAGE0") || upper.includes("STAGE_0")) {
    return "Finding shots";
  }
  if (
    upper.includes("DIRECTOR") ||
    upper.includes("STAGE2") ||
    upper.includes("STAGE_2") ||
    upper.includes("STAGE1") ||
    upper.includes("STAGE_1") ||
    upper.includes("TRACK")
  ) {
    return "Choosing framing";
  }
  if (upper.includes("SOLV") || upper.includes("STAGE3") || upper.includes("STAGE_3")) {
    return "Smoothing camera";
  }
  if (upper.includes("RENDER") || upper.includes("STAGE4") || upper.includes("STAGE_4")) {
    return "Rendering video";
  }
  if (upper.includes("QUEUE") || upper === "INIT") return "Starting";
  if (upper.includes("READY") || upper.includes("COMPLETE") || upper.includes("AUDIT")) {
    return "Ready";
  }
  return "Working";
}

/** Returns null when connected/idle; only surfaces "Reconnecting" if the live connection drops. */
export function formatConnectionState(state: ConnectionState): string | null {
  return state === "reconnecting" ? "Reconnecting" : null;
}

/** Cleans backend event text so legacy jargon strings never appear in the main UI. */
export function formatEventMessage(message: string | null | undefined, stage?: string): string {
  if (!message || message.trim().length === 0) {
    return formatStageLabel(stage);
  }
  const trimmed = message.trim();
  const lower = trimmed.toLowerCase();
  if (lower.includes("hitl") || lower.includes("awaiting_audit")) {
    return "Ready for review";
  }
  if (lower.includes("air gap")) {
    return lower.includes("render") ? "Render started" : "Preparing render";
  }
  if (/\bedl\b/i.test(trimmed)) {
    return trimmed.replace(/\bedl\b/gi, "framing plan");
  }
  if (/\bsse\b/i.test(trimmed)) {
    return trimmed.replace(/\bsse\b/gi, "live connection");
  }
  return trimmed;
}

// ---------------------------------------------------------------------------
// Review Reasons, Shot Titles, Track Labels
// ---------------------------------------------------------------------------

const REVIEW_REASON_MAP: Readonly<Record<string, string>> = {
  director_flagged_review: "The AI is unsure about this shot",
  subject_clipped: "The crop cuts the subject",
  downgraded_split_missing_secondary: "Only one person found for the split",
  downgraded_split_insufficient_separation: "The two people are too close to split",
  downgraded_speaker_cut_single_track: "Only one speaker found",
};

export function formatReviewReason(code: string): string {
  const normalized = code.trim();
  if (normalized in REVIEW_REASON_MAP) {
    return REVIEW_REASON_MAP[normalized];
  }
  if (normalized === "deterministic_fallback" || normalized.startsWith("deterministic_fallback:")) {
    return "The AI could not frame this shot. A default was used";
  }
  return "Check this shot";
}

export function getShotNumber(shotId: string, fallbackIndex?: number): number | null {
  const match = /^(?:shot|seg)_0*(\d+)/i.exec(shotId.trim());
  if (match) {
    const parsed = Number.parseInt(match[1], 10);
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
  }
  const trailing = /(\d+)/.exec(shotId);
  if (trailing) {
    const parsed = Number.parseInt(trailing[1], 10);
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
  }
  if (fallbackIndex !== undefined && fallbackIndex >= 0) {
    return fallbackIndex + 1;
  }
  return null;
}

export function formatShotTitle(shotId: string, fallbackIndex?: number): string {
  const num = getShotNumber(shotId, fallbackIndex);
  return num !== null ? `Shot ${num}` : "Shot";
}

const UPPERCASE_ACRONYMS: ReadonlySet<string> = new Set([
  "TV",
  "AI",
  "UI",
  "UX",
  "DJ",
  "MC",
  "PC",
  "VR",
  "AR",
  "HD",
  "4K",
  "8K",
  "3D",
  "2D",
  "ID",
  "URL",
  "LED",
  "LCD",
  "CEO",
  "CFO",
  "CTO",
  "MVP",
  "NBA",
  "NFL",
  "NHL",
  "MLB",
  "UFC",
  "FIFA",
  "CPU",
  "GPU",
  "API",
  "SDK",
  "PPT",
  "PDF",
  "BBQ",
  "SUV",
  "BMW",
  "UK",
  "US",
  "USA",
  "EU",
  "NYC",
  "LA",
  "HQ",
  "PR",
  "HR",
  "QA",
  "QR",
  "SIM",
  "USB",
  "HDMI",
]);

export function formatTrackLabel(label: string): string {
  const tokens = label
    .trim()
    .split(/[_\-\s]+/)
    .filter((token) => token.length > 0);
  if (tokens.length === 0) return "Subject";

  return tokens
    .map((token, idx) => {
      const upper = token.toUpperCase();
      if (UPPERCASE_ACRONYMS.has(upper)) {
        return upper;
      }
      if (token.length >= 2 && token === upper && /^[A-Z0-9]+$/.test(token)) {
        return token;
      }
      const lower = token.toLowerCase();
      if (idx === 0) {
        return lower.charAt(0).toUpperCase() + lower.slice(1);
      }
      return lower;
    })
    .join(" ");
}

// ---------------------------------------------------------------------------
// Friendly Three-Part Error Formatter (Summary + Reassurance + Action + Details)
// ---------------------------------------------------------------------------

export interface FriendlyError {
  summary: string;
  reassurance: string;
  action: string;
  details: string;
}

export type FriendlyErrorInput =
  | {
      code?: string | null;
      message?: string | null;
      detail?: string | null;
      stage?: string | null;
      status?: number;
    }
  | Error
  | string
  | null
  | undefined;

export function formatFriendlyError(error: FriendlyErrorInput): FriendlyError {
  let code = "";
  let rawMessage = "";
  let stage = "";
  let status: number | undefined;

  if (typeof error === "string") {
    rawMessage = error;
  } else if (error instanceof Error) {
    rawMessage = error.message;
    const maybeApi = error as { code?: unknown; detail?: unknown; status?: unknown };
    if (typeof maybeApi.code === "string") code = maybeApi.code;
    if (typeof maybeApi.detail === "string") rawMessage = maybeApi.detail;
    if (typeof maybeApi.status === "number") status = maybeApi.status;
  } else if (error && typeof error === "object") {
    if (typeof error.code === "string") code = error.code;
    if (typeof error.message === "string") rawMessage = error.message;
    else if (typeof error.detail === "string") rawMessage = error.detail;
    if (typeof error.stage === "string") stage = error.stage;
    if (typeof error.status === "number") status = error.status;
  }

  const combined = `${code} ${stage} ${rawMessage}`.toLowerCase();
  const detailParts: string[] = [];
  if (code) detailParts.push(`Code: ${code}`);
  if (stage) detailParts.push(`Stage: ${stage}`);
  if (rawMessage) detailParts.push(rawMessage);
  const details = detailParts.join(" · ") || "No additional technical details available.";

  if (
    status === 401 ||
    status === 403 ||
    combined.includes("unauthorized") ||
    combined.includes("session")
  ) {
    return {
      summary: "Your session expired.",
      reassurance: "Your saved work is safe.",
      action: "Reload the page to sign in again.",
      details,
    };
  }

  if (status === 409 || combined.includes("if-match") || combined.includes("conflict")) {
    return {
      summary: "A newer version was saved elsewhere.",
      reassurance: "Your edits are still on screen.",
      action: "Load the latest version before saving.",
      details,
    };
  }

  if (status === 413 || combined.includes("too large") || combined.includes("10 gib")) {
    return {
      summary: "This file is larger than the upload limit.",
      reassurance: "No other projects were affected.",
      action: "Export a smaller video file and try again.",
      details,
    };
  }

  if (
    status === 429 ||
    status === 503 ||
    combined.includes("quota") ||
    combined.includes("rate") ||
    combined.includes("resource_exhausted") ||
    combined.includes("busy") ||
    combined.includes("unavailable") ||
    combined.includes("overload")
  ) {
    const isRender = combined.includes("render");
    return {
      summary: isRender
        ? "The render stopped because the service was busy."
        : "The analysis stopped because the AI service was busy.",
      reassurance: isRender ? "Your framing edits are safe." : "Your upload is safe.",
      action: "Try again in a moment.",
      details,
    };
  }

  if (
    combined.includes("corrupt") ||
    combined.includes("decode") ||
    combined.includes("ffprobe") ||
    combined.includes("unsupported") ||
    combined.includes("invalid video")
  ) {
    return {
      summary: "The video file could not be read.",
      reassurance: "Your other projects are unaffected.",
      action: "Check the file or export it as MP4, then try again.",
      details,
    };
  }

  if (combined.includes("render")) {
    return {
      summary: "The video render stopped before finishing.",
      reassurance: "Your framing edits are saved.",
      action: "Try rendering again.",
      details,
    };
  }

  if (combined.includes("analy") || combined.includes("stage0") || combined.includes("stage2")) {
    return {
      summary: "The analysis stopped before finishing.",
      reassurance: "Your upload and completed steps are safe.",
      action: "Try again.",
      details,
    };
  }

  return {
    summary: "Something went wrong while processing this project.",
    reassurance: "Your upload and completed steps are safe.",
    action: "Try again.",
    details,
  };
}

// ---------------------------------------------------------------------------
// Export Metadata Formatting (Item 17)
// ---------------------------------------------------------------------------

export function formatFileSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes <= 0) {
    return "0 B";
  }
  const units = ["B", "KB", "MB", "GB"];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function formatCodecName(codec: string): string {
  const normalized = codec.trim().toLowerCase();
  if (normalized === "h264" || normalized === "avc" || normalized === "avc1") return "H.264";
  if (normalized === "h265" || normalized === "hevc" || normalized === "hvc1") return "H.265";
  if (normalized === "vp9") return "VP9";
  if (normalized === "av1") return "AV1";
  if (normalized === "aac") return "AAC";
  if (normalized === "opus") return "Opus";
  if (normalized === "mp3") return "MP3";
  return codec.trim().toUpperCase();
}

export function formatExportDetails(
  codecSummary: CodecSummary | Record<string, unknown> | null | undefined,
  outputBytes?: number | null,
): string {
  const summary = (codecSummary ?? {}) as Record<string, unknown>;
  const parts: string[] = [];

  const width = typeof summary.width === "number" && summary.width > 0 ? summary.width : null;
  const height = typeof summary.height === "number" && summary.height > 0 ? summary.height : null;
  if (width !== null && height !== null) {
    parts.push(`${width}×${height}`);
  } else if (typeof summary.resolution === "string" && summary.resolution.trim().length > 0) {
    parts.push(summary.resolution.trim().replace(/x/i, "×"));
  }

  const rawVideo =
    typeof summary.video === "string" && summary.video.trim().length > 0
      ? summary.video
      : typeof summary.video_codec === "string" && summary.video_codec.trim().length > 0
        ? summary.video_codec
        : null;
  if (rawVideo) {
    parts.push(formatCodecName(rawVideo));
  }

  const rawAudio =
    typeof summary.audio === "string" &&
    summary.audio.trim().length > 0 &&
    summary.audio.trim().toLowerCase() !== "none"
      ? summary.audio
      : null;
  if (rawAudio) {
    parts.push(formatCodecName(rawAudio));
  }

  const colorSpace =
    typeof summary.color_space === "string" ? summary.color_space.toLowerCase() : "";
  const colorPrimaries =
    typeof summary.color_primaries === "string" ? summary.color_primaries.toLowerCase() : "";
  if (colorSpace === "bt709" || colorPrimaries === "bt709") {
    parts.push("BT.709");
  }

  if (typeof outputBytes === "number" && Number.isFinite(outputBytes) && outputBytes > 0) {
    parts.push(formatFileSize(outputBytes));
  }

  return parts.join(" · ");
}

export function formatVersionLabel(version: number): string {
  return `Version ${version}`;
}
