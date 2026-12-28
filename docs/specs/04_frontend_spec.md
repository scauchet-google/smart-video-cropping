# Smart-Cropping Engine V3 — Frontend Engineering Specification

**Status:** Verified V3 Specification (Cross-Spec, Biome 2.4.4, & `Lunear` Design System Audited)
**Source of Truth:** [02_global_tdd.md](./02_global_tdd.md)
**Companion Specs:** [01_user_stories.md](./01_user_stories.md), [02_global_tdd.md](./02_global_tdd.md), [03_backend_spec.md](./03_backend_spec.md)
**Strategy:** Selective Salvage — retain the Vite 7 + React 19 + strict TypeScript 5.9 + Tailwind CSS v4 shell; delete dead boilerplate and duplicated linters; rebuild the transport, upload, state, and video-editor layers from scratch.

---

## 1. Objective & User Story Traceability

This specification defines the production React single-page application (**Reframe Studio**) for reframing arbitrary 16:9 videos into vertical `9:16` outputs (with `4:5` and `1:1` schema support). Every control binds to a real backend capability on `/api/v1`, every media transfer flows directly between the browser and private GCS via IAM `signBlob` V4 signed URLs, and every video overlay aligns within `1 frame` (`<= 33 ms`) and `<= 2 px` of the final rendered output.

| Story | Primary Frontend Surface | Key Frontend Capabilities | Canonical API / Transport |
|---|---|---|---|
| `US-01` | Guided Ingest (`/new`) | Drag-and-drop & picker validation, client `<video>` pre-flight probe, vertical-input warning, 8 MiB chunked V4 GCS upload with progress/ETA/retry/cancel, zero `window.alert` | `POST /api/v1/jobs`, GCS V4 Resumable PUT, `POST /api/v1/jobs/{id}/upload-complete`, `POST /api/v1/jobs/{id}/cancel` |
| `US-02` | Guided Ingest (`/new`) | Wired `ContentPreset`, collapsed Advanced `SmoothingPreset`, visible Sample Clips shelf with posters; `TargetAspect` locked to `9:16`; `wide_fallback` (`STATIC_CENTER` fallback) and `BillingTier` (`ARCHIVE` processing priority) **Not implemented (hidden in UI; API/DB fields retained for future implementation)** | `GET /api/v1/demos`, `POST /api/v1/jobs` (`UPLOAD` or `DEMO` with `demo_id`) |
| `US-03` | Unified Reframe Studio (`/job/:jobId`) | 4-stage milestone progress, real shot counts, elapsed timer, Cancel Job, `FAILED` banner + Retry from Failed Stage, reconnectable SSE + polling fallback | `GET /api/v1/jobs/{id}`, `GET /api/v1/jobs/{id}/events` (`Last-Event-ID`), `POST /cancel`, `POST /retry` |
| `US-04` | Unified Reframe Studio (`/job/:jobId`) | Side-by-side 16:9 `object-contain` source + live 9:16 preview driven by one `<video>` + `requestVideoFrameCallback`, unmutable audio, Social Safe Zones, keyboard shortcuts | `GET /api/v1/jobs/{id}/edl` (`signed_source_url`, `preview_path`) |
| `US-05` | Unified Reframe Studio (`/job/:jobId`) | Scrubbable SoM thumbnail timeline (`som/{shot_id}.jpg`), `MM:SS.d` timecodes, `FramingMode` pills, target labels, **Needs Review** triage filter + `reviewed` toggle | `GET /api/v1/jobs/{id}/edl` (`signed_thumbnails`, `needs_review`, `review_reasons`) |
| `US-06` | Unified Reframe Studio (`/job/:jobId`) | Inspector for all 6 `FramingMode`s, draggable `MANUAL_CROP` + Start/End pan keyframes, Split (`S`) & Merge shots, Undo/Redo, `sessionStorage` draft, `If-Match` conflict handling | `PUT /api/v1/jobs/{id}/edl` (`If-Match: {edl_version}`) |
| `US-07` | Inline Export & Compare (`/job/:jobId`) | Locked master transport syncing 16:9 source + rendered 9:16 MP4 (drift `<= 33 ms`, buffering lock), fresh V4 signed Download action, codec/size metadata, zero stock placeholders | `POST /api/v1/jobs/{id}/render` (`Idempotency-Key`), `GET /api/v1/jobs/{id}/download` |
| `US-08` | Inline Export & Compare (`/job/:jobId`) | One-click **Back to Edit** reopening `COMPLETED` job over the Air Gap; **Re-Render** triggers `render-workflow` only; retains `last_good_render_run` if re-render fails | `GET /api/v1/jobs/{id}/edl`, `PUT /edl`, `POST /render` |
| `US-09` | Unified Reframe Studio (`/job/:jobId`) | Virtualized shot strip for 400+ shots (1h+ archives), `O(log N)` binary-search frame/shot lookup, Map-Reduce `task_count` progress display | `GET /api/v1/jobs/{id}/events`, `GET /api/v1/jobs/{id}/edl` |
| `US-10` | Ingest & Studio (`/new`, `/job/:jobId`) | Displays `media_profile.warnings` (`LOW_RESOLUTION_SOURCE`, `narrow_source`), disables audio toggle when `has_audio === false`, respects `active_rect` and display aspect ratio | `MediaProfile` inside `GET /api/v1/jobs/{id}/edl` |
| `US-11` | Projects Dashboard (`/`) | Paginated, filterable job list (`JobStatus`, `ContentPreset`, search), empty state, Duplicate Settings, Delete Job, fresh 15-min signed URL auto-refresh on multi-day reopen | `GET /api/v1/jobs`, `DELETE /api/v1/jobs/{id}`, `GET /api/v1/jobs/{id}/edl` |
| `US-12`–`US-14` | App Shell & API Client | IAP/OIDC `401` handling, zero client `gs://` URLs, `PUT /edl` strict payload (no `video_url`), real `/readyz` health badge, inline `413`/`429` quota banners | `GET /readyz`, all `/api/v1/*` |

---

## 2. Tech Stack & Build Configuration

### 2.1 Core Stack & V2 Cleanup
- **Runtime:** React `19.2`, TypeScript `5.9` (`strict: true`), Vite `7.3`, Tailwind CSS `4.2` (`@tailwindcss/vite`), React Router `7.13`, Zustand `5.0`, Zod `3.24`, Lucide React `0.575`, `clsx` + `tailwind-merge`.
- **Quality & Testing:** Milestone 3 ships Biome `2.4` (single formatter + linter), Vitest `3.1`, `@testing-library/react`, `@testing-library/user-event`, `@testing-library/jest-dom`, and `jsdom` (27 unit and component tests via `npm run test`). Milestone 4 adds Playwright and `@axe-core/playwright` (`npm run test:e2e`) for browser E2E and WCAG CI gates.
- **Explicit Deletions from V2:** Delete `frontend/eslint.config.js`, `frontend/components.json`, `frontend/src/App.css`, `frontend/src/assets/react.svg`, `frontend/public/vite.svg`. Remove all 9 unused runtime packages (`@radix-ui/react-*`, `framer-motion`, `class-variance-authority`, `tailwindcss-animate`) and redundant dev packages (`eslint`, `@eslint/js`, `eslint-plugin-react-hooks`, `eslint-plugin-react-refresh`, `typescript-eslint`, `globals`, `postcss`, `autoprefixer`). Regenerate `package-lock.json` cleanly via `npm install` (reverting V2's 10,482-line tab-formatting churn).

### 2.2 `frontend/package.json` (Milestone 3 Shipped)

```json
{
  "name": "smart-cropping-frontend",
  "private": true,
  "version": "3.0.0",
  "type": "module",
  "scripts": {
    "dev": "vite",
    "build": "tsc -b && vite build",
    "typecheck": "tsc -b --noEmit",
    "lint": "biome check .",
    "lint:fix": "biome check --write .",
    "format": "biome format --write .",
    "test": "vitest run",
    "test:watch": "vitest",
    "preview": "vite preview"
  },
  "dependencies": {
    "@tailwindcss/vite": "^4.2.0",
    "clsx": "^2.1.1",
    "lucide-react": "^0.575.0",
    "react": "^19.2.0",
    "react-dom": "^19.2.0",
    "react-router-dom": "^7.13.0",
    "tailwind-merge": "^3.5.0",
    "zod": "^3.24.2",
    "zustand": "^5.0.11"
  },
  "devDependencies": {
    "@biomejs/biome": "^2.4.4",
    "@testing-library/jest-dom": "^6.6.3",
    "@testing-library/react": "^16.3.0",
    "@testing-library/user-event": "^14.6.1",
    "@types/node": "^24.10.13",
    "@types/react": "^19.2.7",
    "@types/react-dom": "^19.2.3",
    "@vitejs/plugin-react": "^5.1.1",
    "jsdom": "^26.0.0",
    "tailwindcss": "^4.2.0",
    "typescript": "~5.9.3",
    "vite": "^7.3.1",
    "vitest": "^3.1.1"
  }
}
```

*Milestone 4 addition:* Add `@playwright/test`, `@axe-core/playwright`, and `"test:e2e": "playwright test"` when wiring browser E2E CI.

### 2.3 `frontend/biome.json` (Biome 2.x Compliant)

Fixes V2's fatal Biome v1 `files.include` crash, enables `rules.recommended: true`, and excludes lockfiles and build outputs:

```json
{
  "$schema": "https://biomejs.dev/schemas/2.4.4/schema.json",
  "vcs": {
    "enabled": true,
    "clientKind": "git",
    "useIgnoreFile": true
  },
  "files": {
    "includes": [
      "src/**/*.ts",
      "src/**/*.tsx",
      "src/**/*.css",
      "e2e/**/*.ts",
      "vite.config.ts",
      "vitest.config.ts",
      "playwright.config.ts",
      "!**/dist",
      "!**/node_modules",
      "!package-lock.json"
    ]
  },
  "formatter": {
    "enabled": true,
    "indentStyle": "space",
    "indentWidth": 2,
    "lineWidth": 100
  },
  "css": {
    "parser": {
      "tailwindDirectives": true
    }
  },
  "linter": {
    "enabled": true,
    "rules": {
      "recommended": true,
      "suspicious": {
        "noExplicitAny": "error"
      },
      "correctness": {
        "useExhaustiveDependencies": "error"
      }
    }
  },
  "javascript": {
    "formatter": {
      "quoteStyle": "double",
      "semicolons": "always"
    }
  }
}
```

### 2.4 `frontend/vite.config.ts` & Environment Contract

Zero hardcoded `localhost:8000` URLs exist anywhere in `src/`. Local development proxies `/api`, `/healthz`, and `/readyz` through Vite; production deployments read `VITE_API_BASE_URL` (defaulting to same-origin `""` behind Cloud Load Balancer / IAP).

```ts
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const proxyTarget = env.VITE_DEV_API_PROXY || "http://127.0.0.1:8000";
  const extraAllowedHosts = (env.VITE_ALLOWED_HOSTS || "")
    .split(",")
    .map((h) => h.trim())
    .filter(Boolean);

  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "./src"),
      },
    },
    server: {
      port: 5173,
      allowedHosts: ["localhost", "127.0.0.1", ...extraAllowedHosts],
      proxy: {
        "/api": {
          target: proxyTarget,
          changeOrigin: true,
        },
        "/healthz": {
          target: proxyTarget,
          changeOrigin: true,
        },
        "/readyz": {
          target: proxyTarget,
          changeOrigin: true,
        },
      },
    },
    test: {
      environment: "jsdom",
      setupFiles: "./src/test/setup.ts",
      globals: true,
    },
  };
});
```

**Environment Variables:**
```dotenv
# Leave empty for same-origin deployment behind Cloud CDN / IAP or Vite dev proxy.
VITE_API_BASE_URL=
# Local Vite dev proxy target (dev server only, never bundled into client JS).
VITE_DEV_API_PROXY=http://127.0.0.1:8000
# Optional comma-separated extra hostnames for remote dev proxies.
VITE_ALLOWED_HOSTS=
```

---

## 3. Executable Commands

Run all commands from `frontend/`:

```bash
# Install dependencies cleanly
npm ci

# Local development server (http://localhost:5173, proxies /api & /readyz)
npm run dev

# Static type checking (both app & node tsconfigs, zero emit)
npm run typecheck

# Lint & formatting verification (Biome 2.x)
npm run lint
npm run lint:fix

# Production build (typecheck + Vite bundle to dist/)
npm run build
npm run preview

# Unit & component test suite (Milestone 3: 27 Vitest tests)
npm run test
npm run test:watch

# End-to-end & accessibility regression suite (Deferred to Milestone 4: Playwright + axe-core)
# npx playwright install chromium
# npm run test:e2e
```

---

## 4. Project Directory Structure

```text
frontend/
├── index.html                           # Title ("SmartCrop Studio"), Inter + Geist Mono fonts, dark class
├── biome.json                           # Biome 2.x single linter/formatter
├── package.json                         # Pruned dependencies + test/lint scripts
├── tsconfig.json                        # Project references
├── tsconfig.app.json                    # Strict TS 5.9 app config
├── tsconfig.node.json                   # Strict TS 5.9 build/test config
├── vite.config.ts                       # Dev proxy + Tailwind v4 + @ alias
├── vitest.config.ts                     # jsdom environment + setupFiles
├── playwright.config.ts                 # E2E + axe-core config
├── e2e/
│   ├── fixtures/                        # Mocked API/SSE route handlers + synthetic MP4 fixture
│   ├── ingest-upload.spec.ts            # US-01, US-02 upload validation, progress, demo clip
│   ├── studio-audit.spec.ts             # US-03..US-06 SSE, triage, modes, split/merge, keyboard
│   ├── compare-airgap.spec.ts           # US-07, US-08 synced compare, download, Back to Edit
│   └── accessibility.spec.ts            # WCAG 2.1 AA axe-core + keyboard-only flow
└── src/
    ├── main.tsx                         # Named createRoot, StrictMode, BrowserRouter
    ├── index.css                        # Lunear Tailwind v4 @theme tokens, tabular-nums, .custom-scrollbar
    ├── App.tsx                          # ErrorBoundary, routes (/, /new, /job/:jobId, legacy redirects, *)
    ├── types/
    │   └── contracts.ts                 # Re-exported inferred Zod types matching 02_global_tdd.md
    ├── api/
    │   ├── config.ts                    # apiUrl(path) resolver using VITE_API_BASE_URL
    │   ├── schemas.ts                   # Zod schemas for every REST & SSE payload
    │   └── client.ts                    # Typed fetch wrapper, ApiError, AbortSignal, If-Match, Idempotency-Key
    ├── lib/
    │   ├── utils.ts                     # cn(), formatTimecode(), formatBytes(), formatEta()
    │   ├── mediaProbe.ts                # Client <video> metadata + thumbnail pre-flight probe
    │   ├── uploader.ts                  # Resumable GCS V4 chunked uploader (progress, retry, abort, 0-byte guard)
    │   ├── sseClient.ts                 # Fetch-based SSE parser with Last-Event-ID + backoff + polling fallback
    │   ├── videoSync.ts                 # object-contain mapper, O(log N) lookup, requestVideoFrameCallback loop
    │   ├── previewRenderer.ts           # Canvas 2D renderer for all 6 FramingModes + Safe-Zone overlays
    │   └── draftStorage.ts              # sessionStorage EDL draft backup keyed by jobId:edlVersion
    ├── store/
    │   ├── useJobStore.ts               # Active job telemetry, SSE connectionState, monotonic events
    │   └── useStudioStore.ts            # EDL working copy, Undo/Redo stack, dirty flag, active segment, triage filter
    ├── components/
    │   ├── ErrorBoundary.tsx            # Top-level crash boundary with reload & report details
    │   ├── layout/
    │   │   ├── AppLayout.tsx            # Responsive shell with desktop sidebar + mobile header/drawer
    │   │   ├── Sidebar.tsx              # Fixed active indicator + live /readyz health indicator
    │   │   └── HealthBadge.tsx          # Polls GET /readyz (never hardcoded Online)
    │   ├── ingest/
    │   │   ├── UploadDropzone.tsx       # Validated drag-and-drop + picker + keyboard focus
    │   │   ├── MediaPreflightCard.tsx   # Local probe readout + vertical-input warning banner
    │   │   ├── UploadProgressCard.tsx   # Determinate bar (%, MB, rate, ETA) + Cancel Upload
    │   │   ├── PresetConfigPanel.tsx    # ContentPreset, SmoothingPreset, WideFallback, TargetAspect, BillingTier
    │   │   └── SampleClipsDrawer.tsx    # Collapsible drawer backed by GET /api/v1/demos
    │   ├── studio/
    │   │   ├── PipelineProgressView.tsx # Honest 4-stage stepper, shot counts, Cancel, FAILED + Retry banner
    │   │   ├── SourceCropCanvas.tsx     # 16:9 video + interactive canvas overlay (tracks, crop, MANUAL_CROP drag)
    │   │   ├── LivePreviewCanvas.tsx    # 9:16 real-time preview canvas + Social Safe-Zone overlay
    │   │   ├── TransportBar.tsx         # Unified play/pause, J/K/L, frame step, speed, unmute/volume, loop-shot
    │   │   ├── ShotTimeline.tsx         # Scrubbable SoM thumbnail strip, virtualized for 400+ shots, Split/Merge
    │   │   ├── TriageBar.tsx            # "Needs Review" filter, reason pills, Reviewed progress counter
    │   │   ├── ShotInspector.tsx        # All 6 FramingModes, blur slider, manual keyframes, smoothing override
    │   │   └── ConflictDialog.tsx       # HTTP 409 If-Match conflict resolution modal
    │   └── compare/
    │       ├── CompareExportView.tsx    # Side-by-side 16:9 + rendered 9:16 with locked master transport
    │       └── ExportSummaryBar.tsx     # Working Download button (fresh V4 URL), codec/bytes, Back to Edit
    └── pages/
        ├── DashboardPage.tsx            # / — Projects dashboard, filters, pagination, empty state
        ├── NewJobPage.tsx               # /new — Guided ingest & upload flow
        ├── JobStudioPage.tsx            # /job/:jobId — Unified Progress + Studio + Compare/Export
        └── NotFoundPage.tsx             # * — 404 fallback with Dashboard link
```

---

## 5. Code Style & Concrete Reference Snippets

### 5.1 Coding Rules
- **Pure Renders Only:** Never call `new Date()`, `Math.random()`, or mutate state during render. Server timestamps come from `job_events.created_at`; progress indicators derive exclusively from real `progress_pct` or `completed_shots / total_shots`.
- **Zero Untyped Network Boundaries:** Every HTTP JSON response and SSE `data:` frame passes through a Zod schema before entering React or Zustand state.
- **No `any`:** Biome enforces `noExplicitAny: "error"`. Type DOM events explicitly (`React.SyntheticEvent<HTMLVideoElement>`).
- **No Per-Frame React State:** High-frequency playback updates (`24–60 FPS`) run inside `requestVideoFrameCallback` / `requestAnimationFrame` drawing directly to `<canvas>` refs; React state updates only on discrete transitions (active segment change, play/pause, user override, throttled 10 Hz timecode readout).
- **Cancellable Effects:** Every `useEffect` async fetch passes an `AbortController.signal` and cleans up on unmount or `jobId` change.

### 5.2 Zod-Validated API Schemas & Client (`src/api/schemas.ts`, `src/api/client.ts`)

Matches `02_global_tdd.md` Sections 5.1, 5.5, and 5.6 identically:

```ts
// src/api/schemas.ts
import { z } from "zod";

export const JobStatusSchema = z.enum([
  "PENDING_UPLOAD",
  "QUEUED_ANALYSIS",
  "ANALYZING",
  "AWAITING_AUDIT",
  "QUEUED_RENDER",
  "RENDERING",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
]);
export type JobStatus = z.infer<typeof JobStatusSchema>;

export const FramingModeSchema = z.enum([
  "TRACK_SUBJECT",
  "SPEAKER_CUT",
  "SPLIT_SCREEN_2UP",
  "FIT_WIDTH_BLUR_PAD",
  "STATIC_CENTER",
  "MANUAL_CROP",
]);
export type FramingMode = z.infer<typeof FramingModeSchema>;

export const ContentPresetSchema = z.enum([
  "AUTO_DIRECTOR",
  "SPEAKER_INTERVIEW",
  "SPORTS_ACTION",
  "SCREEN_DEMO",
]);
export type ContentPreset = z.infer<typeof ContentPresetSchema>;

export const SmoothingPresetSchema = z.enum(["LOCKED", "CINEMATIC", "RESPONSIVE"]);
export type SmoothingPreset = z.infer<typeof SmoothingPresetSchema>;

export const WideFallbackSchema = z.enum(["FIT_WIDTH_BLUR_PAD", "STATIC_CENTER"]);
export type WideFallback = z.infer<typeof WideFallbackSchema>;

export const TargetAspectSchema = z.enum(["9:16", "4:5", "1:1"]);
export type TargetAspect = z.infer<typeof TargetAspectSchema>;

export const BillingTierSchema = z.enum(["INTERACTIVE", "ARCHIVE"]);
export type BillingTier = z.infer<typeof BillingTierSchema>;

export const NormalizedBoxSchema = z.object({
  x_min: z.number().min(0).max(1),
  y_min: z.number().min(0).max(1),
  x_max: z.number().min(0).max(1),
  y_max: z.number().min(0).max(1),
});
export type NormalizedBox = z.infer<typeof NormalizedBoxSchema>;

export const MediaProfileSchema = z.object({
  schema_version: z.string(),
  source_codec: z.string(),
  coded_width: z.number().int().positive(),
  coded_height: z.number().int().positive(),
  rotation_deg: z.number().int(),
  sar: z.string(),
  display_width: z.number().int().positive(),
  display_height: z.number().int().positive(),
  source_fps_avg: z.string(),
  is_vfr: z.boolean(),
  target_fps_num: z.number().int().positive(),
  target_fps_den: z.number().int().positive(),
  video_start_time_sec: z.number(),
  duration_sec: z.number().nonnegative(),
  total_frames: z.number().int().nonnegative(),
  pix_fmt: z.string(),
  color_primaries: z.string(),
  color_transfer: z.string(),
  color_space: z.string(),
  is_hdr: z.boolean(),
  has_audio: z.boolean(),
  audio_codec: z.string().nullable().optional(),
  audio_sample_rate: z.number().int().nullable().optional(),
  audio_channels: z.number().int().nullable().optional(),
  narrow_source: z.boolean(),
  global_active_rect: NormalizedBoxSchema,
  warnings: z.array(z.string()),
});
export type MediaProfile = z.infer<typeof MediaProfileSchema>;

export const ManualCropKeyframeSchema = z.object({
  frame_idx: z.number().int().nonnegative(),
  time_sec: z.number().nonnegative(),
  cx: z.number().min(0).max(1),
  cy: z.number().min(0).max(1),
  zoom: z.number().min(1.0).max(1.25),
});
export type ManualCropKeyframe = z.infer<typeof ManualCropKeyframeSchema>;

export const PreviewPathPointSchema = z.object({
  frame_idx: z.number().int().nonnegative(),
  time_sec: z.number().nonnegative(),
  cx: z.number().min(0).max(1),
  cy: z.number().min(0).max(1),
  w_norm: z.number().min(0).max(1),
  h_norm: z.number().min(0).max(1),
  top_roi: NormalizedBoxSchema.nullable().optional(),
  bottom_roi: NormalizedBoxSchema.nullable().optional(),
});
export type PreviewPathPoint = z.infer<typeof PreviewPathPointSchema>;

export const EdlSegmentSchema = z.object({
  segment_id: z.string(),
  shot_id: z.string(),
  start_frame: z.number().int().nonnegative(),
  end_frame: z.number().int().nonnegative(),
  start_time: z.number().nonnegative(),
  end_time: z.number().nonnegative(),
  framing_mode: FramingModeSchema,
  smoothing_preset: SmoothingPresetSchema,
  primary_track_id: z.number().int().nullable(),
  secondary_track_id: z.number().int().nullable(),
  grounded_roi: NormalizedBoxSchema.nullable(),
  manual_keyframes: z.array(ManualCropKeyframeSchema),
  blur_intensity: z.number().min(0).max(1),
  protected_text_boxes: z.array(NormalizedBoxSchema),
  confidence: z.number().min(0).max(1),
  needs_review: z.boolean(),
  review_reasons: z.array(z.string()),
  reviewed: z.boolean(),
  rationale: z.string(),
  preview_path: z.array(PreviewPathPointSchema),
});
export type EdlSegment = z.infer<typeof EdlSegmentSchema>;

export const TrackFrameSchema = z.object({
  frame_idx: z.number().int().nonnegative(),
  time_sec: z.number().nonnegative(),
  bbox: NormalizedBoxSchema,
  head_bbox: NormalizedBoxSchema.nullable().optional(),
  speaking_score: z.number().min(0).max(1).optional(),
});

export const TrackSummarySchema = z.object({
  track_id: z.number().int(),
  shot_id: z.string(),
  kind: z.enum(["FACE", "PERSON", "OBJECT", "GROUNDED_ROI"]),
  label: z.string(),
  confidence: z.number().min(0).max(1),
  diarized_speaker_tag: z.string().nullable().optional(),
  mean_speaking_score: z.number().min(0).max(1).optional(),
  frames: z.array(TrackFrameSchema),
});
export type TrackSummary = z.infer<typeof TrackSummarySchema>;

export const FramingPlanSchema = z.object({
  schema_version: z.string(),
  job_id: z.string().uuid(),
  edl_version: z.number().int().positive(),
  target_aspect: TargetAspectSchema,
  content_preset: ContentPresetSchema,
  smoothing_preset: SmoothingPresetSchema,
  wide_fallback: WideFallbackSchema,
  source_model: z.string(),
  segments: z.array(EdlSegmentSchema),
});
export type FramingPlan = z.infer<typeof FramingPlanSchema>;

export const EdlPayloadSchema = z.object({
  edl: FramingPlanSchema,
  track_summaries: z.array(TrackSummarySchema),
  media_profile: MediaProfileSchema,
  signed_source_url: z.string().url(),
  signed_thumbnails: z.record(z.string(), z.string().url()),
  expires_at: z.string().datetime(),
});
export type EdlPayload = z.infer<typeof EdlPayloadSchema>;

export const JobEventSchema = z.object({
  seq: z.number().int().positive(),
  job_id: z.string().uuid(),
  event_type: z.enum(["job_status", "stage_progress", "job_error"]),
  status: JobStatusSchema,
  stage: z.string(),
  progress_pct: z.number().int().min(0).max(100),
  message: z.string(),
  payload: z.record(z.string(), z.unknown()).default({}),
  created_at: z.string().datetime(),
});
export type JobEvent = z.infer<typeof JobEventSchema>;

export const RenderRunSummarySchema = z.object({
  id: z.string().uuid(),
  edl_version: z.number().int().positive(),
  target_aspect: TargetAspectSchema,
  smoothing_preset: SmoothingPresetSchema,
  status: z.enum(["QUEUED_RENDER", "RENDERING", "COMPLETED", "FAILED", "CANCELLED"]),
  task_count: z.number().int().positive(),
  output_bytes: z.number().int().nonnegative().nullable().optional(),
  codec_summary: z.record(z.string(), z.unknown()).default({}),
  duration_ms: z.number().int().nonnegative().nullable().optional(),
  error_code: z.string().nullable().optional(),
  error_message: z.string().nullable().optional(),
  created_at: z.string().datetime(),
  completed_at: z.string().datetime().nullable().optional(),
});
export type RenderRunSummary = z.infer<typeof RenderRunSummarySchema>;

export const JobErrorSchema = z.object({
  code: z.string(),
  message: z.string(),
  stage: z.string().nullable().optional(),
});
export type JobError = z.infer<typeof JobErrorSchema>;

export const JobSummarySchema = z.object({
  job_id: z.string().uuid(),
  title: z.string(),
  status: JobStatusSchema,
  content_preset: ContentPresetSchema,
  smoothing_preset: SmoothingPresetSchema,
  wide_fallback: WideFallbackSchema,
  target_aspect: TargetAspectSchema,
  billing_tier: BillingTierSchema,
  duration_sec: z.number().nonnegative().nullable().optional(),
  active_edl_version: z.number().int().nonnegative(),
  progress_pct: z.number().int().min(0).max(100),
  thumbnail_url: z.string().url().nullable().optional(),
  created_at: z.string().datetime(),
  updated_at: z.string().datetime(),
});
export type JobSummary = z.infer<typeof JobSummarySchema>;

export const JobListResponseSchema = z.object({
  items: z.array(JobSummarySchema),
  next_cursor: z.string().nullable(),
});
export type JobListResponse = z.infer<typeof JobListResponseSchema>;

export const JobDetailSchema = z.object({
  job_id: z.string().uuid(),
  title: z.string(),
  status: JobStatusSchema,
  content_preset: ContentPresetSchema,
  smoothing_preset: SmoothingPresetSchema,
  wide_fallback: WideFallbackSchema,
  target_aspect: TargetAspectSchema,
  billing_tier: BillingTierSchema,
  progress_pct: z.number().int().min(0).max(100),
  checkpoint_stage: z.string().nullable(),
  active_edl_version: z.number().int().nonnegative(),
  latest_render_run: RenderRunSummarySchema.nullable(),
  last_good_render_run: RenderRunSummarySchema.nullable(),
  cost_metrics: z.record(z.string(), z.unknown()).default({}),
  error: JobErrorSchema.nullable(),
  created_at: z.string().datetime(),
  updated_at: z.string().datetime(),
});
export type JobDetail = z.infer<typeof JobDetailSchema>;

export const CreateJobResponseSchema = z.object({
  job_id: z.string().uuid(),
  status: JobStatusSchema,
  upload_url: z.string().url().optional(),
  upload_headers: z.record(z.string(), z.string()).optional(),
  expires_at: z.string().datetime().optional(),
});
export type CreateJobResponse = z.infer<typeof CreateJobResponseSchema>;

export const DownloadInfoSchema = z.object({
  playback_url: z.string().url(),
  download_url: z.string().url(),
  filename: z.string(),
  bytes: z.number().int().nonnegative(),
  codec_summary: z.record(z.string(), z.unknown()),
  expires_at: z.string().datetime(),
});
export type DownloadInfo = z.infer<typeof DownloadInfoSchema>;

export const DemoClipSchema = z.object({
  demo_id: z.string(),
  title: z.string(),
  archetype: z.string(),
  duration_sec: z.number().nonnegative(),
  est_seconds: z.number().nonnegative(),
  thumbnail_url: z.string().url().nullable().optional(),
});
export type DemoClip = z.infer<typeof DemoClipSchema>;
```

```ts
// src/api/client.ts
import type { z } from "zod";
import { apiUrl } from "./config";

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

interface RequestOptions<TSchema extends z.ZodTypeAny> {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  schema?: TSchema;
}

export async function apiRequest<TSchema extends z.ZodTypeAny>(
  path: string,
  options: RequestOptions<TSchema> = {},
): Promise<z.infer<TSchema>> {
  const { method = "GET", body, headers = {}, signal, schema } = options;

  const res = await fetch(apiUrl(path), {
    method,
    credentials: "include", // Supports IAP session cookies and same-origin auth
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...headers,
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    signal,
  });

  if (!res.ok) {
    let code = `HTTP_${res.status}`;
    let detail = res.statusText || "Request failed";
    try {
      const errBody = (await res.json()) as { error_code?: string; detail?: string };
      if (errBody.error_code) code = errBody.error_code;
      if (errBody.detail) detail = errBody.detail;
    } catch {
      // Non-JSON proxy or gateway error
    }
    throw new ApiError(res.status, code, detail);
  }

  if (res.status === 204) {
    return undefined as z.infer<TSchema>;
  }

  const json: unknown = await res.json();
  if (!schema) return json as z.infer<TSchema>;
  return schema.parse(json);
}
```

### 5.3 Resumable GCS V4 Chunked Uploader (`src/lib/uploader.ts`)

Handles 0-byte guard, CORS `Location` check, 8 MiB aligned chunks (multiple of 256 KiB), `308 Resume Incomplete` offset confirmation via `Range` header, exponential retry with `Content-Range: bytes */{total}` server-offset probing, `AbortSignal`, and real rate/ETA telemetry:

```ts
// src/lib/uploader.ts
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
  /** Exact V4 signed headers returned by POST /api/v1/jobs (incl. x-goog-resumable, x-goog-content-length-range, Content-Type). */
  uploadHeaders: Record<string, string>;
  chunkSizeBytes?: number; // Must be a multiple of 256 KiB
  maxRetriesPerChunk?: number;
  signal?: AbortSignal;
  onProgress?: (progress: UploadProgress) => void;
}

const CHUNK_ALIGN = 256 * 1024;
const DEFAULT_CHUNK_SIZE = 8 * 1024 * 1024; // 8 MiB

function parseCommittedEndByte(rangeHeader: string | null): number | null {
  if (!rangeHeader) return null;
  const match = /bytes=0-(\d+)/.exec(rangeHeader);
  return match ? Number.parseInt(match[1], 10) + 1 : null;
}

async function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) throw new DOMException("Upload cancelled", "AbortError");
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
  if (probe.status === 200 || probe.status === 201) return totalBytes;
  if (probe.status === 308) {
    return parseCommittedEndByte(probe.headers.get("Range")) ?? 0;
  }
  throw new Error(`Unable to query upload resume offset (HTTP ${probe.status})`);
}

export async function uploadFileResumable(opts: UploadOptions): Promise<void> {
  const {
    file,
    signedUploadUrl,
    uploadHeaders,
    chunkSizeBytes = DEFAULT_CHUNK_SIZE,
    maxRetriesPerChunk = 4,
    signal,
    onProgress,
  } = opts;

  if (file.size <= 0) {
    throw new Error("Selected file is empty (0 bytes).");
  }
  if (chunkSizeBytes % CHUNK_ALIGN !== 0) {
    throw new Error("Chunk size must be a multiple of 256 KiB for GCS resumable uploads.");
  }

  // 1. Initiate resumable session forwarding server-signed upload_headers verbatim
  // (includes x-goog-resumable: start, x-goog-content-length-range: 1,<declared_bytes>, Content-Type).
  // Backend GCS bucket CORS MUST expose: responseHeader: ["Location", "Range", "Content-Type", "ETag"].
  const sessionRes = await fetch(signedUploadUrl, {
    method: "POST",
    headers: { ...uploadHeaders },
    signal,
  });
  if (!sessionRes.ok) {
    throw new Error(`Failed to initialize GCS upload session (HTTP ${sessionRes.status}).`);
  }

  const sessionUrl = sessionRes.headers.get("Location");
  if (!sessionUrl) {
    throw new Error(
      "GCS upload session missing Location header. Verify GCS bucket CORS exposes 'Location'.",
    );
  }

  const contentType =
    uploadHeaders["Content-Type"] ?? uploadHeaders["content-type"] ?? (file.type || "video/mp4");

  // 2. Upload chunks sequentially with automatic offset-verified retries.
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
        if (putRes.status >= 400 && putRes.status < 500 && putRes.status !== 408 && putRes.status !== 429) {
          throw new Error(`Permanent GCS upload error (HTTP ${putRes.status}).`);
        }
        throw new Error(`Transient chunk failure (HTTP ${putRes.status}).`);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") throw err;
        attempt += 1;
        if (attempt > maxRetriesPerChunk) throw err;
        await sleep(Math.min(1000 * 2 ** (attempt - 1), 16000), signal);
        // Reconcile exact committed offset before retrying the chunk.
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
      percent: Math.round((offset / totalBytes) * 100),
      bytesPerSec,
      etaSeconds: bytesPerSec > 0 ? Math.ceil(remaining / bytesPerSec) : null,
    });
  }
}
```

### 5.4 SSE Stream Client with `Last-Event-ID`, Backoff & Polling Fallback (`src/lib/sseClient.ts`)

Uses `fetch` + `ReadableStream` (not raw `EventSource`) so IAP/OIDC auth handling, `401`/`404` status classification, and `Last-Event-ID` header replay work identically in dev and production:

```ts
// src/lib/sseClient.ts
import { apiUrl } from "@/api/config";
import { type JobEvent, JobEventSchema } from "@/api/schemas";

export type ConnectionState = "connecting" | "open" | "reconnecting" | "polling" | "closed";

interface SseSubscriptionOptions {
  jobId: string;
  initialLastEventId?: number;
  onEvent: (event: JobEvent) => void;
  onStateChange: (state: ConnectionState) => void;
  onFallbackPoll: () => Promise<boolean>; // Return true if job reached terminal/audit state
  onFatalError: (status: number) => void; // e.g., 401 or 404
}

export function subscribeJobEvents(opts: SseSubscriptionOptions): () => void {
  let disposed = false;
  let lastEventId = opts.initialLastEventId ?? 0;
  let backoffMs = 1000;
  let activeController: AbortController | null = null;
  let pollTimer: ReturnType<typeof setInterval> | null = null;

  const stopPolling = () => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  };

  const startPollingFallback = () => {
    if (pollTimer || disposed) return;
    opts.onStateChange("polling");
    pollTimer = setInterval(() => {
      void opts.onFallbackPoll().then((shouldStop) => {
        if (shouldStop) stopPolling();
      });
    }, 5000);
  };

  const connect = async () => {
    if (disposed) return;
    opts.onStateChange(lastEventId > 0 ? "reconnecting" : "connecting");
    activeController = new AbortController();

    try {
      const headers: Record<string, string> = { Accept: "text/event-stream" };
      if (lastEventId > 0) headers["Last-Event-ID"] = String(lastEventId);

      const res = await fetch(apiUrl(`/api/v1/jobs/${opts.jobId}/events`), {
        credentials: "include",
        headers,
        signal: activeController.signal,
      });

      if (res.status === 401 || res.status === 403 || res.status === 404) {
        opts.onStateChange("closed");
        opts.onFatalError(res.status);
        return;
      }
      if (!res.ok || !res.body) {
        throw new Error(`SSE HTTP ${res.status}`);
      }

      stopPolling();
      backoffMs = 1000;
      opts.onStateChange("open");

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!disposed) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const frames = buffer.split("\n\n");
        buffer = frames.pop() ?? "";

        for (const frame of frames) {
          if (!frame.trim() || frame.startsWith(":")) continue; // Keepalive comment
          const lines = frame.split("\n");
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
            typeof rawPayload === "object" && rawPayload !== null && !("event_type" in rawPayload) && eventHeader
              ? { ...rawPayload, event_type: eventHeader }
              : rawPayload;

          const parsed = JobEventSchema.safeParse(candidate);
          if (parsed.success && parsed.data.seq > lastEventId) {
            lastEventId = parsed.data.seq;
            opts.onEvent(parsed.data);
          }
        }
      }
    } catch (err) {
      if (disposed || (err instanceof DOMException && err.name === "AbortError")) return;
    }

    if (disposed) return;
    startPollingFallback();
    const jitter = Math.floor(Math.random() * 400);
    setTimeout(() => {
      if (!disposed) void connect();
    }, backoffMs + jitter);
    backoffMs = Math.min(backoffMs * 2, 30000);
  };

  void connect();

  return () => {
    disposed = true;
    stopPolling();
    activeController?.abort();
    opts.onStateChange("closed");
  };
}
```

### 5.5 `requestVideoFrameCallback` + `object-contain` Coordinate Mapper (`src/lib/videoSync.ts`)

Eliminates V2's `object-cover` misalignment, ~4 Hz `onTimeUpdate` jitter, and `O(N)` per-tick linear scans:

```ts
// src/lib/videoSync.ts
import { useEffect } from "react";
import type { EdlSegment, NormalizedBox, PreviewPathPoint } from "@/api/schemas";

export interface ContainedRect {
  offsetX: number;
  offsetY: number;
  drawW: number;
  drawH: number;
}

/**
 * Computes the exact painted rectangle of a video rendered with object-contain
 * inside a container of size (containerW, containerH).
 */
export function computeContainedVideoRect(
  containerW: number,
  containerH: number,
  videoW: number,
  videoH: number,
): ContainedRect {
  if (containerW <= 0 || containerH <= 0 || videoW <= 0 || videoH <= 0) {
    return { offsetX: 0, offsetY: 0, drawW: 0, drawH: 0 };
  }
  const containerAr = containerW / containerH;
  const videoAr = videoW / videoH;

  if (videoAr > containerAr) {
    const drawW = containerW;
    const drawH = containerW / videoAr;
    return { offsetX: 0, offsetY: (containerH - drawH) / 2, drawW, drawH };
  }
  const drawH = containerH;
  const drawW = containerH * videoAr;
  return { offsetX: (containerW - drawW) / 2, offsetY: 0, drawW, drawH };
}

export function normalizedBoxToCanvas(box: NormalizedBox, rect: ContainedRect) {
  return {
    x: rect.offsetX + box.x_min * rect.drawW,
    y: rect.offsetY + box.y_min * rect.drawH,
    w: (box.x_max - box.x_min) * rect.drawW,
    h: (box.y_max - box.y_min) * rect.drawH,
  };
}

/** O(log N) binary search over contiguous sorted EDL segments. */
export function findSegmentAtTime(segments: readonly EdlSegment[], timeSec: number): number {
  let lo = 0;
  let hi = segments.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const seg = segments[mid];
    if (timeSec < seg.start_time) hi = mid - 1;
    else if (timeSec >= seg.end_time) lo = mid + 1;
    else return mid;
  }
  return segments.length > 0 ? Math.max(0, Math.min(lo, segments.length - 1)) : -1;
}

/** O(log N) binary search + linear interpolation for sub-frame smooth preview_path lookup. */
export function samplePreviewPath(
  path: readonly PreviewPathPoint[],
  timeSec: number,
): PreviewPathPoint | null {
  if (path.length === 0) return null;
  if (timeSec <= path[0].time_sec) return path[0];
  if (timeSec >= path[path.length - 1].time_sec) return path[path.length - 1];

  let lo = 0;
  let hi = path.length - 1;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >>> 1;
    if (path[mid].time_sec <= timeSec) lo = mid;
    else hi = mid;
  }
  const a = path[lo];
  const b = path[hi];
  const span = b.time_sec - a.time_sec;
  const t = span > 0 ? (timeSec - a.time_sec) / span : 0;

  return {
    frame_idx: Math.round(a.frame_idx + (b.frame_idx - a.frame_idx) * t),
    time_sec: timeSec,
    cx: a.cx + (b.cx - a.cx) * t,
    cy: a.cy + (b.cy - a.cy) * t,
    w_norm: a.w_norm + (b.w_norm - a.w_norm) * t,
    h_norm: a.h_norm + (b.h_norm - a.h_norm) * t,
    top_roi: t < 0.5 ? a.top_roi : b.top_roi,
    bottom_roi: t < 0.5 ? a.bottom_roi : b.bottom_roi,
  };
}

/** Frame-accurate render hook using requestVideoFrameCallback with rAF fallback. */
export function useVideoFrameLoop(
  videoRef: React.RefObject<HTMLVideoElement | null>,
  onFrame: (mediaTimeSec: number) => void,
  enabled: boolean,
): void {
  useEffect(() => {
    const video = videoRef.current;
    if (!video || !enabled) return;

    let cancelled = false;
    let handleId = 0;

    if ("requestVideoFrameCallback" in video) {
      const rvfcVideo = video as HTMLVideoElement & {
        requestVideoFrameCallback: (
          cb: (now: DOMHighResTimeStamp, meta: { mediaTime: number }) => void,
        ) => number;
        cancelVideoFrameCallback: (id: number) => void;
      };
      const tick = (_now: DOMHighResTimeStamp, meta: { mediaTime: number }) => {
        if (cancelled) return;
        onFrame(meta.mediaTime);
        handleId = rvfcVideo.requestVideoFrameCallback(tick);
      };
      handleId = rvfcVideo.requestVideoFrameCallback(tick);

      // Also repaint immediately on paused seeks.
      const onSeeked = () => onFrame(video.currentTime);
      video.addEventListener("seeked", onSeeked);
      return () => {
        cancelled = true;
        rvfcVideo.cancelVideoFrameCallback(handleId);
        video.removeEventListener("seeked", onSeeked);
      };
    }

    const rafTick = () => {
      if (cancelled) return;
      onFrame(video.currentTime);
      handleId = requestAnimationFrame(rafTick);
    };
    handleId = requestAnimationFrame(rafTick);
    return () => {
      cancelled = true;
      cancelAnimationFrame(handleId);
    };
  }, [videoRef, onFrame, enabled]);
}
```

---

## 6. Visual Design System (`flavors.design` — `Lunear`)

### 6.1 Flavor Selection & Broadcast Grading Ergonomics
- **Selected Flavor:** **`Lunear`** — `https://flavors.design/f/lunear` (`tier: free`, `shadSlug: lunear`, `pairedKitSlug: linear`).
- **Why `Lunear` Fits Reframe Studio:**
  - **Neutral Video-Monitor Surround:** Uses a 3-tier near-achromatic obsidian ramp (`#08090a` -> `#0f1011` -> `#161718`, RGB channel spread `<= 2/255`) that eliminates chromatic color casts around video frames so skin tones and white balance stay unbiased, while staying above `#000000` so dark/letterboxed video edges remain distinct.
  - **Native Semantic & Canvas Palette:** Provides WCAG 2.1 AA-verified semantic and overlay hues (`#4ea7fc`, `#f0bf00`, `#27a644`, `#eb5757`, `#83dcdc`, `#f79ce0`, `#5e6ad2`) without ad-hoc color invention.
  - **Precision Telemetry Typography & Motion:** Pairs `Inter` (`400–700`, `510–600` headings, `-0.02em` tracking) with `Geist Mono` (`tabular-nums`) for jitter-free timecodes, frame indices, and cost metrics; uses `8px` panel radii, `4px` base grid, flat-hairline elevation, and `100–160ms` surgical transitions (`cubic-bezier(0.25, 0.46, 0.45, 0.94)`).
- **Mandatory NLE-Lite Adaptations:**
  1. **Viewport-Locked Studio Density:** Retain balanced spacing on `/` and `/new`, but tighten `/job/:jobId` into a compact `100dvh` (`overflow-hidden`) NLE grid (`40px` header, `36px` transport bar, `300px` Inspector rail, `168px` timeline dock).
  2. **WCAG 2.1 AA Guardrail (`#62666d`):** `#62666d` (`--color-fg-subtle`) measures `3.30:1` on `#0f1011` (fails AA body text). Restrict `#62666d` strictly to disabled icons, timeline minor ticks, and decorative dividers — **never** readable body copy, labels, or placeholders. Use `#8a8f98` (`--color-fg-muted`, `5.86:1`) or `#d0d6e0` (`--color-fg-secondary`, `13.04:1`) for all readable text.
  3. **Accent Link Contrast:** `#5e6ad2` (`--color-accent`) yields `4.70:1` with `#ffffff` on filled primary buttons (`Approve & Render`, `New Reframe`, `Download 9:16 MP4`), active crop frames, and focus rings; use `#4ea7fc` (`7.49:1`) for colored inline links on dark surfaces.
  4. **Interactive Borders & Matte Discipline:** Keep `8%` white (`--color-border`) for structural dividers, step interactive inputs/sliders/keycaps up to `16%` white (`--color-border-strong`), and strip all decorative background glows behind video monitors.

### 6.2 Tailwind v4 `@theme` Tokens (`frontend/src/index.css`) & Font Setup (`frontend/index.html`)

Add Google Fonts to `frontend/index.html`:

```html
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link
  rel="stylesheet"
  href="https://fonts.googleapis.com/css2?family=Inter:opsz,wght@14..32,400..700&family=Geist+Mono:wght@400;500&display=swap"
/>
```

Replace `frontend/src/index.css` with the canonical `Lunear` Tailwind v4 theme:

```css
@import "tailwindcss";

@theme {
  --font-sans: "Inter", "Inter Variable", system-ui, -apple-system, sans-serif;
  --font-mono: "Geist Mono", ui-monospace, "SF Mono", Menlo, monospace;

  --color-bg: #08090a;
  --color-surface: #0f1011;
  --color-surface-elevated: #161718;
  --color-fg: #f7f8f8;
  --color-fg-secondary: #d0d6e0;
  --color-fg-muted: #8a8f98;
  --color-fg-subtle: #62666d;
  --color-border: rgba(247, 248, 248, 0.08);
  --color-border-strong: rgba(247, 248, 248, 0.16);

  --color-accent: #5e6ad2;
  --color-accent-hover: #6d78de;
  --color-accent-fg: #ffffff;

  --color-status-analyzing: #4ea7fc;
  --color-status-warning: #f0bf00;
  --color-status-success: #27a644;
  --color-status-error: #eb5757;

  --color-track-primary: #83dcdc;
  --color-track-secondary: #f79ce0;
  --color-canvas-mask: rgba(8, 9, 10, 0.68);
  --color-safe-zone: rgba(240, 191, 0, 0.45);

  --radius-sm: 4px;
  --radius-md: 6px;
  --radius-lg: 8px;
}

@layer base {
  html {
    color-scheme: dark;
    background-color: var(--color-bg);
    color: var(--color-fg);
    font-family: var(--font-sans);
    -webkit-font-smoothing: antialiased;
  }
  .tabular-nums {
    font-variant-numeric: tabular-nums;
  }
  .custom-scrollbar {
    scrollbar-width: thin;
    scrollbar-color: rgba(247, 248, 248, 0.16) transparent;
  }
}
```

### 6.3 Canvas Overlay & Status Pill Palette Mapping

| UI / Canvas Element | Token / Value | Contrast / Rule |
|---|---|---|
| **Outside-Crop Dimmed Mask** | `--color-canvas-mask` (`rgba(8, 9, 10, 0.68)`) | Neutral darkening outside active `9:16` frame on 16:9 canvas |
| **Active 9:16 Crop Frame** | `--color-accent` (`#5e6ad2`, `2px`); `--color-track-primary` (`#83dcdc`) while dragging `MANUAL_CROP` | Distinct interactive feedback without hue bleed |
| **Track A / Primary & Top ROI (`SPLIT_SCREEN_2UP`)** | `--color-track-primary` (`#83dcdc`) | `12.01:1` on `--color-surface` (AAA) |
| **Track B / Secondary & Bottom ROI (`SPLIT_SCREEN_2UP`)** | `--color-track-secondary` (`#f79ce0`) | `9.78:1` on `--color-surface` (AAA) |
| **Active Speaker (`SPK`) Badge** | Fill `--color-status-warning` (`#f0bf00`), text `#08090a` | `11.54:1` (AAA) |
| **Social Safe-Zone Guides (TikTok / Reels / Shorts)** | `--color-safe-zone` (`rgba(240, 191, 0, 0.45)`), dashed `1px` | Optional toggleable overlay on `LivePreviewCanvas` |
| **Protected Text Safe-Zone Boxes** | `#f0bf00` dashed `1px` + `10%` fill | Marks chyrons/lower-thirds on `SourceCropCanvas` |
| **Timeline Playhead** | `--color-status-error` (`#eb5757`, `2px`) | Standard broadcast tally playhead |
| **`JobStatus` Pills** (`QUEUED_*`, `ANALYZING`, `RENDERING` -> `#4ea7fc`; `AWAITING_AUDIT` / `needs_review` -> `#f0bf00`; `COMPLETED` / `reviewed` -> `#27a644`; `FAILED` -> `#eb5757`; `PENDING_UPLOAD` / `CANCELLED` -> `#8a8f98`) | `12%` tinted fill (`color-mix(in srgb, <hue> 12%, transparent)`), `28%` border, `100%` `<hue>` text | `>= 5.4:1` AA across all states on `#0f1011` |
| **`FramingMode` Pills** (`TRACK_SUBJECT` -> `#83dcdc`; `SPEAKER_CUT` -> `#4ea7fc`; `SPLIT_SCREEN_2UP` -> `#f79ce0`; `FIT_WIDTH_BLUR_PAD` -> `#f0bf00`; `STATIC_CENTER` -> `#d0d6e0`; `MANUAL_CROP` -> `#5e6ad2` fill / `#ffffff` text) | Compact `4px`-radius badges in `Geist Mono` `11px` | Immediately scannable on 400+ shot timelines |

### 6.4 Surface-by-Surface Visual Mapping

| Surface | Layout & Surface Hierarchy | `Lunear` Token & Component Mapping |
|---|---|---|
| **Projects Dashboard (`/`)** | Slim `56px` collapsible rail (`#0f1011`, mobile drawer `< 768px`) + `max-w-[1344px]` content on `#08090a`; rows/cards on `#0f1011` hovering to `#161718` (`100ms`). | 12%-tint semantic `JobStatus` pills, `Geist Mono` `tabular-nums` duration/`v{n}`/cost columns, `#5e6ad2` **New Reframe** CTA. |
| **Guided Ingest (`/new`)** | `max-w-[1344px]` two-column form on `#08090a` with `#0f1011` cards and `1px` `--color-border`. | Dropzone dashed `--color-border-strong` switching to `#5e6ad2` on drag-over; `#4ea7fc` determinate upload fill on `#161718` track; `#f0bf00` vertical-input warning card. |
| **Unified Reframe Studio (`/job/:jobId`)** | Compact `100dvh` NLE grid (`overflow-hidden`): `40px` header (`#0f1011`), flat `#08090a` dual-stage monitor surround (zero glows), `300px` Inspector (`#0f1011`), `168px` Transport + SoM Timeline (`#0f1011`). | `2px` `#5e6ad2` crop box, `#83dcdc`/`#f79ce0` tracks, `#f0bf00` `SPK` + flagged-shot top bars, `2px` `#eb5757` playhead, `#161718` `<kbd>` shortcut keycaps (`--color-border-strong`). |
| **Inline Export & Compare (`/job/:jobId`)** | Mode toggle inside `/job/:jobId`: symmetric 16:9 + 9:16 stages on flat `#08090a`, locked master transport & export summary header on `#0f1011`. | Solid `#5e6ad2` (`#ffffff`) **Download 9:16 MP4** CTA, `#161718` (`--color-border-strong`) **Back to Edit** Air Gap button, `Geist Mono` `tabular-nums` codec/size readout, `#161718` skeletons + `#eb5757` retry banners. |

---

## 7. Surface-by-Surface Specification

### 7.1 Application Shell & Navigation (`AppLayout`, `Sidebar`, `HealthBadge`)
- **Routes (`App.tsx`):**
  - `/` -> `DashboardPage`
  - `/new` -> `NewJobPage`
  - `/job/:jobId` -> `JobStudioPage` (unified surface for processing, HITL editing, and compare/export)
  - `/job/:jobId/audit` & `/job/:jobId/result` -> `<Navigate to="/job/:jobId" replace />` (legacy bookmark compatibility)
  - `*` -> `NotFoundPage`
- **Sidebar Fixes:** Place `relative` on each `<Link>` so the active left indicator bar aligns with the active link (removing V2's invalid `rounded-r-auto`). Replace the hardcoded `"GCP Render Engine Online"` box with `HealthBadge` polling `GET /readyz` every 60s (states: `Healthy`, `Degraded`, `Offline`).
- **Responsive Navigation:** Render a top mobile bar (`md:hidden`) with a keyboard-accessible slide-over navigation drawer so viewports `< 768 px` remain operable.

### 7.2 Surface 1: Projects Dashboard (`/` — `US-11`)
- **Data Fetching:** Calls `GET /api/v1/jobs?cursor=&limit=20&status=&content_preset=&q=` with debounced search (300 ms) and cursor pagination ("Load More").
- **Controls:**
  - Status filter pills (`All`, `Awaiting Audit`, `Processing`, `Completed`, `Failed`).
  - `ContentPreset` dropdown filter and filename/title search input.
  - Primary **New Reframe** button navigating to `/new`.
- **Job Row / Card:** Displays SoM thumbnail (or skeleton/video icon if pending), job title, duration (`MM:SS`), `ContentPreset` badge, `JobStatus` badge with semantic color, `v{active_edl_version}` pill, relative `updated_at` timestamp, and row actions:
  - **Open** -> `/job/{id}`
  - **Duplicate Settings** -> `/new` prefilled with `content_preset` and `smoothing_preset` (always sends default `INTERACTIVE` and `FIT_WIDTH_BLUR_PAD`; does not copy hidden `billing_tier` or `wide_fallback`).
  - **Delete** -> confirmation dialog calling `DELETE /api/v1/jobs/{id}` (disabled while `ANALYZING` or `RENDERING`; handles `409 Conflict` inline).
- **Empty State:** When total jobs is `0`, display a focused onboarding card explaining the 3-step Air Gap flow (*Upload -> Audit -> Export*) with **Upload Video** (`/new`) and **Try Sample Clip** (`/new?samples=open`) buttons.

### 7.3 Surface 2: Guided Ingest (`/new` — `US-01`, `US-02`, `US-10`, `US-14`)
- **File Drop & Pre-Flight Probe (`UploadDropzone` + `MediaPreflightCard`):**
  - Enforces allowed extensions/MIME types (`video/mp4`, `video/quicktime`, `video/webm`, `video/x-matroska`) and size (`> 0` and `<= VITE_MAX_UPLOAD_BYTES`) on **both** `onDrop` and `<input type="file">`.
  - Reads local video header via an offscreen `<video preload="metadata">` (`URL.createObjectURL`, revoked on cleanup) to display filename, real container badge (`.MP4`/`.MOV`/`.WEBM`/`.MKV` — never hardcoded `MP4`), file size, `videoWidth x videoHeight`, aspect ratio, duration, and first-frame thumbnail before creating a job.
  - **Corrupted File Guard:** If `<video>` emits `onerror` or reports `videoWidth === 0` or `duration === 0`, block submit with an inline error card.
  - **Already-Vertical Guard:** If `videoWidth / videoHeight < 1.0`, show an inline warning banner requiring explicit checkbox confirmation before submission.
- **Framing Intent Configuration (`PresetConfigPanel`):**
  - `ContentPreset` radio cards: `AUTO_DIRECTOR` (default), `SPEAKER_INTERVIEW`, `SPORTS_ACTION`, `SCREEN_DEMO`. Changing `ContentPreset` updates the recommended default `SmoothingPreset` (`SPEAKER_INTERVIEW`/`SCREEN_DEMO` -> `LOCKED`, `AUTO_DIRECTOR` -> `CINEMATIC`, `SPORTS_ACTION` -> `RESPONSIVE`) unless the user manually overrode it.
  - `SmoothingPreset` segmented control inside collapsed **Advanced** disclosure: `LOCKED` ("Still") | `CINEMATIC` ("Smooth") | `RESPONSIVE` ("Fast").
  - `WideFallback` (`STATIC_CENTER` fallback): **Not implemented (hidden in UI; API/DB fields retained for future implementation)**. UI omits this selector and always sends `FIT_WIDTH_BLUR_PAD`.
  - `TargetAspect`: Locked to `9:16` in UI (`4:5` and `1:1` hidden until implemented; schema retained).
  - Processing Priority (`ARCHIVE` billing tier): **Not implemented (hidden in UI; API/DB fields retained for future implementation)**. UI omits this selector and always sends `INTERACTIVE`.
- **Sample Clips Drawer (`SampleClipsDrawer`):**
  - Collapsible panel fetching `GET /api/v1/demos` on open. Shows archetype badge, duration, and estimated processing time. Submitting a sample clip sends `POST /api/v1/jobs` with `{ source_type: "DEMO", demo_id, ...presets }` — zero client `gs://` URLs.
- **Upload Lifecycle (`UploadProgressCard`):**
  1. `POST /api/v1/jobs` (`source_type: "UPLOAD"`, metadata + presets, size `<= 10 GiB` / `10,737,418,240` bytes) -> receives `201 { job_id, status: "PENDING_UPLOAD", upload_url, upload_headers, expires_at }`. Surfaces `413` (file too large) and `429` (tenant quota exceeded) inline.
  2. Streams chunks directly to GCS via `uploadFileResumable({ file, signedUploadUrl: upload_url, uploadHeaders: upload_headers })`, forwarding `upload_headers` verbatim (`x-goog-resumable`, `x-goog-content-length-range`, `Content-Type`), showing determinate progress bar (`%`, `MB / MB`, `MB/s`, `ETA`) and an active **Cancel Upload** button (aborts `AbortController` and calls `POST /api/v1/jobs/{job_id}/cancel`).
  3. On final chunk completion, calls `POST /api/v1/jobs/{job_id}/upload-complete` -> navigates to `/job/{job_id}`.

### 7.4 Surface 3: Unified Reframe Studio (`/job/:jobId` — `US-03` – `US-06`, `US-08`, `US-09`, `US-10`)

`JobStudioPage` hydrates via `GET /api/v1/jobs/{jobId}` on mount and subscribes via `subscribeJobEvents()` while active. It renders one of three views based on `job.status` and user mode:

#### A. Live Pipeline Progress (`PENDING_UPLOAD`, `QUEUED_ANALYSIS`, `ANALYZING`, `QUEUED_RENDER`, `RENDERING`, `FAILED`, `CANCELLED`)
- **Honest Milestone Stepper:**
  - Phase 1 milestones: *1. Inspecting video & scenes (`STAGE_0_PROBE`) -> 2. Tracking subjects & speech (`STAGE_1_PERCEPTION`) -> 3. Selecting framing per shot (`STAGE_2_DIRECTOR`) -> 4. Ready to review (`AWAITING_AUDIT`)*.
  - Phase 2 milestones: *1. Solving camera paths (`STAGE_3_4_RENDER`) -> 2. Rendering segments (shows `task_count` Map-Reduce progress when `> 1`) -> 3. Mastering final MP4 -> 4. Export ready (`COMPLETED`)*.
  - **Strict State Semantics:** Never spins a render step during `AWAITING_AUDIT`. Stops all spinners immediately on `FAILED` or `CANCELLED`.
- **Telemetry Details:** Real `progress_pct` bar, completed/total shot count from SSE `payload`, elapsed wall-clock timer (ticked via `setInterval` in `useEffect`, never impure render), server-timestamped event feed (`event.created_at`), real connection badge (`Live` / `Reconnecting` / `Polling` / `Offline`), and **Cancel Job** button (`POST /api/v1/jobs/{jobId}/cancel`).
- **Failure Recovery (`FAILED`):** Prominent alert banner showing failed `checkpoint_stage`, plain-language `error_message`, **Retry from Failed Stage** button (`POST /api/v1/jobs/{jobId}/retry`), collapsible technical details (`error_code`, `job_id`), and—if `last_good_render_run` exists after a failed Air Gap re-render (`US-08`)—a **View Previous Render** button.

#### B. Interactive Reframe Editor (`AWAITING_AUDIT`, or `COMPLETED` in Edit Mode)
Loads `GET /api/v1/jobs/{jobId}/edl` and schedules a silent URL refresh 3 minutes before `expires_at` (plus immediate refresh if `<video>` fires an auth/expiry error).

- **Dual-Canvas Stage (Zero Decoder Desync):**
  - Uses a **single** `<video>` element bound to `signed_source_url` with `object-contain` sizing and `crossOrigin="anonymous"`.
  - **Left Canvas (`SourceCropCanvas`):** Overlays the `<video>` using `computeContainedVideoRect()`. Draws dimmed outside-crop mask, active `preview_path` crop rectangle (or Top/Bottom rectangles for `SPLIT_SCREEN_2UP`), `protected_text_boxes` amber dashed outlines, and clickable subject track bounding boxes (`#ID`, `label`, `SPK` badge). Clicking any track switches the shot to `TRACK_SUBJECT` on that track. In `MANUAL_CROP` mode, renders draggable move/zoom handles clamped strictly inside `active_rect`.
  - **Right Canvas (`LivePreviewCanvas`):** Draws directly from the same `<video>` frame inside `useVideoFrameLoop` onto a `9:16` `<canvas>` (`previewRenderer.ts`), rendering all 6 `FramingMode`s accurately:
    - `TRACK_SUBJECT`, `SPEAKER_CUT`, `STATIC_CENTER`, `MANUAL_CROP`: crops exact `preview_path` rect onto canvas.
    - `SPLIT_SCREEN_2UP`: draws `top_roi` (top half) and `bottom_roi` (bottom half) with a `4 px` `#141414` horizontal divider.
    - `FIT_WIDTH_BLUR_PAD`: draws darkened blurred background (scaled by `blur_intensity`; solid `#08090a` matte at `0.0`) behind fit-width active foreground.
  - **Social Safe Zones Toggle:** Optional translucent overlay on `LivePreviewCanvas` showing TikTok / Reels / Shorts unsafe top (`14%`), bottom (`20%`), and right-rail (`15%`) margins.
- **Unified Media Transport (`TransportBar`):**
  - Controls Play/Pause (`Space`), shuttle (`J` `-1x`/`-2x`, `K` pause, `L` `+1x`/`+2x`), frame step (`←`/`→` by `target_fps_den / target_fps_num`), speed (`0.5x`/`1x`/`2x`), **Loop Shot** toggle, timecode (`MM:SS.ff / MM:SS.ff`), and **Audio Mute/Volume** (`M`). When `media_profile.has_audio === false`, audio control disables with `"No audio track"` tooltip.
  - Displays non-blocking media warnings from `media_profile.warnings` (e.g., `LOW_RESOLUTION_SOURCE`, `narrow_source`, `HDR -> BT.709 SDR`).
- **Scrubbable SoM Thumbnail Timeline & Triage (`ShotTimeline` + `TriageBar`):**
  - Virtualized horizontal/list shot strip (smooth at 400+ shots for 1h+ archives) displaying `signed_thumbnails[shot_id]`, formatted `MM:SS.d` timecodes, `FramingMode` pill, target label, confidence indicator, and `reviewed` checkmark.
  - **Needs Review Filter:** Filters to `needs_review === true` segments, shows `review_reasons` tags (`Low Confidence`, `Multi-Speaker`, `Text Detected`, `No Track`, `Deterministic Fallback`), and tracks `X / Y flagged shots reviewed`.
  - **Shot Editing:** **Split Shot** (`S`) splits active segment at current playhead frame (`start_frame < k < end_frame`, minimum `0.25s` per side) into two independent segments; **Merge** combines selected adjacent segments; **Undo (`Cmd/Ctrl+Z`) / Redo (`Cmd/Ctrl+Shift+Z`)** maintains a 50-step client command stack in `useStudioStore`.
- **Per-Shot Inspector (`ShotInspector`):**
  - Mode selector for all 6 `FramingMode`s:
    1. `TRACK_SUBJECT`: Track list with `SPK` badge + canvas click selection.
    2. `SPEAKER_CUT`: Primary + Secondary speaker track dropdowns.
    3. `SPLIT_SCREEN_2UP`: Top Track + Bottom Track pickers.
    4. `FIT_WIDTH_BLUR_PAD`: `blur_intensity` slider (`0.0` solid dark matte – `1.0` full blur).
    5. `STATIC_CENTER`: Center lock indicator.
    6. `MANUAL_CROP`: Interactive canvas drag + zoom slider (`1.0x–1.25x`) + **Set Start Keyframe** / **Set End Keyframe** buttons for linear pan interpolation.
  - Per-shot `SmoothingPreset` override (`LOCKED` / `CINEMATIC` / `RESPONSIVE`), **Mark Reviewed** button, and **Reset Shot to AI Default**.
- **Draft Safety, Persistence & Render Trigger:**
  - Debounced save (500 ms) of uncommitted segment edits to `sessionStorage` (`smartcrop:draft:{jobId}:{edlVersion}`) + `beforeunload` & React Router `useBlocker` confirmation when dirty.
  - **Save Draft** and **Approve & Render** send `PUT /api/v1/jobs/{jobId}/edl` with `If-Match: {edl_version}` containing **only** `{ smoothing_preset, wide_fallback, target_aspect, segments }` (strictly omitting `video_url`, GCS URIs, and `media_profile`).
  - On `409 Conflict` (another tab/editor saved a newer EDL version), open `ConflictDialog` offering **Reload Latest** or **Review & Overwrite**.
  - **Approve & Render** (or **Re-Render** on a reopened `COMPLETED` job) sends `POST /api/v1/jobs/{jobId}/render` with a fresh `crypto.randomUUID()` `Idempotency-Key` header, transitioning inline to the render progress view.
- **Full Keyboard Shortcut Map (disabled when focus is inside `<input>`/`<textarea>`/`<select>`):**
  - `Space`: Play / Pause · `J` / `K` / `L`: Shuttle · `←` / `→`: Step `-1` / `+1` frame · `↑` / `↓`: Prev / Next shot · `M`: Mute / Unmute · `S`: Split shot at playhead · `1`–`9`: Assign subject track `#1`–`#9` · `0`: Toggle `FIT_WIDTH_BLUR_PAD` / `STATIC_CENTER` · `R`: Toggle shot `reviewed` · `Cmd/Ctrl+Z`: Undo · `Cmd/Ctrl+Shift+Z`: Redo.

### 7.5 Surface 4: Inline Export & Synced Compare (`CompareExportView` — `US-07`, `US-08`)
Shown inside `/job/:jobId` when `status === "COMPLETED"` (with an instant **Back to Edit** toggle returning to Surface 3 over the Air Gap with zero re-analysis):

- **Media Hydration:** Calls `GET /api/v1/jobs/{jobId}/download` for `{ playback_url, download_url, filename, bytes, codec_summary, expires_at }` alongside `GET /api/v1/jobs/{jobId}/edl` for `signed_source_url` and `preview_path`. Displays skeleton loaders while fetching and an explicit Retry card on error — **zero third-party/Unsplash placeholder images**.
- **Locked Master Transport (Bidirectional Sync `<= 33 ms`):**
  - Native `controls` are disabled on both `<video>` elements; a single `TransportBar` drives both `sourceVideoRef` and `resultVideoRef`.
  - `resultVideoRef` acts as the master audio/clock element (`muted` controlled by user); `sourceVideoRef` stays `muted` to prevent double-audio echo.
  - **Buffering Lock:** If either element emits `waiting`, pause the peer immediately until both emit `canplay` / `playing`.
  - **Drift Clamping:** Inside `useVideoFrameLoop`, if `Math.abs(source.currentTime - result.currentTime) > 0.033`, snap `source.currentTime = result.currentTime` and repaint the 16:9 `preview_path` overlay canvas (`full-color`, no grayscale filter).
- **Verified Download & Re-Edit (`ExportSummaryBar`):**
  - Displays `filename`, formatted file size (`bytes`), codec/resolution summary (`1080×1920 · H.264 · BT.709 · AAC`), and `EDL v{active_edl_version}`.
  - **Download 9:16 MP4:** Fetches a fresh `GET /api/v1/jobs/{jobId}/download` on click (preventing stale 15-min signed URL failures) and triggers download via `<a href={download_url} download={filename}>` (server sets `Content-Disposition: attachment; filename="{original_name}_9x16_v{edl_version}.mp4"`).
  - **Back to Edit:** Switches `/job/:jobId` into Reframe Editor mode using the persisted Air Gap EDL without triggering `analysis-workflow`.

---

## 8. Error Boundaries, Accessibility, Testing & Engineering Boundaries

### 8.1 Error Handling & 404 Route
- Wrap `<Routes>` in a class-based `<ErrorBoundary>` that catches unexpected render failures, displays a structured recovery card (**Reload Studio** + **Back to Dashboard**), and logs the error without exposing raw stack traces to end users.
- Provide a dedicated `NotFoundPage` on `<Route path="*">`.
- Handle `401 Unauthorized` globally in `apiRequest` / `sseClient` by surfacing a session-expired prompt that triggers a clean top-level reload into the IAP/OIDC login flow (never silently hanging).
- Never use `window.alert()`, `window.confirm()`, or `window.prompt()`; use accessible inline banners and `<dialog>` modals.

### 8.2 Accessibility (WCAG 2.1 AA)
- **Keyboard Operability:** Every control, timeline shot, track overlay, modal, and drawer is focusable (`tabIndex`, visible `focus-visible:ring-2` in `--color-accent`) with logical tab order and `Escape` modal dismissal.
- **ARIA & Live Regions:** Progress milestones and upload percentages expose `role="progressbar"` (`aria-valuenow`, `aria-valuemin`, `aria-valuemax`); error banners use `role="alert"`; SSE status transitions announce politely via `aria-live="polite"`; icon-only buttons carry `aria-label`.
- **Contrast & Reduced Motion:** Text and interactive controls meet `>= 4.5:1` contrast (large text/icons `>= 3:1`) across the Lunear `#08090a` / `#0f1011` / `#161718` surfaces (`--color-fg-subtle` `#62666d` is prohibited on readable text; use `--color-fg-muted` `#8a8f98` at `5.86:1` minimum); honor `@media (prefers-reduced-motion: reduce)` by disabling pulse/slide transitions.

### 8.3 Testing Strategy

Milestone 3 ships 4 Vitest suites (`27` unit and component tests in `frontend/src/test/`) executed by `npm run test`. Milestone 4 adds Playwright and `@axe-core/playwright` (`npm run test:e2e`) for full browser E2E and automated WCAG CI verification.

| Layer | Milestone & Runner | Scope & Test Coverage |
|---|---|---|
| **Unit (`src/test/*.test.ts`)** | **Shipped (M3)** — Vitest (`npm run test`, 23 tests) | 1. `schemas_and_client.test.ts` (10 tests): Zod schema parity, `NormalizedBox` ordering, safe URL validation, `toEdlShotPatch` read-only stripping, all 15 API client methods (`If-Match`, `Idempotency-Key`, `ETag`, `ApiError`).<br>2. `uploader_and_sse.test.ts` (7 tests): `uploadFileResumable` (`0`-byte / `10 GiB` / 256 KiB guards, verbatim `uploadHeaders`, `308`/`Range`, retry probe, `AbortError`) and `subscribeJobEvents` (`Last-Event-ID`, `event:` fallback, reconnect backoff, 5s polling fallback, `404` close).<br>3. `video_sync_and_store.test.ts` (6 tests): `computeContainedVideoRect`, `O(log N)` segment/preview/track lookups, `clampManualCrop`, Canvas 2D renderers for all 6 `FramingMode`s, and `useStudioStore` (Undo/Redo, split/merge, `sessionStorage` drafts). |
| **Component (`src/test/pages_ui.test.tsx`)** | **Shipped (M3)** — Vitest + Testing Library (`npm run test`, 4 tests) | `ProjectsDashboard` list and native `<dialog>` delete, `NewJobPage` dropzone validation and `SampleClipsDrawer` demo launch, `ReframeStudioPage` mode override + `409` conflict recovery + Air Gap render trigger + Export/Edit toggle, and `NotFoundPage`. |
| **E2E & Accessibility (`e2e/*.spec.ts`)** | **Planned (M4)** — Playwright + `@axe-core/playwright` (`npm run test:e2e`) | 1. Full upload -> SSE milestones -> Audit triage -> `MANUAL_CROP` drag + Split -> Render -> Synced Compare -> Download -> Back to Edit Air Gap browser flow.<br>2. Page reload mid-analysis and mid-audit verifying hydration and draft recovery.<br>3. Automated `axe-core` WCAG 2.1 AA scan across `/`, `/new`, `/job/:id` asserting `0` critical/serious violations plus keyboard-only workflow test. |

### 8.4 Always / Ask First / Never Boundaries

- **Always:**
  - Validate every API response and SSE payload with Zod schemas aligned to `02_global_tdd.md`.
  - Keep `npm run typecheck`, `npm run lint`, `npm run build`, and `npm run test` green before opening a PR.
  - Use `object-contain` + `computeContainedVideoRect` for every video overlay and `useVideoFrameLoop` for playback rendering.
  - Send `If-Match` on `PUT /edl` and UUID `Idempotency-Key` on `POST /render`.
  - Revoke every `URL.createObjectURL` handle and abort in-flight requests on unmount.
- **Ask First:**
  - Adding any new runtime npm dependency beyond `package.json` Section 2.2 (e.g., a third-party video player or virtualization library).
  - Exposing `4:5` or `1:1` as active export options before backend QA sign-off.
  - Adding client-side SRT/VTT caption preview or download UI (pending TDD Open Question #3).
- **Never:**
  - Hardcode `localhost:8000`, `ws://`, raw `gs://` URLs, or third-party stock image URLs in `src/`.
  - Send `video_url`, GCS paths, or `media_profile` inside `PUT /api/v1/jobs/{id}/edl`.
  - Use `window.alert()`, `any`, impure `new Date()`/`Math.random()` inside render, or `onTimeUpdate` React state loops for video overlays.
  - Re-introduce ESLint alongside Biome or format `package-lock.json` with Biome.

### 8.5 Testable Success Criteria (Frontend Gate)

| Criterion | Pass Bar | Verification |
|---|---|---|
| **Static Quality** | `0` TS errors, `0` Biome lint/format errors, `0` hardcoded `localhost:8000` or `gs://` matches in `src/` | `npm run typecheck && npm run lint && npm run build` |
| **Overlay & Compare Sync** | `<= 1 frame` (`<= 33 ms`) sync delta between 16:9 overlay and 9:16 preview/render; `<= 2 px` spatial error vs. rendered MP4 across `16:9` and `2.39:1` inputs | Unit math suite + Playwright frame-alignment check |
| **Large-Archive Responsiveness** | `< 16 ms` frame budget on 500-shot EDL timeline scrub and canvas repaint | Vitest benchmark + Playwright performance trace |
| **Resilience** | Upload survives simulated chunk 503 retry; SSE reconnects with `Last-Event-ID` zero duplicates; page reload recovers state cleanly | Vitest `uploader` & `sseClient` suites + Playwright reload E2E |
| **Accessibility** | `0` critical/serious `axe-core` violations; complete ingest -> audit -> override -> export via keyboard | `npm run test:e2e` (`accessibility.spec.ts`) |

### 8.6 Open Questions
1. **Virtualization Strategy for 400+ Shots (`US-09`):** Implement a zero-dependency windowed horizontal shot strip (recommended for MVP to keep bundle lean) or approve `@tanstack/react-virtual`?
2. **Client-Side Preview Update During `MANUAL_CROP` Drag:** While dragging a `MANUAL_CROP` box before clicking **Save Draft**, the client synthesizes linear keyframe interpolation locally and replaces it with server-solved `preview_path` upon `PUT /edl` response. Confirm whether `PUT /edl` should auto-save debounced (2s) or trigger only on explicit **Save Draft** / **Approve & Render** (recommended: explicit save + `sessionStorage` crash recovery to avoid noisy EDL version increments).
3. **Optional Transcript SRT Download:** Confirm whether `ExportSummaryBar` should render a secondary **Download Transcript (.srt)** link when `GET /download` includes `transcript_srt_url` (aligned with `02_global_tdd.md` Open Question #3).
4. **Alternative `flavors.design` Themes (Token-Only Swap):** Confirm `Lunear` (`https://flavors.design/f/lunear`) as the default visual system, or opt into either verified runner-up by swapping only the `@theme` block in `frontend/src/index.css`:
   - **`Polaris`** (`https://flavors.design/f/polaris`, `tier: pro`): Pure `R=G=B` achromatic greyscale (`#090909` / `#111111` / `#181818`, `#ffffff` accent, `Inter` + `Geist Mono`) closest to a DaVinci Resolve grading suite; trade-off: ships only `danger: #d94c3d` (requires custom semantic/overlay hues) and bright white pill CTAs create glare next to dark footage.
   - **`Raycats`** (`https://flavors.design/f/raycats`, `tier: free`): Keyboard-first desktop workstation (`#07080a` / `#111214`, `#222222` keycaps, `Inter` + `Geist Mono`, full semantic hues); trade-off: primary `#ff6363` crimson accent collides semantically with `FAILED` error/destructive states and requires stripping decorative light streaks around video canvases.
