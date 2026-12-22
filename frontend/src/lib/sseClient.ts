import { apiUrl, getJob } from "@/api/client";
import {
  type JobDetail,
  type JobEventPayload,
  JobEventPayloadSchema,
  type JobStatus,
} from "@/api/schemas";

export type ConnectionState = "connecting" | "open" | "reconnecting" | "polling" | "closed";

const TERMINAL_STATUSES: ReadonlySet<JobStatus> = new Set(["COMPLETED", "FAILED", "CANCELLED"]);

export interface SseSubscriptionOptions {
  jobId: string;
  initialLastEventId?: number;
  pollIntervalMs?: number;
  onEvent: (event: JobEventPayload) => void;
  onStateChange?: (state: ConnectionState) => void;
  onPolledJob?: (job: JobDetail) => void;
  onFatalError?: (status: number) => void;
}

export function subscribeJobEvents(opts: SseSubscriptionOptions): () => void {
  const { jobId, pollIntervalMs = 5000 } = opts;

  let disposed = false;
  let lastEventId = opts.initialLastEventId ?? 0;
  let backoffMs = 1000;
  let activeController: AbortController | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let pollTimer: ReturnType<typeof setInterval> | null = null;

  const setState = (state: ConnectionState) => {
    if (!disposed) {
      opts.onStateChange?.(state);
    }
  };

  const stopPolling = () => {
    if (pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const clearReconnect = () => {
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  };

  const runPollOnce = async () => {
    if (disposed) return;
    try {
      const job = await getJob(jobId);
      if (disposed) return;
      opts.onPolledJob?.(job);
      if (TERMINAL_STATUSES.has(job.status) || job.status === "AWAITING_AUDIT") {
        stopPolling();
      }
    } catch {
      // Transient poll error; next tick will retry.
    }
  };

  const startPollingFallback = () => {
    if (pollTimer !== null || disposed) return;
    setState("polling");
    void runPollOnce();
    pollTimer = setInterval(() => {
      void runPollOnce();
    }, pollIntervalMs);
  };

  const connect = async () => {
    if (disposed) return;
    setState(lastEventId > 0 ? "reconnecting" : "connecting");

    const controller = new AbortController();
    activeController = controller;

    try {
      const headers: Record<string, string> = { Accept: "text/event-stream" };
      if (lastEventId > 0) {
        headers["Last-Event-ID"] = String(lastEventId);
      }

      const res = await fetch(apiUrl(`/api/v1/jobs/${encodeURIComponent(jobId)}/events`), {
        method: "GET",
        credentials: "include",
        headers,
        signal: controller.signal,
      });

      if (disposed || activeController !== controller) return;

      if (res.status === 401 || res.status === 403 || res.status === 404) {
        stopPolling();
        setState("closed");
        opts.onFatalError?.(res.status);
        return;
      }

      if (!res.ok || !res.body) {
        throw new Error(`SSE stream failed with HTTP ${res.status}`);
      }

      stopPolling();
      backoffMs = 1000;
      setState("open");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!disposed && activeController === controller) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const frames = buffer.split(/\r?\n\r?\n/);
        buffer = frames.pop() ?? "";

        for (const frame of frames) {
          if (!frame.trim()) continue;
          const lines = frame.split(/\r?\n/);
          if (lines.every((line) => line.startsWith(":"))) continue;

          const eventHeader = lines
            .find((line) => line.startsWith("event:"))
            ?.slice(6)
            .trim();
          const dataLines = lines
            .filter((line) => line.startsWith("data:"))
            .map((line) => line.slice(5).trimStart());
          if (dataLines.length === 0) continue;

          let rawPayload: unknown;
          try {
            rawPayload = JSON.parse(dataLines.join("\n"));
          } catch {
            continue;
          }

          const candidate =
            typeof rawPayload === "object" &&
            rawPayload !== null &&
            !("event_type" in rawPayload) &&
            eventHeader
              ? { ...rawPayload, event_type: eventHeader }
              : rawPayload;

          const parsed = JobEventPayloadSchema.safeParse(candidate);
          if (!parsed.success) continue;

          if (parsed.data.seq > lastEventId) {
            lastEventId = parsed.data.seq;
            opts.onEvent(parsed.data);

            if (
              TERMINAL_STATUSES.has(parsed.data.status) &&
              (parsed.data.event_type === "job_status" || parsed.data.event_type === "job_error")
            ) {
              stopPolling();
              setState("closed");
              return;
            }
          }
        }
      }
    } catch (err) {
      if (disposed || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
    }

    if (disposed) return;

    startPollingFallback();
    const jitter = Math.floor(Math.random() * 400);
    const delay = backoffMs + jitter;
    backoffMs = Math.min(backoffMs * 2, 30000);
    clearReconnect();
    reconnectTimer = setTimeout(() => {
      if (!disposed) {
        void connect();
      }
    }, delay);
  };

  void connect();

  return () => {
    disposed = true;
    stopPolling();
    clearReconnect();
    activeController?.abort();
    activeController = null;
    opts.onStateChange?.("closed");
  };
}
