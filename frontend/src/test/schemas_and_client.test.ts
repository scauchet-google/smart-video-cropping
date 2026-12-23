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
  triggerRender,
  updateEdl,
} from "@/api/client";
import {
  CreateJobResponseSchema,
  DownloadResponseSchema,
  EdlResponseSchema,
  EdlUpdateRequestSchema,
  JobDetailSchema,
  JobEventPayloadSchema,
  NormalizedBoxSchema,
  type ShotDecision,
  toEdlShotPatch,
} from "@/api/schemas";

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
          },
        ],
      },
    ],
    media_profile: makeSampleMediaProfile(),
    signed_source_url: "https://storage.googleapis.com/fsa-smart-crop/raw/t/job-123/source.mp4",
    signed_thumbnails: {
      shot_0001: "https://storage.googleapis.com/fsa-smart-crop/artifacts/job-123/thumb_1.jpg",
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

describe("Zod schemas (backend contract parity & safety)", () => {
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

  it("blocks unsafe URL schemes (javascript:, gs:, data:) in media URL fields", () => {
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

  it("accepts UTC Z, +00:00 offset, and local ISO datetime formats from FastAPI", () => {
    for (const ts of [
      "2026-12-22T20:15:00Z",
      "2026-12-22T20:15:00.123456+00:00",
      "2026-12-22T20:15:00",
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
    }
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

  it("validates CreateJobResponse, JobDetail, and EdlResponse contracts", () => {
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

describe("API client (relative URLs, headers, ETag, Idempotency-Key, error handling)", () => {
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
        codec_summary: { video: "h264" },
        expires_at: NOW_ISO,
      }),
    );
    const dl = await getDownload("job-123", { renderRunId: "run-1" });
    expect(dl.filename).toBe("clip_9x16_v2.mp4");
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
