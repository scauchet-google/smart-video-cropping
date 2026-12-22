import { useCallback, useEffect, useRef, useState } from "react";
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
  onTimeTick: (timeSec: number) => void;
  onLoadedMetadata?: () => void;
  onVideoError?: () => void;
  onSelectTrack: (trackId: number) => void;
  onDragManualCrop: (cx: number, cy: number) => void;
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
  onTimeTick,
  onLoadedMetadata,
  onVideoError,
  onSelectTrack,
  onDragManualCrop,
}: DualStageCanvasProps) {
  const sourceWrapRef = useRef<HTMLDivElement>(null);
  const sourceCanvasRef = useRef<HTMLCanvasElement>(null);
  const previewWrapRef = useRef<HTMLDivElement>(null);
  const previewCanvasRef = useRef<HTMLCanvasElement>(null);
  const lastUiTickMsRef = useRef(0);
  const [isDraggingManual, setIsDraggingManual] = useState(false);

  const paintAtTime = useCallback(
    (timeSec: number, forceUiTick = false) => {
      const video = videoRef.current;
      const sourceCanvas = sourceCanvasRef.current;
      const previewCanvas = previewCanvasRef.current;

      const activeSeg = findActiveSegment(segments, timeSec) ?? selectedSegment;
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

  // Repaint on paused state changes & container resize.
  useEffect(() => {
    const repaint = () => {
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

    const zoom = selectedSegment.manual_keyframes[0]?.zoom ?? 1.0;
    const clamped = clampManualCrop(
      norm.x,
      norm.y,
      zoom,
      targetAspect,
      vw / vh,
      mediaProfile?.global_active_rect,
    );
    onDragManualCrop(clamped.cx, clamped.cy);
  };

  const handleCanvasPointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = sourceCanvasRef.current;
    const video = videoRef.current;
    if (!canvas || !selectedSegment) return;

    if (selectedSegment.framing_mode === "MANUAL_CROP") {
      setIsDraggingManual(true);
      e.currentTarget.setPointerCapture(e.pointerId);
      applyManualPointer(e);
      return;
    }

    if (!showTracks) return;
    const bounds = canvas.getBoundingClientRect();
    const px = e.clientX - bounds.left;
    const py = e.clientY - bounds.top;
    const vw = video?.videoWidth || mediaProfile?.display_width || 1920;
    const vh = video?.videoHeight || mediaProfile?.display_height || 1080;
    const rect = computeContainedVideoRect(bounds.width, bounds.height, vw, vh);
    const norm = canvasPointToNormalized(px, py, rect);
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
    if (!isDraggingManual) return;
    applyManualPointer(e);
  };

  const handleCanvasPointerUp = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (!isDraggingManual) return;
    setIsDraggingManual(false);
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
  };

  return (
    <div className="flex-1 min-h-0 bg-bg grid grid-cols-1 lg:grid-cols-[1fr_minmax(220px,320px)] gap-3 p-3 overflow-hidden">
      {/* Left 16:9 Source Monitor (flat #08090a matte, zero glow) */}
      <div className="flex flex-col min-h-0 min-w-0">
        <div className="flex items-center justify-between pb-1.5 text-[11px] text-fg-muted">
          <span className="font-medium text-fg-secondary">16:9 Source Monitor</span>
          <span className="font-mono tabular-nums">
            {mediaProfile
              ? `${mediaProfile.display_width}x${mediaProfile.display_height} · ${(
                  mediaProfile.target_fps_num / mediaProfile.target_fps_den
                ).toFixed(2)} fps`
              : "Loading profile..."}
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
                src={signedSourceUrl}
                crossOrigin="anonymous"
                playsInline
                preload="auto"
                onLoadedMetadata={() => {
                  onLoadedMetadata?.();
                  paintAtTime(videoRef.current?.currentTime ?? 0, true);
                }}
                onSeeked={() => paintAtTime(videoRef.current?.currentTime ?? 0, true)}
                onError={onVideoError}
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
            <div className="text-xs text-fg-muted animate-pulse">Loading source media...</div>
          )}
        </div>
      </div>

      {/* Right Live 9:16 Preview Canvas */}
      <div className="flex flex-col min-h-0 min-w-0">
        <div className="flex items-center justify-between pb-1.5 text-[11px] text-fg-muted">
          <span className="font-medium text-fg-secondary">{targetAspect} Live Preview</span>
          {selectedSegment && <FramingModePill mode={selectedSegment.framing_mode} />}
        </div>

        <div
          ref={previewWrapRef}
          className="flex-1 min-h-0 rounded-lg border border-border bg-bg flex items-center justify-center p-2 overflow-hidden"
        >
          <canvas
            ref={previewCanvasRef}
            aria-label={`${targetAspect} live vertical reframing preview`}
            className={cn(
              "max-h-full max-w-full rounded-sm border border-border-strong bg-bg",
              aspectClass(targetAspect),
            )}
          />
        </div>
      </div>
    </div>
  );
}
