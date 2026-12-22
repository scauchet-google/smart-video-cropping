import { beforeEach, describe, expect, it, vi } from "vitest";
import type { EdlResponse, PreviewPathPoint, ShotDecision, Track } from "@/api/schemas";
import {
  canvasPointToNormalized,
  clampManualCrop,
  computeContainedVideoRect,
  drawPortraitPreview,
  drawSourceOverlay,
  findActiveSegment,
  findTrackFrameAtTime,
  formatTimecode,
  normalizedBoxToCanvas,
  samplePreviewPath,
} from "@/lib/videoSync";
import { useStudioStore } from "@/store/useStudioStore";

const NOW_ISO = "2026-12-22T20:30:00Z";

function makeSegment(
  id: string,
  startFrame: number,
  endFrame: number,
  startTime: number,
  endTime: number,
  overrides: Partial<ShotDecision> = {},
): ShotDecision {
  return {
    segment_id: id,
    shot_id: id.replace("seg_", "shot_"),
    start_frame: startFrame,
    end_frame: endFrame,
    start_time: startTime,
    end_time: endTime,
    framing_mode: "TRACK_SUBJECT",
    smoothing_preset: "CINEMATIC",
    primary_track_id: 1,
    secondary_track_id: null,
    grounded_roi: null,
    manual_keyframes: [],
    blur_intensity: 0.7,
    protected_text_boxes: [],
    confidence: 0.9,
    needs_review: false,
    review_reasons: [],
    reviewed: false,
    rationale: "Sample shot.",
    preview_path: [
      { frame_idx: startFrame, time_sec: startTime, cx: 0.4, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
      { frame_idx: endFrame - 1, time_sec: endTime, cx: 0.6, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
    ],
    ...overrides,
  };
}

function makeEdlPayload(jobId = "job-studio"): EdlResponse {
  return {
    edl: {
      schema_version: "3.0",
      job_id: jobId,
      edl_version: 1,
      target_aspect: "9:16",
      content_preset: "AUTO_DIRECTOR",
      smoothing_preset: "CINEMATIC",
      wide_fallback: "FIT_WIDTH_BLUR_PAD",
      source_model: "gemini-4-hydrogen",
      segments: [
        makeSegment("seg_0001", 0, 60, 0, 2.0),
        makeSegment("seg_0002", 60, 120, 2.0, 4.0, {
          framing_mode: "FIT_WIDTH_BLUR_PAD",
          primary_track_id: null,
        }),
      ],
    },
    track_summaries: [
      {
        track_id: 1,
        shot_id: "shot_0001",
        kind: "FACE",
        label: "host",
        confidence: 0.95,
        mean_speaking_score: 0.9,
        frames: [
          {
            frame_idx: 15,
            time_sec: 0.5,
            bbox: { x_min: 0.3, y_min: 0.2, x_max: 0.5, y_max: 0.6 },
            gaze_dir_x: 0,
            lip_activity: 0.8,
            speaking_score: 0.85,
          },
        ],
      },
    ],
    media_profile: {
      schema_version: "3.0",
      source_codec: "h264",
      coded_width: 1280,
      coded_height: 720,
      rotation_deg: 0,
      sar: "1:1",
      display_width: 1280,
      display_height: 720,
      source_fps_avg: "30/1",
      is_vfr: false,
      target_fps_num: 30,
      target_fps_den: 1,
      video_start_time_sec: 0,
      duration_sec: 4.0,
      total_frames: 120,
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
    },
    signed_source_url: "https://storage.googleapis.com/fsa-smart-crop/raw/t/job-studio/source.mp4",
    signed_thumbnails: {
      shot_0001: "https://storage.googleapis.com/fsa-smart-crop/artifacts/job-studio/thumb_1.jpg",
    },
    expires_at: NOW_ISO,
  };
}

function makeMockCanvas2D(): CanvasRenderingContext2D {
  const ctx = {
    clearRect: vi.fn(),
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    beginPath: vi.fn(),
    rect: vi.fn(),
    fill: vi.fn(),
    stroke: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    save: vi.fn(),
    restore: vi.fn(),
    setLineDash: vi.fn(),
    measureText: vi.fn(() => ({ width: 48 })),
    fillText: vi.fn(),
    drawImage: vi.fn(),
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
    font: "",
    filter: "none",
  };
  return ctx as unknown as CanvasRenderingContext2D;
}

describe("Video geometry & canvas rendering math (lib/videoSync.ts)", () => {
  it("computes object-contain rects accurately for both letterbox and pillarbox containers", () => {
    // 16:9 video inside 800x600 (4:3) -> full width 800, height 450, vertical offset 75
    const letterbox = computeContainedVideoRect(800, 600, 1920, 1080);
    expect(letterbox.offsetX).toBe(0);
    expect(letterbox.drawW).toBeCloseTo(800, 3);
    expect(letterbox.drawH).toBeCloseTo(450, 3);
    expect(letterbox.offsetY).toBeCloseTo(75, 3);

    // 16:9 video inside 1000x360 (ultra-wide) -> full height 360, width 640, horizontal offset 180
    const pillarbox = computeContainedVideoRect(1000, 360, 1280, 720);
    expect(pillarbox.offsetY).toBe(0);
    expect(pillarbox.drawH).toBeCloseTo(360, 3);
    expect(pillarbox.drawW).toBeCloseTo(640, 3);
    expect(pillarbox.offsetX).toBeCloseTo(180, 3);

    // Round-trip normalized <-> canvas coordinate mapping
    const px = normalizedBoxToCanvas(
      { x_min: 0.25, y_min: 0.5, x_max: 0.75, y_max: 1.0 },
      letterbox,
    );
    expect(px).toEqual({ x: 200, y: 300, w: 400, h: 225 });
    const norm = canvasPointToNormalized(400, 300, letterbox);
    expect(norm.x).toBeCloseTo(0.5, 4);
    expect(norm.y).toBeCloseTo(0.5, 4);
  });

  it("binary-searches active segments, interpolates preview_path, and formats timecodes", () => {
    const segs = [
      makeSegment("seg_0001", 0, 60, 0, 2),
      makeSegment("seg_0002", 60, 120, 2, 4),
      makeSegment("seg_0003", 120, 180, 4, 6),
    ];
    expect(findActiveSegment(segs, 0)?.segment_id).toBe("seg_0001");
    expect(findActiveSegment(segs, 2.0)?.segment_id).toBe("seg_0002");
    expect(findActiveSegment(segs, 5.99)?.segment_id).toBe("seg_0003");
    expect(findActiveSegment([], 1.0)).toBeNull();

    const path: PreviewPathPoint[] = [
      { frame_idx: 0, time_sec: 0, cx: 0.2, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
      { frame_idx: 30, time_sec: 1, cx: 0.6, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
    ];
    const mid = samplePreviewPath(path, 0.5);
    expect(mid?.cx).toBeCloseTo(0.4, 4);
    expect(mid?.frame_idx).toBe(15);

    const frames = makeEdlPayload().track_summaries[0].frames;
    expect(findTrackFrameAtTime(frames, 0.6)?.frame_idx).toBe(15);
    expect(findTrackFrameAtTime(frames, 3.0, 0.35)).toBeNull();

    expect(formatTimecode(0)).toBe("00:00.0");
    expect(formatTimecode(65.4)).toBe("01:05.4");
    expect(formatTimecode(3661.2)).toBe("01:01:01.2");
  });

  it("clamps manual crop boxes strictly inside activeRect across zoom levels", () => {
    const activeRect = { x_min: 0.1, y_min: 0.05, x_max: 0.9, y_max: 0.95 };
    const clamped = clampManualCrop(0.0, 1.0, 1.5, "9:16", 16 / 9, activeRect);
    expect(clamped.cx - clamped.wNorm / 2).toBeGreaterThanOrEqual(activeRect.x_min - 1e-6);
    expect(clamped.cx + clamped.wNorm / 2).toBeLessThanOrEqual(activeRect.x_max + 1e-6);
    expect(clamped.cy - clamped.hNorm / 2).toBeGreaterThanOrEqual(activeRect.y_min - 1e-6);
    expect(clamped.cy + clamped.hNorm / 2).toBeLessThanOrEqual(activeRect.y_max + 1e-6);
  });

  it("renders source overlays and portrait previews across all framing modes without errors", () => {
    const tracks: Track[] = makeEdlPayload().track_summaries;
    const fakeVideo = {
      videoWidth: 1280,
      videoHeight: 720,
      readyState: 4,
    } as unknown as HTMLVideoElement;

    const modes: ShotDecision[] = [
      makeSegment("seg_1", 0, 60, 0, 2, { framing_mode: "TRACK_SUBJECT", primary_track_id: 1 }),
      makeSegment("seg_2", 0, 60, 0, 2, {
        framing_mode: "SPLIT_SCREEN_2UP",
        primary_track_id: 1,
        secondary_track_id: 2,
        preview_path: [
          {
            frame_idx: 0,
            time_sec: 0,
            cx: 0.5,
            cy: 0.5,
            w_norm: 1,
            h_norm: 1,
            top_roi: { x_min: 0.05, y_min: 0.0, x_max: 0.45, y_max: 1.0 },
            bottom_roi: { x_min: 0.55, y_min: 0.0, x_max: 0.95, y_max: 1.0 },
          },
        ],
      }),
      makeSegment("seg_3", 0, 60, 0, 2, {
        framing_mode: "FIT_WIDTH_BLUR_PAD",
        primary_track_id: null,
        blur_intensity: 0.8,
        protected_text_boxes: [{ x_min: 0.1, y_min: 0.8, x_max: 0.9, y_max: 0.95 }],
      }),
      makeSegment("seg_4", 0, 60, 0, 2, {
        framing_mode: "MANUAL_CROP",
        primary_track_id: null,
        manual_keyframes: [{ frame_idx: 0, time_sec: 0, cx: 0.5, cy: 0.5, zoom: 1.2 }],
      }),
      makeSegment("seg_5", 0, 60, 0, 2, { framing_mode: "STATIC_CENTER", primary_track_id: null }),
    ];

    for (const seg of modes) {
      const srcCtx = makeMockCanvas2D();
      drawSourceOverlay(srcCtx, 800, 450, 1280, 720, {
        segment: seg,
        timeSec: 0.5,
        targetAspect: "9:16",
        tracks,
        showTracks: true,
      });
      expect(srcCtx.clearRect).toHaveBeenCalledTimes(1);

      const dstCtx = makeMockCanvas2D();
      drawPortraitPreview(dstCtx, 270, 480, fakeVideo, {
        segment: seg,
        timeSec: 0.5,
        targetAspect: "9:16",
        showSafeZones: true,
      });
      expect(dstCtx.drawImage).toHaveBeenCalled();
    }
  });
});

describe("Studio Zustand Store (store/useStudioStore.ts)", () => {
  beforeEach(() => {
    window.sessionStorage.clear();
    useStudioStore.getState().resetStudio();
  });

  it("loads EDL, mutates segments with undo/redo, splits/merges, and builds strict PUT payloads", () => {
    const payload = makeEdlPayload("job-store-1");
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');

    expect(useStudioStore.getState().dirty).toBe(false);
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0001");

    // Switching to MANUAL_CROP automatically seeds a valid keyframe
    useStudioStore.getState().updateSegment("seg_0001", { framing_mode: "MANUAL_CROP" });
    const afterManual = useStudioStore.getState();
    expect(afterManual.dirty).toBe(true);
    expect(afterManual.edl?.segments[0].manual_keyframes).toHaveLength(1);
    expect(afterManual.undoStack).toHaveLength(1);

    // Draft saved to sessionStorage without storing any signed URL or token
    const draftRaw = window.sessionStorage.getItem('smartcrop:edl-draft:job-store-1:"v1"');
    expect(draftRaw).not.toBeNull();
    expect(draftRaw).not.toContain("storage.googleapis.com");

    // Undo / Redo round-trip
    useStudioStore.getState().undo();
    expect(useStudioStore.getState().edl?.segments[0].framing_mode).toBe("TRACK_SUBJECT");
    useStudioStore.getState().redo();
    expect(useStudioStore.getState().edl?.segments[0].framing_mode).toBe("MANUAL_CROP");

    // Split segment at valid time (1.0s) succeeds; micro-split (< 0.25s) rejected
    expect(useStudioStore.getState().splitSegmentAtTime("seg_0001", 0.1)).toBe(false);
    expect(useStudioStore.getState().splitSegmentAtTime("seg_0001", 1.0)).toBe(true);
    expect(useStudioStore.getState().edl?.segments).toHaveLength(3);
    expect(useStudioStore.getState().edl?.segments[0].end_frame).toBe(30);
    expect(useStudioStore.getState().edl?.segments[1].start_frame).toBe(30);

    // Merge split halves back together
    expect(useStudioStore.getState().mergeWithNextSegment("seg_0001")).toBe(true);
    expect(useStudioStore.getState().edl?.segments).toHaveLength(2);
    expect(useStudioStore.getState().edl?.segments[0].end_frame).toBe(60);

    // Manual keyframe deduplicates within 0.05s and sorts chronologically
    useStudioStore.getState().addManualKeyframe("seg_0001", {
      frame_idx: 30,
      time_sec: 1.0,
      cx: 0.65,
      cy: 0.45,
      zoom: 1.4,
    });
    useStudioStore.getState().addManualKeyframe("seg_0001", {
      frame_idx: 31,
      time_sec: 1.02,
      cx: 0.7,
      cy: 0.45,
      zoom: 1.5,
    });
    const kfs = useStudioStore.getState().edl?.segments[0].manual_keyframes ?? [];
    expect(kfs.some((k) => k.cx === 0.7)).toBe(true);
    expect(kfs.some((k) => k.cx === 0.65)).toBe(false);

    // buildUpdatePayload omits read-only ShotDecision metadata
    const updateBody = useStudioStore.getState().buildUpdatePayload();
    expect(updateBody).not.toBeNull();
    expect(updateBody?.segments).toHaveLength(2);
    expect("preview_path" in (updateBody?.segments[0] ?? {})).toBe(false);

    // markSaved clears old sessionStorage draft and updates ETag
    const v2Payload = makeEdlPayload("job-store-1");
    v2Payload.edl.edl_version = 2;
    useStudioStore.getState().markSaved(v2Payload, '"v2"');
    expect(useStudioStore.getState().dirty).toBe(false);
    expect(useStudioStore.getState().etag).toBe('"v2"');
    expect(window.sessionStorage.getItem('smartcrop:edl-draft:job-store-1:"v1"')).toBeNull();
  });

  it("restores saved sessionStorage draft when reloading same jobId + etag", () => {
    const payload = makeEdlPayload("job-draft-restore");
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');
    useStudioStore.getState().updatePlanSettings({ smoothing_preset: "RESPONSIVE" });

    // Simulate page reload into fresh Zustand state
    useStudioStore.getState().resetStudio();
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');
    expect(useStudioStore.getState().dirty).toBe(true);
    expect(useStudioStore.getState().edl?.smoothing_preset).toBe("RESPONSIVE");

    useStudioStore.getState().resetDraft();
    expect(useStudioStore.getState().dirty).toBe(false);
    expect(useStudioStore.getState().edl?.smoothing_preset).toBe("CINEMATIC");
  });
});
