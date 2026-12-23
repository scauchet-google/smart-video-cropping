export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024 * 1024; // 10 GiB (10,737,418,240 bytes)
export const CHUNK_ALIGN_BYTES = 256 * 1024; // 256 KiB GCS alignment
export const DEFAULT_CHUNK_SIZE_BYTES = 8 * 1024 * 1024; // 8 MiB

export interface UploadProgress {
  bytesUploaded: number;
  totalBytes: number;
  percent: number;
  bytesPerSec: number;
  etaSeconds: number | null;
}

export interface UploadOptions {
  file: File;
  signedUploadUrl: string;
  /** Exact server-signed V4 headers (x-goog-resumable, x-goog-content-length-range, Content-Type). */
  uploadHeaders: Record<string, string>;
  chunkSizeBytes?: number;
  maxUploadBytes?: number;
  maxRetriesPerChunk?: number;
  signal?: AbortSignal;
  onProgress?: (progress: UploadProgress) => void;
}

function parseCommittedEndByte(rangeHeader: string | null): number | null {
  if (!rangeHeader) return null;
  const match = /bytes=0-(\d+)/.exec(rangeHeader);
  return match ? Number.parseInt(match[1], 10) + 1 : null;
}

async function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) {
    throw new DOMException("Upload cancelled", "AbortError");
  }
  await new Promise<void>((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new DOMException("Upload cancelled", "AbortError"));
      },
      { once: true },
    );
  });
}

async function queryResumableOffset(
  sessionUrl: string,
  totalBytes: number,
  signal?: AbortSignal,
): Promise<number> {
  const probe = await fetch(sessionUrl, {
    method: "PUT",
    headers: { "Content-Range": `bytes */${totalBytes}` },
    signal,
  });
  if (probe.status === 200 || probe.status === 201) {
    return totalBytes;
  }
  if (probe.status === 308) {
    return parseCommittedEndByte(probe.headers.get("Range")) ?? 0;
  }
  throw new Error(`Unable to query upload resume offset (HTTP ${probe.status}).`);
}

function resolveSessionUrl(locationHeader: string, baseUrl: string): string {
  try {
    return new URL(locationHeader, baseUrl).toString();
  } catch {
    return locationHeader;
  }
}

export async function uploadFileResumable(opts: UploadOptions): Promise<void> {
  const {
    file,
    signedUploadUrl,
    uploadHeaders,
    chunkSizeBytes = DEFAULT_CHUNK_SIZE_BYTES,
    maxUploadBytes = MAX_UPLOAD_BYTES,
    maxRetriesPerChunk = 4,
    signal,
    onProgress,
  } = opts;

  if (file.size <= 0) {
    throw new Error("Selected file is empty (0 bytes).");
  }
  if (file.size > maxUploadBytes) {
    throw new Error("Selected file exceeds the 10 GiB upload limit.");
  }
  if (chunkSizeBytes <= 0 || chunkSizeBytes % CHUNK_ALIGN_BYTES !== 0) {
    throw new Error("Chunk size must be a positive multiple of 256 KiB.");
  }

  // 1. Initiate resumable session forwarding server-signed headers verbatim.
  const sessionRes = await fetch(signedUploadUrl, {
    method: "POST",
    headers: { ...uploadHeaders },
    signal,
  });
  if (!sessionRes.ok) {
    throw new Error(`Failed to initialize upload session (HTTP ${sessionRes.status}).`);
  }

  const rawLocation = sessionRes.headers.get("Location");
  if (!rawLocation) {
    throw new Error(
      "Upload session response is missing the Location header. Verify storage CORS exposes 'Location'.",
    );
  }
  const sessionUrl = resolveSessionUrl(rawLocation, signedUploadUrl);

  const contentType =
    uploadHeaders["Content-Type"] ?? uploadHeaders["content-type"] ?? (file.type || "video/mp4");

  // 2. Stream aligned chunks sequentially with offset-verified retries.
  const totalBytes = file.size;
  const startedAt = performance.now();
  let offset = 0;

  while (offset < totalBytes) {
    const end = Math.min(offset + chunkSizeBytes, totalBytes);
    const chunk = file.slice(offset, end);
    let attempt = 0;

    while (true) {
      try {
        const putRes = await fetch(sessionUrl, {
          method: "PUT",
          headers: {
            "Content-Type": contentType,
            "Content-Range": `bytes ${offset}-${end - 1}/${totalBytes}`,
          },
          body: chunk,
          signal,
        });

        if (putRes.status === 200 || putRes.status === 201) {
          offset = totalBytes;
          break;
        }
        if (putRes.status === 308) {
          const committed = parseCommittedEndByte(putRes.headers.get("Range"));
          offset = committed !== null ? committed : end;
          break;
        }
        if (
          putRes.status >= 400 &&
          putRes.status < 500 &&
          putRes.status !== 408 &&
          putRes.status !== 429
        ) {
          throw new Error(`Permanent upload error (HTTP ${putRes.status}).`);
        }
        throw new Error(`Transient chunk upload failure (HTTP ${putRes.status}).`);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          throw err;
        }
        if (err instanceof Error && err.message.startsWith("Permanent upload error")) {
          throw err;
        }
        attempt += 1;
        if (attempt > maxRetriesPerChunk) {
          throw err;
        }
        await sleep(Math.min(1000 * 2 ** (attempt - 1), 16000), signal);
        offset = await queryResumableOffset(sessionUrl, totalBytes, signal);
        break;
      }
    }

    const elapsedSec = Math.max((performance.now() - startedAt) / 1000, 0.001);
    const bytesPerSec = offset / elapsedSec;
    const remaining = totalBytes - offset;
    onProgress?.({
      bytesUploaded: offset,
      totalBytes,
      percent: Math.min(100, Math.round((offset / totalBytes) * 100)),
      bytesPerSec,
      etaSeconds: bytesPerSec > 0 ? Math.ceil(remaining / bytesPerSec) : null,
    });
  }
}
