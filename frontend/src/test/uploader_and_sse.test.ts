import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { JobEventPayload } from "@/api/schemas";
import { type ConnectionState, subscribeJobEvents } from "@/lib/sseClient";
import { CHUNK_ALIGN_BYTES, type UploadProgress, uploadFileResumable } from "@/lib/uploader";

const NOW_ISO = "2026-12-22T20:20:00Z";

function makeStreamResponse(chunks: string[], status = 200): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status,
    headers: { "Content-Type": "text/event-stream" },
  });
}

describe("Resumable GCS uploader (lib/uploader.ts)", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("rejects 0-byte files, oversized files, and non-256KiB-aligned chunks before network calls", async () => {
    const emptyFile = new File([], "empty.mp4", { type: "video/mp4" });
    await expect(
      uploadFileResumable({
        file: emptyFile,
        signedUploadUrl: "http://127.0.0.1/api/v1/local-storage/upload/tok",
        uploadHeaders: { "x-goog-resumable": "start" },
      }),
    ).rejects.toThrow(/empty/i);

    const smallFile = new File([new Uint8Array(1024)], "clip.mp4", { type: "video/mp4" });
    await expect(
      uploadFileResumable({
        file: smallFile,
        signedUploadUrl: "http://127.0.0.1/api/v1/local-storage/upload/tok",
        uploadHeaders: { "x-goog-resumable": "start" },
        maxUploadBytes: 512,
      }),
    ).rejects.toThrow(/exceeds/i);

    await expect(
      uploadFileResumable({
        file: smallFile,
        signedUploadUrl: "http://127.0.0.1/api/v1/local-storage/upload/tok",
        uploadHeaders: { "x-goog-resumable": "start" },
        chunkSizeBytes: 1000,
      }),
    ).rejects.toThrow(/256 KiB/i);

    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("forwards server upload_headers verbatim, streams 256KiB-aligned chunks, and reports progress", async () => {
    const totalBytes = CHUNK_ALIGN_BYTES + 12_345;
    const file = new File([new Uint8Array(totalBytes)], "demo.mp4", { type: "video/mp4" });
    const signedHeaders = {
      "x-goog-resumable": "start",
      "x-goog-content-length-range": `1,${totalBytes}`,
      "Content-Type": "video/mp4",
    };

    // 1. POST init -> 200 + Location
    fetchMock.mockResolvedValueOnce(
      new Response(null, {
        status: 200,
        headers: { Location: "/api/v1/local-storage/upload/session-abc" },
      }),
    );
    // 2. Chunk 1 PUT -> 308 + Range
    fetchMock.mockResolvedValueOnce(
      new Response(null, {
        status: 308,
        headers: { Range: `bytes=0-${CHUNK_ALIGN_BYTES - 1}` },
      }),
    );
    // 3. Chunk 2 PUT -> 200 complete
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 200 }));

    const progressUpdates: UploadProgress[] = [];
    await uploadFileResumable({
      file,
      signedUploadUrl: "http://127.0.0.1/api/v1/local-storage/upload/tok",
      uploadHeaders: signedHeaders,
      chunkSizeBytes: CHUNK_ALIGN_BYTES,
      onProgress: (p) => progressUpdates.push(p),
    });

    expect(fetchMock).toHaveBeenCalledTimes(3);
    const initCall = fetchMock.mock.calls[0];
    expect(initCall[1]?.method).toBe("POST");
    expect(initCall[1]?.headers).toEqual(signedHeaders);

    const put1Headers = fetchMock.mock.calls[1][1]?.headers as Record<string, string>;
    expect(put1Headers["Content-Range"]).toBe(`bytes 0-${CHUNK_ALIGN_BYTES - 1}/${totalBytes}`);

    const put2Headers = fetchMock.mock.calls[2][1]?.headers as Record<string, string>;
    expect(put2Headers["Content-Range"]).toBe(
      `bytes ${CHUNK_ALIGN_BYTES}-${totalBytes - 1}/${totalBytes}`,
    );

    expect(progressUpdates).toHaveLength(2);
    expect(progressUpdates[0].bytesUploaded).toBe(CHUNK_ALIGN_BYTES);
    expect(progressUpdates[1].bytesUploaded).toBe(totalBytes);
    expect(progressUpdates[1].percent).toBe(100);
  });

  it("recovers from transient 503 via bytes */total offset probe and fails fast on 403", async () => {
    vi.useFakeTimers();
    const totalBytes = CHUNK_ALIGN_BYTES + 100;
    const file = new File([new Uint8Array(totalBytes)], "retry.mp4", { type: "video/mp4" });

    fetchMock
      .mockResolvedValueOnce(
        new Response(null, {
          status: 200,
          headers: { Location: "http://127.0.0.1/api/v1/local-storage/upload/s1" },
        }),
      )
      // First chunk returns 503
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      // Offset probe says chunk 1 actually committed
      .mockResolvedValueOnce(
        new Response(null, {
          status: 308,
          headers: { Range: `bytes=0-${CHUNK_ALIGN_BYTES - 1}` },
        }),
      )
      // Second chunk succeeds
      .mockResolvedValueOnce(new Response(null, { status: 200 }));

    const uploadPromise = uploadFileResumable({
      file,
      signedUploadUrl: "http://127.0.0.1/api/v1/local-storage/upload/tok",
      uploadHeaders: { "x-goog-resumable": "start", "Content-Type": "video/mp4" },
      chunkSizeBytes: CHUNK_ALIGN_BYTES,
    });

    await vi.advanceTimersByTimeAsync(1500);
    await uploadPromise;

    const probeHeaders = fetchMock.mock.calls[2][1]?.headers as Record<string, string>;
    expect(probeHeaders["Content-Range"]).toBe(`bytes */${totalBytes}`);

    // Permanent 403 error does NOT retry
    fetchMock.mockReset();
    fetchMock
      .mockResolvedValueOnce(
        new Response(null, {
          status: 200,
          headers: { Location: "http://127.0.0.1/api/v1/local-storage/upload/s2" },
        }),
      )
      .mockResolvedValueOnce(new Response(null, { status: 403 }));

    await expect(
      uploadFileResumable({
        file: new File([new Uint8Array(100)], "bad.mp4", { type: "video/mp4" }),
        signedUploadUrl: "http://127.0.0.1/api/v1/local-storage/upload/tok",
        uploadHeaders: { "x-goog-resumable": "start", "Content-Type": "video/mp4" },
        chunkSizeBytes: CHUNK_ALIGN_BYTES,
      }),
    ).rejects.toThrow(/Permanent upload error \(HTTP 403\)/);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("propagates AbortError immediately when cancelled", async () => {
    const controller = new AbortController();
    controller.abort();
    fetchMock.mockRejectedValueOnce(new DOMException("Aborted", "AbortError"));

    await expect(
      uploadFileResumable({
        file: new File([new Uint8Array(100)], "abort.mp4", { type: "video/mp4" }),
        signedUploadUrl: "http://127.0.0.1/api/v1/local-storage/upload/tok",
        uploadHeaders: { "x-goog-resumable": "start" },
        signal: controller.signal,
      }),
    ).rejects.toMatchObject({ name: "AbortError" });
  });
});

describe("Fetch SSE Client (lib/sseClient.ts)", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("parses chunked SSE frames, ignores keepalive, deduplicates seq, and closes on terminal status", async () => {
    const ev1 = JSON.stringify({
      seq: 1,
      job_id: "job-sse",
      status: "ANALYZING",
      stage: "STAGE0_PROBE",
      progress_pct: 10,
      message: "Probing",
      created_at: NOW_ISO,
    });
    const ev2 = JSON.stringify({
      seq: 2,
      job_id: "job-sse",
      event_type: "job_status",
      status: "COMPLETED",
      stage: "STAGE_4_RENDER",
      progress_pct: 100,
      message: "Done",
      created_at: NOW_ISO,
    });

    // Notice ev1 intentionally omits event_type to verify fallback to `event:` header,
    // and repeats seq 1 to verify deduplication.
    fetchMock.mockResolvedValueOnce(
      makeStreamResponse([
        `: keepalive\n\n`,
        `id: 1\nevent: stage_progress\ndata: ${ev1.slice(0, 25)}`,
        `${ev1.slice(25)}\n\nid: 1\nevent: stage_progress\ndata: ${ev1}\n\n`,
        `id: 2\nevent: job_status\ndata: ${ev2}\n\n`,
      ]),
    );

    const received: JobEventPayload[] = [];
    const states: ConnectionState[] = [];

    const unsubscribe = subscribeJobEvents({
      jobId: "job-sse",
      onEvent: (ev) => received.push(ev),
      onStateChange: (st) => states.push(st),
    });

    await vi.waitFor(() => {
      expect(received).toHaveLength(2);
      expect(states[states.length - 1]).toBe("closed");
    });

    expect(received[0].event_type).toBe("stage_progress");
    expect(received[0].seq).toBe(1);
    expect(received[1].status).toBe("COMPLETED");
    unsubscribe();
  });

  it("reconnects with Last-Event-ID and starts getJob polling fallback after stream drop", async () => {
    vi.useFakeTimers();

    const ev1 = JSON.stringify({
      seq: 5,
      job_id: "job-drop",
      event_type: "stage_progress",
      status: "ANALYZING",
      stage: "STAGE2_DIRECTOR",
      progress_pct: 45,
      message: "Directing",
      created_at: NOW_ISO,
    });
    const ev2 = JSON.stringify({
      seq: 6,
      job_id: "job-drop",
      event_type: "job_status",
      status: "COMPLETED",
      stage: "STAGE_4_RENDER",
      progress_pct: 100,
      message: "Finished",
      created_at: NOW_ISO,
    });

    // 1. Initial SSE emits seq 5 then closes cleanly (simulating LB idle disconnect)
    fetchMock.mockResolvedValueOnce(
      makeStreamResponse([`id: 5\nevent: stage_progress\ndata: ${ev1}\n\n`]),
    );
    // 2. Fallback getJob poll
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          job_id: "job-drop",
          title: "Clip",
          status: "ANALYZING",
          content_preset: "AUTO_DIRECTOR",
          smoothing_preset: "CINEMATIC",
          wide_fallback: "FIT_WIDTH_BLUR_PAD",
          target_aspect: "9:16",
          billing_tier: "INTERACTIVE",
          progress_pct: 50,
          active_edl_version: 0,
          created_at: NOW_ISO,
          updated_at: NOW_ISO,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    // 3. Reconnect SSE carrying Last-Event-ID: 5 -> emits terminal seq 6
    fetchMock.mockResolvedValueOnce(
      makeStreamResponse([`id: 6\nevent: job_status\ndata: ${ev2}\n\n`]),
    );

    const received: JobEventPayload[] = [];
    const polledStatuses: string[] = [];

    const unsubscribe = subscribeJobEvents({
      jobId: "job-drop",
      pollIntervalMs: 5000,
      onEvent: (ev) => received.push(ev),
      onPolledJob: (job) => polledStatuses.push(job.status),
    });

    await vi.advanceTimersByTimeAsync(1600);

    expect(received.map((e) => e.seq)).toEqual([5, 6]);
    expect(polledStatuses).toEqual(["ANALYZING"]);

    const reconnectHeaders = fetchMock.mock.calls[2][1]?.headers as Record<string, string>;
    expect(reconnectHeaders["Last-Event-ID"]).toBe("5");
    unsubscribe();
  });

  it("invokes onFatalError and stops retrying on 401/404", async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 404 }));
    const onFatal = vi.fn();

    const unsubscribe = subscribeJobEvents({
      jobId: "missing-job",
      onEvent: vi.fn(),
      onFatalError: onFatal,
    });

    await vi.waitFor(() => {
      expect(onFatal).toHaveBeenCalledWith(404);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    unsubscribe();
  });
});
