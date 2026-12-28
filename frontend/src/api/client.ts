import type { z } from "zod";
import {
  type CancelJobResponse,
  CancelJobResponseSchema,
  type ContentPreset,
  type CreateJobRequest,
  type CreateJobResponse,
  CreateJobResponseSchema,
  type DemoListResponse,
  DemoListResponseSchema,
  type DownloadResponse,
  DownloadResponseSchema,
  type EdlResponse,
  EdlResponseSchema,
  type EdlSolveRequest,
  type EdlSolveResponse,
  EdlSolveResponseSchema,
  type EdlUpdateRequest,
  type JobDetail,
  JobDetailSchema,
  type JobListResponse,
  JobListResponseSchema,
  type JobStatus,
  ReadyResponseSchema,
  type RenderTriggerRequest,
  type RenderTriggerResponse,
  RenderTriggerResponseSchema,
  type RetryJobResponse,
  RetryJobResponseSchema,
  type UploadCompleteResponse,
  UploadCompleteResponseSchema,
} from "./schemas";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;

  constructor(status: number, code: string, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

export function apiBaseUrl(): string {
  const configured = import.meta.env.VITE_API_BASE_URL;
  if (typeof configured === "string" && configured.trim().length > 0) {
    return configured.trim().replace(/\/+$/, "");
  }
  return "";
}

export function apiUrl(path: string): string {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `${apiBaseUrl()}${normalized}`;
}

interface RawRequestOptions<TSchema extends z.ZodTypeAny> {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  schema?: TSchema;
}

async function rawRequest<TSchema extends z.ZodTypeAny>(
  path: string,
  options: RawRequestOptions<TSchema> = {},
): Promise<{ data: z.infer<TSchema>; response: Response }> {
  const { method = "GET", body, headers = {}, signal, schema } = options;

  const response = await fetch(apiUrl(path), {
    method,
    credentials: "include",
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...headers,
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  });

  if (!response.ok) {
    let code = `HTTP_${response.status}`;
    let detail = response.statusText || "Request failed";
    try {
      const errBody = (await response.json()) as {
        error_code?: string;
        detail?: string | Array<{ msg?: string }>;
      };
      if (typeof errBody.error_code === "string" && errBody.error_code.length > 0) {
        code = errBody.error_code;
      }
      if (typeof errBody.detail === "string" && errBody.detail.length > 0) {
        detail = errBody.detail;
      } else if (Array.isArray(errBody.detail) && errBody.detail.length > 0) {
        detail = errBody.detail
          .map((item) => item.msg)
          .filter((msg): msg is string => typeof msg === "string" && msg.length > 0)
          .join("; ");
      }
    } catch {
      // Non-JSON proxy or gateway error
    }
    throw new ApiError(response.status, code, detail);
  }

  if (response.status === 204) {
    return { data: undefined as z.infer<TSchema>, response };
  }

  const json: unknown = await response.json();
  const data = schema ? schema.parse(json) : (json as z.infer<TSchema>);
  return { data, response };
}

export interface HealthCheckResult {
  status: "ready" | "degraded" | "offline";
  db?: string;
}

export async function checkHealth(signal?: AbortSignal): Promise<HealthCheckResult> {
  try {
    const response = await fetch(apiUrl("/readyz"), {
      method: "GET",
      credentials: "include",
      signal,
    });
    const json: unknown = await response.json().catch(() => null);
    const parsed = ReadyResponseSchema.safeParse(json);
    if (response.ok && parsed.success && parsed.data.status === "ready") {
      return { status: "ready", db: parsed.data.db };
    }
    return { status: "degraded", db: parsed.success ? parsed.data.db : "error" };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    return { status: "offline" };
  }
}

export async function listDemos(signal?: AbortSignal): Promise<DemoListResponse> {
  const { data } = await rawRequest("/api/v1/demos", {
    schema: DemoListResponseSchema,
    signal,
  });
  return data;
}

export interface ListJobsParams {
  cursor?: string | null;
  limit?: number;
  status?: JobStatus | null;
  contentPreset?: ContentPreset | null;
  q?: string | null;
}

export async function listJobs(
  params: ListJobsParams = {},
  signal?: AbortSignal,
): Promise<JobListResponse> {
  const qs = new URLSearchParams();
  if (params.cursor) qs.set("cursor", params.cursor);
  if (params.limit !== undefined) qs.set("limit", String(params.limit));
  if (params.status) qs.set("status", params.status);
  if (params.contentPreset) qs.set("content_preset", params.contentPreset);
  if (params.q && params.q.trim().length > 0) qs.set("q", params.q.trim());

  const query = qs.toString();
  const path = query ? `/api/v1/jobs?${query}` : "/api/v1/jobs";
  const { data } = await rawRequest(path, {
    schema: JobListResponseSchema,
    signal,
  });
  return data;
}

export async function getJob(jobId: string, signal?: AbortSignal): Promise<JobDetail> {
  const { data } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}`, {
    schema: JobDetailSchema,
    signal,
  });
  return data;
}

export async function createJob(
  payload: CreateJobRequest,
  signal?: AbortSignal,
): Promise<CreateJobResponse> {
  const { data } = await rawRequest("/api/v1/jobs", {
    method: "POST",
    body: payload,
    schema: CreateJobResponseSchema,
    signal,
  });
  return data;
}

export async function completeUpload(
  jobId: string,
  signal?: AbortSignal,
): Promise<UploadCompleteResponse> {
  const { data } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}/upload-complete`, {
    method: "POST",
    body: {},
    schema: UploadCompleteResponseSchema,
    signal,
  });
  return data;
}

export interface EdlWithEtag {
  data: EdlResponse;
  etag: string;
}

export async function getEdl(
  jobId: string,
  options: { version?: number; signal?: AbortSignal } = {},
): Promise<EdlWithEtag> {
  const qs = options.version !== undefined ? `?version=${options.version}` : "";
  const { data, response } = await rawRequest(
    `/api/v1/jobs/${encodeURIComponent(jobId)}/edl${qs}`,
    {
      schema: EdlResponseSchema,
      signal: options.signal,
    },
  );
  const etag = response.headers.get("ETag") || `"v${data.edl.edl_version}"`;
  return { data, etag };
}

export async function updateEdl(
  jobId: string,
  payload: EdlUpdateRequest,
  ifMatch: string,
  signal?: AbortSignal,
): Promise<EdlWithEtag> {
  const { data, response } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}/edl`, {
    method: "PUT",
    body: payload,
    headers: { "If-Match": ifMatch },
    schema: EdlResponseSchema,
    signal,
  });
  const etag = response.headers.get("ETag") || `"v${data.edl.edl_version}"`;
  return { data, etag };
}

export async function solveEdlShot(
  jobId: string,
  payload: EdlSolveRequest,
  signal?: AbortSignal,
): Promise<EdlSolveResponse> {
  const { data } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}/edl/solve`, {
    method: "POST",
    body: payload,
    schema: EdlSolveResponseSchema,
    signal,
  });
  return data;
}

export async function triggerRender(
  jobId: string,
  payload: RenderTriggerRequest,
  options: { idempotencyKey?: string; signal?: AbortSignal } = {},
): Promise<RenderTriggerResponse> {
  const key = options.idempotencyKey || crypto.randomUUID();
  const { data } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}/render`, {
    method: "POST",
    body: payload,
    headers: { "Idempotency-Key": key },
    schema: RenderTriggerResponseSchema,
    signal: options.signal,
  });
  return data;
}

export async function getDownload(
  jobId: string,
  options: { renderRunId?: string; signal?: AbortSignal } = {},
): Promise<DownloadResponse> {
  const qs = options.renderRunId ? `?render_run_id=${encodeURIComponent(options.renderRunId)}` : "";
  const { data } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}/download${qs}`, {
    schema: DownloadResponseSchema,
    signal: options.signal,
  });
  return data;
}

export async function retryJob(jobId: string, signal?: AbortSignal): Promise<RetryJobResponse> {
  const { data } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}/retry`, {
    method: "POST",
    schema: RetryJobResponseSchema,
    signal,
  });
  return data;
}

export async function cancelJob(jobId: string, signal?: AbortSignal): Promise<CancelJobResponse> {
  const { data } = await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
    schema: CancelJobResponseSchema,
    signal,
  });
  return data;
}

export async function deleteJob(jobId: string, signal?: AbortSignal): Promise<void> {
  await rawRequest(`/api/v1/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
    signal,
  });
}
