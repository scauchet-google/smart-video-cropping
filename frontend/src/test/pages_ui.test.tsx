import fs from "node:fs";
import path from "node:path";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import type { JobDetail, JobEventPayload, ShotDecision } from "@/api/schemas";
import { AnalysisProgressPanel } from "@/components/studio/AnalysisProgressPanel";
import { useStudioStore } from "@/store/useStudioStore";

const NOW_ISO = "2026-12-22T21:00:00Z";

function jsonResp(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: {
      ...(status === 204 ? {} : { "Content-Type": "application/json" }),
      ...headers,
    },
  });
}

function makeMediaProfile() {
  return {
    schema_version: "3.0",
    source_codec: "h264",
    coded_width: 1280,
    coded_height: 720,
    rotation_deg: 0,
    sar: "1:1",
    display_width: 1280,
    display_height: 720,
    source_fps_avg: "24/1",
    is_vfr: false,
    target_fps_num: 24,
    target_fps_den: 1,
    video_start_time_sec: 0,
    duration_sec: 6,
    total_frames: 144,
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

function makeEdlPayload(jobId: string, version = 1, overrides?: { segments?: ShotDecision[] }) {
  const defaultSegments: ShotDecision[] = [
    {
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
      needs_review: true,
      review_reasons: ["subject_clipped"],
      reviewed: false,
      rationale: "Tracks main speaker.",
      preview_path: [{ frame_idx: 0, time_sec: 0, cx: 0.5, cy: 0.5, w_norm: 0.3164, h_norm: 1 }],
    },
    {
      segment_id: "seg_0002",
      shot_id: "shot_0002",
      start_frame: 48,
      end_frame: 96,
      start_time: 2,
      end_time: 4,
      framing_mode: "FIT_WIDTH_BLUR_PAD",
      smoothing_preset: "LOCKED",
      primary_track_id: null,
      secondary_track_id: null,
      grounded_roi: null,
      manual_keyframes: [],
      blur_intensity: 0.7,
      protected_text_boxes: [],
      confidence: 0.96,
      needs_review: false,
      review_reasons: [],
      reviewed: true,
      rationale: "Preserves end card.",
      preview_path: [{ frame_idx: 48, time_sec: 2, cx: 0.5, cy: 0.5, w_norm: 1, h_norm: 1 }],
    },
  ];

  return {
    edl: {
      schema_version: "3.0",
      job_id: jobId,
      edl_version: version,
      target_aspect: "9:16",
      content_preset: "AUTO_DIRECTOR",
      smoothing_preset: "CINEMATIC",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      source_model: "gemini-4-hydrogen",
      segments: overrides?.segments ?? defaultSegments,
    },
    track_summaries: [
      {
        track_id: 1,
        shot_id: "shot_0001",
        kind: "FACE",
        label: "speaker_one",
        confidence: 0.95,
        mean_speaking_score: 0.85,
        frames: [],
      },
      {
        track_id: 2,
        shot_id: "shot_0001",
        kind: "PERSON",
        label: "guest_two",
        confidence: 0.9,
        mean_speaking_score: 0.2,
        frames: [],
      },
    ],
    media_profile: makeMediaProfile(),
    signed_source_url: "https://storage.googleapis.com/fsa-smart-crop/raw/t/j/source.mp4",
    signed_thumbnails: {},
    thumbnail_sheets: [],
    shot_thumbnail_tiles: {},
    expires_at: NOW_ISO,
  };
}

describe("Lunear UI Pages (Dashboard, Guided Ingest, Reframe Studio, 404)", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    window.sessionStorage.clear();
    useStudioStore.getState().resetStudio();
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    if (!HTMLDialogElement.prototype.showModal) {
      HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
        this.setAttribute("open", "");
      };
    }
    if (!HTMLDialogElement.prototype.close) {
      HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
        this.removeAttribute("open");
      };
    }
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("renders ProjectsDashboard with editor labels, filters jobs, and deletes via ConfirmDialog", async () => {
    const user = userEvent.setup();
    let jobs = [
      {
        job_id: "job-dash-1",
        title: "For Bigger Fun",
        status: "AWAITING_AUDIT",
        content_preset: "AUTO_DIRECTOR",
        smoothing_preset: "CINEMATIC",
        wide_fallback: "FIT_WIDTH_BLUR_PAD",
        target_aspect: "9:16",
        billing_tier: "INTERACTIVE",
        duration_sec: 60,
        active_edl_version: 1,
        progress_pct: 100,
        created_at: NOW_ISO,
        updated_at: NOW_ISO,
      },
    ];

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/readyz")) {
        return jsonResp({ status: "ready", db: "ok" });
      }
      if (url.startsWith("/api/v1/jobs") && method === "GET") {
        return jsonResp({ items: jobs, next_cursor: null });
      }
      if (url === "/api/v1/jobs/job-dash-1" && method === "DELETE") {
        jobs = [];
        return jsonResp(null, 204);
      }
      return jsonResp({ detail: "Not found" }, 404);
    });

    render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByText("For Bigger Fun")).toBeInTheDocument();
    expect(document.title).toBe("Projects · Reframe Studio");
    expect(screen.getByRole("region", { name: "Studio overview" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Reframe Studio" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Projects" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Try sample clip" })).toHaveAttribute(
      "href",
      "/new?samples=1",
    );
    expect(screen.getByText("Review")).toBeInTheDocument();
    expect(screen.queryByText("Resume Audit")).not.toBeInTheDocument();
    expect(screen.getByText("Version 1")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh projects" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Delete For Bigger Fun" }));
    expect(await screen.findByText("Delete project?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete project" }));

    await waitFor(() => {
      expect(screen.queryByText("For Bigger Fun")).not.toBeInTheDocument();
    });
    expect(screen.getByText("No reframing projects yet")).toBeInTheDocument();
    expect(screen.queryByLabelText("Search projects")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Upload video" })).not.toBeInTheDocument();
  });

  it("prioritizes Sample clips on /new?samples=1 and renders stopped failed state + 404 wording", async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/readyz")) return jsonResp({ status: "ready", db: "ok" });
      if (url.endsWith("/api/v1/demos")) {
        return jsonResp({
          demos: [
            {
              demo_id: "for_bigger_fun",
              title: "For Bigger Fun",
              archetype: "Broadcast",
              duration_sec: 60,
              est_seconds: 90,
            },
          ],
        });
      }
      return jsonResp({ detail: "Not found" }, 404);
    });

    const { unmount } = render(
      <MemoryRouter initialEntries={["/new?samples=1"]}>
        <App />
      </MemoryRouter>,
    );

    const samplesBtn = await screen.findByRole("button", { name: /Sample clips/i });
    expect(document.title).toBe("New Reframe · Reframe Studio");
    expect(samplesBtn).toHaveFocus();
    const samplesRegion = screen.getByRole("region", { name: "Sample clips" });
    const dropzoneText = screen.getByText(/Drop a 16:9 video/i);
    expect(
      samplesRegion.compareDocumentPosition(dropzoneText) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    unmount();

    const failedJob: JobDetail = {
      job_id: "job-failed-1",
      title: "Product walkthrough",
      status: "FAILED",
      content_preset: "SCREEN_DEMO",
      smoothing_preset: "LOCKED",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      target_aspect: "9:16",
      billing_tier: "INTERACTIVE",
      progress_pct: 45,
      checkpoint_stage: "STAGE0_DONE",
      active_edl_version: 0,
      thumbnail_url: null,
      latest_render_run: null,
      last_good_render_run: null,
      cost_metrics: {
        prompt_tokens: 0,
        cached_tokens: 0,
        output_tokens: 0,
        compute_vcpu_sec: 0,
        estimated_usd: 0,
      },
      error: { code: "LOCAL_ANALYSIS_FAILED", message: "503 UNAVAILABLE", stage: "STAGE0_DONE" },
      created_at: NOW_ISO,
      updated_at: NOW_ISO,
    };

    const { unmount: unmountFailed } = render(
      <AnalysisProgressPanel
        job={failedJob}
        events={[]}
        connectionState="open"
        isCancelling={false}
        isRetrying={false}
        onCancel={async () => {}}
        onRetry={async () => {}}
      />,
    );

    expect(screen.getByRole("heading", { level: 2, name: "Analysis stopped" })).toBeInTheDocument();
    expect(screen.queryByText("Preparing your video")).not.toBeInTheDocument();
    expect(screen.getByText("Ready to review")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Job progress" })).toHaveStyle({
      "--progress-bar-fill": "var(--color-status-error)",
    });
    unmountFailed();

    render(
      <MemoryRouter initialEntries={["/does-not-exist"]}>
        <App />
      </MemoryRouter>,
    );
    expect(document.title).toBe("Page not found · Reframe Studio");
    expect(
      screen.getByText("This page does not exist, or the project link is wrong."),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to projects" })).toBeInTheDocument();
  });

  it("hides non-functional setup options and always sends INTERACTIVE + FIT_WIDTH_BLUR_PAD for sample, upload, and duplicated Archive jobs (Item 5 & 14)", async () => {
    const user = userEvent.setup({ applyAccept: false });
    const createdPayloads: Array<Record<string, unknown>> = [];

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/readyz")) return jsonResp({ status: "ready", db: "ok" });
      if (url.startsWith("/api/v1/jobs") && method === "GET" && !url.includes("job-")) {
        return jsonResp({
          items: [
            {
              job_id: "job-archive-old",
              title: "Legacy Archive Clip",
              status: "COMPLETED",
              content_preset: "SPORTS_ACTION",
              smoothing_preset: "RESPONSIVE",
              wide_fallback: "STATIC_CENTER",
              target_aspect: "9:16",
              billing_tier: "ARCHIVE",
              duration_sec: 45,
              active_edl_version: 1,
              progress_pct: 100,
              created_at: NOW_ISO,
              updated_at: NOW_ISO,
            },
          ],
          next_cursor: null,
        });
      }
      if (url.endsWith("/api/v1/demos")) {
        return jsonResp({
          demos: [
            {
              demo_id: "for_bigger_fun",
              title: "For Bigger Fun",
              archetype: "Broadcast",
              duration_sec: 60,
              est_seconds: 120,
              thumbnail_url: "/api/v1/demos/for_bigger_fun/thumbnail",
            },
          ],
        });
      }
      if (url === "/api/v1/jobs" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        createdPayloads.push(body);
        if (body.source_type === "UPLOAD") {
          return jsonResp(
            {
              job_id: "job-up-1",
              status: "PENDING_UPLOAD",
              upload_url: "/api/v1/uploads/job-up-1",
              upload_headers: { "Content-Type": "video/mp4" },
              expires_at: NOW_ISO,
            },
            201,
          );
        }
        return jsonResp({ job_id: "job-demo-9", status: "QUEUED_ANALYSIS" }, 202);
      }
      if (url === "/api/v1/uploads/job-up-1" && method === "PUT") {
        return new Response(null, { status: 200 });
      }
      if (url === "/api/v1/jobs/job-up-1/upload-complete" && method === "POST") {
        return jsonResp({ job_id: "job-up-1", status: "QUEUED_ANALYSIS" }, 200);
      }
      if (url.startsWith("/api/v1/jobs/job-") && method === "GET") {
        return jsonResp({
          job_id: "job-demo-9",
          title: "For Bigger Fun",
          status: "QUEUED_ANALYSIS",
          content_preset: "AUTO_DIRECTOR",
          smoothing_preset: "CINEMATIC",
          wide_fallback: "FIT_WIDTH_BLUR_PAD",
          target_aspect: "9:16",
          billing_tier: "INTERACTIVE",
          progress_pct: 5,
          active_edl_version: 0,
          created_at: NOW_ISO,
          updated_at: NOW_ISO,
        });
      }
      if (url.endsWith("/events")) {
        return new Response(null, { status: 503 });
      }
      return jsonResp({ detail: "Not found" }, 404);
    });

    // 1. Duplicate an old Archive / STATIC_CENTER job from Dashboard -> lands on /new
    const { container, unmount } = render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Legacy Archive Clip")).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Duplicate settings from Legacy Archive Clip" }),
    );

    expect(await screen.findByText("What kind of video is this?")).toBeInTheDocument();
    // Verify hidden options are absent
    expect(screen.queryByText(/Processing Priority/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Wide \/ Untracked/i)).not.toBeInTheDocument();
    expect(screen.queryByText("Archive")).not.toBeInTheDocument();
    expect(screen.queryByText("4:5")).not.toBeInTheDocument();
    expect(screen.queryByText("1:1")).not.toBeInTheDocument();

    // Launch sample clip from duplicated Archive state -> must still send INTERACTIVE + FIT_WIDTH_BLUR_PAD
    expect(await screen.findByText("For Bigger Fun")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Run For Bigger Fun" }));

    await waitFor(() => {
      expect(createdPayloads.length).toBe(1);
    });
    expect(createdPayloads[0]).toMatchObject({
      source_type: "DEMO",
      billing_tier: "INTERACTIVE",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      target_aspect: "9:16",
    });

    unmount();

    // 2. Fresh /new page: rejects bad file, then launches valid sample & checks dropzone validation
    const view2 = render(
      <MemoryRouter initialEntries={["/new?samples=1"]}>
        <App />
      </MemoryRouter>,
    );
    const fileInput = view2.container.querySelector('input[type="file"]');
    expect(fileInput).not.toBeNull();
    const badFile = new File(["hello"], "notes.txt", { type: "text/plain" });
    await user.upload(fileInput as HTMLInputElement, badFile);
    expect(await screen.findByRole("alert")).toHaveTextContent(/Unsupported file format/i);

    // Select a valid MP4 file -> Title auto-fills & Start sends INTERACTIVE + FIT_WIDTH_BLUR_PAD
    const goodFile = new File(["fake-mp4"], "keynote_clip.mp4", { type: "video/mp4" });
    await user.upload(fileInput as HTMLInputElement, goodFile);
    const titleInput = await screen.findByLabelText("Title");
    expect(titleInput).toHaveValue("keynote_clip");

    await user.click(screen.getByRole("button", { name: /^Start$/i }));
    await waitFor(() => {
      expect(createdPayloads.length).toBe(2);
    });
    expect(createdPayloads[1]).toMatchObject({
      source_type: "UPLOAD",
      title: "keynote_clip",
      billing_tier: "INTERACTIVE",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      target_aspect: "9:16",
    });
    void container;
  });

  it("handles review queue flow, keyboard shortcuts (1-3, Enter, E), auto-save once at end, conflict recovery, and render warning (Items 6, 13, 15)", async () => {
    const user = userEvent.setup();
    let putCalls = 0;
    let renderCalls = 0;
    let renderIdempotencyHeader: string | null = null;
    let currentStatus: "AWAITING_AUDIT" | "COMPLETED" = "AWAITING_AUDIT";
    let currentVersion = 1;

    const twoFlaggedSegments: ShotDecision[] = [
      {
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
        confidence: 0.91,
        needs_review: true,
        review_reasons: ["subject_clipped"],
        reviewed: false,
        rationale: "Frames main speaker.",
        preview_path: [{ frame_idx: 0, time_sec: 0, cx: 0.5, cy: 0.5, w_norm: 0.3164, h_norm: 1 }],
      },
      {
        segment_id: "seg_0002",
        shot_id: "shot_0002",
        start_frame: 48,
        end_frame: 96,
        start_time: 2,
        end_time: 4,
        framing_mode: "TRACK_SUBJECT",
        smoothing_preset: "CINEMATIC",
        primary_track_id: 1,
        secondary_track_id: null,
        grounded_roi: null,
        manual_keyframes: [],
        blur_intensity: 0.7,
        protected_text_boxes: [],
        confidence: 0.85,
        needs_review: true,
        review_reasons: ["director_flagged_review"],
        reviewed: false,
        rationale: "Uncertain framing.",
        preview_path: [{ frame_idx: 48, time_sec: 2, cx: 0.5, cy: 0.5, w_norm: 0.3164, h_norm: 1 }],
      },
      {
        segment_id: "seg_0003",
        shot_id: "shot_0003",
        start_frame: 96,
        end_frame: 144,
        start_time: 4,
        end_time: 6,
        framing_mode: "FIT_WIDTH_BLUR_PAD",
        smoothing_preset: "LOCKED",
        primary_track_id: null,
        secondary_track_id: null,
        grounded_roi: null,
        manual_keyframes: [],
        blur_intensity: 0.7,
        protected_text_boxes: [],
        confidence: 0.98,
        needs_review: false,
        review_reasons: [],
        reviewed: true,
        rationale: "Wide slide.",
        preview_path: [{ frame_idx: 96, time_sec: 4, cx: 0.5, cy: 0.5, w_norm: 1, h_norm: 1 }],
      },
    ];

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/readyz")) return jsonResp({ status: "ready", db: "ok" });
      if (url === "/api/v1/jobs/job-edl-1" && method === "GET") {
        return jsonResp({
          job_id: "job-edl-1",
          title: "Keynote Reframe",
          status: currentStatus,
          content_preset: "AUTO_DIRECTOR",
          smoothing_preset: "CINEMATIC",
          wide_fallback: "FIT_WIDTH_BLUR_PAD",
          target_aspect: "9:16",
          billing_tier: "INTERACTIVE",
          progress_pct: 100,
          active_edl_version: currentVersion,
          last_good_render_run:
            currentStatus === "COMPLETED"
              ? {
                  id: "run-1",
                  edl_version: 2,
                  target_aspect: "9:16",
                  smoothing_preset: "CINEMATIC",
                  status: "COMPLETED",
                  task_count: 1,
                  output_bytes: 5_000_000,
                  codec_summary: { width: 1080, height: 1920, video: "h264", audio: "aac" },
                  created_at: NOW_ISO,
                  completed_at: NOW_ISO,
                }
              : null,
          created_at: NOW_ISO,
          updated_at: NOW_ISO,
        });
      }
      if (url.startsWith("/api/v1/jobs/job-edl-1/edl/solve") && method === "POST") {
        return jsonResp({
          segment_id: "seg_0001",
          preview_path: [
            { frame_idx: 0, time_sec: 0, cx: 0.4, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
          ],
        });
      }
      if (url.startsWith("/api/v1/jobs/job-edl-1/edl") && method === "GET") {
        return jsonResp(
          makeEdlPayload("job-edl-1", currentVersion, { segments: twoFlaggedSegments }),
          200,
          { ETag: `"v${currentVersion}"` },
        );
      }
      if (url === "/api/v1/jobs/job-edl-1/edl" && method === "PUT") {
        putCalls += 1;
        if (putCalls === 1) {
          return jsonResp({ detail: "Stale If-Match" }, 409);
        }
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          segments: Array<{
            segment_id: string;
            reviewed: boolean;
            framing_mode: ShotDecision["framing_mode"];
          }>;
        };
        const updatedSegments = twoFlaggedSegments.map((seg) => {
          const patch = body.segments.find((p) => p.segment_id === seg.segment_id);
          return patch
            ? { ...seg, reviewed: patch.reviewed, framing_mode: patch.framing_mode }
            : seg;
        });
        currentVersion = 2;
        return jsonResp(makeEdlPayload("job-edl-1", 2, { segments: updatedSegments }), 200, {
          ETag: '"v2"',
        });
      }
      if (url === "/api/v1/jobs/job-edl-1/render" && method === "POST") {
        renderCalls += 1;
        const hdrs = init?.headers as Record<string, string>;
        renderIdempotencyHeader = hdrs["Idempotency-Key"] ?? null;
        currentStatus = "COMPLETED";
        return jsonResp({ render_run_id: "run-1", status: "QUEUED_RENDER" }, 202);
      }
      if (url.startsWith("/api/v1/jobs/job-edl-1/download") && method === "GET") {
        return jsonResp({
          playback_url: "https://storage.googleapis.com/fsa-smart-crop/out.mp4",
          download_url: "https://storage.googleapis.com/fsa-smart-crop/out.mp4?dl=1",
          filename: "Keynote_Reframe_9x16_v2.mp4",
          bytes: 5_000_000,
          codec_summary: { width: 1080, height: 1920, video: "h264", audio: "aac" },
          expires_at: NOW_ISO,
        });
      }
      return jsonResp({ detail: "Not found" }, 404);
    });

    render(
      <MemoryRouter initialEntries={["/job/job-edl-1"]}>
        <App />
      </MemoryRouter>,
    );

    // Opens directly in Review queue on Shot 1 with plain review reason and progress
    expect(await screen.findByText("Keynote Reframe")).toBeInTheDocument();
    expect(await screen.findByText("Review queue")).toBeInTheDocument();
    expect(screen.getByText("The crop cuts the subject")).toBeInTheDocument();
    expect(screen.getByText("0 of 2 reviewed")).toBeInTheDocument();
    expect(screen.queryByText(/subject_clipped/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/\bEDL\b/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Progress/i)).not.toBeInTheDocument();

    // Item 13: Clicking Render while 2 flagged shots remain opens ConfirmDialog
    await user.click(screen.getByRole("button", { name: /^Render$/i }));
    expect(await screen.findByText("2 flagged shots are not reviewed")).toBeInTheDocument();
    expect(screen.getByText("You can render now, or check them first.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review 2 shots" }));
    expect(renderCalls).toBe(0);

    // Item 6 keyboard flow: press '2' to pick "Show full width", then 'E' to toggle Adjust, then 'E' to close
    fireEvent.keyDown(window, { key: "2" });
    await waitFor(() => {
      expect(useStudioStore.getState().edl?.segments[0].framing_mode).toBe("FIT_WIDTH_BLUR_PAD");
    });

    fireEvent.keyDown(window, { key: "e" });
    expect(await screen.findByRole("button", { name: "Full width" })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "e" });

    // Press Enter to approve Shot 1 and advance to Shot 2 (NO save triggered yet!)
    fireEvent.keyDown(window, { key: "Enter" });
    expect(await screen.findByText("1 of 2 reviewed")).toBeInTheDocument();
    expect(screen.getByText("The AI is unsure about this shot")).toBeInTheDocument();
    expect(putCalls).toBe(0);

    // Pause queue by switching to All shots and clicking unflagged Shot 3 -> Back to queue appears
    await user.click(screen.getByRole("button", { name: /All shots/i }));
    await user.click(screen.getByRole("button", { name: /Shot 3/i }));
    const backToQueueBtn = await screen.findByRole("button", { name: "Back to queue" });
    await user.click(backToQueueBtn);
    expect(await screen.findByText("The AI is unsure about this shot")).toBeInTheDocument();

    // Approve Shot 2 -> finishes queue and triggers auto-save ONCE; first PUT returns 409 conflict
    fireEvent.keyDown(window, { key: "Enter" });
    expect(await screen.findByText("All flagged shots reviewed")).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: "Load the latest version" }),
    ).toBeInTheDocument();
    expect(putCalls).toBe(1);

    // Manual Save retries and succeeds -> Version 2
    await user.click(screen.getByRole("button", { name: /^Save$/i }));
    await waitFor(() => {
      expect(screen.getByText("Version 2")).toBeInTheDocument();
    });

    // With 0 unreviewed flagged shots, Render triggers immediately with NO warning dialog
    await user.click(screen.getByRole("button", { name: /^Render$/i }));
    await waitFor(() => {
      expect(renderIdempotencyHeader).not.toBeNull();
    });
    expect(screen.queryByText(/flagged shots are not reviewed/i)).not.toBeInTheDocument();

    // Lands on Export comparison with "Back to edit" and real codec details
    const backToEdit = await screen.findByRole("button", { name: /Back to edit/i });
    expect(screen.getByRole("button", { name: /Download 9:16 MP4/i })).toBeInTheDocument();
    expect(screen.getByText(/1080×1920 · H\.264 · AAC/i)).toBeInTheDocument();

    await user.click(backToEdit);
    expect(await screen.findByText("Shot inspector")).toBeInTheDocument();
  });

  it("enforces Item 10 Space/Tab semantics and Item 18 slim render bar in Edit view", async () => {
    const user = userEvent.setup();
    const playSpy = vi
      .spyOn(HTMLMediaElement.prototype, "play")
      .mockImplementation(() => Promise.resolve());
    const pauseSpy = vi
      .spyOn(HTMLMediaElement.prototype, "pause")
      .mockImplementation(() => undefined);

    const noFlaggedSegments: ShotDecision[] = [
      {
        segment_id: "seg_0001",
        shot_id: "shot_0001",
        start_frame: 0,
        end_frame: 48,
        start_time: 0,
        end_time: 2,
        framing_mode: "FIT_WIDTH_BLUR_PAD",
        smoothing_preset: "CINEMATIC",
        primary_track_id: null,
        secondary_track_id: null,
        grounded_roi: null,
        manual_keyframes: [],
        blur_intensity: 0.7,
        protected_text_boxes: [],
        confidence: 0.96,
        needs_review: false,
        review_reasons: [],
        reviewed: false,
        rationale: "Wide establishing shot.",
        preview_path: [{ frame_idx: 0, time_sec: 0, cx: 0.5, cy: 0.5, w_norm: 1, h_norm: 1 }],
      },
    ];

    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/readyz")) return jsonResp({ status: "ready", db: "ok" });
      if (url === "/api/v1/jobs/job-render-1") {
        return jsonResp({
          job_id: "job-render-1",
          title: "Live Render Edit",
          status: "RENDERING",
          content_preset: "AUTO_DIRECTOR",
          smoothing_preset: "CINEMATIC",
          wide_fallback: "FIT_WIDTH_BLUR_PAD",
          target_aspect: "9:16",
          billing_tier: "INTERACTIVE",
          progress_pct: 45,
          checkpoint_stage: "STAGE4_RENDER",
          active_edl_version: 2,
          latest_render_run: {
            id: "run-2",
            edl_version: 2,
            target_aspect: "9:16",
            smoothing_preset: "CINEMATIC",
            status: "RENDERING",
            task_count: 1,
            codec_summary: {},
            created_at: NOW_ISO,
          },
          created_at: NOW_ISO,
          updated_at: NOW_ISO,
        });
      }
      if (url.startsWith("/api/v1/jobs/job-render-1/edl")) {
        return jsonResp(makeEdlPayload("job-render-1", 2, { segments: noFlaggedSegments }), 200, {
          ETag: '"v2"',
        });
      }
      if (url.endsWith("/events")) {
        return new Response(null, { status: 503 });
      }
      return jsonResp({ detail: "Not found" }, 404);
    });

    render(
      <MemoryRouter initialEntries={["/job/job-render-1"]}>
        <App />
      </MemoryRouter>,
    );

    // Item 18: Edit stays usable during RENDERING with slim top banner & zero Progress tab
    expect(
      await screen.findByText("Rendering version 2. New edits go into version 3."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Progress" })).not.toBeInTheDocument();
    // No flagged shots state message is visible
    expect(screen.getByText("The AI flagged nothing. Watch once, or render.")).toBeInTheDocument();

    // Item 10A: Tab navigation onto a mode button -> Space lets native button activate, does NOT play video
    const centerBtn = screen.getByRole("button", { name: "Center" });
    fireEvent.keyDown(window, { key: "Tab" });
    centerBtn.focus();
    const spaceEvent = new KeyboardEvent("keydown", {
      key: " ",
      bubbles: true,
      cancelable: true,
    });
    centerBtn.dispatchEvent(spaceEvent);
    expect(spaceEvent.defaultPrevented).toBe(false);
    expect(playSpy).not.toHaveBeenCalled();

    // Item 10B: Mouse click on a button -> Space toggles play/pause!
    fireEvent.pointerDown(centerBtn);
    await user.click(centerBtn);
    expect(useStudioStore.getState().edl?.segments[0].framing_mode).toBe("STATIC_CENTER");
    fireEvent.keyDown(centerBtn, { key: " " });
    expect(playSpy).toHaveBeenCalledTimes(1);

    // Item 10C: Range slider focused -> Space still toggles play/pause!
    const timelineSlider = screen.getByLabelText("Video timeline position");
    timelineSlider.focus();
    fireEvent.keyDown(timelineSlider, { key: " " });
    expect(playSpy).toHaveBeenCalledTimes(2);

    playSpy.mockRestore();
    pauseSpy.mockRestore();
  });

  it("renders NotFoundPage for unknown routes", async () => {
    fetchMock.mockResolvedValue(jsonResp({ status: "ready", db: "ok" }));
    render(
      <MemoryRouter initialEntries={["/does-not-exist"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });

  it("renders analysis stage progress in editor language with zero legacy MediaPipe copy in src/", () => {
    const baseJob: JobDetail = {
      job_id: "job-ch-1",
      title: "Long Broadcast",
      status: "ANALYZING",
      content_preset: "AUTO_DIRECTOR",
      smoothing_preset: "CINEMATIC",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      target_aspect: "9:16",
      billing_tier: "INTERACTIVE",
      progress_pct: 62,
      checkpoint_stage: "STAGE2_DIRECTOR",
      active_edl_version: 0,
      latest_render_run: null,
      last_good_render_run: null,
      cost_metrics: {
        prompt_tokens: 0,
        cached_tokens: 0,
        output_tokens: 0,
        compute_vcpu_sec: 0,
        estimated_usd: 0,
      },
      error: null,
      created_at: NOW_ISO,
      updated_at: NOW_ISO,
    };

    const makeEvent = (payload: Record<string, unknown>): JobEventPayload => ({
      seq: 2,
      job_id: "job-ch-1",
      event_type: "stage_progress",
      status: "ANALYZING",
      stage: "STAGE2_DIRECTOR",
      progress_pct: 62,
      message: "Analyzing chapters",
      payload,
      created_at: NOW_ISO,
    });

    const noop = async () => {};

    // 1. Default copy when no events yet (no "Live SSE" when connected!)
    const { rerender } = render(
      <AnalysisProgressPanel
        job={baseJob}
        events={[]}
        connectionState="open"
        isCancelling={false}
        isRetrying={false}
        onCancel={noop}
        onRetry={noop}
      />,
    );
    expect(screen.getByText("Preparing your video")).toBeInTheDocument();
    expect(
      screen.getByText("Finding shots and choosing the best vertical framing."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Live SSE/i)).not.toBeInTheDocument();

    // 2. Both chapter + shot counters present
    rerender(
      <AnalysisProgressPanel
        job={baseJob}
        events={[
          makeEvent({
            completed_chapters: 3,
            total_chapters: 8,
            completed_shots: 42,
            total_shots: 120,
          }),
        ]}
        connectionState="open"
        isCancelling={false}
        isRetrying={false}
        onCancel={noop}
        onRetry={noop}
      />,
    );
    expect(screen.getByText("Chapter 3 / 8 · 42 / 120 shots processed")).toBeInTheDocument();

    // 3. Chapters-only fallback
    rerender(
      <AnalysisProgressPanel
        job={baseJob}
        events={[makeEvent({ completed_chapters: 4, total_chapters: 8 })]}
        connectionState="open"
        isCancelling={false}
        isRetrying={false}
        onCancel={noop}
        onRetry={noop}
      />,
    );
    expect(screen.getByText("Chapter 4 / 8 processed")).toBeInTheDocument();

    // 4. Shots-only fallback & Reconnecting badge only when link drops
    rerender(
      <AnalysisProgressPanel
        job={baseJob}
        events={[makeEvent({ completed_shots: 12, total_shots: 30 })]}
        connectionState="reconnecting"
        isCancelling={false}
        isRetrying={false}
        onCancel={noop}
        onRetry={noop}
      />,
    );
    expect(screen.getByText("12 / 30 shots processed")).toBeInTheDocument();
    expect(screen.getByText("Reconnecting")).toBeInTheDocument();

    // 5. Static guard: zero legacy MediaPipe references remain anywhere in frontend/src/
    const srcRoot = path.resolve(__dirname, "..");
    const walk = (dir: string): string[] =>
      fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) return entry.name === "test" ? [] : walk(full);
        return /\.(ts|tsx|css)$/.test(entry.name) ? [full] : [];
      });

    const staleMatches = walk(srcRoot).filter((filePath) =>
      fs.readFileSync(filePath, "utf8").includes("MediaPipe"),
    );
    expect(staleMatches).toEqual([]);
  });
});
