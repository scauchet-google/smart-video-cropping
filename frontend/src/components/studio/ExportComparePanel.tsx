import {
  AlertTriangle,
  ArrowLeft,
  ChevronDown,
  Download,
  Pause,
  Play,
  RefreshCw,
  Volume2,
  VolumeX,
} from "lucide-react";
import { type CSSProperties, useCallback, useEffect, useRef, useState } from "react";
import type {
  DownloadResponse,
  FramingPlan,
  JobDetail,
  JobEventPayload,
  MediaProfile,
} from "@/api/schemas";
import {
  AnalysisProgressPanel,
  RenderProgressBar,
} from "@/components/studio/AnalysisProgressPanel";
import { formatExportDetails, formatFriendlyError, formatVersionLabel } from "@/lib/labels";
import type { ConnectionState } from "@/lib/sseClient";
import {
  drawSourceOverlay,
  findActiveSegment,
  formatTimecode,
  useVideoFrameLoop,
} from "@/lib/videoSync";

export interface ExportComparePanelProps {
  job: JobDetail;
  edl: FramingPlan | null;
  signedSourceUrl: string | null;
  mediaProfile: MediaProfile | null;
  downloadInfo: DownloadResponse | null;
  downloadError: string | null;
  isLoadingDownload: boolean;
  isDownloading: boolean;
  events: readonly JobEventPayload[];
  connectionState: ConnectionState;
  isCancelling: boolean;
  isRetrying: boolean;
  onRetryDownloadFetch: () => void;
  onFreshDownload: () => Promise<void>;
  onBackToEdit: () => void;
  onCancelRender: () => Promise<void>;
  onRetryRender: () => Promise<void>;
}

const DRIFT_THRESHOLD_SEC = 0.033;

export function ExportComparePanel({
  job,
  edl,
  signedSourceUrl,
  mediaProfile,
  downloadInfo,
  downloadError,
  isLoadingDownload,
  isDownloading,
  events,
  connectionState,
  isCancelling,
  isRetrying,
  onRetryDownloadFetch,
  onFreshDownload,
  onBackToEdit,
  onCancelRender,
  onRetryRender,
}: ExportComparePanelProps) {
  const sourceRef = useRef<HTMLVideoElement>(null);
  const resultRef = useRef<HTMLVideoElement>(null);
  const overlayCanvasRef = useRef<HTMLCanvasElement>(null);
  const sourceWaitingRef = useRef(false);
  const resultWaitingRef = useRef(false);
  const wantPlayingRef = useRef(false);
  const lastUiTickRef = useRef(0);

  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(mediaProfile?.duration_sec ?? 0);
  const [muted, setMuted] = useState(false);
  const [volume, setVolume] = useState(0.85);

  const isRenderActive = job.status === "QUEUED_RENDER" || job.status === "RENDERING";
  const hasAudio = mediaProfile?.has_audio ?? true;

  const paintOverlayAndSync = useCallback(
    (masterTime: number) => {
      const source = sourceRef.current;
      const canvas = overlayCanvasRef.current;

      if (source && Number.isFinite(masterTime)) {
        if (Math.abs(source.currentTime - masterTime) > DRIFT_THRESHOLD_SEC) {
          source.currentTime = masterTime;
        }
      }

      if (canvas && edl) {
        const dpr = window.devicePixelRatio || 1;
        const cssW = canvas.clientWidth;
        const cssH = canvas.clientHeight;
        if (cssW > 0 && cssH > 0) {
          const tw = Math.round(cssW * dpr);
          const th = Math.round(cssH * dpr);
          if (canvas.width !== tw || canvas.height !== th) {
            canvas.width = tw;
            canvas.height = th;
          }
          const ctx = canvas.getContext("2d");
          if (ctx) {
            const vw = source?.videoWidth || mediaProfile?.display_width || 1920;
            const vh = source?.videoHeight || mediaProfile?.display_height || 1080;
            const activeSeg = findActiveSegment(edl.segments, masterTime);
            ctx.save();
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            drawSourceOverlay(ctx, cssW, cssH, vw, vh, {
              segment: activeSeg,
              timeSec: masterTime,
              targetAspect: edl.target_aspect,
              tracks: [],
              showTracks: false,
              activeRect: mediaProfile?.global_active_rect,
            });
            ctx.restore();
          }
        }
      }

      const now = performance.now();
      if (now - lastUiTickRef.current >= 66) {
        lastUiTickRef.current = now;
        setCurrentTime(masterTime);
      }
    },
    [edl, mediaProfile],
  );

  useVideoFrameLoop(resultRef, paintOverlayAndSync, Boolean(downloadInfo?.playback_url));

  useEffect(() => {
    const result = resultRef.current;
    if (!result) return;
    result.muted = !hasAudio || muted;
    result.volume = volume;
  }, [hasAudio, muted, volume]);

  if (isRenderActive && !downloadInfo) {
    return (
      <AnalysisProgressPanel
        job={job}
        events={events}
        connectionState={connectionState}
        isCancelling={isCancelling}
        isRetrying={isRetrying}
        onCancel={onCancelRender}
        onRetry={onRetryRender}
      />
    );
  }

  const pauseBoth = () => {
    wantPlayingRef.current = false;
    sourceRef.current?.pause();
    resultRef.current?.pause();
    setIsPlaying(false);
  };

  const playBoth = async () => {
    const source = sourceRef.current;
    const result = resultRef.current;
    if (!result) return;
    wantPlayingRef.current = true;
    if (source && Math.abs(source.currentTime - result.currentTime) > DRIFT_THRESHOLD_SEC) {
      source.currentTime = result.currentTime;
    }
    try {
      await Promise.all([result.play(), source ? source.play() : Promise.resolve()]);
      setIsPlaying(true);
    } catch {
      pauseBoth();
    }
  };

  const handleTogglePlay = () => {
    if (isPlaying) pauseBoth();
    else void playBoth();
  };

  const handleSeek = (t: number) => {
    const safeT = Math.min(duration || 1, Math.max(0, t));
    if (resultRef.current) resultRef.current.currentTime = safeT;
    if (sourceRef.current) sourceRef.current.currentTime = safeT;
    setCurrentTime(safeT);
    paintOverlayAndSync(safeT);
  };

  const handlePeerWaiting = (which: "source" | "result") => {
    if (which === "source") {
      sourceWaitingRef.current = true;
      resultRef.current?.pause();
    } else {
      resultWaitingRef.current = true;
      sourceRef.current?.pause();
    }
  };

  const handlePeerCanPlay = (which: "source" | "result") => {
    if (which === "source") sourceWaitingRef.current = false;
    else resultWaitingRef.current = false;
    if (wantPlayingRef.current && !sourceWaitingRef.current && !resultWaitingRef.current) {
      void playBoth();
    }
  };

  const downloadCodecSummary = downloadInfo?.codec_summary;
  const codecSummary =
    downloadCodecSummary && Object.keys(downloadCodecSummary).length > 0
      ? downloadCodecSummary
      : (job.last_good_render_run?.codec_summary ?? job.latest_render_run?.codec_summary ?? {});
  const outputBytes =
    downloadInfo?.bytes ??
    job.last_good_render_run?.output_bytes ??
    job.latest_render_run?.output_bytes ??
    null;
  const exportDetails = formatExportDetails(codecSummary, outputBytes);
  const renderVersion =
    job.last_good_render_run?.edl_version ?? Math.max(1, job.active_edl_version);
  const metadataLine = exportDetails
    ? `${exportDetails} · ${formatVersionLabel(renderVersion)}`
    : isLoadingDownload
      ? `Loading export details... · ${formatVersionLabel(renderVersion)}`
      : `${job.target_aspect} video · ${formatVersionLabel(renderVersion)}`;

  const friendlyDownloadError = downloadError ? formatFriendlyError(downloadError) : null;

  return (
    <div className="flex-1 min-h-0 flex flex-col bg-bg overflow-hidden">
      {isRenderActive && (
        <RenderProgressBar
          job={job}
          connectionState={connectionState}
          isCancelling={isCancelling}
          onCancel={onCancelRender}
        />
      )}

      {/* Export Summary Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border bg-surface px-4 py-2.5 shrink-0">
        <div className="min-w-0 space-y-0.5">
          <p className="text-sm font-medium text-fg truncate">
            {downloadInfo?.filename ?? `${job.title} (${job.target_aspect})`}
          </p>
          <p className="font-mono text-xs tabular-nums text-fg-muted">{metadataLine}</p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onBackToEdit}
            className="inline-flex h-8 min-h-7 items-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-3 text-xs font-medium text-fg hover:bg-white/10 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            Back to edit
          </button>
          <button
            type="button"
            disabled={isDownloading || isLoadingDownload || Boolean(downloadError)}
            onClick={() => void onFreshDownload()}
            className="inline-flex h-8 min-h-7 items-center gap-1.5 rounded-md bg-accent px-3.5 text-[13px] font-medium text-accent-fg hover:bg-accent-hover disabled:opacity-50 transition-colors focus-visible:outline-2 focus-visible:outline-accent"
          >
            <Download className="h-3.5 w-3.5" aria-hidden="true" />
            {isDownloading ? "Preparing..." : `Download ${job.target_aspect} MP4`}
          </button>
        </div>
      </div>

      {/* Error State (zero stock placeholders) */}
      {friendlyDownloadError ? (
        <div className="flex-1 flex items-center justify-center p-6">
          <div
            role="alert"
            className="max-w-md w-full rounded-lg border border-status-error/40 bg-status-error/10 p-5 space-y-3"
          >
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="h-5 w-5 text-status-error shrink-0" aria-hidden="true" />
              <div className="space-y-1">
                <h3 className="text-sm font-medium text-fg">Unable to load exported video</h3>
                <p className="text-xs text-fg-secondary">
                  {friendlyDownloadError.reassurance} {friendlyDownloadError.action}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onRetryDownloadFetch}
              className="inline-flex h-8 min-h-7 items-center gap-1.5 rounded-md border border-border-strong bg-surface-elevated px-3 text-xs font-medium text-fg hover:bg-white/10 focus-visible:outline-2 focus-visible:outline-accent"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Try again
            </button>
            <details className="rounded-md border border-border bg-bg/70 group">
              <summary className="flex cursor-pointer list-none items-center justify-between px-3 py-2 text-xs font-medium text-fg-muted hover:text-fg">
                <span>Details</span>
                <ChevronDown
                  className="h-3.5 w-3.5 transition-transform group-open:rotate-180"
                  aria-hidden="true"
                />
              </summary>
              <p className="border-t border-border px-3 py-2 font-mono text-xs text-fg-muted break-words">
                {friendlyDownloadError.details}
              </p>
            </details>
          </div>
        </div>
      ) : (
        <>
          {/* Dual Synced Video Stage */}
          <div className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-[1fr_minmax(240px,360px)] gap-3 p-3 overflow-hidden">
            {/* Full-Color 16:9 Source + Solved Camera Path Overlay */}
            <div className="flex flex-col min-h-0">
              <div className="pb-1.5 text-xs font-medium text-fg-secondary">
                16:9 Source with crop path
              </div>
              <div className="relative flex-1 min-h-0 rounded-lg border border-border bg-bg overflow-hidden flex items-center justify-center">
                {signedSourceUrl ? (
                  <>
                    <video
                      ref={sourceRef}
                      src={signedSourceUrl}
                      muted
                      playsInline
                      preload="auto"
                      onWaiting={() => handlePeerWaiting("source")}
                      onCanPlay={() => handlePeerCanPlay("source")}
                      className="h-full w-full object-contain"
                    />
                    <canvas
                      ref={overlayCanvasRef}
                      aria-label="Rendered crop path overlay"
                      className="pointer-events-none absolute inset-0 h-full w-full"
                    />
                  </>
                ) : (
                  <div className="h-full w-full bg-surface-elevated animate-pulse" />
                )}
              </div>
            </div>

            {/* Exported Vertical Video */}
            <div className="flex flex-col min-h-0">
              <div className="pb-1.5 text-xs font-medium text-fg-secondary">
                Exported {job.target_aspect} video
              </div>
              <div className="flex-1 min-h-0 rounded-lg border border-border bg-bg flex items-center justify-center p-2 overflow-hidden">
                {isLoadingDownload || !downloadInfo ? (
                  <output
                    aria-label="Loading exported video"
                    className="block h-full aspect-[9/16] rounded-sm bg-surface-elevated animate-pulse"
                  />
                ) : (
                  <video
                    ref={resultRef}
                    src={downloadInfo.playback_url}
                    playsInline
                    preload="auto"
                    onLoadedMetadata={(e) => {
                      const d = e.currentTarget.duration;
                      if (Number.isFinite(d) && d > 0) setDuration(d);
                    }}
                    onPlay={() => setIsPlaying(true)}
                    onPause={() => {
                      if (!sourceWaitingRef.current && !resultWaitingRef.current) {
                        setIsPlaying(false);
                      }
                    }}
                    onWaiting={() => handlePeerWaiting("result")}
                    onCanPlay={() => handlePeerCanPlay("result")}
                    onEnded={() => pauseBoth()}
                    className="max-h-full max-w-full aspect-[9/16] rounded-sm border border-border-strong object-contain bg-bg"
                  >
                    <track kind="captions" label="Captions" />
                  </video>
                )}
              </div>
            </div>
          </div>

          {/* Locked Bidirectional Master Transport */}
          <div className="flex items-center gap-3 border-t border-border bg-surface px-4 py-2 shrink-0">
            <button
              type="button"
              disabled={!downloadInfo}
              onClick={handleTogglePlay}
              aria-label={isPlaying ? "Pause comparison" : "Play comparison"}
              className="inline-flex h-8 w-8 min-h-7 items-center justify-center rounded-md bg-accent text-accent-fg hover:bg-accent-hover disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-accent"
            >
              {isPlaying ? (
                <Pause className="h-4 w-4" aria-hidden="true" />
              ) : (
                <Play className="h-4 w-4 translate-x-[0.5px]" aria-hidden="true" />
              )}
            </button>
            <span className="font-mono text-xs tabular-nums text-fg shrink-0">
              {formatTimecode(currentTime)}
            </span>
            <input
              type="range"
              min={0}
              max={duration > 0 ? duration : 1}
              step={0.01}
              value={Math.min(currentTime, duration > 0 ? duration : 1)}
              aria-label="Comparison timeline"
              onChange={(e) => handleSeek(Number.parseFloat(e.target.value))}
              style={
                {
                  "--range-pct": `${Math.max(0, Math.min(100, (Math.min(currentTime, duration > 0 ? duration : 1) / (duration > 0 ? duration : 1)) * 100))}%`,
                } as CSSProperties
              }
              className="flex-1"
            />
            <span className="font-mono text-xs tabular-nums text-fg-muted shrink-0">
              {formatTimecode(duration)}
            </span>

            <div className="flex items-center gap-1.5 border-l border-border pl-3">
              <button
                type="button"
                disabled={!hasAudio}
                onClick={() => setMuted((m) => !m)}
                aria-label={!hasAudio ? "No audio track" : muted ? "Unmute" : "Mute"}
                className="inline-flex h-7 w-7 min-h-7 items-center justify-center rounded-md text-fg-secondary hover:bg-surface-elevated hover:text-fg disabled:text-fg-subtle focus-visible:outline-2 focus-visible:outline-accent"
              >
                {!hasAudio || muted || volume === 0 ? (
                  <VolumeX className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <Volume2 className="h-4 w-4" aria-hidden="true" />
                )}
              </button>
              <input
                type="range"
                min={0}
                max={1}
                step={0.05}
                disabled={!hasAudio}
                value={!hasAudio || muted ? 0 : volume}
                aria-label="Comparison audio volume"
                onChange={(e) => {
                  const v = Number.parseFloat(e.target.value);
                  setVolume(v);
                  if (v > 0 && muted) setMuted(false);
                }}
                style={
                  {
                    "--range-pct": `${Math.max(0, Math.min(100, (!hasAudio || muted ? 0 : volume) * 100))}%`,
                  } as CSSProperties
                }
                className="w-20 disabled:opacity-40"
              />
            </div>
          </div>
        </>
      )}
    </div>
  );
}
