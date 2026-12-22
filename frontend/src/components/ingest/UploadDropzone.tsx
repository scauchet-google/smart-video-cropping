import { AlertCircle, FileVideo, UploadCloud } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import { ALLOWED_UPLOAD_MIME_TYPES, type AllowedUploadMimeType } from "@/api/schemas";
import { MAX_UPLOAD_BYTES } from "@/lib/uploader";
import { cn } from "@/lib/utils";

const EXTENSION_TO_MIME: Record<string, AllowedUploadMimeType> = {
  ".mp4": "video/mp4",
  ".m4v": "video/mp4",
  ".mov": "video/quicktime",
  ".webm": "video/webm",
  ".mkv": "video/x-matroska",
};

const ACCEPT_ATTR = [...ALLOWED_UPLOAD_MIME_TYPES, ...Object.keys(EXTENSION_TO_MIME)].join(",");

export function resolveUploadContentType(file: File): AllowedUploadMimeType | null {
  const normalizedMime = file.type.trim().toLowerCase();
  if ((ALLOWED_UPLOAD_MIME_TYPES as readonly string[]).includes(normalizedMime)) {
    return normalizedMime as AllowedUploadMimeType;
  }
  const lowerName = file.name.toLowerCase();
  for (const [ext, mime] of Object.entries(EXTENSION_TO_MIME)) {
    if (lowerName.endsWith(ext)) {
      return mime;
    }
  }
  return null;
}

export function validateVideoFile(file: File): string | null {
  if (file.size <= 0) {
    return "Selected file is empty (0 bytes). Choose a valid video file.";
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return "File exceeds the 10 GiB upload limit. Trim or compress the video before uploading.";
  }
  if (!resolveUploadContentType(file)) {
    return "Unsupported file format. Upload an MP4, MOV, WebM, or MKV video.";
  }
  return null;
}

export interface UploadDropzoneProps {
  disabled?: boolean;
  onFileSelect: (file: File) => void;
}

export function UploadDropzone({ disabled = false, onFileSelect }: UploadDropzoneProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [validationError, setValidationError] = useState<string | null>(null);

  const handleCandidate = useCallback(
    (file: File | undefined) => {
      if (!file || disabled) return;
      const err = validateVideoFile(file);
      if (err) {
        setValidationError(err);
        return;
      }
      setValidationError(null);
      onFileSelect(file);
    },
    [disabled, onFileSelect],
  );

  const handleDrag = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (disabled) return;
      if (e.type === "dragenter" || e.type === "dragover") {
        setIsDragging(true);
      } else if (e.type === "dragleave") {
        setIsDragging(false);
      }
    },
    [disabled],
  );

  const handleDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      setIsDragging(false);
      handleCandidate(e.dataTransfer.files?.[0]);
    },
    [handleCandidate],
  );

  return (
    <div className="space-y-2.5">
      <button
        type="button"
        disabled={disabled}
        onClick={() => inputRef.current?.click()}
        onDragEnter={handleDrag}
        onDragOver={handleDrag}
        onDragLeave={handleDrag}
        onDrop={handleDrop}
        aria-describedby={validationError ? "upload-dropzone-error" : "upload-dropzone-hint"}
        className={cn(
          "group flex w-full flex-col items-center justify-center rounded-[var(--radius-lg)] border border-dashed px-6 py-10 text-center transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-50",
          isDragging
            ? "border-accent bg-accent/10"
            : validationError
              ? "border-status-error bg-status-error/5"
              : "border-border-strong bg-surface hover:border-fg-muted hover:bg-surface-elevated/60",
        )}
      >
        <div
          className={cn(
            "mb-4 flex h-12 w-12 items-center justify-center rounded-[var(--radius-md)] border transition-colors duration-150",
            isDragging
              ? "border-accent bg-accent text-accent-fg"
              : "border-border-strong bg-surface-elevated text-fg-secondary group-hover:text-fg",
          )}
        >
          {isDragging ? (
            <FileVideo className="h-6 w-6" aria-hidden="true" />
          ) : (
            <UploadCloud className="h-6 w-6" aria-hidden="true" />
          )}
        </div>

        <p className="text-sm font-medium text-fg">
          {isDragging ? "Drop video file to inspect" : "Drop a 16:9 video or click to browse"}
        </p>
        <p id="upload-dropzone-hint" className="mt-1.5 text-xs text-fg-muted">
          MP4, MOV, WebM, or MKV · Up to{" "}
          <span className="font-mono tabular-nums text-fg-secondary">10 GiB</span> · Resumable
          direct-to-GCS transfer
        </p>
      </button>

      <input
        ref={inputRef}
        type="file"
        accept={ACCEPT_ATTR}
        disabled={disabled}
        tabIndex={-1}
        aria-hidden="true"
        className="sr-only"
        onChange={(e) => {
          handleCandidate(e.target.files?.[0]);
          e.currentTarget.value = "";
        }}
      />

      {validationError && (
        <div
          id="upload-dropzone-error"
          role="alert"
          className="flex items-start gap-2 rounded-[var(--radius-md)] border border-status-error/35 bg-status-error/10 px-3 py-2.5 text-xs text-status-error"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{validationError}</span>
        </div>
      )}
    </div>
  );
}
