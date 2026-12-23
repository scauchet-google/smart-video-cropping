# Smart-Cropping Engine V3

Smart-Cropping Engine V3 converts 16:9 horizontal video into 9:16 vertical video. The system handles interviews, multi-speaker panels, sports, screen recordings, slides, text overlays, and long broadcast archives.

## Architecture Overview

The platform separates AI analysis from final video rendering across a durable Air Gap (`track_registry.json` and versioned `edl_v{N}.json`). Editors inspect framing, override shots, and trigger new renders without repeating AI analysis.

### Pipeline Stages

1. **Stage 0 — Media Probe (`backend/worker/stages/stage0_probe.py`)**: Probes source streams with `ffprobe` and detects shot cuts with `PySceneDetect`. It splits uncut shots longer than `60 s` (`is_synthetic_boundary`) and builds `midpoints.zip` via single-handle NumPy active-rect sampling. For `.mkv` or `> 1.8 GiB` sources, it also creates a `480p` `analysis_proxy.mp4`.
2. **Stage 2 — Video Director (`backend/worker/stages/stage2_video_director.py`)**: Sends video chapters and 4x3 grids from `midpoints.zip` to Vertex AI `gemini-helium` (fallback `gemini-4-hydrogen`) without downloading the source video. It uses `MediaProcessing.STATIC`, `content_layers` (`FRAMES` on silent or visual-only presets, `TRANSCRIPT` pre-pass `>= 300 s`), chapter checkpoints (`chapters/ch_XXXX.json`), live chapter SSE progress, and real `CostMetrics`.
3. **Stage 3 — Camera Solver (`backend/worker/stages/stage3_camera.py`)**: Computes deterministic, shot-isolated trajectories in normalized `[0.0, 1.0]` space. It resets on real cuts, applies a `0.5 s` smoothstep Hermite blend across synthetic `60 s` boundaries, and clamps headroom and active bounds.
4. **Stage 4 — FFmpeg Compositor (`backend/worker/stages/stage4_compositor.py`, `backend/worker/map_reduce.py`)**: Streams normalized frames through an OpenCV/NumPy compositor into `libx264` (`1080x1920`, `yuv420p`, BT.709, `+faststart`, synced AAC). Clips longer than 10 minutes use shot-aligned Map-Reduce rendering (`--tasks=N`).

### Runtime Components

- **Control Plane (`backend/app/`)**: Stateless FastAPI service that handles IAP `ES256` or OIDC `RS256` authentication, rate limits, and SQLAlchemy state (SQLite WAL or Cloud SQL PostgreSQL). It also signs GCS V4 URLs via IAM `signBlob` and streams Server-Sent Events (`Last-Event-ID`).
- **Orchestration (`backend/workflows/`)**: Two Cloud Workflows definitions (`analysis_workflow.yaml` and `render_workflow.yaml`) run Cloud Run Jobs and keep idle audit cost at zero. Local mode uses `LocalSubprocessOrchestrator` and `LocalDiskStorageService`.
- **Lunear Reframe Studio (`frontend/`)**: React 19, TypeScript 5.9, Vite 7, and Tailwind CSS 4 web application. It provides a Projects Dashboard (`/`), Guided Ingest (`/new`), and a Unified Reframe Studio (`/job/:jobId`).

## Repository Structure

```text
smart-cropping/
├── README.md                              # Project overview and local quickstart
├── docs/
│   └── specs/
│       ├── 01_user_stories.md             # MVP user stories and acceptance criteria
│       ├── 02_global_tdd.md               # Global architecture, contracts, and TCO model
│       ├── 03_backend_spec.md             # Control Plane, worker CLI, and security spec
│       └── 04_frontend_spec.md            # Lunear Reframe Studio UI and state spec
├── backend/
│   ├── README.md                          # Backend setup, env vars, CLI, and deploy guide
│   ├── Dockerfile                         # Multi-stage non-root Python 3.13 + FFmpeg image
│   ├── pyproject.toml                     # Python dependencies, Ruff, Mypy, and Pytest config
│   ├── app/                               # FastAPI Control Plane, auth, DB, and storage adapters
│   ├── worker/                            # Media/AI stages (0, 2, 3, 4), Map-Reduce, and DB reporter
│   ├── workflows/                         # Cloud Workflows YAML definitions
│   └── tests/                             # Unit, API contract, security, E2E, and FFmpeg golden suites
├── frontend/
│   ├── README.md                          # Frontend setup, scripts, routes, and architecture
│   ├── package.json                       # React 19, Vite 7, Tailwind 4, Biome, and Vitest config
│   ├── vite.config.ts                     # Dev proxy and allowedHosts configuration
│   └── src/                               # Pages, Studio canvases, Zustand store, and Vitest tests
└── infra/
    ├── Dockerfile.studio                  # Unified 3-stage non-root Studio + API + Worker image
    ├── cloudbuild.yaml                    # Cloud Build pipeline for Artifact Registry
    ├── deploy.sh                          # Idempotent one-command GCP deployment script
    └── terraform/                         # HCL2 Terraform module for GCP provisioning
```

## Documentation

- [Backend Documentation](./backend/README.md)
- [Frontend Documentation](./frontend/README.md)
- [Terraform Infrastructure Guide](./infra/terraform/README.md)
- [User Stories Specification](./docs/specs/01_user_stories.md)
- [Global Technical Design Document](./docs/specs/02_global_tdd.md)
- [Backend Specification](./docs/specs/03_backend_spec.md)
- [Frontend Specification](./docs/specs/04_frontend_spec.md)

## Prerequisites

- **Python 3.13+** (`>=3.12,<3.14`) and `uv`
- **Node.js 20+** and `npm`
- **FFmpeg** (`ffmpeg` and `ffprobe` on `PATH`)
- **Google Cloud Project** with Vertex AI and Cloud Storage enabled (optional when you set `LOCAL_SKIP_AI=true` for offline local testing)

## Local End-to-End Quickstart

Run the backend and frontend in two separate terminals to test the full upload, analysis, audit, and render workflow on your machine.

### 1. Start the Backend API (Terminal 1)

1. Open the `backend/` directory and install dependencies:

   ```bash
   cd backend
   uv sync --all-groups
   ```

2. Start FastAPI in local subprocess mode:

   ```bash
   ENVIRONMENT=local \
   AUTH_MODE=dev_bypass \
   WORKFLOW_MODE=local_subprocess \
   LOCAL_BASE_URL=http://127.0.0.1:8000 \
   uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

3. For fully offline testing without GCP credentials, add `LOCAL_SKIP_AI=true` before `uv run`:

   ```bash
   ENVIRONMENT=local \
   AUTH_MODE=dev_bypass \
   WORKFLOW_MODE=local_subprocess \
   LOCAL_SKIP_AI=true \
   LOCAL_BASE_URL=http://127.0.0.1:8000 \
   uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

4. Open `http://127.0.0.1:8000/healthz` or `http://127.0.0.1:8000/docs` to verify the API.

### 2. Start the Frontend Studio (Terminal 2)

1. Open the `frontend/` directory and install packages:

   ```bash
   cd frontend
   npm install
   ```

2. Start the Vite development server:

   ```bash
   npm run dev
   ```

3. Open `http://localhost:5173`. Vite proxies `/api`, `/healthz`, and `/readyz` to `http://127.0.0.1:8000` by default.

### 3. Run Verification Suites

Run the backend and frontend checks from their respective directories:

```bash
cd backend && uv run ruff check app worker tests && uv run mypy app worker && uv run pytest
```

```bash
cd frontend && npm run lint && npm run typecheck && npm test
```

## Deploy to Google Cloud

Deploy the unified Studio SPA, FastAPI Control Plane, four Cloud Run Jobs, two Cloud Workflows, and Cloud SQL PostgreSQL 16 behind Direct Cloud Run IAP.

1. Run the idempotent deployment script from the repository root:

   ```bash
   GCP_PROJECT="your-gcp-project" \
   GCP_REGION="europe-west1" \
   IAP_MEMBERS="user:alice@example.com,group:editors@example.com" \
   ./infra/deploy.sh
   ```

2. Or provision the same architecture with Terraform by following [infra/terraform/README.md](./infra/terraform/README.md).

## License

This project is proprietary.
