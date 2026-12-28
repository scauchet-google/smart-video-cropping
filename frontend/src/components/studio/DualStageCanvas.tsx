import { Loader2 } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { MediaProfile, ShotDecision, TargetAspect, Track } from "@/api/schemas";
import { FramingModePill } from "@/components/common/StatusPill";
import { cn } from "@/lib/utils";
import {
  canvasPointToNormalized,
  clampManualCrop,
  computeContainedVideoRect,
  drawPortraitPreview,
  drawSourceOverlay,
  findActiveSegment,
  findTrackFrameAtTime,
  interpolateManualKeyframe,
  isPointInNormalizedBox,
  pointToNormalizedBox,
  resolveSegmentPreviewPoint,
  useVideoFrameLoop,
} from "@/lib/videoSync";

export interface DualStageCanvasProps {
  videoRef: React.RefObject<HTMLVideoElement | null>;
  signedSourceUrl: string | null;
  segments: readonly ShotDecision[];
  selectedSegment: ShotDecision | null;
  targetAspect: TargetAspect;
  tracks: readonly Track[];
  mediaProfile: MediaProfile | null;
  showTracks: boolean;
  showSafeZones: boolean;
  isSolvingPreview?: boolean;
  onTimeTick: (timeSec: number) => void;
  onLoadedMetadata?: () => void;
  onVideoError?: () => void;
  onPlayStateChange?: (playing: boolean) => void;
  onSelectTrack: (trackId: number) => void;
  onBeginGesture?: () => void;
  onEndGesture?: () => void;
  onDragManualCrop: (cx: number, cy: number, timeSec: number) => void;
}

function aspectClass(aspect: TargetAspect): string {
  switch (aspect) {
    case "9:16":
      return "aspect-[9/16]";
    case "4:5":
      return "aspect-[4/5]";
    case "1:1":
      return "aspect-square";
  }
}

export function DualStageCanvas({
  videoRef,
  signedSourceUrl,
  segments,
  selectedSegment,
  targetAspect,
  tracks,
  mediaProfile,
  showTracks,
  showSafeZones,
  isSolvingPreview = false,
  onTimeTick,
  onLoadedMetadata,
  onVideoError,
  onPlayStateChange,
  onSelectTrack,
  onBeginGesture,
  onEndGesture,
  onDragManualCrop,
}: DualStageCanvasProps) {
  const sourceWrapRef = useRef<HTMLDivElement>(null);
  const sourceCanvasRef = useRef<HTMLCanvasElement>(null);
  const previewWrapRef = useRef<HTMLDivElement>(null);
  const previewCanvasRef = useRef<HTMLCanvasElement>(null);
  const lastUiTickMsRef = useRef(0);

  // Signed URL refresh preservation (mutated only in effects/handlers, never during render).
  const loadedUrlRef = useRef<string | null>(null);
  const resumeRef = useRef<{ time: number; playing: boolean } | null>(null);
  const lastKnownPlaybackRef = useRef<{ time: number; playing: boolean }>({
    time: 0,
    playing: false,
  });

  // Manual crop drag gesture tracking (pointer offset + playhead timestamp + zoom).
  const [isDraggingManual, setIsDraggingManual] = useState(false);
  const draggingManualRef = useRef(false);
  const dragOffsetRef = useRef<{ dx: number; dy: number }>({ dx: 0, dy: 0 });
  const dragStartClientRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 });
  const dragMovedRef = useRef(false);
  const dragTimeSecRef = useRef(0);
  const dragZoomRef = useRef(1);
  const onEndGestureRef = useRef(onEndGesture);

  useEffect(() => {
    onEndGestureRef.current = onEndGesture;
  }, [onEndGesture]);

  useEffect(() => {
    return () => {
      if (draggingManualRef.current) {
        draggingManualRef.current = false;
        onEndGestureRef.current?.();
      }
    };
  }, []);

  // Manage <video>.src imperatively inside useLayoutEffect so we snapshot { time, playing }
  // BEFORE swapping src on a signed URL refresh (never writing refs during render).
  useLayoutEffect(() => {
    const video = videoRef.current;
    if (!signedSourceUrl) {
      loadedUrlRef.current = null;
      resumeRef.current = null;
      return;
    }
    if (!video) return;

    if (loadedUrlRef.current === signedSourceUrl) {
      if (video.getAttribute("src") !== signedSourceUrl) {
        video.src = signedSourceUrl;
      }
      return;
    }

    const isUrlRefresh = loadedUrlRef.current !== null;
    if (isUrlRefresh) {
      const time =
        Number.isFinite(video.currentTime) && video.currentTime > 0
          ? video.currentTime
          : lastKnownPlaybackRef.current.time;
      const playing = !video.paused || lastKnownPlaybackRef.current.playing;
      if (time > 0 || playing) {
        resumeRef.current = { time, playing };
      }
    }

    loadedUrlRef.current = signedSourceUrl;
    video.src = signedSourceUrl;
    if (isUrlRefresh) {
      video.load();
    }
  }, [signedSourceUrl, videoRef]);

  const paintAtTime = useCallback(
    (timeSec: number, forceUiTick = false) => {
      if (resumeRef.current) return;
      const video = videoRef.current;
      const sourceCanvas = sourceCanvasRef.current;
      const previewCanvas = previewCanvasRef.current;

      if (Number.isFinite(timeSec)) {
        lastKnownPlaybackRef.current.time = timeSec;
      }
      if (video && !video.error) {
        lastKnownPlaybackRef.current.playing = !video.paused;
      }

      const foundSeg = findActiveSegment(segments, timeSec);
      const activeSeg =
        selectedSegment &&
        timeSec >= selectedSegment.start_time - 0.01 &&
        timeSec <= selectedSegment.end_time + 0.01 &&
        (!foundSeg ||
          foundSeg.segment_id === selectedSegment.segment_id ||
          Math.abs(timeSec - selectedSegment.start_time) < 0.01)
          ? selectedSegment
          : (foundSeg ?? selectedSegment);

      const vw = video?.videoWidth || mediaProfile?.display_width || 1920;
      const vh = video?.videoHeight || mediaProfile?.display_height || 1080;
      const activeRect = mediaProfile?.global_active_rect;

      if (sourceCanvas) {
        const dpr = window.devicePixelRatio || 1;
        const cssW = sourceCanvas.clientWidth;
        const cssH = sourceCanvas.clientHeight;
        if (cssW > 0 && cssH > 0) {
          const targetW = Math.round(cssW * dpr);
          const targetH = Math.round(cssH * dpr);
          if (sourceCanvas.width !== targetW || sourceCanvas.height !== targetH) {
            sourceCanvas.width = targetW;
            sourceCanvas.height = targetH;
          }
          const ctx = sourceCanvas.getContext("2d");
          if (ctx) {
            ctx.save();
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            drawSourceOverlay(ctx, cssW, cssH, vw, vh, {
              segment: activeSeg,
              timeSec,
              targetAspect,
              tracks,
              showTracks,
              isDraggingManual,
              activeRect,
            });
            ctx.restore();
          }
        }
      }

      if (previewCanvas && video) {
        const dpr = window.devicePixelRatio || 1;
        const cssW = previewCanvas.clientWidth;
        const cssH = previewCanvas.clientHeight;
        if (cssW > 0 && cssH > 0) {
          const targetW = Math.round(cssW * dpr);
          const targetH = Math.round(cssH * dpr);
          if (previewCanvas.width !== targetW || previewCanvas.height !== targetH) {
            previewCanvas.width = targetW;
            previewCanvas.height = targetH;
          }
          const ctx = previewCanvas.getContext("2d");
          if (ctx) {
            ctx.save();
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            drawPortraitPreview(ctx, cssW, cssH, video, {
              segment: activeSeg,
              timeSec,
              targetAspect,
              showSafeZones,
              activeRect,
            });
            ctx.restore();
          }
        }
      }

      // Throttle React timecode/playhead ticks to ~15Hz while keeping canvases at native video FPS.
      const now = performance.now();
      if (forceUiTick || now - lastUiTickMsRef.current >= 66) {
        lastUiTickMsRef.current = now;
        onTimeTick(timeSec);
      }
    },
    [
      isDraggingManual,
      mediaProfile,
      onTimeTick,
      segments,
      selectedSegment,
      showSafeZones,
      showTracks,
      targetAspect,
      tracks,
      videoRef,
    ],
  );

  useVideoFrameLoop(videoRef, paintAtTime, Boolean(signedSourceUrl));

  // Repaint on paused state changes, live preview_path updates, & container resize.
  useEffect(() => {
    const repaint = () => {
      if (resumeRef.current) return;
      const t = videoRef.current?.currentTime ?? selectedSegment?.start_time ?? 0;
      paintAtTime(t, false);
    };
    repaint();

    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(repaint);
    if (sourceWrapRef.current) observer.observe(sourceWrapRef.current);
    if (previewWrapRef.current) observer.observe(previewWrapRef.current);
    return () => observer.disconnect();
  }, [paintAtTime, selectedSegment, videoRef]);

  const applyManualPointer = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = sourceCanvasRef.current;
    const video = videoRef.current;
    if (!canvas || !selectedSegment) return;

    const bounds = canvas.getBoundingClientRect();
    const px = e.clientX - bounds.left;
    const py = e.clientY - bounds.top;
    const vw = video?.videoWidth || mediaProfile?.display_width || 1920;
    const vh = video?.videoHeight || mediaProfile?.display_height || 1080;
    const rect = computeContainedVideoRect(bounds.width, bounds.height, vw, vh);
    const norm = canvasPointToNormalized(px, py, rect);

    const targetCx = norm.x - dragOffsetRef.current.dx;
    const targetCy = norm.y - dragOffsetRef.current.dy;
    const clamped = clampManualCrop(
      targetCx,
      targetCy,
      dragZoomRef.current,
      targetAspect,
      vw / vh,
      mediaProfile?.global_active_rect,
    );
    onDragManualCrop(clamped.cx, clamped.cy, dragTimeSecRef.current);
  };

  const handleCanvasPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = sourceCanvasRef.current;
    const video = videoRef.current;
    if (!canvas || !selectedSegment) return;

    const bounds = canvas.getBoundingClientRect();
    const px = e.clientX - bounds.left;
    const py = e.clientY - bounds.top;
    const vw = video?.videoWidth || mediaProfile?.display_width || 1920;
    const vh = video?.videoHeight || mediaProfile?.display_height || 1080;
    const rect = computeContainedVideoRect(bounds.width, bounds.height, vw, vh);
    const norm = canvasPointToNormalized(px, py, rect);

    if (selectedSegment.framing_mode === "MANUAL_CROP") {
      const rawTime = video?.currentTime ?? selectedSegment.start_time;
      const t = Math.min(selectedSegment.end_time, Math.max(selectedSegment.start_time, rawTime));
      const activeRect = mediaProfile?.global_active_rect;
      const pt = resolveSegmentPreviewPoint(selectedSegment, t, targetAspect, vw / vh, activeRect);
      const cropBox = pointToNormalizedBox(pt);
      const interpolated = interpolateManualKeyframe(selectedSegment, t, {
        cx: pt.cx,
        cy: pt.cy,
        zoom: 1,
      });

      const isInsideCrop = isPointInNormalizedBox(norm.x, norm.y, cropBox);
      dragOffsetRef.current = isInsideCrop
        ? { dx: norm.x - pt.cx, dy: norm.y - pt.cy }
        : { dx: 0, dy: 0 };
      dragStartClientRef.current = { x: e.clientX, y: e.clientY };
      dragMovedRef.current = false;
      dragTimeSecRef.current = t;
      dragZoomRef.current = interpolated.zoom;
      draggingManualRef.current = true;
      setIsDraggingManual(true);
      onBeginGesture?.();

      if (typeof e.currentTarget.setPointerCapture === "function") {
        try {
          e.currentTarget.setPointerCapture(e.pointerId);
        } catch {
          // Synthetic pointer events in tests may lack an active pointerId.
        }
      }
      return;
    }

    if (!showTracks) return;
    const t = video?.currentTime ?? selectedSegment.start_time;
    const shotTracks = tracks.filter((tr) => tr.shot_id === selectedSegment.shot_id);
    for (const tr of shotTracks) {
      const frame = findTrackFrameAtTime(tr.frames, t);
      if (!frame) continue;
      const { x_min, y_min, x_max, y_max } = frame.bbox;
      if (norm.x >= x_min && norm.x <= x_max && norm.y >= y_min && norm.y <= y_max) {
        onSelectTrack(tr.track_id);
        return;
      }
    }
  };

  const handleCanvasPointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!draggingManualRef.current || !selectedSegment) return;
    if (!dragMovedRef.current) {
      const dist = Math.hypot(
        e.clientX - dragStartClientRef.current.x,
        e.clientY - dragStartClientRef.current.y,
      );
      if (dist < 1) return;
      dragMovedRef.current = true;
    }
    applyManualPointer(e);
  };

  const handleCanvasPointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!draggingManualRef.current) return;
    draggingManualRef.current = false;
    dragMovedRef.current = false;
    setIsDraggingManual(false);
    if (
      typeof e.currentTarget.hasPointerCapture === "function" &&
      e.currentTarget.hasPointerCapture(e.pointerId)
    ) {
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {
        // Ignore release failures on synthetic events.
      }
    }
    onEndGesture?.();
  };

  return (
    <div className="flex-1 min-h-0 bg-bg grid grid-cols-1 lg:grid-cols-[1fr_minmax(220px,320px)] gap-3 p-3 overflow-hidden">
      {/* Left 16:9 Source Monitor (flat #08090a matte, zero glow) */}
      <div className="flex flex-col min-h-0 min-w-0">
        <div className="mb-1.5 flex h-6 items-center justify-between gap-2 text-xs text-fg-muted">
          <span className="font-medium text-fg-secondary truncate">16:9 Source</span>
          <span className="font-mono text-xs tabular-nums shrink-0">
            {mediaProfile
              ? `${mediaProfile.display_width}×${mediaProfile.display_height} · ${(
                  mediaProfile.target_fps_num / mediaProfile.target_fps_den
                ).toFixed(2)} fps`
              : "Loading video..."}
          </span>
        </div>

        <div
          ref={sourceWrapRef}
          className="relative flex-1 min-h-0 rounded-lg border border-border bg-bg overflow-hidden flex items-center justify-center"
        >
          {signedSourceUrl ? (
            <>
              <video
                ref={videoRef}
                crossOrigin="anonymous"
                playsInline
                preload="auto"
                onLoadedData={() => {
                  paintAtTime(
                    videoRef.current?.currentTime ?? selectedSegment?.start_time ?? 0,
                    true,
                  );
                }}
                onCanPlay={() => {
                  paintAtTime(
                    videoRef.current?.currentTime ?? selectedSegment?.start_time ?? 0,
                    false,
                  );
                }}
                onLoadedMetadata={() => {
                  onLoadedMetadata?.();
                  const video = videoRef.current;
                  const resume = resumeRef.current;
                  if (resume && video) {
                    resumeRef.current = null;
                    const targetTime =
                      Number.isFinite(video.duration) && video.duration > 0
                        ? Math.min(resume.time, video.duration)
                        : resume.time;
                    video.currentTime = targetTime;
                    lastKnownPlaybackRef.current.time = targetTime;
                    if (resume.playing) {
                      void video.play().catch(() => {
                        lastKnownPlaybackRef.current.playing = false;
                        onPlayStateChange?.(false);
                      });
                    } else {
                      lastKnownPlaybackRef.current.playing = false;
                      onPlayStateChange?.(false);
                      if (targetTime === 0 && video.readyState >= 2) {
                        paintAtTime(0, true);
                      }
                    }
                    return;
                  }
                  paintAtTime(video?.currentTime ?? 0, true);
                }}
                onPlay={() => {
                  lastKnownPlaybackRef.current.playing = true;
                  onPlayStateChange?.(true);
                }}
                onPause={() => {
                  if (resumeRef.current || videoRef.current?.error) return;
                  lastKnownPlaybackRef.current.playing = false;
                  onPlayStateChange?.(false);
                }}
                onEnded={() => {
                  if (resumeRef.current) return;
                  lastKnownPlaybackRef.current.playing = false;
                  onPlayStateChange?.(false);
                }}
                onSeeked={() => {
                  const t = videoRef.current?.currentTime ?? 0;
                  if (!resumeRef.current) {
                    lastKnownPlaybackRef.current.time = t;
                  }
                  paintAtTime(t, true);
                }}
                onError={() => {
                  const video = videoRef.current;
                  if (video && !resumeRef.current) {
                    const t =
                      Number.isFinite(video.currentTime) && video.currentTime > 0
                        ? video.currentTime
                        : lastKnownPlaybackRef.current.time;
                    const playing = !video.paused || lastKnownPlaybackRef.current.playing;
                    lastKnownPlaybackRef.current = { time: t, playing };
                  }
                  onVideoError?.();
                }}
                className="h-full w-full object-contain"
              >
                <track kind="captions" label="Captions" />
              </video>
              <canvas
                ref={sourceCanvasRef}
                onPointerDown={handleCanvasPointerDown}
                onPointerMove={handleCanvasPointerMove}
                onPointerUp={handleCanvasPointerUp}
                onPointerCancel={handleCanvasPointerUp}
                aria-label="Interactive framing crop overlay"
                className={cn(
                  "absolute inset-0 h-full w-full touch-none",
                  selectedSegment?.framing_mode === "MANUAL_CROP"
                    ? isDraggingManual
                      ? "cursor-grabbing"
                      : "cursor-grab"
                    : "cursor-pointer",
                )}
              />
            </>
          ) : (
            <div className="text-xs text-fg-muted animate-pulse">Loading source video...</div>
          )}
        </div>
      </div>

      {/* Right Live 9:16 Preview Canvas */}
      <div className="flex flex-col min-h-0 min-w-0">
        <div className="mb-1.5 flex h-6 items-center justify-between gap-2 text-xs text-fg-muted">
          <span className="font-medium text-fg-secondary truncate">{targetAspect} Preview</span>
          {selectedSegment && <FramingModePill mode={selectedSegment.framing_mode} />}
        </div>

        <div
          ref={previewWrapRef}
          className="relative flex-1 min-h-0 rounded-lg border border-border bg-bg flex items-center justify-center p-2 overflow-hidden"
        >
          <canvas
            ref={previewCanvasRef}
            aria-label={`${targetAspect} live vertical reframing preview`}
            className={cn(
              "max-h-full max-w-full rounded-sm border border-border-strong bg-bg transition-opacity",
              isSolvingPreview && "opacity-35",
              aspectClass(targetAspect),
            )}
          />
          {isSolvingPreview && (
            <output
              aria-live="polite"
              className="pointer-events-none absolute inset-0 flex items-center justify-center bg-bg/40"
            >
              <span className="inline-flex items-center gap-2 rounded-md border border-border-strong bg-surface/95 px-3 py-1.5 text-xs font-medium text-fg">
                <Loader2
                  className="h-3.5 w-3.5 animate-spin text-status-analyzing"
                  aria-hidden="true"
                />
                Updating preview
              </span>
            </output>
          )}
        </div>
      </div>
    </div>
  );
}
