import { AlertCircle, AlertTriangle, Film, Loader2, Replace, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { ALLOWED_UPLOAD_MIME_TYPES } from "@/api/schemas";
import { validateVideoFile } from "@/components/ingest/UploadDropzone";
import { formatTimecode } from "@/lib/videoSync";

const REPLACE_ACCEPT = [...ALLOWED_UPLOAD_MIME_TYPES, ".mp4", ".m4v", ".mov", ".webm", ".mkv"].join(
  ",",
);

export interface VideoPreflightResult {
  status: "loading" | "ready" | "error";
  width: number | null;
  height: number | null;
  durationSec: number | null;
  aspectRatio: number | null;
  isVertical: boolean;
  isLowRes: boolean;
  thumbnailDataUrl: string | null;
  errorMessage: string | null;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const kib = bytes / 1024;
  if (kib < 1024) return `${kib.toFixed(1)} KiB`;
  const mib = kib / 1024;
  if (mib < 1024) return `${mib.toFixed(1)} MiB`;
  return `${(mib / 1024).toFixed(2)} GiB`;
}

function formatAspectLabel(width: number, height: number): string {
  const ratio = width / height;
  if (Math.abs(ratio - 16 / 9) < 0.04) return "16:9";
  if (Math.abs(ratio - 9 / 16) < 0.04) return "9:16";
  if (Math.abs(ratio - 4 / 3) < 0.04) return "4:3";
  if (Math.abs(ratio - 1) < 0.04) return "1:1";
  if (Math.abs(ratio - 21 / 9) < 0.08) return "21:9";
  return `${ratio.toFixed(2)}:1`;
}

export interface VideoPreflightCardProps {
  file: File;
  disabled?: boolean;
  verticalConfirmed: boolean;
  onVerticalConfirmChange: (confirmed: boolean) => void;
  onPreflightChange: (result: VideoPreflightResult) => void;
  onReplaceFile?: (file: File) => void;
  onRemove: () => void;
}

export function VideoPreflightCard({
  file,
  disabled = false,
  verticalConfirmed,
  onVerticalConfirmChange,
  onPreflightChange,
  onReplaceFile,
  onRemove,
}: VideoPreflightCardProps) {
  const checkboxId = useId();
  const replaceInputRef = useRef<HTMLInputElement>(null);
  const [replaceError, setReplaceError] = useState<string | null>(null);
  const [result, setResult] = useState<VideoPreflightResult>({
    status: "loading",
    width: null,
    height: null,
    durationSec: null,
    aspectRatio: null,
    isVertical: false,
    isLowRes: false,
    thumbnailDataUrl: null,
    errorMessage: null,
  });

  useEffect(() => {
    let active = true;
    setReplaceError(null);
    const loadingState: VideoPreflightResult = {
      status: "loading",
      width: null,
      height: null,
      durationSec: null,
      aspectRatio: null,
      isVertical: false,
      isLowRes: false,
      thumbnailDataUrl: null,
      errorMessage: null,
    };
    setResult(loadingState);
    onPreflightChange(loadingState);

    if (typeof URL.createObjectURL !== "function") {
      const fallback: VideoPreflightResult = {
        ...loadingState,
        status: "ready",
      };
      setResult(fallback);
      onPreflightChange(fallback);
      return;
    }

    const objectUrl = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.preload = "metadata";
    video.muted = true;
    video.playsInline = true;

    const cleanup = () => {
      video.onloadedmetadata = null;
      video.onseeked = null;
      video.onerror = null;
      video.removeAttribute("src");
      video.load();
      URL.revokeObjectURL(objectUrl);
    };

    const finishReady = (
      width: number,
      height: number,
      durationSec: number,
      thumbnailDataUrl: string | null,
    ) => {
      if (!active) return;
      const aspectRatio = height > 0 ? width / height : null;
      const next: VideoPreflightResult = {
        status: "ready",
        width,
        height,
        durationSec,
        aspectRatio,
        isVertical: aspectRatio !== null && aspectRatio < 1.0,
        isLowRes: height > 0 && height < 720,
        thumbnailDataUrl,
        errorMessage: null,
      };
      setResult(next);
      onPreflightChange(next);
    };

    video.onloadedmetadata = () => {
      if (!active) return;
      const width = video.videoWidth;
      const height = video.videoHeight;
      const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;

      if (width <= 0 || height <= 0 || duration <= 0) {
        const errResult: VideoPreflightResult = {
          ...loadingState,
          status: "error",
          errorMessage:
            "Video header has invalid dimensions or zero duration. Choose an uncorrupted source file.",
        };
        setResult(errResult);
        onPreflightChange(errResult);
        cleanup();
        return;
      }

      // Immediately report ready with metadata; attempt a thumbnail frame capture opportunistically.
      finishReady(width, height, duration, null);

      try {
        video.onseeked = () => {
          if (!active) return;
          try {
            const canvas = document.createElement("canvas");
            const thumbW = 320;
            const thumbH = Math.max(1, Math.round((height / width) * thumbW));
            canvas.width = thumbW;
            canvas.height = thumbH;
            const ctx = canvas.getContext("2d");
            if (ctx) {
              ctx.drawImage(video, 0, 0, thumbW, thumbH);
              const dataUrl = canvas.toDataURL("image/jpeg", 0.78);
              finishReady(width, height, duration, dataUrl);
            }
          } catch {
            // Thumbnail capture is best-effort
          } finally {
            cleanup();
          }
        };
        video.currentTime = Math.min(duration * 0.1, 1.5);
      } catch {
        cleanup();
      }
    };

    video.onerror = () => {
      if (!active) return;
      const errResult: VideoPreflightResult = {
        ...loadingState,
        status: "error",
        errorMessage:
          "Browser could not decode this video file. It may be corrupted or use an unsupported codec.",
      };
      setResult(errResult);
      onPreflightChange(errResult);
      cleanup();
    };

    video.src = objectUrl;

    return () => {
      active = false;
      cleanup();
    };
  }, [file, onPreflightChange]);

  return (
    <div className="rounded-[var(--radius-lg)] border border-border-strong bg-bg p-4">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
        <div className="relative flex aspect-video w-full shrink-0 items-center justify-center overflow-hidden rounded-[var(--radius-md)] border border-border bg-surface sm:w-52 lg:w-60">
          {result.thumbnailDataUrl ? (
            <img
              src={result.thumbnailDataUrl}
              alt={`Preview frame of ${file.name}`}
              className="block h-full w-full object-contain"
            />
          ) : result.status === "loading" ? (
            <Loader2 className="h-5 w-5 animate-spin text-fg-muted" aria-hidden="true" />
          ) : (
            <Film className="h-6 w-6 text-fg-muted" aria-hidden="true" />
          )}
        </div>

        <div className="min-w-0 flex-1 space-y-1.5">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <p className="truncate text-sm font-medium text-fg" title={file.name}>
                {file.name}
              </p>
              <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-xs tabular-nums text-fg-muted">
                <span>{formatBytes(file.size)}</span>
                {result.status === "loading" && <span>Reading video info…</span>}
                {result.status === "ready" && result.width !== null && result.height !== null && (
                  <>
                    <span className="text-fg-secondary">
                      {result.width}×{result.height}
                    </span>
                    <span>{formatAspectLabel(result.width, result.height)}</span>
                    {result.durationSec !== null && (
                      <span>{formatTimecode(result.durationSec)}</span>
                    )}
                  </>
                )}
              </div>
            </div>

            <div className="flex shrink-0 items-center gap-1.5">
              {onReplaceFile && (
                <>
                  <button
                    type="button"
                    disabled={disabled}
                    onClick={() => replaceInputRef.current?.click()}
                    className="inline-flex min-h-7 items-center gap-1.5 rounded-[var(--radius-sm)] border border-border-strong bg-surface-elevated px-2.5 py-1 text-xs font-medium text-fg-secondary transition-colors duration-100 hover:text-fg disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                  >
                    <Replace className="h-3.5 w-3.5" aria-hidden="true" />
                    Replace
                  </button>
                  <input
                    ref={replaceInputRef}
                    type="file"
                    accept={REPLACE_ACCEPT}
                    disabled={disabled}
                    tabIndex={-1}
                    aria-hidden="true"
                    className="sr-only"
                    onChange={(e) => {
                      const nextFile = e.target.files?.[0];
                      e.currentTarget.value = "";
                      if (!nextFile) return;
                      const err = validateVideoFile(nextFile);
                      if (err) {
                        setReplaceError(err);
                        return;
                      }
                      setReplaceError(null);
                      onReplaceFile(nextFile);
                    }}
                  />
                </>
              )}
              <button
                type="button"
                disabled={disabled}
                onClick={onRemove}
                aria-label="Remove selected file"
                className="inline-flex h-7 w-7 items-center justify-center rounded-[var(--radius-sm)] border border-border-strong bg-surface-elevated text-fg-muted transition-colors duration-100 hover:text-fg disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>
      </div>

      {replaceError && (
        <div
          role="alert"
          className="mt-2.5 flex items-start gap-2 rounded-[var(--radius-md)] border border-status-error/35 bg-status-error/10 px-3 py-2 text-xs text-status-error"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{replaceError}</span>
        </div>
      )}

      {result.status === "error" && result.errorMessage && (
        <div
          role="alert"
          className="mt-2.5 flex items-start gap-2 rounded-[var(--radius-md)] border border-status-error/35 bg-status-error/10 px-3 py-2 text-xs text-status-error"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{result.errorMessage}</span>
        </div>
      )}

      {result.status === "ready" && result.isVertical && (
        <div
          role="alert"
          className="mt-2.5 space-y-1.5 rounded-[var(--radius-md)] border border-status-warning/35 bg-status-warning/10 px-3 py-2 text-xs text-status-warning"
        >
          <div className="flex items-start gap-2">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <span>
              This video is already vertical ({result.width}×{result.height}). Shots will use Full
              width instead of cropping the sides.
            </span>
          </div>
          <label htmlFor={checkboxId} className="flex cursor-pointer items-center gap-2 text-fg">
            <input
              id={checkboxId}
              type="checkbox"
              disabled={disabled}
              checked={verticalConfirmed}
              onChange={(e) => onVerticalConfirmChange(e.target.checked)}
              className="h-4 w-4 rounded border-border-strong"
            />
            <span>Continue with vertical video anyway</span>
          </label>
        </div>
      )}

      {result.status === "ready" && result.isLowRes && (
        <div className="mt-2.5 flex items-start gap-2 rounded-[var(--radius-md)] border border-status-warning/30 bg-status-warning/8 px-3 py-2 text-xs text-status-warning">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>
            Source height is below 720p ({result.height}px). Output will cap at 720×1280 to avoid
            excessive upscaling blur.
          </span>
        </div>
      )}
    </div>
  );
}
