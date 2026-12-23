# Smart-Cropping Engine V3 — Frontend (`Lunear` Unified Reframe Studio)

The Smart-Cropping Engine V3 frontend provides a dark-theme React studio for 16:9-to-9:16 video reframing. Users upload broadcast files, inspect real-time SSE progress, adjust per-shot framing, and export mastered vertical MP4 videos. The interface follows the `Lunear` design system (`#08090a` / `#0f1011` / `#161718`) with `Inter` and `Geist Mono` (`tabular-nums`) typography.

## Tech Stack

- **Core:** React `19.2`, TypeScript `5.9` (`strict`), Vite `7.3`, React Router `7.13`
- **Styling & Icons:** Tailwind CSS `4.2` (`@tailwindcss/vite`), Lucide React, `clsx`, `tailwind-merge`
- **State & Validation:** Zustand `5.0`, Zod `3.24`
- **Quality & Tests:** Biome `2.4`, Vitest `3.1`, `@testing-library/react`, `jsdom`

## Prerequisites

- Install Node.js `20+` and `npm`.
- Start the V3 backend API on `http://127.0.0.1:8000` (see `../backend/README.md`).

## Local Setup

1. Change to the `frontend/` directory:

   ```bash
   cd frontend
   ```

2. Install dependencies:

   ```bash
   npm install
   ```

3. Start the Vite development server:

   ```bash
   npm run dev
   ```

4. Open `http://localhost:5173` in a browser.

## Environment Variables

Configure optional environment variables in `frontend/.env.local` or your shell environment.

| Variable | Default | Purpose |
|---|---|---|
| `VITE_API_BASE_URL` | `""` (same-origin) | Overrides the API origin for standalone deployments. Leave empty to use the Vite dev proxy. |
| `VITE_DEV_API_PROXY` | `http://127.0.0.1:8000` | Sets the local proxy target for `/api`, `/healthz`, and `/readyz`. |
| `VITE_ALLOWED_HOSTS` | `""` | Adds comma-separated extra hostnames to the Vite dev server allowlist alongside `localhost` and `127.0.0.1`. |

## npm Scripts

Run all commands from `frontend/`:

| Command | Action |
|---|---|
| `npm run dev` | Starts the Vite development server on port `5173`. |
| `npm run build` | Runs `tsc -b` and creates a production bundle in `dist/`. |
| `npm run preview` | Serves the production bundle in `dist/` locally. |
| `npm run typecheck` | Runs TypeScript checks (`tsc -b --noEmit`) without output files. |
| `npm run lint` | Runs Biome lint and format checks across `src/` and `vite.config.ts`. |
| `npm run lint:fix` | Applies safe Biome lint and format fixes automatically. |
| `npm run format` | Formats matching frontend files with Biome. |
| `npm run test` | Executes the 27 Vitest unit and component tests once. |
| `npm run test:watch` | Runs Vitest in interactive watch mode. |

## Routes & Core Features

- **Projects Dashboard (`/`):** Lists tenant jobs with debounced search, `JobStatus` and `ContentPreset` filters, cursor pagination, `tabular-nums` duration and EDL version readouts, settings duplication, and native `<dialog>` delete confirmation.
- **Guided Ingest (`/new`):** Validates `MP4`, `MOV`, `WebM`, and `MKV` files (`> 0` bytes and `<= 10 GiB`) on drop or selection. Probes local `<video>` metadata for resolution, aspect ratio, duration, and vertical-input warnings. Uploads directly via 8 MiB chunked resumable PUT with progress, transfer rate, ETA, retry probing, and `AbortController` cancel. Includes wired `ContentPreset`, `SmoothingPreset`, `WideFallback`, and `BillingTier` controls plus a collapsible Sample Clips drawer (`GET /api/v1/demos`).
- **Unified Reframe Studio (`/job/:jobId`):** Consolidates pipeline telemetry, editorial review, and export into one `100dvh` workspace:
  - **Progress Tab:** Streams `Last-Event-ID` SSE updates (`GET /api/v1/jobs/{job_id}/events`) with 5-second polling fallback, 4-stage milestone progress, cancellation, and stage-aware failure recovery.
  - **Edit Tab:** Pairs a single `<video>` element (`object-contain`) with HiDPI canvases (`requestVideoFrameCallback`) for a 16:9 crop overlay and live 9:16 preview across all 6 `FramingMode`s (`TRACK_SUBJECT`, `SPEAKER_CUT`, `SPLIT_SCREEN_2UP`, `FIT_WIDTH_BLUR_PAD`, `STATIC_CENTER`, `MANUAL_CROP`). Supports unmutable audio, keyboard shortcuts, scrubbable thumbnail timeline, **Needs Review** filter, Split/Merge, Undo/Redo, `sessionStorage` drafts, `If-Match` save, and `Idempotency-Key` render triggers.
  - **Export Tab:** Synchronizes the 16:9 source and rendered 9:16 MP4 on a locked master transport (`<= 33 ms` drift clamp), downloads fresh signed MP4 links (`GET /api/v1/jobs/{job_id}/download`), and offers one-click **Back to Edit** Air Gap re-renders.
- **Legacy Redirects & 404:** Redirects `/job/:jobId/audit` and `/job/:jobId/result` to `/job/:jobId`, and renders `NotFoundPage` for unknown paths.

## Source Directory Overview

```text
frontend/src/
├── api/
│   ├── schemas.ts                  # Zod schemas matching backend/app/models/contracts.py
│   └── client.ts                   # Typed fetch wrapper for all 15 REST and health endpoints
├── components/
│   ├── common/                     # StatusPill, ConfirmDialog, ErrorBoundary, ToastRegion
│   ├── ingest/                     # UploadDropzone, VideoPreflightCard, PresetSelector, SampleClipsDrawer
│   ├── layout/                     # AppLayout and Sidebar with live /readyz status probe
│   └── studio/                     # AnalysisProgressPanel, DualStageCanvas, TransportBar,
│                                   # ShotTimeline, ShotInspector, ExportComparePanel
├── lib/
│   ├── uploader.ts                 # 8 MiB aligned resumable uploader with retry and cancel
│   ├── sseClient.ts                # Fetch SSE reader with Last-Event-ID and polling fallback
│   ├── videoSync.ts                # object-contain math, O(log N) lookups, Canvas 2D renderers
│   └── utils.ts                    # Tailwind class merge helper
├── pages/                          # ProjectsDashboard, NewJobPage, ReframeStudioPage, NotFoundPage
├── store/
│   └── useStudioStore.ts           # Zustand EDL state, Undo/Redo stack, sessionStorage drafts
└── test/                           # 4 Vitest suites (27 unit and component tests)
```

## Related Documentation

- Architecture and contracts: `../docs/specs/02_global_tdd.md`
- Frontend engineering specification: `../docs/specs/04_frontend_spec.md`
- Backend setup and worker CLI: `../backend/README.md`
