import { z } from "zod";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const NAIVE_ISO_DATETIME_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/;

/** Normalizes naive ISO datetime strings (no Z or +/-offset) as UTC by appending Z. */
export function normalizeUtcIsoDateTime(value: string): string {
  const trimmed = value.trim();
  if (NAIVE_ISO_DATETIME_RE.test(trimmed)) {
    return `${trimmed.replace(" ", "T")}Z`;
  }
  return trimmed;
}

export const IsoDateTimeSchema = z.preprocess(
  (val) => (typeof val === "string" ? normalizeUtcIsoDateTime(val) : val),
  z.string().datetime({ offset: true }),
);

const SafeMediaUrlSchema = z
  .string()
  .min(1)
  .refine(
    (value) => {
      if (value.startsWith("/")) return true;
      try {
        const parsed = new URL(value);
        return parsed.protocol === "http:" || parsed.protocol === "https:";
      } catch {
        return false;
      }
    },
    { message: "URL must be http(s) or a relative path" },
  );

// ---------------------------------------------------------------------------
// Locked Shared Enumerations (backend/app/models/contracts.py)
// ---------------------------------------------------------------------------

export const JobStatusSchema = z.enum([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "AWAITING_AUDIT",
  "QUEUED_RENDER",
  "RENDERING",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
]);
export type JobStatus = z.infer<typeof JobStatusSchema>;

export const FramingModeSchema = z.enum([
  "TRACK_SUBJECT",
  "SPEAKER_CUT",
  "SPLIT_SCREEN_2UP",
  "FIT_WIDTH_BLUR_PAD",
  "STATIC_CENTER",
  "MANUAL_CROP",
]);
export type FramingMode = z.infer<typeof FramingModeSchema>;

export const ContentPresetSchema = z.enum([
  "AUTO_DIRECTOR",
  "SPEAKER_INTERVIEW",
  "SPORTS_ACTION",
  "SCREEN_DEMO",
]);
export type ContentPreset = z.infer<typeof ContentPresetSchema>;

export const SmoothingPresetSchema = z.enum(["LOCKED", "CINEMATIC", "RESPONSIVE"]);
export type SmoothingPreset = z.infer<typeof SmoothingPresetSchema>;

export const WideFallbackSchema = z.enum(["FIT_WIDTH_BLUR_PAD", "STATIC_CENTER"]);
export type WideFallback = z.infer<typeof WideFallbackSchema>;

export const TargetAspectSchema = z.enum(["9:16", "4:5", "1:1"]);
export type TargetAspect = z.infer<typeof TargetAspectSchema>;

export const BillingTierSchema = z.enum(["INTERACTIVE", "ARCHIVE"]);
export type BillingTier = z.infer<typeof BillingTierSchema>;

export const TrackKindSchema = z.enum(["FACE", "PERSON", "OBJECT", "GROUNDED_ROI"]);
export type TrackKind = z.infer<typeof TrackKindSchema>;

export const SourceTypeSchema = z.enum(["UPLOAD", "DEMO"]);
export type SourceType = z.infer<typeof SourceTypeSchema>;

export const ALLOWED_UPLOAD_MIME_TYPES = [
  "video/mp4",
  "video/quicktime",
  "video/webm",
  "video/x-matroska",
] as const;

export type AllowedUploadMimeType = (typeof ALLOWED_UPLOAD_MIME_TYPES)[number];

// ---------------------------------------------------------------------------
// Canonical Geometry & Media Contracts
// ---------------------------------------------------------------------------

export const NormalizedPointSchema = z.object({
  x: z.number().min(0).max(1),
  y: z.number().min(0).max(1),
});
export type NormalizedPoint = z.infer<typeof NormalizedPointSchema>;

export const NormalizedBoxSchema = z
  .object({
    x_min: z.number().min(0).max(1),
    y_min: z.number().min(0).max(1),
    x_max: z.number().min(0).max(1),
    y_max: z.number().min(0).max(1),
  })
  .refine((b) => b.x_max > b.x_min && b.y_max > b.y_min, {
    message: "NormalizedBox requires x_max > x_min and y_max > y_min",
  });
export type NormalizedBox = z.infer<typeof NormalizedBoxSchema>;

export const MediaProfileSchema = z.object({
  schema_version: z.string(),
  source_codec: z.string(),
  coded_width: z.number().int().positive(),
  coded_height: z.number().int().positive(),
  rotation_deg: z.number().int(),
  sar: z.string(),
  display_width: z.number().int().positive(),
  display_height: z.number().int().positive(),
  source_fps_avg: z.string(),
  is_vfr: z.boolean(),
  target_fps_num: z.number().int().positive(),
  target_fps_den: z.number().int().positive(),
  video_start_time_sec: z.number(),
  duration_sec: z.number().positive(),
  total_frames: z.number().int().positive(),
  pix_fmt: z.string(),
  color_primaries: z.string(),
  color_transfer: z.string(),
  color_space: z.string(),
  is_hdr: z.boolean(),
  has_audio: z.boolean(),
  audio_codec: z.string().nullable().optional(),
  audio_sample_rate: z.number().int().nullable().optional(),
  audio_channels: z.number().int().nullable().optional(),
  narrow_source: z.boolean(),
  global_active_rect: NormalizedBoxSchema,
  warnings: z.array(z.string()),
});
export type MediaProfile = z.infer<typeof MediaProfileSchema>;

// ---------------------------------------------------------------------------
// Track Registry Contracts
// ---------------------------------------------------------------------------

export const FaceLandmarksSchema = z.object({
  head_bbox: NormalizedBoxSchema.nullable().optional(),
  eye_anchor: NormalizedPointSchema.nullable().optional(),
  gaze_dir_x: z.number().min(-1).max(1).default(0),
  lip_activity: z.number().min(0).max(1).default(0),
  speaking_score: z.number().min(0).max(1).default(0),
});
export type FaceLandmarks = z.infer<typeof FaceLandmarksSchema>;

export const TrackFrameSchema = z.object({
  frame_idx: z.number().int().nonnegative(),
  time_sec: z.number().nonnegative(),
  bbox: NormalizedBoxSchema,
  head_bbox: NormalizedBoxSchema.nullable().optional(),
  eye_anchor: NormalizedPointSchema.nullable().optional(),
  gaze_dir_x: z.number().min(-1).max(1).default(0),
  lip_activity: z.number().min(0).max(1).default(0),
  speaking_score: z.number().min(0).max(1).default(0),
  active_speaker: z.boolean().nullable().optional(),
  face_landmarks: FaceLandmarksSchema.nullable().optional(),
});
export type TrackFrame = z.infer<typeof TrackFrameSchema>;

export const TrackSchema = z.object({
  track_id: z.number().int().min(1),
  shot_id: z.string().min(1),
  kind: TrackKindSchema,
  label: z.string().min(1),
  confidence: z.number().min(0).max(1),
  linked_person_track_id: z.number().int().nullable().optional(),
  diarized_speaker_tag: z.string().nullable().optional(),
  mean_speaking_score: z.number().min(0).max(1).default(0),
  frames: z.array(TrackFrameSchema).default([]),
});
export type Track = z.infer<typeof TrackSchema>;

// ---------------------------------------------------------------------------
// FramingPlan / EDL Contracts
// ---------------------------------------------------------------------------

export const ManualCropKeyframeSchema = z.object({
  frame_idx: z.number().int().nonnegative(),
  time_sec: z.number().nonnegative(),
  cx: z.number().min(0).max(1),
  cy: z.number().min(0).max(1),
  zoom: z.number().min(1).max(3).default(1),
});
export type ManualCropKeyframe = z.infer<typeof ManualCropKeyframeSchema>;

export const PreviewPathPointSchema = z.object({
  frame_idx: z.number().int().nonnegative(),
  time_sec: z.number().nonnegative(),
  cx: z.number().min(0).max(1),
  cy: z.number().min(0).max(1),
  w_norm: z.number().gt(0).max(1),
  h_norm: z.number().gt(0).max(1),
  top_roi: NormalizedBoxSchema.nullable().optional(),
  bottom_roi: NormalizedBoxSchema.nullable().optional(),
});
export type PreviewPathPoint = z.infer<typeof PreviewPathPointSchema>;

export const ShotDecisionSchema = z.object({
  segment_id: z.string().min(1),
  shot_id: z.string().min(1),
  start_frame: z.number().int().nonnegative(),
  end_frame: z.number().int().positive(),
  start_time: z.number().nonnegative(),
  end_time: z.number().positive(),
  framing_mode: FramingModeSchema,
  smoothing_preset: SmoothingPresetSchema.default("CINEMATIC"),
  primary_track_id: z.number().int().nullable(),
  secondary_track_id: z.number().int().nullable(),
  grounded_roi: NormalizedBoxSchema.nullable(),
  manual_keyframes: z.array(ManualCropKeyframeSchema).default([]),
  blur_intensity: z.number().min(0).max(1).default(0.7),
  protected_text_boxes: z.array(NormalizedBoxSchema).default([]),
  confidence: z.number().min(0).max(1).default(1),
  needs_review: z.boolean().default(false),
  review_reasons: z.array(z.string()).default([]),
  reviewed: z.boolean().default(false),
  rationale: z.string().default(""),
  preview_path: z.array(PreviewPathPointSchema).default([]),
});
export type ShotDecision = z.infer<typeof ShotDecisionSchema>;

export const FramingPlanSchema = z.object({
  schema_version: z.string(),
  job_id: z.string().min(1),
  edl_version: z.number().int().min(1),
  target_aspect: TargetAspectSchema,
  content_preset: ContentPresetSchema,
  smoothing_preset: SmoothingPresetSchema,
  wide_fallback: WideFallbackSchema,
  source_model: z.string(),
  segments: z.array(ShotDecisionSchema).min(1),
});
export type FramingPlan = z.infer<typeof FramingPlanSchema>;

// ---------------------------------------------------------------------------
// REST & SSE DTOs (exact parity with backend/app/models/contracts.py)
// ---------------------------------------------------------------------------

export const DemoItemSchema = z.object({
  demo_id: z.string().min(1),
  title: z.string().min(1),
  archetype: z.string().min(1),
  duration_sec: z.number().nonnegative(),
  est_seconds: z.number().nonnegative(),
  thumbnail_url: SafeMediaUrlSchema.nullable().optional(),
});
export type DemoItem = z.infer<typeof DemoItemSchema>;

export const DemoListResponseSchema = z.object({
  demos: z.array(DemoItemSchema),
});
export type DemoListResponse = z.infer<typeof DemoListResponseSchema>;

export const CreateJobRequestSchema = z.object({
  source_type: SourceTypeSchema,
  title: z.string().min(1).max(200),
  filename: z.string().min(1).max(255).nullable().optional(),
  content_type: z.string().nullable().optional(),
  size_bytes: z.number().int().positive().nullable().optional(),
  demo_id: z.string().min(1).max(64).nullable().optional(),
  content_preset: ContentPresetSchema.default("AUTO_DIRECTOR"),
  smoothing_preset: SmoothingPresetSchema.default("CINEMATIC"),
  wide_fallback: WideFallbackSchema.default("FIT_WIDTH_BLUR_PAD"),
  target_aspect: TargetAspectSchema.default("9:16"),
  billing_tier: BillingTierSchema.default("INTERACTIVE"),
});
export type CreateJobRequest = z.infer<typeof CreateJobRequestSchema>;

export const CreateJobResponseSchema = z.object({
  job_id: z.string().min(1),
  status: JobStatusSchema,
  upload_url: SafeMediaUrlSchema.nullable().optional(),
  upload_headers: z.record(z.string(), z.string()).nullable().optional(),
  expires_at: IsoDateTimeSchema.nullable().optional(),
});
export type CreateJobResponse = z.infer<typeof CreateJobResponseSchema>;

export const UploadCompleteResponseSchema = z.object({
  job_id: z.string().min(1),
  status: JobStatusSchema,
});
export type UploadCompleteResponse = z.infer<typeof UploadCompleteResponseSchema>;

export const RenderRunStatusSchema = z.enum([
  "QUEUED_RENDER",
  "RENDERING",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
]);
export type RenderRunStatus = z.infer<typeof RenderRunStatusSchema>;

export const CodecSummarySchema = z
  .object({
    video: z.string().nullable().optional(),
    audio: z.string().nullable().optional(),
    width: z.number().int().positive().nullable().optional(),
    height: z.number().int().positive().nullable().optional(),
    color_space: z.string().nullable().optional(),
    color_primaries: z.string().nullable().optional(),
    faststart: z.boolean().nullable().optional(),
  })
  .passthrough();
export type CodecSummary = z.infer<typeof CodecSummarySchema>;

export const RenderRunSummarySchema = z.object({
  id: z.string().min(1),
  edl_version: z.number().int().min(1),
  target_aspect: TargetAspectSchema,
  smoothing_preset: SmoothingPresetSchema,
  status: RenderRunStatusSchema,
  task_count: z.number().int().min(1).default(1),
  output_bytes: z.number().int().nonnegative().nullable().optional(),
  codec_summary: CodecSummarySchema.default({}),
  duration_ms: z.number().int().nonnegative().nullable().optional(),
  error_code: z.string().nullable().optional(),
  error_message: z.string().nullable().optional(),
  created_at: IsoDateTimeSchema,
  completed_at: IsoDateTimeSchema.nullable().optional(),
});
export type RenderRunSummary = z.infer<typeof RenderRunSummarySchema>;

export const JobErrorDetailSchema = z.object({
  code: z.string(),
  message: z.string(),
  stage: z.string().nullable().optional(),
});
export type JobErrorDetail = z.infer<typeof JobErrorDetailSchema>;

export const CostMetricsSchema = z.object({
  prompt_tokens: z.number().int().nonnegative().default(0),
  cached_tokens: z.number().int().nonnegative().default(0),
  output_tokens: z.number().int().nonnegative().default(0),
  compute_vcpu_sec: z.number().nonnegative().default(0),
  estimated_usd: z.number().nonnegative().default(0),
  model: z.string().nullable().optional(),
});
export type CostMetrics = z.infer<typeof CostMetricsSchema>;

export const JobSummarySchema = z.object({
  job_id: z.string().min(1),
  title: z.string(),
  status: JobStatusSchema,
  content_preset: ContentPresetSchema,
  smoothing_preset: SmoothingPresetSchema,
  wide_fallback: WideFallbackSchema,
  target_aspect: TargetAspectSchema,
  billing_tier: BillingTierSchema,
  duration_sec: z.number().nonnegative().nullable().optional(),
  active_edl_version: z.number().int().nonnegative(),
  progress_pct: z.number().int().min(0).max(100),
  thumbnail_url: SafeMediaUrlSchema.nullable().optional(),
  created_at: IsoDateTimeSchema,
  updated_at: IsoDateTimeSchema,
});
export type JobSummary = z.infer<typeof JobSummarySchema>;

export const JobListResponseSchema = z.object({
  items: z.array(JobSummarySchema),
  next_cursor: z.string().nullable().optional(),
});
export type JobListResponse = z.infer<typeof JobListResponseSchema>;

export const JobDetailSchema = z.object({
  job_id: z.string().min(1),
  title: z.string(),
  status: JobStatusSchema,
  content_preset: ContentPresetSchema,
  smoothing_preset: SmoothingPresetSchema,
  wide_fallback: WideFallbackSchema,
  target_aspect: TargetAspectSchema,
  billing_tier: BillingTierSchema,
  progress_pct: z.number().int().min(0).max(100),
  checkpoint_stage: z.string().nullable().optional(),
  active_edl_version: z.number().int().nonnegative(),
  thumbnail_url: SafeMediaUrlSchema.nullable().optional(),
  latest_render_run: RenderRunSummarySchema.nullable().optional(),
  last_good_render_run: RenderRunSummarySchema.nullable().optional(),
  cost_metrics: CostMetricsSchema.default({
    prompt_tokens: 0,
    cached_tokens: 0,
    output_tokens: 0,
    compute_vcpu_sec: 0,
    estimated_usd: 0,
  }),
  error: JobErrorDetailSchema.nullable().optional(),
  created_at: IsoDateTimeSchema,
  updated_at: IsoDateTimeSchema,
});
export type JobDetail = z.infer<typeof JobDetailSchema>;

export const EdlShotPatchSchema = z.object({
  segment_id: z.string().min(1),
  shot_id: z.string().min(1),
  start_frame: z.number().int().nonnegative(),
  end_frame: z.number().int().positive(),
  start_time: z.number().nonnegative(),
  end_time: z.number().positive(),
  framing_mode: FramingModeSchema,
  smoothing_preset: SmoothingPresetSchema,
  primary_track_id: z.number().int().nullable(),
  secondary_track_id: z.number().int().nullable(),
  grounded_roi: NormalizedBoxSchema.nullable(),
  manual_keyframes: z.array(ManualCropKeyframeSchema),
  blur_intensity: z.number().min(0).max(1),
  protected_text_boxes: z.array(NormalizedBoxSchema),
  reviewed: z.boolean(),
});
export type EdlShotPatch = z.infer<typeof EdlShotPatchSchema>;

export const EdlUpdateRequestSchema = z.object({
  smoothing_preset: SmoothingPresetSchema,
  wide_fallback: WideFallbackSchema,
  target_aspect: TargetAspectSchema,
  segments: z.array(EdlShotPatchSchema).min(1),
});
export type EdlUpdateRequest = z.infer<typeof EdlUpdateRequestSchema>;

export const ShotThumbnailTileSchema = z.object({
  sheet_index: z.number().int().nonnegative(),
  col: z.number().int().nonnegative(),
  row: z.number().int().nonnegative(),
});
export type ShotThumbnailTile = z.infer<typeof ShotThumbnailTileSchema>;

export const SignedContactSheetSchema = z.object({
  sheet_index: z.number().int().nonnegative(),
  url: SafeMediaUrlSchema,
  columns: z.number().int().positive().default(10),
  rows: z.number().int().positive().default(10),
  tile_width: z.number().int().positive().default(160),
  tile_height: z.number().int().positive().default(90),
});
export type SignedContactSheet = z.infer<typeof SignedContactSheetSchema>;

export const EdlSolveRequestSchema = z.object({
  target_aspect: TargetAspectSchema.default("9:16"),
  segment: EdlShotPatchSchema,
});
export type EdlSolveRequest = z.infer<typeof EdlSolveRequestSchema>;

export const EdlSolveResponseSchema = z.object({
  segment_id: z.string().min(1),
  preview_path: z.array(PreviewPathPointSchema).default([]),
});
export type EdlSolveResponse = z.infer<typeof EdlSolveResponseSchema>;

export const EdlResponseSchema = z.object({
  edl: FramingPlanSchema,
  track_summaries: z.array(TrackSchema),
  media_profile: MediaProfileSchema,
  signed_source_url: SafeMediaUrlSchema,
  signed_thumbnails: z.record(z.string(), SafeMediaUrlSchema).default({}),
  thumbnail_sheets: z.array(SignedContactSheetSchema).default([]),
  shot_thumbnail_tiles: z.record(z.string(), ShotThumbnailTileSchema).default({}),
  expires_at: IsoDateTimeSchema,
});
export type EdlResponse = z.infer<typeof EdlResponseSchema>;

export const RenderTriggerRequestSchema = z.object({
  edl_version: z.number().int().min(1),
  target_aspect: TargetAspectSchema.default("9:16"),
  smoothing_preset: SmoothingPresetSchema.default("CINEMATIC"),
});
export type RenderTriggerRequest = z.infer<typeof RenderTriggerRequestSchema>;

export const RenderTriggerResponseSchema = z.object({
  render_run_id: z.string().min(1),
  status: JobStatusSchema,
});
export type RenderTriggerResponse = z.infer<typeof RenderTriggerResponseSchema>;

export const DownloadResponseSchema = z.object({
  playback_url: SafeMediaUrlSchema,
  download_url: SafeMediaUrlSchema,
  filename: z.string().min(1),
  bytes: z.number().int().nonnegative(),
  codec_summary: CodecSummarySchema.default({}),
  expires_at: IsoDateTimeSchema,
});
export type DownloadResponse = z.infer<typeof DownloadResponseSchema>;

export const RetryJobResponseSchema = z.object({
  job_id: z.string().min(1),
  status: JobStatusSchema,
  resumed_from_stage: z.string(),
});
export type RetryJobResponse = z.infer<typeof RetryJobResponseSchema>;

export const CancelJobResponseSchema = z.object({
  job_id: z.string().min(1),
  status: JobStatusSchema,
});
export type CancelJobResponse = z.infer<typeof CancelJobResponseSchema>;

export const JobEventTypeSchema = z.enum(["job_status", "stage_progress", "job_error"]);
export type JobEventType = z.infer<typeof JobEventTypeSchema>;

export const JobEventPayloadSchema = z.object({
  seq: z.number().int().min(1),
  job_id: z.string().min(1),
  event_type: JobEventTypeSchema,
  status: JobStatusSchema,
  stage: z.string(),
  progress_pct: z.number().int().min(0).max(100),
  message: z.string(),
  payload: z.record(z.string(), z.unknown()).default({}),
  created_at: IsoDateTimeSchema,
});
export type JobEventPayload = z.infer<typeof JobEventPayloadSchema>;

export const ReadyResponseSchema = z.object({
  status: z.enum(["ready", "degraded"]),
  db: z.string().optional(),
});
export type ReadyResponse = z.infer<typeof ReadyResponseSchema>;

/** Strips read-only ShotDecision metadata to satisfy strict backend EdlShotPatch (extra="forbid"). */
export function toEdlShotPatch(segment: ShotDecision): EdlShotPatch {
  return {
    segment_id: segment.segment_id,
    shot_id: segment.shot_id,
    start_frame: segment.start_frame,
    end_frame: segment.end_frame,
    start_time: segment.start_time,
    end_time: segment.end_time,
    framing_mode: segment.framing_mode,
    smoothing_preset: segment.smoothing_preset,
    primary_track_id: segment.primary_track_id,
    secondary_track_id: segment.secondary_track_id,
    grounded_roi: segment.grounded_roi,
    manual_keyframes: segment.manual_keyframes,
    blur_intensity: segment.blur_intensity,
    protected_text_boxes: segment.protected_text_boxes,
    reviewed: segment.reviewed,
  };
}
