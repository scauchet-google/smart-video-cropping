import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type ApiError,
  apiBaseUrl,
  apiUrl,
  cancelJob,
  checkHealth,
  completeUpload,
  createJob,
  deleteJob,
  getDownload,
  getEdl,
  getJob,
  listDemos,
  listJobs,
  retryJob,
  solveEdlShot,
  triggerRender,
  updateEdl,
} from "@/api/client";
import {
  CodecSummarySchema,
  CreateJobResponseSchema,
  DownloadResponseSchema,
  EdlResponseSchema,
  EdlSolveResponseSchema,
  EdlUpdateRequestSchema,
  IsoDateTimeSchema,
  JobDetailSchema,
  JobEventPayloadSchema,
  NormalizedBoxSchema,
  normalizeUtcIsoDateTime,
  RenderRunSummarySchema,
  type ShotDecision,
  TrackFrameSchema,
  toEdlShotPatch,
} from "@/api/schemas";
import {
  CONTENT_PRESET_LABELS,
  FRAMING_MODE_LABELS,
  formatConnectionState,
  formatEventMessage,
  formatExportDetails,
  formatFriendlyError,
  formatReviewReason,
  formatShotTitle,
  formatStageLabel,
  formatTrackLabel,
  getDefaultSmoothingForPreset,
  getJobPrimaryActionLabel,
  JOB_STATUS_LABELS,
  SMOOTHING_PRESET_LABELS,
} from "@/lib/labels";

const NOW_ISO = "2026-12-22T20:15:00.123456+00:00";

function makeSampleMediaProfile() {
  return {
    schema_version: "3.0",
    source_codec: "h264",
    coded_width: 1280,
    coded_height: 720,
    rotation_deg: 0,
    sar: "1:1",
    display_width: 1280,
    display_height: 720,
    source_fps_avg: "24000/1001",
    is_vfr: false,
    target_fps_num: 24000,
    target_fps_den: 1001,
    video_start_time_sec: 0,
    duration_sec: 60.04,
    total_frames: 1440,
    pix_fmt: "yuv420p",
    color_primaries: "bt709",
    color_transfer: "bt709",
    color_space: "bt709",
    is_hdr: false,
    has_audio: true,
    audio_codec: "aac",
    audio_sample_rate: 48000,
    audio_channels: 2,
    narrow_source: false,
    global_active_rect: { x_min: 0, y_min: 0, x_max: 1, y_max: 1 },
    warnings: [],
  };
}

function makeSampleSegment(overrides: Partial<ShotDecision> = {}): ShotDecision {
  return {
    segment_id: "seg_0001",
    shot_id: "shot_0001",
    start_frame: 0,
    end_frame: 48,
    start_time: 0,
    end_time: 2,
    framing_mode: "TRACK_SUBJECT",
    smoothing_preset: "CINEMATIC",
    primary_track_id: 1,
    secondary_track_id: null,
    grounded_roi: null,
    manual_keyframes: [],
    blur_intensity: 0.7,
    protected_text_boxes: [],
    confidence: 0.94,
    needs_review: false,
    review_reasons: [],
    reviewed: false,
    rationale: "Tracks main speaker.",
    preview_path: [
      { frame_idx: 0, time_sec: 0, cx: 0.5, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
      { frame_idx: 47, time_sec: 1.958, cx: 0.52, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
    ],
    ...overrides,
  };
}

function makeSampleEdlResponse(version = 1) {
  return {
    edl: {
      schema_version: "3.0",
      job_id: "job-123",
      edl_version: version,
      target_aspect: "9:16",
      content_preset: "AUTO_DIRECTOR",
      smoothing_preset: "CINEMATIC",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      source_model: "gemini-4-hydrogen",
      segments: [makeSampleSegment()],
    },
    track_summaries: [
      {
        track_id: 1,
        shot_id: "shot_0001",
        kind: "FACE",
        label: "speaker",
        confidence: 0.95,
        mean_speaking_score: 0.85,
        frames: [
          {
            frame_idx: 0,
            time_sec: 0,
            bbox: { x_min: 0.35, y_min: 0.15, x_max: 0.6, y_max: 0.55 },
            gaze_dir_x: 0.1,
            lip_activity: 0.8,
            speaking_score: 0.85,
            active_speaker: true,
          },
        ],
      },
    ],
    media_profile: makeSampleMediaProfile(),
    signed_source_url: "https://storage.googleapis.com/fsa-smart-crop/raw/t/job-123/source.mp4",
    signed_thumbnails: {
      shot_0001: "https://storage.googleapis.com/fsa-smart-crop/artifacts/job-123/thumb_1.jpg",
    },
    thumbnail_sheets: [
      {
        sheet_index: 0,
        url: "/api/v1/local-storage/objects/contact_sheet_0.jpg",
        columns: 10,
        rows: 10,
        tile_width: 160,
        tile_height: 90,
      },
    ],
    shot_thumbnail_tiles: {
      shot_0001: { sheet_index: 0, col: 0, row: 0 },
    },
    expires_at: NOW_ISO,
  };
}

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: {
      ...(status === 204 ? {} : { "Content-Type": "application/json" }),
      ...headers,
    },
  });
}

describe("Zod schemas (backend contract parity, UTC normalization, contact sheets & active_speaker)", () => {
  it("validates NormalizedBox ordering and rejects inverted coordinates", () => {
    expect(
      NormalizedBoxSchema.safeParse({ x_min: 0.1, y_min: 0.2, x_max: 0.8, y_max: 0.9 }).success,
    ).toBe(true);
    expect(
      NormalizedBoxSchema.safeParse({ x_min: 0.8, y_min: 0.2, x_max: 0.1, y_max: 0.9 }).success,
    ).toBe(false);
    expect(
      NormalizedBoxSchema.safeParse({ x_min: 0.1, y_min: 0.5, x_max: 0.8, y_max: 0.5 }).success,
    ).toBe(false);
  });

  it("blocks unsafe URL schemes (javascript:, gs:, data:) in media URL and contact sheet fields", () => {
    for (const badUrl of [
      "javascript:alert(1)",
      "gs://fsa-smart-crop/secret.mp4",
      "data:text/html,<script>alert(1)</script>",
    ]) {
      const parsed = DownloadResponseSchema.safeParse({
        playback_url: badUrl,
        download_url: "https://storage.googleapis.com/ok.mp4",
        filename: "out.mp4",
        bytes: 100,
        expires_at: NOW_ISO,
      });
      expect(parsed.success).toBe(false);

      const badSheetEdl = EdlResponseSchema.safeParse({
        ...makeSampleEdlResponse(1),
        thumbnail_sheets: [
          { sheet_index: 0, url: badUrl, columns: 10, rows: 10, tile_width: 160, tile_height: 90 },
        ],
      });
      expect(badSheetEdl.success).toBe(false);
    }

    const relativeOk = DownloadResponseSchema.safeParse({
      playback_url: "/api/v1/local-storage/objects/abc.sig",
      download_url: "http://127.0.0.1/api/v1/local-storage/objects/abc.sig",
      filename: "out.mp4",
      bytes: 100,
      expires_at: "2026-12-22T20:15:00Z",
    });
    expect(relativeOk.success).toBe(true);
  });

  it("normalizes naive ISO datetimes as UTC Z while preserving explicit offsets (Item 17)", () => {
    expect(normalizeUtcIsoDateTime("2026-12-22T20:15:00")).toBe("2026-12-22T20:15:00Z");
    expect(normalizeUtcIsoDateTime("2026-12-22T20:15:00.123456")).toBe(
      "2026-12-22T20:15:00.123456Z",
    );
    expect(normalizeUtcIsoDateTime("2026-12-22 20:15:00")).toBe("2026-12-22T20:15:00Z");
    expect(normalizeUtcIsoDateTime("2026-12-22T20:15:00+02:00")).toBe("2026-12-22T20:15:00+02:00");
    expect(normalizeUtcIsoDateTime("2026-12-22T20:15:00Z")).toBe("2026-12-22T20:15:00Z");

    const naiveParsed = IsoDateTimeSchema.parse("2026-12-22T20:15:00");
    expect(naiveParsed).toBe("2026-12-22T20:15:00Z");
    expect(Date.parse(naiveParsed)).toBe(Date.UTC(2026, 11, 22, 20, 15, 0));

    for (const ts of [
      "2026-12-22T20:15:00Z",
      "2026-12-22T20:15:00.123456+00:00",
      "2026-12-22T20:15:00",
      "2026-12-22T20:15:00.500",
    ]) {
      const res = JobEventPayloadSchema.safeParse({
        seq: 1,
        job_id: "job-1",
        event_type: "job_status",
        status: "QUEUED_ANALYSIS",
        stage: "INIT",
        progress_pct: 0,
        message: "Queued",
        created_at: ts,
      });
      expect(res.success).toBe(true);
      if (res.success) {
        expect(
          res.data.created_at.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(res.data.created_at),
        ).toBe(true);
      }
    }

    expect(IsoDateTimeSchema.safeParse("not-a-timestamp").success).toBe(false);
  });

  it("validates TrackFrame active_speaker optional/nullable strictness (Item 11)", () => {
    const baseFrame = {
      frame_idx: 10,
      time_sec: 0.4,
      bbox: { x_min: 0.1, y_min: 0.1, x_max: 0.4, y_max: 0.5 },
      speaking_score: 0.8,
    };

    const legacy = TrackFrameSchema.parse(baseFrame);
    expect(legacy.active_speaker).toBeUndefined();

    const explicitlyFalse = TrackFrameSchema.parse({ ...baseFrame, active_speaker: false });
    expect(explicitlyFalse.active_speaker).toBe(false);

    const explicitlyNull = TrackFrameSchema.parse({ ...baseFrame, active_speaker: null });
    expect(explicitlyNull.active_speaker).toBeNull();

    const explicitlyTrue = TrackFrameSchema.parse({ ...baseFrame, active_speaker: true });
    expect(explicitlyTrue.active_speaker).toBe(true);

    expect(TrackFrameSchema.safeParse({ ...baseFrame, active_speaker: "yes" }).success).toBe(false);
  });

  it("parses contact sheets and defaults thumbnail_sheets / shot_thumbnail_tiles when omitted (Item 7)", () => {
    const withSheets = EdlResponseSchema.parse(makeSampleEdlResponse(1));
    expect(withSheets.thumbnail_sheets).toHaveLength(1);
    expect(withSheets.thumbnail_sheets[0].columns).toBe(10);
    expect(withSheets.shot_thumbnail_tiles.shot_0001).toEqual({ sheet_index: 0, col: 0, row: 0 });

    const {
      thumbnail_sheets: _s,
      shot_thumbnail_tiles: _t,
      ...legacyPayload
    } = makeSampleEdlResponse(1);
    const parsedLegacy = EdlResponseSchema.parse(legacyPayload);
    expect(parsedLegacy.thumbnail_sheets).toEqual([]);
    expect(parsedLegacy.shot_thumbnail_tiles).toEqual({});
  });

  it("parses export codec_summary fields on RenderRunSummary and DownloadResponse (Item 17)", () => {
    const codec = CodecSummarySchema.parse({
      video: "h264",
      audio: "aac",
      width: 1080,
      height: 1920,
      color_space: "bt709",
      color_primaries: "bt709",
      faststart: true,
    });
    expect(codec.width).toBe(1080);
    expect(codec.height).toBe(1920);
    expect(codec.video).toBe("h264");
    expect(codec.audio).toBe("aac");
    expect(codec.color_space).toBe("bt709");

    const run = RenderRunSummarySchema.parse({
      id: "run-1",
      edl_version: 2,
      target_aspect: "9:16",
      smoothing_preset: "CINEMATIC",
      status: "COMPLETED",
      output_bytes: 34_078_720,
      codec_summary: codec,
      created_at: "2026-12-22T20:15:00",
    });
    expect(run.created_at).toBe("2026-12-22T20:15:00Z");
    expect(run.codec_summary.width).toBe(1080);
  });

  it("toEdlShotPatch strips read-only ShotDecision metadata cleanly", () => {
    const seg = makeSampleSegment({ confidence: 0.77, rationale: "AI note", needs_review: true });
    const patch = toEdlShotPatch(seg);
    expect("confidence" in patch).toBe(false);
    expect("rationale" in patch).toBe(false);
    expect("preview_path" in patch).toBe(false);
    expect("needs_review" in patch).toBe(false);
    expect(
      EdlUpdateRequestSchema.safeParse({
        smoothing_preset: "CINEMATIC",
        wide_fallback: "FIT_WIDTH_BLUR_PAD",
        target_aspect: "9:16",
        segments: [patch],
      }).success,
    ).toBe(true);
  });

  it("validates CreateJobResponse, JobDetail, EdlSolveResponse, and EdlResponse contracts", () => {
    expect(
      CreateJobResponseSchema.safeParse({
        job_id: "job-1",
        status: "PENDING_UPLOAD",
        upload_url: "https://storage.googleapis.com/upload",
        upload_headers: { "x-goog-resumable": "start", "Content-Type": "video/mp4" },
        expires_at: NOW_ISO,
      }).success,
    ).toBe(true);
    expect(EdlResponseSchema.safeParse(makeSampleEdlResponse(1)).success).toBe(true);
    expect(
      EdlSolveResponseSchema.safeParse({
        segment_id: "seg_0001",
        preview_path: [{ frame_idx: 0, time_sec: 0, cx: 0.5, cy: 0.5, w_norm: 0.3164, h_norm: 1 }],
      }).success,
    ).toBe(true);
    expect(
      JobDetailSchema.safeParse({
        job_id: "job-1",
        title: "Sample",
        status: "AWAITING_AUDIT",
        content_preset: "AUTO_DIRECTOR",
        smoothing_preset: "CINEMATIC",
        wide_fallback: "FIT_WIDTH_BLUR_PAD",
        target_aspect: "9:16",
        billing_tier: "INTERACTIVE",
        progress_pct: 100,
        active_edl_version: 1,
        created_at: NOW_ISO,
        updated_at: NOW_ISO,
      }).success,
    ).toBe(true);
  });
});

describe("Editor labels & formatting (lib/labels.ts — Items 14, 15, 17)", () => {
  it("provides clean editor labels with zero forbidden internal jargon", () => {
    expect(FRAMING_MODE_LABELS).toEqual({
      TRACK_SUBJECT: "Track subject",
      SPEAKER_CUT: "Follow speaker",
      SPLIT_SCREEN_2UP: "Split screen",
      FIT_WIDTH_BLUR_PAD: "Full width",
      STATIC_CENTER: "Center",
      MANUAL_CROP: "Manual crop",
    });
    expect(SMOOTHING_PRESET_LABELS).toEqual({
      LOCKED: "Still",
      CINEMATIC: "Smooth",
      RESPONSIVE: "Fast",
    });
    expect(CONTENT_PRESET_LABELS).toEqual({
      AUTO_DIRECTOR: "Auto",
      SPEAKER_INTERVIEW: "People talking",
      SPORTS_ACTION: "Sports or action",
      SCREEN_DEMO: "Screen or slides",
    });
    expect(JOB_STATUS_LABELS.AWAITING_AUDIT).toBe("Needs review");
    expect(getJobPrimaryActionLabel("AWAITING_AUDIT")).toBe("Review");

    expect(formatStageLabel("STAGE0_PROBE")).toBe("Finding shots");
    expect(formatStageLabel("STAGE2_DIRECTOR")).toBe("Choosing framing");
    expect(formatStageLabel("STAGE3_SOLVING")).toBe("Smoothing camera");

    expect(formatConnectionState("open")).toBeNull();
    expect(formatConnectionState("polling")).toBeNull();
    expect(formatConnectionState("closed")).toBeNull();
    expect(formatConnectionState("reconnecting")).toBe("Reconnecting");

    expect(formatEventMessage("Ready for HITL audit")).toBe("Ready for review");
    expect(formatEventMessage("Render started over Air Gap.")).toBe("Render started");

    const allUiStrings = [
      ...Object.values(FRAMING_MODE_LABELS),
      ...Object.values(SMOOTHING_PRESET_LABELS),
      ...Object.values(CONTENT_PRESET_LABELS),
      ...Object.values(JOB_STATUS_LABELS),
    ];
    for (const label of allUiStrings) {
      expect(label).not.toMatch(/\b(EDL|Air Gap|SSE|HITL)\b/i);
      expect(label).not.toContain("_");
    }
  });

  it("maps review reason codes, shot titles, track labels, preset defaults, errors, and export details", () => {
    expect(formatReviewReason("director_flagged_review")).toBe("The AI is unsure about this shot");
    expect(formatReviewReason("subject_clipped")).toBe("The crop cuts the subject");
    expect(formatReviewReason("downgraded_split_missing_secondary")).toBe(
      "Only one person found for the split",
    );
    expect(formatReviewReason("downgraded_split_insufficient_separation")).toBe(
      "The two people are too close to split",
    );
    expect(formatReviewReason("downgraded_speaker_cut_single_track")).toBe(
      "Only one speaker found",
    );
    expect(formatReviewReason("deterministic_fallback:quota")).toBe(
      "The AI could not frame this shot. A default was used",
    );
    expect(formatReviewReason("unknown_future_code")).toBe("Check this shot");

    expect(formatShotTitle("shot_0009")).toBe("Shot 9");
    expect(formatShotTitle("seg_0012_s300")).toBe("Shot 12");
    expect(formatShotTitle("custom", 3)).toBe("Shot 4");

    expect(formatTrackLabel("father_and_daughter_watching_tv")).toBe(
      "Father and daughter watching TV",
    );
    expect(formatTrackLabel("ai_ui_presenter")).toBe("AI UI presenter");

    expect(getDefaultSmoothingForPreset("AUTO_DIRECTOR")).toBe("CINEMATIC");
    expect(getDefaultSmoothingForPreset("SPEAKER_INTERVIEW")).toBe("LOCKED");
    expect(getDefaultSmoothingForPreset("SCREEN_DEMO")).toBe("LOCKED");
    expect(getDefaultSmoothingForPreset("SPORTS_ACTION")).toBe("RESPONSIVE");

    const busyErr = formatFriendlyError({
      code: "RESOURCE_EXHAUSTED",
      stage: "STAGE2_DIRECTOR",
      message: "429 quota exceeded",
    });
    expect(busyErr.summary).not.toContain("RESOURCE_EXHAUSTED");
    expect(busyErr.reassurance).toContain("safe");
    expect(busyErr.action.length).toBeGreaterThan(0);
    expect(busyErr.details).toContain("RESOURCE_EXHAUSTED");

    expect(
      formatExportDetails({ width: 1080, height: 1920, video: "h264", audio: "aac" }, 34_078_720),
    ).toBe("1080×1920 · H.264 · AAC · 32.5 MB");
    expect(
      formatExportDetails(
        { width: 1080, height: 1920, video: "h264", audio: "aac", color_primaries: "bt709" },
        34_078_720,
      ),
    ).toBe("1080×1920 · H.264 · AAC · BT.709 · 32.5 MB");
  });
});

describe("API client (relative URLs, headers, ETag, solveEdlShot, Idempotency-Key, error handling)", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("uses relative paths by default without hardcoding localhost:8000", () => {
    expect(apiBaseUrl()).toBe("");
    expect(apiUrl("/api/v1/jobs")).toBe("/api/v1/jobs");
    expect(apiUrl("healthz")).toBe("/healthz");
  });

  it("checks /readyz health for ready, degraded, and offline states", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ status: "ready", db: "ok" }, 200));
    expect(await checkHealth()).toEqual({ status: "ready", db: "ok" });

    fetchMock.mockResolvedValueOnce(jsonResponse({ status: "degraded", db: "error" }, 503));
    expect(await checkHealth()).toEqual({ status: "degraded", db: "error" });

    fetchMock.mockRejectedValueOnce(new TypeError("network down"));
    expect(await checkHealth()).toEqual({ status: "offline" });
  });

  it("calls POST /api/v1/jobs/{jobId}/edl/solve with AbortSignal and validates preview_path (Item 2B)", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        segment_id: "seg_0001",
        preview_path: [
          { frame_idx: 0, time_sec: 0, cx: 0.42, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
          { frame_idx: 47, time_sec: 1.958, cx: 0.45, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
        ],
      }),
    );

    const controller = new AbortController();
    const res = await solveEdlShot(
      "job-123",
      {
        target_aspect: "9:16",
        segment: toEdlShotPatch(makeSampleSegment({ smoothing_preset: "LOCKED" })),
      },
      controller.signal,
    );

    expect(res.segment_id).toBe("seg_0001");
    expect(res.preview_path).toHaveLength(2);
    expect(res.preview_path[0].cx).toBeCloseTo(0.42, 4);

    const [calledUrl, calledInit] = fetchMock.mock.calls[0];
    expect(calledUrl).toBe("/api/v1/jobs/job-123/edl/solve");
    expect((calledInit as RequestInit).method).toBe("POST");
    expect((calledInit as RequestInit).signal).toBe(controller.signal);
  });

  it("calls listDemos, listJobs (with query params), getJob, createJob, and completeUpload", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        demos: [
          {
            demo_id: "for_bigger_fun",
            title: "For Bigger Fun",
            archetype: "Broadcast",
            duration_sec: 60,
            est_seconds: 120,
          },
        ],
      }),
    );
    const demos = await listDemos();
    expect(demos.demos[0].demo_id).toBe("for_bigger_fun");

    fetchMock.mockResolvedValueOnce(jsonResponse({ items: [], next_cursor: null }));
    await listJobs({
      limit: 10,
      status: "AWAITING_AUDIT",
      contentPreset: "SPEAKER_INTERVIEW",
      q: "keynote",
      cursor: "2026-12-22T10:00:00Z",
    });
    const listUrl = String(fetchMock.mock.calls[1][0]);
    expect(listUrl).toContain("/api/v1/jobs?");
    expect(listUrl).toContain("limit=10");
    expect(listUrl).toContain("status=AWAITING_AUDIT");
    expect(listUrl).toContain("content_preset=SPEAKER_INTERVIEW");
    expect(listUrl).toContain("q=keynote");

    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        job_id: "job-1",
        title: "Demo",
        status: "QUEUED_ANALYSIS",
        content_preset: "AUTO_DIRECTOR",
        smoothing_preset: "CINEMATIC",
        wide_fallback: "FIT_WIDTH_BLUR_PAD",
        target_aspect: "9:16",
        billing_tier: "INTERACTIVE",
        progress_pct: 0,
        active_edl_version: 0,
        created_at: NOW_ISO,
        updated_at: NOW_ISO,
      }),
    );
    const detail = await getJob("job-1");
    expect(detail.status).toBe("QUEUED_ANALYSIS");

    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          job_id: "job-2",
          status: "PENDING_UPLOAD",
          upload_url: "https://storage.googleapis.com/up",
          upload_headers: { "x-goog-resumable": "start" },
          expires_at: NOW_ISO,
        },
        201,
      ),
    );
    const created = await createJob({
      source_type: "UPLOAD",
      title: "Clip",
      filename: "clip.mp4",
      content_type: "video/mp4",
      size_bytes: 1024,
      content_preset: "AUTO_DIRECTOR",
      smoothing_preset: "CINEMATIC",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      target_aspect: "9:16",
      billing_tier: "INTERACTIVE",
    });
    expect(created.job_id).toBe("job-2");

    fetchMock.mockResolvedValueOnce(
      jsonResponse({ job_id: "job-2", status: "QUEUED_ANALYSIS" }, 202),
    );
    const completed = await completeUpload("job-2");
    expect(completed.status).toBe("QUEUED_ANALYSIS");
  });

  it("handles getEdl/updateEdl ETag & If-Match, triggerRender Idempotency-Key, download, retry, cancel, delete", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse(makeSampleEdlResponse(1), 200, { ETag: '"v1"' }));
    const edlRes = await getEdl("job-123");
    expect(edlRes.etag).toBe('"v1"');

    fetchMock.mockResolvedValueOnce(jsonResponse(makeSampleEdlResponse(2), 200, { ETag: '"v2"' }));
    const updated = await updateEdl(
      "job-123",
      {
        smoothing_preset: "LOCKED",
        wide_fallback: "FIT_WIDTH_BLUR_PAD",
        target_aspect: "9:16",
        segments: [toEdlShotPatch(makeSampleSegment())],
      },
      '"v1"',
    );
    expect(updated.etag).toBe('"v2"');
    const putInit = fetchMock.mock.calls[1][1] as RequestInit;
    expect((putInit.headers as Record<string, string>)["If-Match"]).toBe('"v1"');

    fetchMock.mockResolvedValueOnce(
      jsonResponse({ render_run_id: "run-1", status: "QUEUED_RENDER" }, 202),
    );
    const rendered = await triggerRender(
      "job-123",
      { edl_version: 2, target_aspect: "9:16", smoothing_preset: "LOCKED" },
      { idempotencyKey: "idem-key-1" },
    );
    expect(rendered.render_run_id).toBe("run-1");
    const renderInit = fetchMock.mock.calls[2][1] as RequestInit;
    expect((renderInit.headers as Record<string, string>)["Idempotency-Key"]).toBe("idem-key-1");

    fetchMock.mockResolvedValueOnce(
      jsonResponse({
        playback_url: "https://storage.googleapis.com/play.mp4",
        download_url: "https://storage.googleapis.com/dl.mp4",
        filename: "clip_9x16_v2.mp4",
        bytes: 4096,
        codec_summary: { video: "h264", audio: "aac", width: 1080, height: 1920 },
        expires_at: NOW_ISO,
      }),
    );
    const dl = await getDownload("job-123", { renderRunId: "run-1" });
    expect(dl.filename).toBe("clip_9x16_v2.mp4");
    expect(dl.codec_summary.width).toBe(1080);
    expect(String(fetchMock.mock.calls[3][0])).toContain("render_run_id=run-1");

    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        { job_id: "job-123", status: "QUEUED_RENDER", resumed_from_stage: "STAGE_3_4_RENDER" },
        202,
      ),
    );
    expect((await retryJob("job-123")).resumed_from_stage).toBe("STAGE_3_4_RENDER");

    fetchMock.mockResolvedValueOnce(jsonResponse({ job_id: "job-123", status: "CANCELLED" }, 200));
    expect((await cancelJob("job-123")).status).toBe("CANCELLED");

    fetchMock.mockResolvedValueOnce(jsonResponse(null, 204));
    await expect(deleteJob("job-123")).resolves.toBeUndefined();
  });

  it("raises typed ApiError on 409 conflict and FastAPI 422 validation arrays", async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ detail: 'If-Match must match current version "v2".' }, 409),
    );
    await expect(
      updateEdl(
        "job-123",
        {
          smoothing_preset: "CINEMATIC",
          wide_fallback: "FIT_WIDTH_BLUR_PAD",
          target_aspect: "9:16",
          segments: [toEdlShotPatch(makeSampleSegment())],
        },
        '"v1"',
      ),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      detail: 'If-Match must match current version "v2".',
    } satisfies Partial<ApiError>);

    fetchMock.mockResolvedValueOnce(
      jsonResponse({ detail: [{ msg: "Extra inputs are not permitted" }] }, 422),
    );
    await expect(getJob("bad")).rejects.toMatchObject({
      status: 422,
      detail: "Extra inputs are not permitted",
    });
  });
});
