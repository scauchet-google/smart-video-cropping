import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { EdlResponse, PreviewPathPoint, ShotDecision, Track } from "@/api/schemas";
import {
  activeRectCenter,
  canvasPointToNormalized,
  clampManualCrop,
  computeContainedVideoRect,
  drawPortraitPreview,
  drawSourceOverlay,
  findActiveKeyframeIndex,
  findActiveSegment,
  findTrackFrameAtTime,
  formatTimecode,
  interpolateManualKeyframe,
  isTrackFrameSpeaking,
  isTrackSpeaking,
  normalizedBoxToCanvas,
  resolveSegmentPreviewPoint,
  samplePreviewPath,
  upsertManualKeyframeAtPlayhead,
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

function makeEdlPayload(jobId = "job-studio", segments?: ShotDecision[]): EdlResponse {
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
      segments: segments ?? [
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
        label: "host_on_tv",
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
            active_speaker: true,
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
    thumbnail_sheets: [
      {
        sheet_index: 0,
        url: "/api/v1/local-storage/objects/sheet_0.jpg",
        columns: 10,
        rows: 10,
        tile_width: 160,
        tile_height: 90,
      },
    ],
    shot_thumbnail_tiles: {
      shot_0001: { sheet_index: 0, col: 0, row: 0 },
      shot_0002: { sheet_index: 0, col: 1, row: 0 },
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

describe("Video geometry, active_speaker strictness & keyframe math (lib/videoSync.ts)", () => {
  it("computes object-contain rects accurately for both letterbox and pillarbox containers", () => {
    const letterbox = computeContainedVideoRect(800, 600, 1920, 1080);
    expect(letterbox.offsetX).toBe(0);
    expect(letterbox.drawW).toBeCloseTo(800, 3);
    expect(letterbox.drawH).toBeCloseTo(450, 3);
    expect(letterbox.offsetY).toBeCloseTo(75, 3);

    const pillarbox = computeContainedVideoRect(1000, 360, 1280, 720);
    expect(pillarbox.offsetY).toBe(0);
    expect(pillarbox.drawH).toBeCloseTo(360, 3);
    expect(pillarbox.drawW).toBeCloseTo(640, 3);
    expect(pillarbox.offsetX).toBeCloseTo(180, 3);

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

  it("centers STATIC_CENTER on uneven active_rect instead of hardcoded 0.5 (Item 2A)", () => {
    const unevenActiveRect = { x_min: 0.0, y_min: 0.1, x_max: 0.8, y_max: 0.9 };
    expect(activeRectCenter(unevenActiveRect)).toEqual({ cx: 0.4, cy: 0.5 });

    const staticSeg = makeSegment("seg_static", 0, 60, 0, 2, {
      framing_mode: "STATIC_CENTER",
      primary_track_id: null,
      preview_path: [],
    });
    const pt = resolveSegmentPreviewPoint(staticSeg, 1.0, "9:16", 16 / 9, unevenActiveRect);
    expect(pt.cx).toBeCloseTo(0.4, 4);
    expect(pt.cy).toBeCloseTo(0.5, 4);
  });

  it("shows Speaking badge ONLY when active_speaker === true and never SPK for legacy scores (Item 11)", () => {
    const legacyTrack: Track = {
      track_id: 2,
      shot_id: "shot_0001",
      kind: "OBJECT",
      label: "bulldog_on_couch",
      confidence: 0.9,
      mean_speaking_score: 0.8,
      frames: [
        {
          frame_idx: 15,
          time_sec: 0.5,
          bbox: { x_min: 0.2, y_min: 0.2, x_max: 0.5, y_max: 0.6 },
          gaze_dir_x: 0,
          lip_activity: 0,
          speaking_score: 0.8,
        },
      ],
    };
    const speakingTrack: Track = {
      ...legacyTrack,
      track_id: 1,
      label: "host_on_tv",
      frames: [{ ...legacyTrack.frames[0], active_speaker: true }],
    };

    expect(isTrackFrameSpeaking(legacyTrack.frames[0])).toBe(false);
    expect(isTrackSpeaking(legacyTrack)).toBe(false);
    expect(isTrackFrameSpeaking({ ...legacyTrack.frames[0], active_speaker: false })).toBe(false);
    expect(isTrackFrameSpeaking({ ...legacyTrack.frames[0], active_speaker: null })).toBe(false);
    expect(isTrackFrameSpeaking(speakingTrack.frames[0])).toBe(true);
    expect(isTrackSpeaking(speakingTrack)).toBe(true);

    const legacyCtx = makeMockCanvas2D();
    drawSourceOverlay(legacyCtx, 800, 450, 1280, 720, {
      segment: makeSegment("seg_0001", 0, 60, 0, 2),
      timeSec: 0.5,
      targetAspect: "9:16",
      tracks: [legacyTrack],
      showTracks: true,
    });
    const legacyCalls = (legacyCtx.fillText as ReturnType<typeof vi.fn>).mock.calls.map(
      (c) => c[0],
    );
    expect(legacyCalls).toContain("#2 Bulldog on couch");
    expect(legacyCalls).not.toContain("SPK");
    expect(legacyCalls).not.toContain("Speaking");

    const speakingCtx = makeMockCanvas2D();
    drawSourceOverlay(speakingCtx, 800, 450, 1280, 720, {
      segment: makeSegment("seg_0001", 0, 60, 0, 2),
      timeSec: 0.5,
      targetAspect: "9:16",
      tracks: [speakingTrack],
      showTracks: true,
    });
    const speakingCalls = (speakingCtx.fillText as ReturnType<typeof vi.fn>).mock.calls.map(
      (c) => c[0],
    );
    expect(speakingCalls).toContain("#1 Host on TV");
    expect(speakingCalls).toContain("Speaking");
    expect(speakingCalls).not.toContain("SPK");
  });

  it("enforces the 3-case playhead-aware keyframe editing rule for drag and zoom (Item 12)", () => {
    const seg1Kf = makeSegment("seg_kf", 0, 180, 0, 6, {
      framing_mode: "MANUAL_CROP",
      manual_keyframes: [{ frame_idx: 0, time_sec: 0, cx: 0.3, cy: 0.5, zoom: 1.0 }],
    });

    // Case 1: 1 keyframe -> edits that keyframe wherever the playhead is
    expect(findActiveKeyframeIndex(seg1Kf.manual_keyframes, 4.5)).toBe(0);
    const editedSingle = upsertManualKeyframeAtPlayhead(seg1Kf, 4.5, 30, { cx: 0.45 });
    expect(editedSingle).toHaveLength(1);
    expect(editedSingle[0].cx).toBe(0.45);
    expect(editedSingle[0].time_sec).toBe(0);

    // Case 2: Multiple keyframes & playhead on keyframe 2 (within tolerance) -> edits keyframe 2
    const seg2Kf = makeSegment("seg_kf", 0, 180, 0, 6, {
      framing_mode: "MANUAL_CROP",
      manual_keyframes: [
        { frame_idx: 0, time_sec: 0, cx: 0.2, cy: 0.5, zoom: 1.0 },
        { frame_idx: 120, time_sec: 4.0, cx: 0.8, cy: 0.5, zoom: 2.0 },
      ],
    });
    expect(findActiveKeyframeIndex(seg2Kf.manual_keyframes, 4.02)).toBe(1);
    const editedOnKf = upsertManualKeyframeAtPlayhead(seg2Kf, 4.02, 30, { zoom: 1.6 });
    expect(editedOnKf).toHaveLength(2);
    expect(editedOnKf[0].zoom).toBe(1.0);
    expect(editedOnKf[1].zoom).toBe(1.6);

    // Case 3: Playhead between keyframes -> inserts a 3rd keyframe seeded from interpolated values
    expect(findActiveKeyframeIndex(seg2Kf.manual_keyframes, 2.0)).toBe(-1);
    const mid = interpolateManualKeyframe(seg2Kf, 2.0);
    expect(mid.cx).toBeCloseTo(0.5, 4);
    expect(mid.zoom).toBeCloseTo(1.5, 4);

    const insertedMid = upsertManualKeyframeAtPlayhead(seg2Kf, 2.0, 30, { cx: 0.62 });
    expect(insertedMid).toHaveLength(3);
    expect(insertedMid.map((k) => k.time_sec)).toEqual([0, 2, 4]);
    expect(insertedMid[1].cx).toBeCloseTo(0.62, 4);
    expect(insertedMid[1].zoom).toBeCloseTo(1.5, 4);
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

  afterEach(() => {
    vi.useRealTimers();
  });

  it("loads EDL, mutates segments with undo/redo, splits/merges, and builds strict PUT payloads", () => {
    const payload = makeEdlPayload("job-store-1");
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');

    expect(useStudioStore.getState().dirty).toBe(false);
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0001");
    expect(useStudioStore.getState().thumbnailSheets).toHaveLength(1);
    expect(useStudioStore.getState().shotThumbnailTiles.shot_0001).toEqual({
      sheet_index: 0,
      col: 0,
      row: 0,
    });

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
  });

  it("clears preview_path selectively on framing/track/smoothing changes, supports live solve & undo (Item 2A)", () => {
    const payload = makeEdlPayload("job-preview-clear");
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');
    const originalPath = useStudioStore.getState().edl?.segments[0].preview_path ?? [];
    expect(originalPath).toHaveLength(2);

    // reviewed and blur_intensity do NOT clear preview_path
    useStudioStore.getState().updateSegment("seg_0001", { reviewed: true });
    expect(useStudioStore.getState().edl?.segments[0].preview_path).toHaveLength(2);
    useStudioStore.getState().updateSegment("seg_0001", { blur_intensity: 0.35 });
    expect(useStudioStore.getState().edl?.segments[0].preview_path).toHaveLength(2);

    // Changing framing_mode / primary_track_id / secondary_track_id / smoothing_preset clears preview_path
    useStudioStore.getState().updateSegment("seg_0001", { smoothing_preset: "LOCKED" });
    expect(useStudioStore.getState().edl?.segments[0].preview_path).toEqual([]);

    // Solving indicator tracks selected segment
    useStudioStore.getState().setSegmentSolving("seg_0001", true);
    expect(useStudioStore.getState().isSolvingPreview).toBe(true);
    expect(useStudioStore.getState().solvingSegmentIds.seg_0001).toBe(true);

    // setSegmentPreviewPath updates preview_path WITHOUT pushing undo history
    const undoCountBeforeSolve = useStudioStore.getState().undoStack.length;
    const solvedPath: PreviewPathPoint[] = [
      { frame_idx: 0, time_sec: 0, cx: 0.55, cy: 0.5, w_norm: 0.3164, h_norm: 1 },
    ];
    useStudioStore.getState().setSegmentPreviewPath("seg_0001", solvedPath);
    useStudioStore.getState().setSegmentSolving("seg_0001", false);
    expect(useStudioStore.getState().isSolvingPreview).toBe(false);
    expect(useStudioStore.getState().undoStack).toHaveLength(undoCountBeforeSolve);
    expect(useStudioStore.getState().edl?.segments[0].preview_path).toEqual(solvedPath);

    // Undo restores BOTH the previous smoothing_preset AND the original preview_path
    useStudioStore.getState().undo();
    expect(useStudioStore.getState().edl?.segments[0].smoothing_preset).toBe("CINEMATIC");
    expect(useStudioStore.getState().edl?.segments[0].preview_path).toEqual(originalPath);

    // Changing track clears preview_path; resetSegmentToDefault supplies preview_path so it stays intact
    useStudioStore.getState().updateSegment("seg_0001", { primary_track_id: 2 });
    expect(useStudioStore.getState().edl?.segments[0].preview_path).toEqual([]);
    useStudioStore.getState().resetSegmentToDefault("seg_0001");
    expect(useStudioStore.getState().edl?.segments[0].preview_path).toEqual(originalPath);
  });

  it("preserves signedSourceUrl, signedExpiresAt, and selectedSegmentId across markSaved (Item 3)", () => {
    const payload = makeEdlPayload("job-save-preserve");
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');
    useStudioStore.getState().selectSegment("seg_0002");
    useStudioStore.getState().updateSegment("seg_0002", { reviewed: true });

    const originalUrl = useStudioStore.getState().signedSourceUrl;
    const originalExp = useStudioStore.getState().signedExpiresAt;

    const v2Payload = makeEdlPayload("job-save-preserve");
    v2Payload.edl.edl_version = 2;
    v2Payload.signed_source_url = "https://storage.googleapis.com/brand-new-signed-url.mp4";
    v2Payload.expires_at = "2026-12-22T20:45:00Z";

    useStudioStore.getState().markSaved(v2Payload, '"v2"');

    const after = useStudioStore.getState();
    expect(after.dirty).toBe(false);
    expect(after.etag).toBe('"v2"');
    expect(after.edl?.edl_version).toBe(2);
    expect(after.selectedSegmentId).toBe("seg_0002");
    expect(after.signedSourceUrl).toBe(originalUrl);
    expect(after.signedExpiresAt).toBe(originalExp);
    expect(window.sessionStorage.getItem('smartcrop:edl-draft:job-save-preserve:"v1"')).toBeNull();

    // refreshSignedUrls DOES update signed URLs while preserving selectedSegmentId & dirty edits
    useStudioStore.getState().updateSegment("seg_0002", { blur_intensity: 0.4 });
    useStudioStore.getState().refreshSignedUrls(v2Payload, '"v3"');
    expect(useStudioStore.getState().signedSourceUrl).toBe(v2Payload.signed_source_url);
    expect(useStudioStore.getState().signedExpiresAt).toBe(v2Payload.expires_at);
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0002");
    expect(useStudioStore.getState().etag).toBe('"v2"');
    expect(useStudioStore.getState().edl?.segments[1].blur_intensity).toBe(0.4);
  });

  it("coalesces gestures into 1 undo step, ignores 0-move presses, and coalesces 500ms keyboard slider moves (Item 4)", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-22T20:30:00Z"));

    const payload = makeEdlPayload("job-gesture");
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');
    useStudioStore.getState().updateSegment("seg_0001", {
      framing_mode: "MANUAL_CROP",
      manual_keyframes: [{ frame_idx: 0, time_sec: 0, cx: 0.4, cy: 0.5, zoom: 1.0 }],
    });
    expect(useStudioStore.getState().undoStack).toHaveLength(1);

    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");
    setItemSpy.mockClear();

    // 1. Press without moving -> 0 undo steps, 0 sessionStorage writes
    useStudioStore.getState().beginGesture();
    expect(useStudioStore.getState().gestureActive).toBe(true);
    useStudioStore.getState().endGesture();
    expect(useStudioStore.getState().gestureActive).toBe(false);
    expect(useStudioStore.getState().undoStack).toHaveLength(1);
    expect(setItemSpy).toHaveBeenCalledTimes(0);

    // 2. Full drag (25 pointer moves) -> 1 undo step, 1 sessionStorage write on endGesture
    useStudioStore.getState().beginGesture();
    for (let step = 1; step <= 25; step += 1) {
      useStudioStore.getState().editKeyframeAtPlayhead("seg_0001", 0.5, 30, {
        cx: 0.4 + step * 0.01,
        cy: 0.5,
      });
    }
    expect(useStudioStore.getState().undoStack).toHaveLength(1);
    expect(setItemSpy).toHaveBeenCalledTimes(0);

    useStudioStore.getState().endGesture();
    expect(useStudioStore.getState().undoStack).toHaveLength(2);
    expect(setItemSpy).toHaveBeenCalledTimes(1);
    expect(useStudioStore.getState().edl?.segments[0].manual_keyframes[0].cx).toBeCloseTo(0.65, 4);

    // 1 undo restores exact pre-drag position (0.4), preserving prior mode change
    useStudioStore.getState().undo();
    expect(useStudioStore.getState().edl?.segments[0].manual_keyframes[0].cx).toBeCloseTo(0.4, 4);
    expect(useStudioStore.getState().edl?.segments[0].framing_mode).toBe("MANUAL_CROP");

    // 3. Keyboard slider moves within 500ms coalesce into 1 undo step; >500ms starts a new undo step
    const undoBeforeKeys = useStudioStore.getState().undoStack.length;
    useStudioStore
      .getState()
      .editKeyframeAtPlayhead("seg_0001", 0.5, 30, { zoom: 1.1 }, { coalesceKey: "zoom:seg_0001" });
    vi.advanceTimersByTime(150);
    useStudioStore
      .getState()
      .editKeyframeAtPlayhead("seg_0001", 0.5, 30, { zoom: 1.2 }, { coalesceKey: "zoom:seg_0001" });
    vi.advanceTimersByTime(200);
    useStudioStore
      .getState()
      .editKeyframeAtPlayhead("seg_0001", 0.5, 30, { zoom: 1.3 }, { coalesceKey: "zoom:seg_0001" });
    expect(useStudioStore.getState().undoStack).toHaveLength(undoBeforeKeys + 1);

    vi.advanceTimersByTime(600);
    useStudioStore
      .getState()
      .editKeyframeAtPlayhead("seg_0001", 0.5, 30, { zoom: 1.4 }, { coalesceKey: "zoom:seg_0001" });
    expect(useStudioStore.getState().undoStack).toHaveLength(undoBeforeKeys + 2);

    setItemSpy.mockRestore();
  });

  it("supports creating and editing 3 distinct keyframe positions at the playhead (Item 12)", () => {
    const seg = makeSegment("seg_0001", 0, 180, 0, 6, {
      framing_mode: "MANUAL_CROP",
      manual_keyframes: [{ frame_idx: 0, time_sec: 0, cx: 0.25, cy: 0.5, zoom: 1.0 }],
    });
    useStudioStore.getState().loadEdlPayload(makeEdlPayload("job-kf3", [seg]), '"v1"');

    // Add 2nd keyframe at 4.0s and move it to cx=0.75, zoom=2.0
    useStudioStore.getState().addKeyframeAtPlayhead("seg_0001", 4.0, 30);
    useStudioStore.getState().editKeyframeAtPlayhead("seg_0001", 4.0, 30, { cx: 0.75, zoom: 2.0 });

    // Add 3rd keyframe at 2.0s -> should capture interpolated (cx=0.5, zoom=1.5), NOT keyframe 0!
    useStudioStore.getState().addKeyframeAtPlayhead("seg_0001", 2.0, 30);
    const kfsBeforeDrag = useStudioStore.getState().edl?.segments[0].manual_keyframes ?? [];
    expect(kfsBeforeDrag).toHaveLength(3);
    expect(kfsBeforeDrag[1].cx).toBeCloseTo(0.5, 4);
    expect(kfsBeforeDrag[1].zoom).toBeCloseTo(1.5, 4);

    // Drag 3rd keyframe at 2.0s to cx=0.6, zoom=1.3 -> leaves keyframe 1 and 3 untouched!
    useStudioStore.getState().editKeyframeAtPlayhead("seg_0001", 2.0, 30, { cx: 0.6, zoom: 1.3 });
    const kfsAfter = useStudioStore.getState().edl?.segments[0].manual_keyframes ?? [];
    expect(kfsAfter).toHaveLength(3);
    expect(kfsAfter.map((k) => Number(k.cx.toFixed(2)))).toEqual([0.25, 0.6, 0.75]);
    expect(kfsAfter.map((k) => Number(k.zoom.toFixed(2)))).toEqual([1.0, 1.3, 2.0]);
  });

  it("manages review queue defaults, approveAndNext, undo restoration, and pause/return (Item 6)", () => {
    const segments = [
      makeSegment("seg_0001", 0, 30, 0, 1),
      makeSegment("seg_0002", 30, 60, 1, 2, {
        needs_review: true,
        review_reasons: ["subject_clipped"],
      }),
      makeSegment("seg_0003", 60, 90, 2, 3),
      makeSegment("seg_0004", 90, 120, 3, 4, {
        needs_review: true,
        review_reasons: ["director_flagged_review"],
      }),
    ];
    useStudioStore.getState().loadEdlPayload(makeEdlPayload("job-queue", segments), '"v1"');

    // Starts in queue mode on first unreviewed flagged shot (seg_0002)
    expect(useStudioStore.getState().reviewMode).toBe("queue");
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0002");
    expect(useStudioStore.getState().reviewProgress).toEqual({
      reviewed: 0,
      total: 2,
      remaining: 2,
    });

    // Pause queue to inspect unflagged shot 1, then return to queue
    useStudioStore.getState().pauseQueueForSegment("seg_0001");
    expect(useStudioStore.getState().reviewMode).toBe("browse");
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0001");

    const returned = useStudioStore.getState().returnToQueue();
    expect(returned?.segment_id).toBe("seg_0002");
    expect(useStudioStore.getState().reviewMode).toBe("queue");
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0002");

    // Approve first flagged shot -> advances to seg_0004, keeps needs_review true
    const firstApprove = useStudioStore.getState().approveAndNext();
    expect(firstApprove).toEqual({
      approvedSegmentId: "seg_0002",
      nextSegmentId: "seg_0004",
      queueCompleted: false,
    });
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0004");
    expect(useStudioStore.getState().edl?.segments[1].needs_review).toBe(true);
    expect(useStudioStore.getState().edl?.segments[1].reviewed).toBe(true);
    expect(useStudioStore.getState().reviewProgress).toEqual({
      reviewed: 1,
      total: 2,
      remaining: 1,
    });

    // Approve last flagged shot -> queueCompleted: true
    const secondApprove = useStudioStore.getState().approveAndNext();
    expect(secondApprove).toEqual({
      approvedSegmentId: "seg_0004",
      nextSegmentId: null,
      queueCompleted: true,
    });
    expect(useStudioStore.getState().reviewProgress).toEqual({
      reviewed: 2,
      total: 2,
      remaining: 0,
    });

    // Undo restores seg_0004 into its queue position and re-selects it
    useStudioStore.getState().undo();
    expect(useStudioStore.getState().selectedSegmentId).toBe("seg_0004");
    expect(useStudioStore.getState().reviewProgress).toEqual({
      reviewed: 1,
      total: 2,
      remaining: 1,
    });
    expect(useStudioStore.getState().unreviewedFlaggedSegments.map((s) => s.segment_id)).toEqual([
      "seg_0004",
    ]);

    // Step backward in queue visits seg_0002
    const stepped = useStudioStore.getState().stepQueue(-1);
    expect(stepped?.segment_id).toBe("seg_0002");
  });

  it("restores saved sessionStorage draft when reloading same jobId + etag", () => {
    const payload = makeEdlPayload("job-draft-restore");
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');
    useStudioStore.getState().updatePlanSettings({ smoothing_preset: "RESPONSIVE" });

    useStudioStore.getState().resetStudio();
    useStudioStore.getState().loadEdlPayload(payload, '"v1"');
    expect(useStudioStore.getState().dirty).toBe(true);
    expect(useStudioStore.getState().edl?.smoothing_preset).toBe("RESPONSIVE");

    useStudioStore.getState().resetDraft();
    expect(useStudioStore.getState().dirty).toBe(false);
    expect(useStudioStore.getState().edl?.smoothing_preset).toBe("CINEMATIC");
  });
});
