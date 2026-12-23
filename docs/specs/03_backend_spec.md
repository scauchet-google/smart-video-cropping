# Smart-Cropping Engine V3 — Backend Specification

**Status:** Shipped V3 Specification (Option B Native Video Director, Control Plane & Worker Bridge)
**Source of Truth:** [02_global_tdd.md](./02_global_tdd.md)
**Companion Specs:** [01_user_stories.md](./01_user_stories.md), [02_global_tdd.md](./02_global_tdd.md), [04_frontend_spec.md](./04_frontend_spec.md)
**Target Platform:** First-Party Google Cloud Platform (GCP), December 2026 Stack (`project_id = "fsa-smart-crop"`, `region = "europe-west1"`, `vertex_location = "global"`, `gcs_bucket = "fsa-smart-crop"`, Python 3.13+, FastAPI on Cloud Run Service, Cloud Run Jobs with Startup CPU Boost, Cloud Workflows, Cloud SQL PostgreSQL, Private GCS, Vertex AI `gemini-helium` primary / `gemini-4-hydrogen` fallback)

---

## 1. Objective & User Story Traceability

This specification defines the complete server-side implementation of Smart-Cropping Engine V3 using **Option B (Native Vertex AI `gemini-helium` Video Understanding + 4×3 midpoint reference grids from `midpoints.zip`)**:

1. **Stateless Control Plane (`backend/app/`)**: Authenticated FastAPI service on Cloud Run managing job lifecycle, per-tenant rate limiting, resumable GCS upload signing, allowlisted demo catalog, Air Gap EDL versioning, PostgreSQL/SQLite-backed SSE progress streaming, and Cloud Workflows dispatch.
2. **Decoupled Media & AI Worker Plane (`backend/worker/`)**: Single-container Cloud Run Jobs CLI executing Stage 0 normalization, `<= 60 s` uncut subdivision, single-handle NumPy active-rect + `midpoints.zip`, and conditional `480p` `analysis_proxy.mp4` (`stage0_probe.py`), Stage 2 native `gemini-helium` Video Direction with `google-genai 3.12.0` `content_layers`, `TRANSCRIPT` pre-pass, chapter checkpoints, and real `CostMetrics` (`stage2_video_director.py`), Stage 3 per-shot non-causal camera solving with synthetic-boundary Hermite continuity (`stage3_camera.py`), and Stage 4 single-pass FFmpeg-OpenCV-FFmpeg compositing (`stage4_compositor.py`, `map_reduce.py`: fast-path `<= 600s` or shot-aligned `--tasks=N` Map-Reduce `> 600s`).
3. **Cloud Workflows Orchestration (`backend/workflows/`)**: Two decoupled workflows (`analysis_workflow.yaml` and `render_workflow.yaml`) separated by the immutable Air Gap (`track_registry.json` + versioned `edl_v{N}.json`) for `$0` idle HITL audit cost and `$0` AI re-render cost.

### Mandatory Exclusions
- **No Cloud Video Intelligence API**: Deprecated September 14, 2026 and shuts down permanently September 14, 2027. Do not import `google-cloud-videointelligence`.
- **No Retired Option A Dependencies (`mediapipe`, `google-cloud-speech`)**: Retired after Milestone 1 live QA proved Option B (native Gemini video+audio + 4×3 reference grids) delivers superior editorial framing, ~2× lower latency, and lower TCO without local ML model bloat or separate STT calls.
- **No `gemini-2.*` or `gemini-3.*` Models**: Forbidden by `Settings` (`forbidden_models = ("videointelligence", "gemini-2.", "gemini-3.")`). Use `gemini-helium` primary with `gemini-4-hydrogen` fallback only.
- **No FFmpeg `-filter_script:v` or `av_expr` strings**: `-filter_script:v` was removed in FFmpeg 8+/9+ and `av_expr` crashes at `>= 96` keyframes.
- **No Cloud Transcoder API for reframing**: Supports only static job-level `PreprocessingConfig.Crop` and cannot execute dynamic per-frame or multi-layout reframing.
- **No FastAPI video reverse proxy**: All media bytes flow directly between browser and Private GCS via IAM `signBlob` V4 signed URLs.

### User Story Traceability (`US-01` – `US-14`)

| Story | Backend Ownership (Modules, Routes, Workflows) | Automated Verification Gate |
|---|---|---|
| `US-01` | `api/v1/jobs.py` (`POST /jobs`, `POST /upload-complete`, `POST /cancel`), `services/gcs_signer.py` | API contract test: MIME/size bounds (`10 GiB`), GCS magic-byte check, `PENDING_UPLOAD -> QUEUED_ANALYSIS` |
| `US-02` | `api/v1/demos.py` (`GET /demos`), `models/contracts.py` (`ContentPreset`, `SmoothingPreset`, `wide_fallback`, `TargetAspect`, `BillingTier`) | Unit + API test verifying presets persist to `jobs` and flow into Stages 2 and 3 |
| `US-03` | `api/v1/events.py` (`GET /events` SSE + `Last-Event-ID`), `api/v1/jobs.py` (`POST /cancel`, `POST /retry`), `services/orchestrator.py`, `services/local_runtime.py` | SSE replay test, Cloud Workflows cancel mock test, Stage 0 checkpoint retry test |
| `US-04` | `api/v1/edl.py` (`GET /edl`), `services/gcs_signer.py`, `worker/stages/stage3_camera.py` (`preview_path`) | Fresh 15-min V4 GET URL test; `preview_path` matches Stage 4 rendered pixel rects (`<= 2 px`) |
| `US-05` | `workflows/analysis_workflow.yaml`, `worker/stages/stage2_video_director.py` (4×3 reference grid, `needs_review`, `review_reasons`) | Unit tests for 4×3 anchor grid, `[0..1000]` -> `NormalizedBox`, `SPLIT_SCREEN_2UP` guard, timeout fallback |
| `US-06` | `api/v1/edl.py` (`PUT /edl` w/ `If-Match`), `models/contracts.py` (all 6 `FramingMode`s, `ManualCropKeyframe`), `stage3_camera.py` | `409 Conflict` on stale `If-Match`, `422` on invalid mode/split/merge, `extra="forbid"` security test |
| `US-07` | `api/v1/jobs.py` (`POST /render`, `GET /download`), `workflows/render_workflow.yaml`, `stage4_compositor.py` | `ffprobe` test (`1080x1920`, `yuv420p`, `bt709`, `+faststart`, AAC); `Content-Disposition` filename check |
| `US-08` | `api/v1/jobs.py` (allows `COMPLETED -> QUEUED_RENDER`), `db/models.py` (`last_good_render_id`), `render_workflow.yaml` | Integration test confirming `0` `analysis-workflow` calls on re-render and preserved `last_good_render_id` |
| `US-09` | `workflows/render_workflow.yaml` (`> 600s` branch), `worker/map_reduce.py` (`--tasks=N` Map + lossless concat Reduce) | 12-min synthetic `N=3` Map-Reduce test asserting exact frame parity and `< 20 ms` A/V drift |
| `US-10` | `worker/stages/stage0_probe.py` (`ffprobe`, `PySceneDetect`, `cropdetect`), `stage4_compositor.py` (HDR->BT.709, VFR->CFR, silent audio) | 10-case live FFmpeg synthetic golden test suite |
| `US-11` | `api/v1/jobs.py` (`GET /jobs` cursor pagination, `DELETE /jobs/{id}`), `api/v1/edl.py` (fresh V4 GET signing), `db/repository.py` | DB pagination/filter/soft-delete tests + expired-URL regeneration test across restarts |
| `US-12` | `core/auth.py` (IAP `ES256` / OIDC `RS256`), `core/rate_limit.py` (`429`), `core/config.py` (strict CORS), `db/repository.py`, `stage4_compositor.py` (`-protocol_whitelist`) | Security regression suite: `401` unauth / `alg: none` / expired JWT, `404` cross-tenant, `429` rate limit, SSRF rejection |
| `US-13` | `api/v1/health.py` (`/healthz`, `/readyz`), `db/models.py` (`render_runs` idempotency), `worker/db_reporter.py` | Readiness DB/GCS failure test (`503`), duplicate `Idempotency-Key` test, worker lifecycle sync tests |
| `US-14` | `worker/stages/stage2_video_director.py` (`cost_metrics`), `worker/db_reporter.py`, `api/v1/jobs.py` (quotas `413`/`429`), `worker/cli.py` (`finally:` scratch purge) | Cost metering unit test, quota enforcement test, AST guard forbidding Video Intelligence / MediaPipe / Speech |

---

## 2. 1P GCP Tech Stack & `backend/pyproject.toml`

### Runtime Stack

| Layer | Technology | Purpose |
|---|---|---|
| Language & Package Manager | Python `>=3.12,<3.14` (Docker `3.13`), `uv` | Fast deterministic builds, modern typing, strict lockfile |
| API & Validation | `fastapi`, `uvicorn[standard]`, `pydantic>=2.12`, `pydantic-settings` | Stateless REST + SSE Control Plane, strict schema validation |
| Database | `sqlalchemy[asyncio]>=2.0.46`, `aiosqlite`, `asyncpg` | Cloud SQL PostgreSQL in GCP; SQLite WAL locally |
| 1P GCP Clients | `google-genai>=3.4.0,<4.0.0` (locked `3.12.0`), `google-cloud-storage`, `google-cloud-workflows`, `google-cloud-run`, `google-auth`, `requests` | Vertex AI `gemini-helium` / `gemini-4-hydrogen` (`VideoMetadataContentLayer`, `MediaProcessing.STATIC`), Private GCS + IAM `signBlob`, Workflows, Cloud Run Jobs, JWKS/IAP verification |
| Media & Signal Processing | `scenedetect`, `opencv-python-headless`, `scipy`, `numpy`, `pillow`, `pyyaml`, system `ffmpeg`/`ffprobe` (`>=7.0`, tested on `9.x`) | Stage 0 probing/cuts, 4×3 reference grids, Stage 3 non-causal solver, Stage 4 single-pass pipe compositor |
| Quality & Testing | `ruff`, `mypy`, `pytest`, `pytest-asyncio`, `httpx`, `types-pyyaml`, `types-requests` | Linting, formatting, strict static typing, async API and live media tests |

### Exact `backend/pyproject.toml`

```toml
[project]
name = "smart-cropping-backend"
version = "3.0.0"
description = "Smart-Cropping Engine V3 Control Plane and Media/AI Worker Plane"
readme = "README.md"
requires-python = ">=3.12,<3.14"
dependencies = [
    "aiosqlite>=0.21.0",
    "asyncpg>=0.30.0",
    "fastapi>=0.129.0",
    "google-auth>=2.38.0",
    "google-cloud-run>=0.10.0",
    "google-cloud-storage>=3.9.0",
    "google-cloud-workflows>=1.16.0",
    "google-genai>=3.4.0,<4.0.0",
    "numpy>=2.2.0",
    "opencv-python-headless>=4.11.0",
    "pillow>=11.1.0",
    "pydantic>=2.12.0",
    "pydantic-settings>=2.8.0",
    "python-dotenv>=1.0.1",
    "pyyaml>=6.0.2",
    "requests>=2.32.0",
    "scenedetect>=0.6.5",
    "scipy>=1.15.0",
    "sqlalchemy[asyncio]>=2.0.46",
    "uvicorn[standard]>=0.41.0",
]

[dependency-groups]
dev = [
    "httpx>=0.28.1",
    "mypy>=1.15.0",
    "pre-commit>=4.5.1",
    "pytest>=8.3.5",
    "pytest-asyncio>=0.25.3",
    "ruff>=0.15.2",
    "types-pyyaml>=6.0.12.20250402",
    "types-requests>=2.32.0.20250328",
]

[tool.ruff]
line-length = 100
target-version = "py313"

[tool.ruff.lint]
select = ["E", "W", "F", "I", "C4", "B", "UP", "SIM", "S", "ASYNC"]
ignore = ["S101"]

[tool.ruff.lint.per-file-ignores]
"tests/**/*.py" = ["S105", "S106", "S603", "S607"]

[tool.ruff.format]
quote-style = "double"
indent-style = "space"

[tool.mypy]
python_version = "3.13"
strict = true
warn_unused_ignores = true
disallow_untyped_defs = true
plugins = ["pydantic.mypy"]

[[tool.mypy.overrides]]
module = [
    "cv2.*",
    "scenedetect.*",
    "scipy.*",
    "google.cloud.*",
]
ignore_missing_imports = true

[tool.pytest.ini_options]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"
pythonpath = ["."]
testpaths = ["tests"]
markers = [
    "unit: fast pure-Python tests with zero cloud or ffmpeg dependencies",
    "api: FastAPI contract and security tests on SQLite WAL",
    "media: live FFmpeg synthetic golden suite",
]
```

---

## 3. Executable Commands

Run all commands from `backend/` unless noted. During local development and tests, servers listen **only** on `127.0.0.1` / `localhost` (or ASGI `httpx.ASGITransport`), never `0.0.0.0`.

```bash
# 1. Environment bootstrap (Python 3.13 + uv)
uv sync --all-groups

# 2. Run Control Plane API locally (SQLite WAL default; dev_bypass allowed ONLY when ENVIRONMENT=local)
ENVIRONMENT=local AUTH_MODE=dev_bypass DATABASE_URL="sqlite+aiosqlite:///./smart_crop_local.db" \
  uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# 3. Run Option B Worker CLI locally (end-to-end or stage-by-stage)
uv run python -m worker.cli run-local --input sample.mp4 --output out.mp4 --preset AUTO_DIRECTOR
uv run python -m worker.cli stage0 --job-id "$JOB_ID" --input "gs://fsa-smart-crop/raw/t/j/source.mp4" --upload-gcs
uv run python -m worker.cli stage2 --job-id "$JOB_ID" --input "gs://fsa-smart-crop/raw/t/j/source.mp4" \
  --source-gcs-uri "gs://fsa-smart-crop/raw/t/j/source.mp4" --from-gcs --upload-gcs
uv run python -m worker.cli render-single --job-id "$JOB_ID" --render-run-id "$RUN_ID" \
  --edl-version 1 --input "gs://fsa-smart-crop/raw/t/j/source.mp4" \
  --output-gcs-uri "gs://fsa-smart-crop/outputs/t/$JOB_ID/$RUN_ID/final.mp4" --from-gcs

# Local Map-Reduce simulation (2 map tasks + 1 reduce task)
CLOUD_RUN_TASK_INDEX=0 CLOUD_RUN_TASK_COUNT=2 \
  uv run python -m worker.cli render-map --job-id "$JOB_ID" --render-run-id "$RUN_ID" --edl-version 1 --input sample.mp4
CLOUD_RUN_TASK_INDEX=1 CLOUD_RUN_TASK_COUNT=2 \
  uv run python -m worker.cli render-map --job-id "$JOB_ID" --render-run-id "$RUN_ID" --edl-version 1 --input sample.mp4
uv run python -m worker.cli render-reduce --job-id "$JOB_ID" --render-run-id "$RUN_ID" --edl-version 1 --input sample.mp4 --output final.mp4

# 4. Lint, format check, static type check, workflow YAML check, and tests (CI gate)
uv run ruff check app worker tests
uv run ruff format --check app worker tests
uv run mypy app worker
uv run python -c "import yaml, pathlib; [yaml.safe_load(p.read_text()) for p in pathlib.Path('workflows').glob('*.yaml')]"
uv run pytest -v

# 5. Build unified non-root multi-stage container image
docker build -f Dockerfile -t "europe-west1-docker.pkg.dev/fsa-smart-crop/smartcrop/backend:$TAG" .

# 6. Deploy Cloud Workflows (europe-west1)
gcloud workflows deploy analysis-workflow \
  --project=fsa-smart-crop --location=europe-west1 --source=workflows/analysis_workflow.yaml \
  --service-account="sa-workflows@fsa-smart-crop.iam.gserviceaccount.com"
gcloud workflows deploy render-workflow \
  --project=fsa-smart-crop --location=europe-west1 --source=workflows/render_workflow.yaml \
  --service-account="sa-workflows@fsa-smart-crop.iam.gserviceaccount.com"

# 7. Deploy Control Plane (Cloud Run Service) and Worker Plane (Cloud Run Jobs)
gcloud run deploy smartcrop-api \
  --project=fsa-smart-crop --region=europe-west1 \
  --image="europe-west1-docker.pkg.dev/fsa-smart-crop/smartcrop/backend:$TAG" \
  --service-account="sa-control-plane@fsa-smart-crop.iam.gserviceaccount.com" \
  --cpu=2 --memory=2Gi --min-instances=0 --max-instances=10 --no-allow-unauthenticated

gcloud run jobs deploy stage0-probe \
  --project=fsa-smart-crop --region=europe-west1 \
  --image="europe-west1-docker.pkg.dev/fsa-smart-crop/smartcrop/backend:$TAG" \
  --service-account="sa-analysis-worker@fsa-smart-crop.iam.gserviceaccount.com" \
  --cpu=4 --memory=8Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
  --command="python" --args="-m,worker.cli,stage0"

gcloud run jobs deploy stage2-video-director \
  --project=fsa-smart-crop --region=europe-west1 \
  --image="europe-west1-docker.pkg.dev/fsa-smart-crop/smartcrop/backend:$TAG" \
  --service-account="sa-analysis-worker@fsa-smart-crop.iam.gserviceaccount.com" \
  --cpu=2 --memory=4Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
  --command="python" --args="-m,worker.cli,stage2"

gcloud run jobs deploy stage3-4-render-map \
  --project=fsa-smart-crop --region=europe-west1 \
  --image="europe-west1-docker.pkg.dev/fsa-smart-crop/smartcrop/backend:$TAG" \
  --service-account="sa-render-worker@fsa-smart-crop.iam.gserviceaccount.com" \
  --cpu=4 --memory=8Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
  --command="python" --args="-m,worker.cli,render-map"

gcloud run jobs deploy stage4-render-reduce \
  --project=fsa-smart-crop --region=europe-west1 \
  --image="europe-west1-docker.pkg.dev/fsa-smart-crop/smartcrop/backend:$TAG" \
  --service-account="sa-render-worker@fsa-smart-crop.iam.gserviceaccount.com" \
  --cpu=4 --memory=8Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
  --command="python" --args="-m,worker.cli,render-reduce"
```

---

## 4. Project Directory Structure

```text
backend/
├── Dockerfile                          # Unified multi-stage non-root Python 3.13 + FFmpeg + uv image
├── pyproject.toml
├── uv.lock
├── README.md
├── workflows/
│   ├── analysis_workflow.yaml          # 2-step Option B: stage0 -> stage2 (--sync-db, --tenant-id, mark-failed)
│   └── render_workflow.yaml            # <=600s render-single vs >600s render-map + render-reduce (--sync-db, mark-failed)
├── app/
│   ├── __init__.py
│   ├── main.py                         # create_app() factory + lazy ASGI `app`, CORS, SecurityHeadersMiddleware, lifespan shutdown
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py                   # Typed Settings (pydantic-settings) incl. local_storage_dir, local_skip_ai, local_base_url
│   │   ├── auth.py                     # IAP (ES256) / OIDC (RS256) JWT verification -> AuthPrincipal
│   │   ├── rate_limit.py               # Per-tenant sliding-window rate limiter (429 + Retry-After)
│   │   └── security_headers.py         # SecurityHeadersMiddleware (nosniff, DENY, no-referrer, no-store on /api/*)
│   ├── db/
│   │   ├── __init__.py
│   │   ├── session.py                  # AsyncEngine + SQLite WAL/FK pragma listener + init_db + get_db_session
│   │   ├── models.py                   # SQLAlchemy ORM: JobRow, EdlVersionRow, RenderRunRow, JobEventRow
│   │   └── repository.py               # Tenant-scoped CRUD, ALLOWED_TRANSITIONS, optimistic locking, bridge helpers, SSE events
│   ├── models/
│   │   ├── __init__.py
│   │   └── contracts.py                # Locked enums, MediaManifest, TrackRegistry, FramingPlan, REST & SSE DTOs
│   ├── services/
│   │   ├── __init__.py
│   │   ├── demo_catalog.py             # Server-allowlisted demo_id -> sample/...
│   │   ├── gcs_signer.py               # IAM signBlob V4 signed PUT/GET + GCS magic-byte & JSON artifact I/O
│   │   ├── orchestrator.py             # CloudWorkflowsOrchestrator + InMemoryRecordingOrchestrator
│   │   └── local_runtime.py            # LocalDiskStorageService (HMAC tokens) + LocalSubprocessOrchestrator (Milestone 2.5)
│   └── api/
│       ├── __init__.py
│       └── v1/
│           ├── __init__.py
│           ├── deps.py                 # FastAPI DI providers (DB session, Settings, Auth, RateLimiter, Services)
│           ├── health.py               # GET /healthz, GET /readyz
│           ├── demos.py                # GET /demos
│           ├── jobs.py                 # POST/GET/DELETE /jobs, /upload-complete, /render, /download, /retry, /cancel
│           ├── edl.py                  # GET/PUT /jobs/{job_id}/edl (If-Match, Stage 3 preview solve)
│           ├── events.py               # GET /jobs/{job_id}/events (SSE + Last-Event-ID)
│           └── local_storage.py        # Local-only GCS-compatible resumable upload/download router (never mounted in staging/prod)
├── worker/
│   ├── __init__.py
│   ├── cli.py                          # Entrypoint: run-local, stage0, stage2, render-single, render-map, render-reduce, mark-failed
│   ├── db_reporter.py                  # Transactional DB + SSE status/progress/failure reporter (--sync-db, Milestone 2.5)
│   ├── map_reduce.py                   # Shot-aligned chunk planner, ChunkManifest, CLOUD_RUN_TASK_INDEX, safe_resolve_path
│   └── stages/
│       ├── __init__.py
│       ├── stage0_probe.py             # ffprobe, PySceneDetect (<=60s splits), NumPy active-rect + midpoints.zip, conditional 480p proxy
│       ├── stage2_video_director.py    # Option B: midpoints.zip 4x3 grid + Vertex AI gemini-helium (content_layers, checkpoints) + fallback
│       ├── stage3_camera.py            # Per-shot non-causal CameraPathSolver (6 FramingModes + synthetic-boundary Hermite blend)
│       └── stage4_compositor.py        # Single-pass FFmpeg decode -> OpenCV/NumPy -> FFmpeg encode + concat
└── tests/
    ├── conftest.py
    ├── unit/
    │   ├── test_contracts_and_config.py
    │   ├── test_camera_and_ai.py       # Camera solver + AST guard (no videointelligence/mediapipe/speech)
    │   ├── test_video_director.py      # Option B director, 4x3 grid, timeout fallback, validation
    │   ├── test_long_video_slicing.py  # Content layers, TRANSCRIPT pre-pass, chapter checkpoints, CostMetrics, sub-windowing
    │   ├── test_stage0_and_stage3_long_video.py # <=60s subdivision, midpoints.zip, 480p proxy, synthetic-boundary Hermite blend
    │   ├── test_db_repository.py       # Tenant isolation, state machine, optimistic EDL lock, idempotency, SSE replay
    │   ├── test_bridge_and_local_runtime.py # HMAC LocalDiskStorageService, db_reporter lifecycle, mark-failed
    │   └── test_map_reduce_and_cli.py
    ├── api/
    │   ├── __init__.py
    │   ├── test_api_contracts.py       # Full 15-endpoint REST + SSE + Air Gap contract suite
    │   ├── test_e2e_worker_bridge.py   # Real chunked upload -> worker.cli subprocesses -> PUT /edl -> render -> ffprobe E2E
    │   └── test_security_boundaries.py # IAP/OIDC alg:none/exp, tenant 404, 429 rate limit, SSRF, headers, prod route guard
    └── media/
        └── test_golden_ffmpeg.py       # 10-case live FFmpeg golden verification suite
```

---

## 5. Code Style & Concrete Reference Snippets

### Style Rules
- Use `from __future__ import annotations`, full PEP 484 type hints, and `pydantic` v2 `ConfigDict(extra="forbid")` on all request DTOs.
- Inject all external clients (GCS, Vertex AI, Workflows, DB session) via constructor or FastAPI `Depends()`; never instantiate SDK clients inside route handlers.
- Wrap all blocking SDK/CPU calls invoked from `async def` routes in `asyncio.to_thread(...)`; never use deprecated `asyncio.get_event_loop()`.
- Always use `try ... finally` (or `tempfile.TemporaryDirectory`) to purge local scratch files under `/tmp/smartcrop/{job_id}/`.

### 5.1 Typed Configuration (`backend/app/core/config.py`)

```python
from __future__ import annotations

from typing import Literal
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: Literal["local", "staging", "prod"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    database_url: str = "sqlite+aiosqlite:///./smart_crop_local.db"

    # GCP Infrastructure (MVP defaults: fsa-smart-crop, europe-west1, global Vertex AI)
    gcp_project: str = "fsa-smart-crop"
    gcp_region: str = "europe-west1"
    vertex_location: str = "global"
    gcs_bucket: str = "fsa-smart-crop"
    raw_bucket: str = "fsa-smart-crop"
    artifacts_bucket: str = "fsa-smart-crop"
    outputs_bucket: str = "fsa-smart-crop"
    signing_service_account_email: str = ""

    # Cloud Workflows & Local Subprocess Runtime
    analysis_workflow_name: str = "analysis-workflow"
    render_workflow_name: str = "render-workflow"
    workflow_mode: Literal["cloud_workflows", "local_subprocess"] = "local_subprocess"
    local_storage_dir: str = "./.local_data"
    local_skip_ai: bool = False
    local_base_url: str = "http://127.0.0.1:8000"

    # Vertex AI (1P Stack — Option B Native Video Director)
    gemini_model: str = "gemini-helium"
    gemini_fallback_model: str = "gemini-4-hydrogen"

    # Security & Quotas
    auth_mode: Literal["iap", "oidc", "dev_bypass"] = "dev_bypass"
    iap_audience: str = ""
    oidc_issuer: str = ""
    oidc_audience: str = ""
    allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    max_upload_bytes: int = 10 * 1024**3  # 10 GiB
    max_duration_sec: int = 4 * 3600
    max_active_jobs_per_tenant: int = 5
    rate_limit_rpm: int = 120
    signed_url_ttl_minutes: int = 15
    upload_url_ttl_minutes: int = 60

    # Pipeline Tuning
    map_reduce_threshold_sec: int = 600
    map_chunk_target_sec: int = 300
    max_map_tasks: int = 24
    director_concurrency: int = 8
    max_shot_duration_sec: float = 60.0
    analysis_proxy_threshold_bytes: int = 1_800 * 1024 * 1024  # 1887436800 (~1.8 GiB)
    transcript_prepass_min_duration_sec: int = 300
    enable_content_layers: bool = True

    @field_validator("allowed_origins")
    @classmethod
    def reject_wildcard_origin(cls, origins: list[str]) -> list[str]:
        if any(o.strip() == "*" for o in origins):
            raise ValueError("Wildcard CORS origin '*' is forbidden.")
        return origins

    @model_validator(mode="after")
    def validate_safety_invariants(self) -> Settings:
        if self.environment != "local":
            if self.auth_mode == "dev_bypass":
                raise ValueError("auth_mode='dev_bypass' is allowed only when environment='local'.")
            if self.auth_mode == "iap" and not self.iap_audience:
                raise ValueError("iap_audience is required when auth_mode='iap' outside local.")
            if self.auth_mode == "oidc" and not self.oidc_audience:
                raise ValueError("oidc_audience is required when auth_mode='oidc' outside local.")
        forbidden_models = ("videointelligence", "gemini-2.", "gemini-3.")
        for candidate in (self.gemini_model, self.gemini_fallback_model):
            lower = candidate.lower()
            if any(prefix in lower for prefix in forbidden_models):
                raise ValueError(f"Deprecated model '{candidate}' is forbidden in V3.")
        return self
```

### 5.2 IAM `signBlob` V4 Signed URLs (`backend/app/services/gcs_signer.py`)

Works on Cloud Run Workload Identity without static service account JSON keys.

```python
from __future__ import annotations

import asyncio
from datetime import timedelta
import google.auth
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.cloud import storage

from app.core.config import Settings


class GcsSignerService:
    def __init__(self, settings: Settings, client: storage.Client | None = None) -> None:
        self._settings = settings
        self._client = client or storage.Client(project=settings.gcp_project)

    def _signing_kwargs(self) -> dict[str, str]:
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        credentials.refresh(GoogleAuthRequest())
        sa_email = (
            self._settings.signing_service_account_email
            or getattr(credentials, "service_account_email", "")
        )
        if not sa_email or not credentials.token:
            raise RuntimeError("Missing service account identity for IAM signBlob signing.")
        return {"service_account_email": sa_email, "access_token": credentials.token}

    async def sign_resumable_upload_url(
        self, object_path: str, content_type: str, declared_bytes: int
    ) -> tuple[str, dict[str, str]]:
        signed_headers = {
            "x-goog-resumable": "start",
            "x-goog-content-length-range": f"1,{declared_bytes}",
        }
        client_headers = {**signed_headers, "Content-Type": content_type}

        def _sign() -> str:
            blob = self._client.bucket(self._settings.raw_bucket).blob(object_path)
            return blob.generate_signed_url(
                version="v4",
                expiration=timedelta(minutes=self._settings.upload_url_ttl_minutes),
                method="POST",
                content_type=content_type,
                headers=signed_headers,
                **self._signing_kwargs(),
            )

        url = await asyncio.to_thread(_sign)
        return url, client_headers

    async def sign_get_url(
        self, bucket_name: str, object_path: str, download_filename: str | None = None
    ) -> str:
        def _sign() -> str:
            blob = self._client.bucket(bucket_name).blob(object_path)
            disposition = (
                f'attachment; filename="{download_filename}"' if download_filename else None
            )
            return blob.generate_signed_url(
                version="v4",
                expiration=timedelta(minutes=self._settings.signed_url_ttl_minutes),
                method="GET",
                response_disposition=disposition,
                **self._signing_kwargs(),
            )

        return await asyncio.to_thread(_sign)
```

### 5.3 Option B Vertex AI `gemini-helium` Native Video Call (`backend/worker/stages/stage2_video_director.py`)

Honors every verified `gemini-helium` / `google-genai 3.12.0` invariant:
- Primary model `gemini-helium` with `gemini-4-hydrogen` fallback (`gemini-2.*` and `gemini-3.*` forbidden).
- `thinking_level=types.ThinkingLevel.MEDIUM` (zero `thinking_budget`, zero `MINIMAL`, zero `temperature`/`top_p`/`top_k`).
- `response_json_schema=VideoDirectorChapterOutput.model_json_schema()`, `max_output_tokens=16384`, and per-chapter `genai.Client` with `http_options=types.HttpOptions(timeout=120_000)`.
- Direct `gs://` `FileData` (resolved to `analysis_proxy_gcs_uri` when present) + integer-aligned `VideoMetadata(start_offset, end_offset, fps, content_layers=...)` + `MediaProcessing.STATIC` on sliced calls + 4×3 midpoint reference grid loaded from `midpoints.zip` at `MEDIA_RESOLUTION_HIGH` (zero Stage 2 source video download).
- Optional whole-video `TRANSCRIPT` pre-pass (`>= 300 s`) producing `GlobalContextBrief` injected into the static system prompt prefix for implicit prompt caching across chapters.
- Parallel chapter execution (`director_concurrency = 8`, `as_completed`) with atomic `ChapterCheckpoint` files (`artifacts/{job_id}/chapters/ch_XXXX.json`), `ChapterProgressEvent` live SSE callbacks, defensive `> 60 s` legacy shot sub-windowing, and `run_gemini_video_director_with_metrics(...) -> tuple[TrackRegistry, FramingPlan, CostMetrics]`.

```python
config = types.GenerateContentConfig(
    system_instruction=system_prompt_with_global_brief,
    response_mime_type="application/json",
    response_json_schema=VideoDirectorChapterOutput.model_json_schema(),
    max_output_tokens=16384,
    http_options=types.HttpOptions(timeout=120_000),
    thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
)

# content_layers=[FRAMES] for SCREEN_DEMO, SPORTS_ACTION, or silent inputs; None (FRAMES+AUDIO) otherwise.
video_part = types.Part(
    file_data=types.FileData(file_uri=effective_gcs_uri, mime_type="video/mp4"),
    video_metadata=types.VideoMetadata(
        start_offset=f"{video_start_offset}s",
        end_offset=f"{video_end_offset}s",
        fps=effective_fps,
        content_layers=chapter_content_layers,
    ),
    media_processing=types.MediaProcessing.STATIC,
    media_resolution=types.PartMediaResolution(
        level=types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM
    ),
)
grid_part = types.Part(
    inline_data=types.Blob(data=anchor_grid_jpeg, mime_type="image/jpeg"),
    media_resolution=types.PartMediaResolution(
        level=types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH
    ),
)
```

### 5.4 PostgreSQL/SQLite-Backed SSE Endpoint (`backend/app/api/v1/events.py`)

```python
@router.get("/jobs/{job_id}/events")
async def stream_job_events(
    job_id: str,
    request: Request,
    principal: AuthDep,
    repo: RepoDep,
    last_event_id_header: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    last_event_id_query: Annotated[int | None, Query(alias="last_event_id", ge=0)] = None,
    once: Annotated[bool, Query()] = False,
) -> StreamingResponse:
    try:
        await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    cursor = _resolve_cursor(last_event_id_header, last_event_id_query)
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory

    async def event_generator() -> AsyncIterator[str]:
        nonlocal cursor
        idle_ticks = 0
        while not await request.is_disconnected():
            async with session_factory() as stream_session:
                events = await JobRepository(stream_session).list_events_since(
                    job_id, after_seq=cursor, limit=50
                )
            if events:
                idle_ticks = 0
                for ev in events:
                    cursor = ev.seq
                    payload = JobEventPayload(
                        seq=ev.seq,
                        job_id=job_id,
                        event_type=ev.event_type,
                        status=JobStatus(ev.status),
                        stage=ev.stage,
                        progress_pct=ev.progress_pct,
                        message=ev.message,
                        payload=dict(ev.payload or {}),
                        created_at=ev.created_at,
                    )
                    yield f"id: {ev.seq}\nevent: {ev.event_type}\ndata: {payload.model_dump_json()}\n\n"
                    if ev.status in TERMINAL_STATUSES and ev.event_type in ("job_status", "job_error"):
                        return
                if once:
                    return
            else:
                if once:
                    yield ": keepalive\n\n"
                    return
                idle_ticks += 1
                if idle_ticks >= 30:
                    idle_ticks = 0
                    yield ": keepalive\n\n"
                await asyncio.sleep(0.5)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
```

### 5.5 Stage 3 `CameraPathSolver` & Stage 4 Pipe Compositor
Implemented and verified in Milestone 1 and upgraded for long-video continuity (`backend/worker/stages/stage3_camera.py` and `backend/worker/stages/stage4_compositor.py`):
- Per-shot non-causal `[0.0, 1.0]` solver with deadzone hysteresis (`LOCKED` `14%`, `CINEMATIC` `10%`, `RESPONSIVE` `4%`), zero-phase `scipy.signal.sosfiltfilt`, two-pass slew clamping, eye headroom (`33%` from top, `>=8%` clearance), nose-room/motion lead, and active-picture clamping. Preserves instantaneous 1-frame hard cut resets on real cuts (`is_synthetic_boundary == False`) and applies a `0.5 s` smoothstep Hermite blend across synthetic `60 s` sub-shot boundaries (`is_synthetic_boundary == True`) when consecutive framing modes match (`TRACK_SUBJECT`, `SPEAKER_CUT`, or `SPLIT_SCREEN_2UP`).
- Single-pass `O(1)`-RAM FFmpeg decode (`-protocol_whitelist file,pipe`, `-fps_mode cfr`, HDR `setparams` + `zscale` + `tonemap=hable`) -> OpenCV/NumPy sub-pixel Lanczos compositor (all 6 `FramingMode`s, `SPLIT_SCREEN_2UP` reading `NormalizedBox` `top_roi`/`bottom_roi`) -> FFmpeg `libx264` (`setsar=1:1,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv`, `-video_track_timescale 90000`, `-movflags +faststart`, `aresample=async=1:first_pts=0`).

---

## 6. API Contract, Database DDL, Cloud Workflows & Worker CLI

### 6.1 Complete REST & SSE API Contract (`/api/v1`)

All `/api/v1/*` routes require IAP/OIDC authentication (`401`), per-tenant rate limiting (`429`), security response headers, and `tenant_id` ownership (`404` on foreign tenant resources).

| Endpoint | Request Contract | Response Contract & Codes | Invariants & Error Rules |
|---|---|---|---|
| `GET /healthz` | None | `200 {"status": "ok"}` | Unauthenticated liveness probe. |
| `GET /readyz` | None | `200 {"db": "ok", "gcs": "ok"}` / `503` | Verifies `SELECT 1` on DB and GCS reachability. |
| `GET /api/v1/demos` | None | `200 {"demos": [DemoItem]}` | Server-allowlisted `sample/` catalog only; zero raw `gs://` URIs exposed. |
| `POST /api/v1/jobs` | `CreateJobRequest` (`extra="forbid"`) | `UPLOAD`: `201 CreateJobResponse` (`upload_url`, `upload_headers`, `expires_at`); `DEMO`: `202 CreateJobResponse` (`QUEUED_ANALYSIS`) | Validates MIME (`mp4/mov/webm/mkv`), `size_bytes <= 10 GiB` (`413`), active tenant jobs `< limit` (`429`). Signs `x-goog-content-length-range: 1,{declared_bytes}`. |
| `POST /api/v1/jobs/{job_id}/upload-complete` | Empty body | `202 {"job_id", "status": "QUEUED_ANALYSIS"}` | Requires `PENDING_UPLOAD` (`409`). Verifies GCS existence, `blob.size == declared_bytes`, and magic bytes (`ftyp`/`moov` at `4..8` or EBML `\x1a\x45\xdf\xa3` at `0..4`) (`422`). Launches `analysis-workflow`. |
| `GET /api/v1/jobs` | Query: `cursor?`, `limit=20` (`<=100`), `status?`, `content_preset?`, `q?` | `200 JobListResponse` | Tenant-scoped, excludes soft-deleted rows, sorted `created_at DESC`. |
| `GET /api/v1/jobs/{job_id}` | None | `200 JobDetail` | `404` if missing or wrong tenant. |
| `GET /api/v1/jobs/{job_id}/events` | Header `Last-Event-ID?`; Query `last_event_id?`, `once?` | `200 text/event-stream` (`job_status`, `stage_progress`, `job_error`, `: keepalive`) | Replays `seq > cursor`; JSON `data:` includes `event_type` and `job_id`. |
| `GET /api/v1/jobs/{job_id}/edl` | Query: `version?` | `200 EdlResponse` | Mints fresh 15-min V4 GET URLs dynamically on every call (`US-11`). |
| `PUT /api/v1/jobs/{job_id}/edl` | Header `If-Match: {edl_version}`; Body: `EdlUpdateRequest` (`extra="forbid"`) | `200 {"edl_version": v+1, "segments": [...]}` | `409` if `If-Match != active_edl_version`; `422` on invalid framing/bounds. Recomputes Stage 3 `preview_path`; never accepts `video_url`, paths, or `media_profile`. |
| `POST /api/v1/jobs/{job_id}/render` | Header `Idempotency-Key`; Body: `RenderTriggerRequest` (`extra="forbid"`) | `202 RenderTriggerResponse` (`QUEUED_RENDER`) | Allowed from `AWAITING_AUDIT`, `COMPLETED`, or `FAILED` (with `track_registry_gcs IS NOT NULL`). Duplicate `(job_id, idempotency_key)` returns existing `render_run_id`. `409` if already rendering. |
| `GET /api/v1/jobs/{job_id}/download` | Query: `render_run_id?` | `200 DownloadResponse` | Uses `render_run_id` or `last_good_render_id` (`404` if none). Sets `Content-Disposition` filename `{sanitized_title}_9x16_v{edl_version}.mp4`. |
| `POST /api/v1/jobs/{job_id}/retry` | Empty body | `202 {"job_id", "status", "resumed_from_stage"}` | Allowed only from `FAILED` (`409`). Dispatches `analysis-workflow` if `track_registry_gcs IS NULL`, else `render-workflow`. |
| `POST /api/v1/jobs/{job_id}/cancel` | Empty body | `200 {"job_id", "status": "CANCELLED"}` | Cancels `active_workflow_exec` and updates status atomically. |
| `DELETE /api/v1/jobs/{job_id}` | None | `204 No Content` | Soft-deletes (`deleted_at = NOW()`); returns `409` if `ANALYZING` or `RENDERING`. |

### 6.2 PostgreSQL / SQLite Portability (`backend/app/db/`)

Implements the exact four tables from `02_global_tdd.md` Section 5.3 (`jobs`, `edl_versions`, `render_runs`, `job_events`):
- Uses SQLAlchemy `JSON().with_variant(JSONB(), "postgresql")` for JSON columns.
- Uses `Uuid(as_uuid=True)` for UUID keys and `BigInteger().with_variant(Integer(), "sqlite")` for `job_events.seq`.
- Executes `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;` on SQLite connect.
- Enforces `ALLOWED_TRANSITIONS` + optimistic `row_version` locking on every job status change.

### 6.3 Cloud Workflows Specifications (`backend/workflows/`)

Both workflow files live under `backend/workflows/` and pass `yaml.safe_load` in CI (using strict YAML block sequences with unquoted `${...}` expressions):
- **`backend/workflows/analysis_workflow.yaml`**: Two-step Option B workflow:
  1. Checks GCS checkpoint `artifacts/{job_id}/media_manifest.json`; runs Cloud Run Job `stage0-probe` (`python -m worker.cli stage0 --job-id ${job_id} --tenant-id ${tenant_id} --input ${source_gcs_uri} --upload-gcs --sync-db`) only if absent.
  2. Runs Cloud Run Job `stage2-video-director` (`python -m worker.cli stage2 --job-id ${job_id} --tenant-id ${tenant_id} --input ${source_gcs_uri} --source-gcs-uri ${source_gcs_uri} --preset ${content_preset} --smoothing ${smoothing_preset} --aspect ${target_aspect} --from-gcs --upload-gcs --sync-db`).
  3. On `except:`, logs structured error telemetry and invokes `worker.cli mark-failed --job-id ${job_id} --tenant-id ${tenant_id} --error-code WORKFLOW_FAILED --error-message ${err.message} --sync-db` before re-raising.
- **`backend/workflows/render_workflow.yaml`**: Air Gap render workflow:
  1. Routes `duration_sec <= 600` to `render-single` (`taskCount: 1`, `--tenant-id ${tenant_id}`, `--sync-db`) on `stage3-4-render-map`.
  2. Routes `duration_sec > 600` to `render-map` (`taskCount: ${task_count}`, `--tenant-id ${tenant_id}`, `--sync-db`) on `stage3-4-render-map`, followed by `render-reduce` (`taskCount: 1`, `--tenant-id ${tenant_id}`, `--sync-db`) on `stage4-render-reduce`.
  3. On `except:`, invokes `worker.cli mark-failed --job-id ${job_id} --tenant-id ${tenant_id} --render-run-id ${render_run_id} --error-code WORKFLOW_FAILED --error-message ${err.message} --sync-db` before re-raising (preserving `last_good_render_id`).

### 6.4 Cloud Run Jobs Worker CLI & Control-Plane Bridge (`backend/worker/cli.py`, `db_reporter.py`, `local_runtime.py`)

Subcommands:
- `run-local --input <path> --output <path> [--preset ...] [--smoothing ...] [--aspect ...] [--video-fps ...] [--skip-ai] [--work-dir ...]`
- `stage0 --job-id <id> --input <path|gs://> [--tenant-id <id>] [--work-dir ...] [--local-root <dir>] [--upload-gcs] [--sync-db]`
- `stage2 --job-id <id> --input <path|gs://> [--tenant-id <id>] [--source-gcs-uri <gs://>] [--preset ...] [--smoothing ...] [--aspect ...] [--video-fps ...] [--skip-ai] [--from-gcs] [--upload-gcs] [--local-root <dir>] [--sync-db]`
- `render-single --job-id <id> --render-run-id <id> --edl-version <int> --input <path|gs://> [--tenant-id <id>] [--output <path>] [--output-gcs-uri <gs://>] [--from-gcs] [--local-root <dir>] [--sync-db]`
- `render-map --job-id <id> --render-run-id <id> --edl-version <int> --input <path|gs://> [--tenant-id <id>] [--from-gcs] [--upload-gcs] [--local-root <dir>] [--sync-db]` (reads `CLOUD_RUN_TASK_INDEX` / `CLOUD_RUN_TASK_COUNT`)
- `render-reduce --job-id <id> --render-run-id <id> --edl-version <int> --input <path|gs://> [--tenant-id <id>] [--output <path>] [--output-gcs-uri <gs://>] [--from-gcs] [--local-root <dir>] [--sync-db]`
- `mark-failed --job-id <id> --tenant-id <id> --error-code <code> --error-message <msg> [--render-run-id <id>] [--sync-db]`

**Database, Chapter Progress & Zero-Download Bridge (`worker/cli.py`, `worker/db_reporter.py`):** In `_cmd_stage2`, the worker downloads `media_manifest.json` and `midpoints.zip` first, resolves `effective_gcs_uri = manifest.analysis_proxy_gcs_uri or args.source_gcs_uri`, and skips `_stage_input_video` completely (`input_path=None`) when both exist. It syncs per-chapter checkpoints (`artifacts/{job_id}/chapters/ch_XXXX.json`) to/from GCS when `--from-gcs`/`--upload-gcs` are active. When `--sync-db` is active, each stage persists transitions, live chapter progress, real `CostMetrics`, and `JobEventRow` SSE records directly through `JobRepository`: `report_stage0_started` (`10%`), `report_stage0_complete` (`35%`), `report_stage2_started` (`45%`), `report_stage2_chapter_progress` (`46%..95%` live `as_completed`), `report_stage2_complete` (`EdlVersionRow v1` + real `CostMetrics` + `AWAITING_AUDIT`, `100%`), `report_render_started` (idempotent across concurrent Map tasks, `15%`), `report_render_complete` (`last_good_render_id` + `COMPLETED`, `100%`), and `report_failure` (on `except:` or `mark-failed`, preserving `last_good_render_id`).

**Local Subprocess Runtime (`app/services/local_runtime.py` + `app/api/v1/local_storage.py`):** When `ENVIRONMENT=local` and `WORKFLOW_MODE=local_subprocess`, `create_app()` wires `LocalDiskStorageService` (HMAC-SHA256 signed upload/download tokens, traversal guard, on-disk size/magic-byte checks), `LocalSubprocessOrchestrator` (spawns real `worker.cli` subprocesses with `--sync-db --local-root` and graceful `shutdown()`), and mounts `/api/v1/local-storage/*` for GCS-compatible resumable uploads and downloads. In `staging` and `prod`, `local_storage.router` never mounts (`404`).

---

## 7. Security Boundaries

1. **Server-Side Authentication (`US-12`):** Every `/api/v1/*` route enforces IAP (`X-Goog-IAP-JWT-Assertion`, hardcoded `ES256`, audience checked) or OIDC Bearer (`RS256`, issuer & audience checked). Reject `alg: none` and expired tokens (`exp`); permit `auth_mode="dev_bypass"` ONLY when `environment == "local"`, rejecting startup otherwise.
2. **Tenant Isolation:** Every repository query predicates `WHERE id = :job_id AND tenant_id = :tenant_id` and returns `404 Not Found` (never `403`) on cross-tenant probes.
3. **Rate Limiting & Quotas:** Per-tenant sliding-window/token-bucket middleware enforces `rate_limit_rpm` (`429 Too Many Requests`), alongside active job concurrency caps (`429`) and `10 GiB` upload bounds (`413`).
4. **Strict CORS & Security Headers:** Explicit `allowed_origins` list (wildcard `*` rejected at startup). Middleware attaches `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on all `/api/v1/*` responses.
5. **Zero SSRF & Safe Queries:** Parameterized SQLAlchemy ORM queries only; generic client error payloads (never leak SQL traces or secrets); `extra="forbid"` on all request DTOs (clients never submit `gs://` URLs or overwrite `video_url`); server-side GCS container magic-byte inspection (`ftyp`/`moov` at offset `4..8`, EBML `\x1a\x45\xdf\xa3` at `0..4`) + `blob.size == declared_bytes`.
6. **FFmpeg & Container Hardening:** Single multi-stage non-root `backend/Dockerfile` (UID `10001`), `-protocol_whitelist file,pipe` on local scratch files only, unconditional `finally:` scratch cleanup, and log redaction for `X-Goog-Signature` and `Bearer` tokens.
7. **Least-Privilege IAM:**
   - `sa-control-plane`: `roles/cloudsql.client`, `roles/workflows.invoker`, `roles/iam.serviceAccountTokenCreator` (self-only for `signBlob`), object viewer/creator on `raw/` and viewer on `artifacts/` + `outputs/`.
   - `sa-analysis-worker`: `roles/cloudsql.client`, `roles/aiplatform.user`, reader on `raw/`, writer on `artifacts/` (no Speech API role required).
   - `sa-render-worker`: `roles/cloudsql.client`, reader on `raw/` + `artifacts/`, writer on `artifacts/renders/` + `outputs/`.

---

## 8. Testing Strategy, Agent Boundaries, Success Criteria & Open Questions

### 8.1 Testing Strategy (4 Automated Suites)

| Suite | Command | Scope & Mocking |
|---|---|---|
| **1. Unit (`-m unit`)** | `uv run pytest tests/unit -v` | Zero cloud creds, zero FFmpeg. Tests config safety validators, state-machine guards, `CameraPathSolver`, Option B `stage2_video_director` (4×3 grid, `[0..1000]` normalization, `SPLIT_SCREEN_2UP` guard, timeout/fallback), `map_reduce` chunking, and AST guard forbidding `google.cloud.videointelligence`, `mediapipe`, and `google.cloud.speech` imports in `app/` and `worker/`. |
| **2. API & Security (`-m api`)** | `uv run pytest tests/api -v` | `httpx.AsyncClient(transport=ASGITransport(app=app))` on SQLite WAL + `FakeGcsSigner` + `FakeWorkflowsClient` (never binds `0.0.0.0`). Tests `401` unauth / `alg: none` / expired JWT, `404` cross-tenant isolation, `429` rate limit, security headers, `422` SSRF (`video_url`/`source_gs_url`), `413` size cap, `If-Match` `409`, `Idempotency-Key` deduplication, Air Gap re-render (`0` analysis calls), SSE `Last-Event-ID` replay, and `/readyz` `503`. |
| **3. 10-Case Synthetic Media (`-m media`)** | `uv run pytest tests/media -v` | Live FFmpeg synthetic fixtures in `tmp_path` covering rotation + SAR, VFR + `start_pts` offset, 10-bit PQ & HLG HDR -> BT.709, pillarboxed `cropdetect`, Opus/PCM/silent audio, narrow `9:20` source, 3,000-keyframe trajectory, all 6 `FramingMode`s + `+faststart`, and `N=3` Map-Reduce concat parity (`< 20 ms` A/V drift). |
| **4. Staging E2E** | Cloud Run Staging (`fsa-smart-crop`) | Full resumable upload -> `analysis-workflow` -> HITL `PUT /edl` -> `render-workflow` -> Air Gap re-render -> download; plus 60-min archive TCO verification. |

### 8.2 Engineering Boundaries (Always / Ask First / Never)

- **Always:**
  - Conform to `02_global_tdd.md` enums, GCS paths, and `NormalizedBox = {x_min, y_min, x_max, y_max}`.
  - Run `ruff check`, `ruff format --check`, `mypy`, `yaml.safe_load`, and `pytest` before finishing any backend change.
  - Validate tenant ownership on every endpoint, enforce `extra="forbid"` on request DTOs, and clean `/tmp/smartcrop/{job_id}/` in `finally:`.
  - Guarantee even output dimensions, `yuv420p`, BT.709 `setparams`, `-video_track_timescale 90000`, and `-movflags +faststart`.
- **Ask First:**
  - Changing any locked enum value, REST path, DB column, or GCS prefix from `02_global_tdd.md`.
  - Re-introducing local ML vision/STT dependencies, GPU requirements, or new managed infrastructure (e.g., Redis, GKE).
- **Never:**
  - Import or call `google.cloud.videointelligence`, `mediapipe`, `google.cloud.speech`, or any `gemini-2.*` / `gemini-3.*` model.
  - Pass `thinking_budget`, `thinking_level="MINIMAL"`, `temperature`, `top_p`, or `top_k` to `gemini-helium` or `gemini-4-hydrogen`.
  - Pass `-filter_script:v`, compiled `av_expr` strings, client-supplied URLs, or CLI bearer tokens to `ffmpeg` or `ffprobe`.
  - Overwrite intentional `null` track selections (`STATIC_CENTER` / `FIT_WIDTH_BLUR_PAD`) with a previous shot's track.
  - Bind test servers to `0.0.0.0` or allow `auth_mode="dev_bypass"` outside `environment="local"`.

### 8.3 Testable Backend Success Criteria

| Gate | Pass Bar | Measurement |
|---|---|---|
| Static Quality & YAML | `0` `ruff` errors, `0` `mypy --strict` errors, `0` deprecated/retired imports, `yaml.safe_load` passes on both workflows | CI lint/typecheck + AST guard + YAML check |
| Security Regression | `100%` pass on IAP/OIDC auth (`401`), `alg: none` rejection, cross-tenant (`404`), rate limit (`429`), SSRF (`422`), security headers, CORS startup check | `pytest tests/api` |
| Media & Mastering | `10/10` synthetic FFmpeg cases pass on FFmpeg 7/8/9+; `0` odd dimensions; `moov` before `mdat`; `< 20 ms` Map-Reduce A/V drift | `pytest tests/media` |
| Air Gap Invariant | Re-rendering after `PUT /edl` executes `0` `analysis-workflow` or `gemini-helium` calls | Integration test on `POST /render` from `COMPLETED` |
| Long-Form Performance | 60-min `1080p` archive completes Stage 3–4 Map-Reduce (`N=12`) in `< 10 min` wall clock at `<= 8 GiB` RAM/task | Staging Cloud Run Jobs benchmark |
| Cost & Telemetry | Every completed job populates `cost_metrics_json` (prompt/cached/output tokens, vCPU-s, USD); typical mixed 240-shot/hr broadcast `<= $2.26/hr` Standard (`$1.95/hr` cached) and `<= $1.36/hr` Batch/Flex (`$1.21/hr` cached) | DB assertion + live Vertex AI metering |

### 8.4 Open Questions for Implementation Sign-Off

1. **Vertex AI Batch/Flex Orchestration for `ARCHIVE` Tier:** Should `analysis_workflow.yaml` add a Vertex AI Batch Prediction LRO polling step in Milestone 4, or keep synchronous parallel chapters for the MVP pilot?
2. **Alembic vs. SQLAlchemy `init_db()`:** Milestone 2 initializes tables via `Base.metadata.create_all` (`init_db`) for rapid local SQLite WAL / Cloud SQL bootstrap; confirm whether Alembic migrations should be added before staging rollout in Milestone 4.
3. **Optional Per-Shot Thumbnail Extraction:** Should `stage0` or `stage2` persist individual shot JPEGs to `artifacts/{job_id}/thumbnails/{shot_id}.jpg` for `GET /edl` `signed_thumbnails`, or extract thumbnails on demand from the 4×3 midpoint reference grid? *(Recommended: persist individual `320×180` midpoint JPEGs during `stage0` so `GET /edl` always has instant thumbnails without waiting for Stage 2.)*
