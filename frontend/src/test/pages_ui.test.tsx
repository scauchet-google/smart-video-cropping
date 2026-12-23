import fs from "node:fs";
import path from "node:path";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "@/App";
import type { JobDetail, JobEventPayload } from "@/api/schemas";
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
    duration_sec: 4,
    total_frames: 96,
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

function makeEdlPayload(jobId: string, version = 1) {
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
      segments: [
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
          review_reasons: ["low_confidence"],
          reviewed: false,
          rationale: "Tracks main speaker.",
          preview_path: [
            { frame_idx: 0, time_sec: 0, cx: 0.5, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
          ],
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
      ],
    },
    track_summaries: [
      {
        track_id: 1,
        shot_id: "shot_0001",
        kind: "FACE",
        label: "speaker",
        confidence: 0.95,
        mean_speaking_score: 0.85,
        frames: [],
      },
    ],
    media_profile: makeMediaProfile(),
    signed_source_url: "https://storage.googleapis.com/fsa-smart-crop/raw/t/j/source.mp4",
    signed_thumbnails: {},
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
    // jsdom does not implement HTMLDialogElement.showModal / close natively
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
    vi.unstubAllGlobals();
  });

  it("renders ProjectsDashboard, filters jobs, and deletes via native ConfirmDialog", async () => {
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
    expect(screen.getByText("Resume Audit")).toBeInTheDocument();
    expect(screen.getByText("v1")).toBeInTheDocument();

    // Open native <dialog> delete confirmation and confirm
    await user.click(screen.getByRole("button", { name: "Delete For Bigger Fun" }));
    expect(await screen.findByText("Delete project?")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete Project" }));

    await waitFor(() => {
      expect(screen.queryByText("For Bigger Fun")).not.toBeInTheDocument();
    });
    expect(screen.getByText("No reframing projects yet")).toBeInTheDocument();
  });

  it("validates files in NewJobPage dropzone and launches allowlisted sample clips", async () => {
    const user = userEvent.setup({ applyAccept: false });
    let createdDemo = false;

    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/readyz")) return jsonResp({ status: "ready", db: "ok" });
      if (url.endsWith("/api/v1/demos")) {
        return jsonResp({
          demos: [
            {
              demo_id: "for_bigger_fun",
              title: "For Bigger Fun",
              archetype: "Broadcast",
              duration_sec: 60,
              est_seconds: 120,
            },
          ],
        });
      }
      if (url === "/api/v1/jobs" && method === "POST") {
        createdDemo = true;
        return jsonResp({ job_id: "job-demo-9", status: "QUEUED_ANALYSIS" }, 202);
      }
      if (url === "/api/v1/jobs/job-demo-9" && method === "GET") {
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
        return new Response(null, { status: 404 });
      }
      return jsonResp({ detail: "Not found" }, 404);
    });

    const { container } = render(
      <MemoryRouter initialEntries={["/new?samples=1"]}>
        <App />
      </MemoryRouter>,
    );

    // Reject unsupported text file on file input
    const fileInput = container.querySelector('input[type="file"]');
    expect(fileInput).not.toBeNull();
    const badFile = new File(["hello"], "notes.txt", { type: "text/plain" });
    await user.upload(fileInput as HTMLInputElement, badFile);
    expect(await screen.findByRole("alert")).toHaveTextContent(/Unsupported file format/i);

    // Sample clips drawer fetched demos and launches a DEMO job
    expect(await screen.findByText("For Bigger Fun")).toBeInTheDocument();
    const launchBtn = screen.getByRole("button", { name: "Run" });
    await user.click(launchBtn);

    await waitFor(() => {
      expect(createdDemo).toBe(true);
    });
  });

  it("edits EDL with If-Match conflict recovery, saves v2, triggers Air Gap render, and switches Export <-> Edit", async () => {
    const user = userEvent.setup();
    let putCalls = 0;
    let renderIdempotencyHeader: string | null = null;
    let currentStatus: "AWAITING_AUDIT" | "COMPLETED" = "AWAITING_AUDIT";
    let currentVersion = 1;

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
                  codec_summary: { resolution: "1080x1920", video_codec: "h264" },
                  created_at: NOW_ISO,
                  completed_at: NOW_ISO,
                }
              : null,
          created_at: NOW_ISO,
          updated_at: NOW_ISO,
        });
      }
      if (url.startsWith("/api/v1/jobs/job-edl-1/edl") && method === "GET") {
        return jsonResp(makeEdlPayload("job-edl-1", currentVersion), 200, {
          ETag: `"v${currentVersion}"`,
        });
      }
      if (url === "/api/v1/jobs/job-edl-1/edl" && method === "PUT") {
        putCalls += 1;
        if (putCalls === 1) {
          return jsonResp({ detail: "Stale If-Match" }, 409);
        }
        currentVersion = 2;
        return jsonResp(makeEdlPayload("job-edl-1", 2), 200, { ETag: '"v2"' });
      }
      if (url === "/api/v1/jobs/job-edl-1/render" && method === "POST") {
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
          codec_summary: { resolution: "1080x1920", video_codec: "h264" },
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

    expect(await screen.findByText("Keynote Reframe")).toBeInTheDocument();
    expect(await screen.findByText("Shot Inspector")).toBeInTheDocument();

    // Mutate shot 1 mode to Blur Pad -> triggers dirty state
    await user.click(screen.getByRole("button", { name: "Blur Pad" }));
    const saveBtn = screen.getByRole("button", { name: "Save EDL Draft" });
    expect(saveBtn).toBeEnabled();

    // First Save simulates HTTP 409 conflict -> displays conflict banner + Reload Latest EDL
    await user.click(saveBtn);
    expect(await screen.findByRole("button", { name: "Reload Latest EDL" })).toBeInTheDocument();

    // Second Save succeeds -> ETag v2
    await user.click(screen.getByRole("button", { name: "Save EDL Draft" }));
    await waitFor(() => {
      expect(screen.getByText("EDL v2")).toBeInTheDocument();
    });

    // Click primary Render CTA -> sends Idempotency-Key and lands on Export tab
    await user.click(screen.getByRole("button", { name: "Render 9:16 MP4" }));
    await waitFor(() => {
      expect(renderIdempotencyHeader).not.toBeNull();
    });

    // Export tab shows Back to Edit (Air Gap) and Download button
    const backToEdit = await screen.findByRole("button", { name: /Back to Edit/i });
    expect(screen.getByRole("button", { name: /Download 9:16 MP4/i })).toBeInTheDocument();

    await user.click(backToEdit);
    expect(await screen.findByText("Shot Inspector")).toBeInTheDocument();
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

  it("renders Gemini Helium chapter and shot progress cleanly with zero legacy MediaPipe copy in src/", () => {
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

    // 1. Default copy when no events yet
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
    expect(
      screen.getByText("Running Gemini Helium video analysis and editorial direction."),
    ).toBeInTheDocument();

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

    // 4. Shots-only fallback
    rerender(
      <AnalysisProgressPanel
        job={baseJob}
        events={[makeEvent({ completed_shots: 12, total_shots: 30 })]}
        connectionState="open"
        isCancelling={false}
        isRetrying={false}
        onCancel={noop}
        onRetry={noop}
      />,
    );
    expect(screen.getByText("12 / 30 shots processed")).toBeInTheDocument();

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
