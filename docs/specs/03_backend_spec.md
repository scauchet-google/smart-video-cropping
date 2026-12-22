# Smart-Cropping Engine V3 — Backend Specification

**Status:** Verified V3 Specification (Cross-Spec, YAML, & FFmpeg 9 Audited)
**Source of Truth:** [02_global_tdd.md](./02_global_tdd.md)
**Companion Specs:** [01_user_stories.md](./01_user_stories.md), [02_global_tdd.md](./02_global_tdd.md), [04_frontend_spec.md](./04_frontend_spec.md)
**Target Platform:** First-Party Google Cloud Platform (GCP), December 2026 Stack (Python 3.13+, FastAPI on Cloud Run Service, Cloud Run Jobs with Startup CPU Boost, Cloud Workflows, Cloud SQL PostgreSQL, Private GCS, Vertex AI `gemini-4-hydrogen`, Cloud Speech-to-Text V2 `chirp_3`, Google MediaPipe)

---

## 1. Objective & User Story Traceability

This specification defines the complete server-side implementation of Smart-Cropping Engine V3:

1. **Stateless Control Plane (`backend/app/`)**: Authenticated FastAPI service on Cloud Run managing job lifecycle, resumable GCS upload signing, allowlisted demo catalog, Air Gap EDL versioning, PostgreSQL-backed SSE progress streaming, and Cloud Workflows dispatch.
2. **Decoupled Media & AI Worker Plane (`backend/worker/`)**: Single-container Cloud Run Jobs CLI executing Stage 0 normalization/segmentation, Stage 1 local MediaPipe tracking, Stage 2 Set-of-Marks (SoM) + Vertex AI `gemini-4-hydrogen` editorial direction, Stage 3 per-shot non-causal camera solving, and Stage 4 single-pass FFmpeg-OpenCV-FFmpeg compositing (fast-path `<= 600s` or shot-aligned `--tasks=N` Map-Reduce `> 600s`).
3. **Cloud Workflows Orchestration (`backend/workflows/`)**: Two decoupled workflows (`analysis_workflow.yaml` and `render_workflow.yaml`) separated by the immutable Air Gap (`track_registry.json` + versioned `edl_v{N}.json`) for `$0` idle HITL audit cost and `$0` AI re-render cost.

### Mandatory V2 Exclusions
- **No Cloud Video Intelligence API**: Deprecated September 14, 2026 and shuts down permanently September 14, 2027. Do not import `google-cloud-videointelligence`.
- **No `gemini-2.5-flash`**: Deprecated. Use `gemini-4-hydrogen` (GA Nov 2026) with `gemini-3.8-flash` fallback only.
- **No FFmpeg `-filter_script:v` or `av_expr` strings**: `-filter_script:v` was removed in FFmpeg 8+/9+ and `av_expr` crashes at `>= 96` keyframes.
- **No Cloud Transcoder API for reframing**: Supports only static job-level `PreprocessingConfig.Crop` and cannot execute dynamic per-frame or multi-layout reframing.
- **No FastAPI video reverse proxy**: All media bytes flow directly between browser and Private GCS via IAM `signBlob` V4 signed URLs.

### User Story Traceability (`US-01` – `US-14`)

| Story | Backend Ownership (Modules, Routes, Workflows) | Automated Verification Gate |
|---|---|---|
| `US-01` | `api/v1/jobs.py` (`POST /jobs`, `POST /upload-complete`, `POST /cancel`), `services/gcs_signer.py` | API contract test: MIME/size bounds, GCS magic-byte check, `PENDING_UPLOAD -> QUEUED_ANALYSIS` |
| `US-02` | `api/v1/demos.py` (`GET /demos`), `models/schemas.py` (`ContentPreset`, `SmoothingPreset`, `wide_fallback`, `TargetAspect`, `BillingTier`) | Unit + API test verifying presets persist to `jobs` and flow into Stages 2 and 3 |
| `US-03` | `api/v1/events.py` (`GET /events` SSE + `Last-Event-ID`), `api/v1/jobs.py` (`POST /cancel`, `POST /retry`), `services/workflows_client.py` | SSE replay test, Cloud Workflows cancel mock test, stage-checkpoint retry test |
| `US-04` | `api/v1/edl.py` (`GET /edl`), `services/gcs_signer.py`, `worker/stages/stage3_solver.py` (`preview_path`) | Fresh 15-min V4 GET URL test; `preview_path` matches Stage 4 rendered pixel rects (`<= 2 px`) |
| `US-05` | `workflows/analysis_workflow.yaml`, `worker/stages/stage1_perception.py`, `stage2_director.py` (`needs_review`, `review_reasons`) | Unit tests for ASD fusion, SoM rendering, `[0..1000]` -> `NormalizedBox`, post-validation, fallback |
| `US-06` | `api/v1/edl.py` (`PUT /edl` w/ `If-Match`), `models/schemas.py` (all 6 `FramingMode`s, `ManualCropKeyframe`), `stage3_solver.py` | `409 Conflict` on stale `If-Match`, `422` on invalid mode/split/merge, `extra="forbid"` security test |
| `US-07` | `api/v1/render.py` (`POST /render`, `GET /download`), `workflows/render_workflow.yaml`, `stage4_compositor.py` | `ffprobe` test (`1080x1920`, `yuv420p`, `bt709`, `+faststart`, AAC); `Content-Disposition` filename check |
| `US-08` | `api/v1/render.py` (allows `COMPLETED -> QUEUED_RENDER`), `db/models.py` (`last_good_render_id`), `render_workflow.yaml` | Integration test confirming `0` `analysis-workflow` calls on re-render and preserved `last_good_render_id` |
| `US-09` | `workflows/render_workflow.yaml` (`> 600s` branch), `worker/stages/stage4_mapreduce.py` (`--tasks=N` Map + lossless concat Reduce) | 12-min synthetic `N=3` Map-Reduce test asserting exact frame parity and `< 20 ms` A/V drift |
| `US-10` | `worker/stages/stage0_probe.py` (`ffprobe`, `PySceneDetect`, `cropdetect`), `stage4_compositor.py` (HDR->BT.709, VFR->CFR, silent audio) | 9-case live FFmpeg synthetic golden test suite |
| `US-11` | `api/v1/jobs.py` (`GET /jobs` cursor pagination, `DELETE /jobs/{id}`), `api/v1/edl.py` (fresh V4 GET signing), `db/models.py` | DB pagination/filter/soft-delete tests + expired-URL regeneration test across restarts |
| `US-12` | `core/auth.py` (IAP/OIDC JWT), `core/config.py` (strict CORS), `db/repositories.py` (tenant scoping), `stage4_compositor.py` (`-protocol_whitelist`) | Security regression suite: `401` unauth, `404` cross-tenant, SSRF rejection on `POST /jobs` & `PUT /edl` |
| `US-13` | `api/health.py` (`/healthz`, `/readyz`), `core/logging.py` (structured JSON + trace correlation + secret redaction), `db/models.py` (`render_runs` idempotency) | Readiness DB/GCS failure test (`503`), duplicate `Idempotency-Key` test, log redaction test |
| `US-14` | `services/cost_meter.py`, `api/v1/jobs.py` (quotas `413`/`429`), `worker/cli.py` (`finally:` scratch purge) | Cost metering unit test, quota enforcement test, AST import guard forbidding Video Intelligence |

---

## 2. 1P GCP Tech Stack & `backend/pyproject.toml`

### Runtime Stack

| Layer | Technology | Purpose |
|---|---|---|
| Language & Package Manager | Python `>=3.13`, `uv` | Fast deterministic builds, modern typing, strict lockfile |
| API & Validation | `fastapi`, `uvicorn[standard]`, `pydantic>=2.12`, `pydantic-settings` | Stateless REST + SSE Control Plane, strict schema validation |
| Database & Migrations | `sqlalchemy[asyncio]>=2.0`, `asyncpg`, `aiosqlite`, `alembic` | Cloud SQL PostgreSQL in GCP; SQLite WAL locally |
| 1P GCP Clients | `google-genai`, `google-cloud-storage`, `google-cloud-speech`, `google-cloud-workflows`, `google-cloud-run`, `google-auth` | Vertex AI `gemini-4-hydrogen`, Private GCS + IAM `signBlob`, `chirp_3`, Workflows, Cloud Run Jobs |
| Media & Dense CV | `mediapipe`, `scenedetect`, `opencv-python-headless`, `scipy`, `numpy`, `pillow`, system `ffmpeg`/`ffprobe` (`>=7.0`, tested on `9.x`) | Stage 0–4 local CPU perception, SoM rendering, non-causal solver, single-pass pipe compositor |
| Quality & Testing | `ruff`, `mypy`, `pytest`, `pytest-asyncio`, `httpx` | Linting, formatting, static typing, async API and media tests |

### Exact `backend/pyproject.toml`

```toml
[project]
name = "smart-cropping-backend"
version = "3.0.0"
description = "Smart-Cropping Engine V3 Control Plane and Media/AI Worker Plane"
requires-python = ">=3.13"
dependencies = [
  "alembic>=1.14.0",
  "aiosqlite>=0.20.0",
  "asyncpg>=0.30.0",
  "fastapi>=0.129.0",
  "google-auth>=2.38.0",
  "google-cloud-run>=0.10.15",
  "google-cloud-speech>=2.31.0",
  "google-cloud-storage>=3.9.0",
  "google-cloud-workflows>=1.17.0",
  "google-genai>=1.64.0",
  "mediapipe>=0.10.21",
  "numpy>=2.2.0",
  "opencv-python-headless>=4.11.0",
  "pillow>=11.1.0",
  "pydantic>=2.12.0",
  "pydantic-settings>=2.8.0",
  "python-dotenv>=1.0.1",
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
]

[tool.ruff]
line-length = 100
target-version = "py313"

[tool.ruff.lint]
select = ["E", "W", "F", "I", "C4", "B", "UP", "SIM", "S", "ASYNC"]
ignore = ["S101"] # Allow assert in pytest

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
exclude = ["alembic/versions/"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
markers = [
  "unit: fast pure-Python tests with zero cloud or ffmpeg dependencies",
  "api: FastAPI contract and security tests on SQLite WAL",
  "media: live FFmpeg synthetic golden suite",
]
```

---

## 3. Executable Commands

Run all commands from `backend/` unless noted.

```bash
# 1. Environment bootstrap (Python 3.13 + uv)
uv sync --all-groups

# 2. Local database migration (SQLite WAL default via DATABASE_URL)
uv run alembic upgrade head

# 3. Run Control Plane API locally (hot reload, dev auth bypass ONLY when ENV=local)
ENV=local DATABASE_URL="sqlite+aiosqlite:///./local_dev.db" \
 uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --reload

# 4. Run Worker CLI locally (bypasses Cloud Workflows for local E2E testing)
uv run python -m worker.cli --job-id "$JOB_ID" --phase stage0_1
uv run python -m worker.cli --job-id "$JOB_ID" --phase stage2
uv run python -m worker.cli --job-id "$JOB_ID" --phase render_fast --render-run-id "$RUN_ID" --edl-version 1

# Local Map-Reduce simulation (2 map tasks + 1 reduce task)
CLOUD_RUN_TASK_INDEX=0 CLOUD_RUN_TASK_COUNT=2 \
 uv run python -m worker.cli --job-id "$JOB_ID" --phase render_map --render-run-id "$RUN_ID" --edl-version 1
CLOUD_RUN_TASK_INDEX=1 CLOUD_RUN_TASK_COUNT=2 \
 uv run python -m worker.cli --job-id "$JOB_ID" --phase render_map --render-run-id "$RUN_ID" --edl-version 1
uv run python -m worker.cli --job-id "$JOB_ID" --phase render_reduce --render-run-id "$RUN_ID" --edl-version 1

# 5. Lint, format check, and static type check (CI gate)
uv run ruff check app worker tests
uv run ruff format --check app worker tests
uv run mypy app worker

# 6. Test suites (CI gates)
uv run pytest -m unit -v
uv run pytest -m api -v
uv run pytest -m media -v
uv run pytest --tb=short

# 7. Build container images (non-root, bundled MediaPipe .task/.tflite weights)
docker build -f docker/Dockerfile.api -t "$REGION-docker.pkg.dev/$PROJECT/smartcrop/api:$TAG" .
docker build -f docker/Dockerfile.worker -t "$REGION-docker.pkg.dev/$PROJECT/smartcrop/worker:$TAG" .

# 8. Deploy Cloud Workflows
gcloud workflows deploy analysis-workflow \
 --location="$REGION" --source=workflows/analysis_workflow.yaml \
 --service-account="sa-workflows@$PROJECT.iam.gserviceaccount.com"
gcloud workflows deploy render-workflow \
 --location="$REGION" --source=workflows/render_workflow.yaml \
 --service-account="sa-workflows@$PROJECT.iam.gserviceaccount.com"

# 9. Deploy Control Plane (Cloud Run Service) and Worker Plane (Cloud Run Jobs)
gcloud run deploy smartcrop-api \
 --region="$REGION" --image="$REGION-docker.pkg.dev/$PROJECT/smartcrop/api:$TAG" \
 --service-account="sa-control-plane@$PROJECT.iam.gserviceaccount.com" \
 --cpu=2 --memory=2Gi --min-instances=0 --max-instances=10 --no-allow-unauthenticated

gcloud run jobs deploy stage0-1-probe-mediapipe \
 --region="$REGION" --image="$REGION-docker.pkg.dev/$PROJECT/smartcrop/worker:$TAG" \
 --service-account="sa-analysis-worker@$PROJECT.iam.gserviceaccount.com" \
 --cpu=4 --memory=8Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
 --command="python,-m,worker.cli" --args="--phase,stage0_1"

gcloud run jobs deploy stage2-editorial-director \
 --region="$REGION" --image="$REGION-docker.pkg.dev/$PROJECT/smartcrop/worker:$TAG" \
 --service-account="sa-analysis-worker@$PROJECT.iam.gserviceaccount.com" \
 --cpu=2 --memory=4Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
 --command="python,-m,worker.cli" --args="--phase,stage2"

gcloud run jobs deploy stage3-4-render-map \
 --region="$REGION" --image="$REGION-docker.pkg.dev/$PROJECT/smartcrop/worker:$TAG" \
 --service-account="sa-render-worker@$PROJECT.iam.gserviceaccount.com" \
 --cpu=4 --memory=8Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
 --command="python,-m,worker.cli" --args="--phase,render_map"

gcloud run jobs deploy stage4-render-reduce \
 --region="$REGION" --image="$REGION-docker.pkg.dev/$PROJECT/smartcrop/worker:$TAG" \
 --service-account="sa-render-worker@$PROJECT.iam.gserviceaccount.com" \
 --cpu=4 --memory=8Gi --task-timeout=3600s --max-retries=2 --startup-cpu-boost \
 --command="python,-m,worker.cli" --args="--phase,render_reduce"
```

---

## 4. Project Directory Structure

```text
backend/
├── pyproject.toml
├── uv.lock
├── .env.example
├── alembic.ini
├── alembic/
│  ├── env.py
│  └── versions/
│    └── 0001_initial_v3_schema.py
├── docker/
│  ├── Dockerfile.api         # Lightweight Python 3.13 slim Control Plane
│  └── Dockerfile.worker        # Python 3.13 + FFmpeg + OpenCV + bundled MediaPipe models
├── workflows/
│  ├── analysis_workflow.yaml     # Cloud Workflows: Stage 0-1 -> Chirp 3 -> Stage 2
│  └── render_workflow.yaml      # Cloud Workflows: Fast-path vs Map-Reduce -> Reduce
├── app/
│  ├── __init__.py
│  ├── main.py             # create_app() factory, CORS, exception handlers, lifespan
│  ├── core/
│  │  ├── config.py          # Typed Settings (pydantic-settings) with startup guards
│  │  ├── auth.py           # IAP / OIDC JWT verification -> AuthContext(tenant_id, user_id)
│  │  ├── logging.py         # Structured Cloud Logging JSON formatter + secret redactor
│  │  └── errors.py          # Typed domain errors -> RFC 7807 / structured JSON responses
│  ├── db/
│  │  ├── session.py         # AsyncEngine + async_sessionmaker (Postgres / SQLite WAL)
│  │  ├── models.py          # SQLAlchemy ORM: Job, EdlVersion, RenderRun, JobEvent
│  │  └── repositories.py       # Transactional state transitions + tenant-scoped queries
│  ├── models/
│  │  ├── enums.py          # Locked enums: JobStatus, FramingMode, ContentPreset, etc.
│  │  ├── media.py          # NormalizedBox, MediaProfile, TrackRegistry DTOs
│  │  └── schemas.py         # Request/response Pydantic models (extra="forbid" on writes)
│  ├── services/
│  │  ├── gcs_signer.py        # IAM signBlob V4 signed PUT/GET + GCS JSON artifact I/O
│  │  ├── workflows_client.py     # Cloud Workflows dispatch/cancel (+ local subprocess adapter)
│  │  ├── demo_catalog.py       # Server-allowlisted demo_id -> gs://{RAW_BUCKET}/demos/...
│  │  ├── edl_service.py       # EDL validation, split/merge, optimistic locking, preview solve
│  │  └── cost_meter.py        # Token, audio-min, vCPU-s USD estimator (US-14)
│  └── api/
│    ├── deps.py           # FastAPI DI providers (DB session, Settings, Auth, Services)
│    ├── health.py          # GET /healthz, GET /readyz
│    └── v1/
│      ├── router.py        # Aggregates v1 routers under /api/v1
│      ├── demos.py        # GET /demos
│      ├── jobs.py         # POST/GET/DELETE /jobs, /upload-complete, /retry, /cancel
│      ├── edl.py         # GET/PUT /jobs/{job_id}/edl
│      ├── render.py        # POST /jobs/{job_id}/render, GET /jobs/{job_id}/download
│      └── events.py        # GET /jobs/{job_id}/events (SSE + Last-Event-ID)
├── worker/
│  ├── __init__.py
│  ├── cli.py             # Entrypoint: --job-id, --phase, CLOUD_RUN_TASK_INDEX
│  ├── scratch.py           # /tmp/smartcrop/{job_id} TemporaryDirectory + GCS staging
│  ├── models/             # Bundled MediaPipe weights (.task / .tflite) in image
│  └── stages/
│    ├── stage0_probe.py       # ffprobe MediaProfile, PySceneDetect, cropdetect, audio.flac
│    ├── stage1_perception.py    # MediaPipe Face/Pose/Object + Kalman/Hungarian + OpenCV signals
│    ├── stage2_som.py        # 2x2 Set-of-Marks JPEG strip compositor
│    ├── stage2_director.py     # Chirp 3 ASD fusion + gemini-4-hydrogen + validation + fallback
│    ├── stage3_solver.py      # Per-shot non-causal CameraPathSolver (6 FramingModes)
│    ├── stage4_compositor.py    # Single-pass FFmpeg decode -> OpenCV/NumPy -> FFmpeg encode
│    └── stage4_mapreduce.py     # Shot-aligned chunk planner, Map (-an), Reduce (concat+mux)
└── tests/
  ├── conftest.py           # In-memory SQLite WAL, FakeGCS, FakeWorkflows, Auth fixture
  ├── unit/
  │  ├── test_state_machine.py
  │  ├── test_camera_solver.py
  │  ├── test_director_validation.py
  │  ├── test_cost_meter.py
  │  └── test_no_deprecated_imports.py
  ├── api/
  │  ├── test_jobs_and_uploads.py
  │  ├── test_edl_and_air_gap.py
  │  ├── test_sse_events.py
  │  └── test_security_boundaries.py
  └── media/
    └── test_synthetic_ffmpeg_suite.py # 9-case live FFmpeg golden verification suite
```

---

## 5. Code Style & Concrete Reference Snippets

### Style Rules
- Use `from __future__ import annotations`, full PEP 484 type hints, and `pydantic` v2 `ConfigDict(extra="forbid")` on all write payloads.
- Inject all external clients (GCS, Vertex AI, Speech-to-Text, Workflows, DB session) via constructor or FastAPI `Depends()`; never instantiate SDK clients inside route handlers or per-shot loops.
- Wrap all blocking SDK/CPU calls invoked from `async def` routes in `asyncio.to_thread(...)`; never use deprecated `asyncio.get_event_loop()`.
- Always use `try ... finally` to remove local scratch files under `/tmp/smartcrop/{job_id}/`.

### 5.1 Typed Configuration (`backend/app/core/config.py`)

```python
from __future__ import annotations

from typing import Literal
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
  model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

  env: Literal["local", "staging", "prod"] = "local"
  log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

  # Database
  database_url: str = "sqlite+aiosqlite:///./local_dev.db"

  # GCP Infrastructure (MVP defaults: project fsa-smart-crop, europe-west1, EU STT, global Vertex AI)
  gcp_project: str = "fsa-smart-crop"
  gcp_region: str = "europe-west1"
  vertex_location: str = "global"
  gcs_bucket: str = "fsa-smart-crop"
  raw_bucket: str = "fsa-smart-crop"
  artifacts_bucket: str = "fsa-smart-crop"
  outputs_bucket: str = "fsa-smart-crop"
  signer_service_account_email: str | None = None # Used with IAM signBlob on Cloud Run

  # Vertex AI & Speech-to-Text V2 (Dec 2026 1P Stack)
  director_model: str = "gemini-4-hydrogen"
  director_fallback_model: str = "gemini-3.8-flash"
  stt_model: str = "chirp_3"
  stt_location: str = "eu" # Multi-region required by Speech-to-Text V2 chirp_3 (eu for europe-west1)

  # Security & Quotas
  auth_mode: Literal["iap", "oidc", "dev_bypass"] = "iap"
  oidc_issuer: str | None = None
  oidc_audience: str | None = None
  allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
  max_upload_bytes: int = 10 * 1024 * 1024 * 1024 # 10 GiB
  max_duration_sec: int = 4 * 3600         # 4 hours
  max_active_jobs_per_tenant: int = 5
  signed_url_ttl_minutes: int = 15
  upload_url_ttl_minutes: int = 60

  # Pipeline Tuning
  map_reduce_threshold_sec: int = 600
  map_chunk_target_sec: int = 300
  max_map_tasks: int = 24
  director_concurrency: int = 4
  workflow_mode: Literal["cloud_workflows", "local_subprocess"] = "cloud_workflows"

  @field_validator("allowed_origins")
  @classmethod
  def reject_wildcard_origin(cls, origins: list[str]) -> list[str]:
    if any(o.strip() == "*" for o in origins):
      raise ValueError("Wildcard CORS origin '*' is forbidden.")
    return origins

  @model_validator(mode="after")
  def validate_prod_safety(self) -> Settings:
    if self.env != "local" and self.auth_mode == "dev_bypass":
      raise ValueError("auth_mode='dev_bypass' is permitted only when env='local'.")
    if "videointelligence" in self.director_model or self.director_model == "gemini-2.5-flash":
      raise ValueError("Deprecated models are forbidden.")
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
      self._settings.signer_service_account_email
      or getattr(credentials, "service_account_email", None)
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

### 5.3 Vertex AI `gemini-4-hydrogen` Director Call (`backend/worker/stages/stage2_director.py`)

Honors all verified Dec 2026 `gemini-4-hydrogen` invariants (`thinking_level="LOW" | "MEDIUM"`, zero `thinking_budget` / `MINIMAL` / `temperature` / `top_p` / `top_k`, implicit caching via static `>=4,096`-token `system_instruction`, direct `gs://` `VideoMetadata` escalation, and `[0..1000]` -> `NormalizedBox` conversion).

```python
from __future__ import annotations

import asyncio
import random
from google import genai
from google.genai import errors as genai_errors, types
from pydantic import BaseModel, Field

from app.models.enums import FramingMode, SmoothingPreset
from app.models.media import NormalizedBox


class GeminiBox1000(BaseModel):
  y_min: int = Field(ge=0, le=1000)
  x_min: int = Field(ge=0, le=1000)
  y_max: int = Field(ge=0, le=1000)
  x_max: int = Field(ge=0, le=1000)

  def to_normalized_box(self) -> NormalizedBox:
    return NormalizedBox(
      x_min=self.x_min / 1000.0,
      y_min=self.y_min / 1000.0,
      x_max=self.x_max / 1000.0,
      y_max=self.y_max / 1000.0,
    )


class EditorialSegmentLLM(BaseModel):
  shot_id: str
  start_time: float = Field(ge=0.0)
  end_time: float = Field(gt=0.0)
  framing_mode: FramingMode
  smoothing_preset: SmoothingPreset
  primary_track_id: int | None = None
  secondary_track_id: int | None = None
  grounded_roi: GeminiBox1000 | None = None
  protected_text_boxes: list[GeminiBox1000] = Field(default_factory=list)
  confidence: float = Field(ge=0.0, le=1.0)
  rationale: str = Field(max_length=240)


class ChapterEditorialPlan(BaseModel):
  chapter_index: int
  segments: list[EditorialSegmentLLM]


async def call_director_chapter(
  client: genai.Client,
  *,
  model: str,
  fallback_model: str,
  system_instruction: str, # Static >= 4,096-token rubric for implicit caching
  som_images: list[tuple[bytes, types.PartMediaResolutionLevel]],
  chapter_digest_json: str,
  escalate_video: tuple[str, float, float, float] | None, # (gs_uri, start_s, end_s, fps)
  complex_reasoning: bool,
  semaphore: asyncio.Semaphore,
) -> tuple[ChapterEditorialPlan, dict[str, int]]:
  contents: list[types.Part | str] = [
    types.Part(
      inline_data=types.Blob(data=img_bytes, mime_type="image/jpeg"),
      media_resolution=types.PartMediaResolution(level=res_level),
    )
    for img_bytes, res_level in som_images
  ]
  if escalate_video is not None:
    gs_uri, start_s, end_s, fps = escalate_video
    contents.append(
      types.Part(
        file_data=types.FileData(file_uri=gs_uri, mime_type="video/mp4"),
        video_metadata=types.VideoMetadata(
          start_offset=f"{start_s:.3f}s",
          end_offset=f"{end_s:.3f}s",
          fps=fps,
        ),
        media_resolution=types.PartMediaResolution(
          level=types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM
        ),
      )
    )
  contents.append(chapter_digest_json)

  # IMPORTANT: Never set thinking_budget, MINIMAL, temperature, top_p, or top_k.
  config = types.GenerateContentConfig(
    system_instruction=system_instruction,
    response_mime_type="application/json",
    response_schema=ChapterEditorialPlan,
    thinking_config=types.ThinkingConfig(
      thinking_level=(
        types.ThinkingLevel.MEDIUM if complex_reasoning else types.ThinkingLevel.LOW
      ),
    ),
  )

  active_model = model
  for attempt in range(4):
    try:
      async with semaphore:
        resp = await client.aio.models.generate_content(
          model=active_model, contents=contents, config=config
        )
      plan = (
        resp.parsed
        if isinstance(resp.parsed, ChapterEditorialPlan)
        else ChapterEditorialPlan.model_validate_json(resp.text or "")
      )
      usage = resp.usage_metadata
      tokens = {
        "input_tokens": getattr(usage, "prompt_token_count", 0) or 0,
        "output_tokens": getattr(usage, "candidates_token_count", 0) or 0,
        "cached_tokens": getattr(usage, "cached_content_token_count", 0) or 0,
      }
      return plan, tokens
    except genai_errors.APIError as exc:
      if exc.code not in (429, 500, 502, 503, 504) or attempt == 3:
        raise
      if attempt == 2:
        active_model = fallback_model # Final retry on gemini-3.8-flash
      await asyncio.sleep((2.0 ** attempt) + random.uniform(0.1, 0.6))
  raise RuntimeError("Unreachable retry exhaustion")
```

### 5.4 PostgreSQL-Backed SSE Endpoint (`backend/app/api/v1/events.py`)

```python
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from uuid import UUID
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_auth_context, get_db_session
from app.core.auth import AuthContext
from app.db.repositories import JobRepository
from app.models.enums import JobStatus

router = APIRouter(tags=["events"])
TERMINAL_STATUSES = {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}


@router.get("/jobs/{job_id}/events")
async def stream_job_events(
  job_id: UUID,
  request: Request,
  last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
  auth: AuthContext = Depends(get_auth_context),
  session: AsyncSession = Depends(get_db_session),
) -> StreamingResponse:
  repo = JobRepository(session)
  job = await repo.get_for_tenant(job_id=job_id, tenant_id=auth.tenant_id)
  if job is None:
    raise HTTPException(status_code=404, detail="Job not found")

  cursor = int(last_event_id) if (last_event_id and last_event_id.isdigit()) else 0

  async def event_generator() -> AsyncIterator[str]:
    nonlocal cursor
    idle_ticks = 0
    while not await request.is_disconnected():
      events = await repo.list_events_after(job_id=job_id, after_seq=cursor, limit=50)
      if events:
        idle_ticks = 0
        for ev in events:
          cursor = ev.seq
          data = json.dumps({
            "seq": ev.seq,
            "job_id": str(job_id),
            "event_type": ev.event_type,
            "status": ev.status,
            "stage": ev.stage,
            "progress_pct": ev.progress_pct,
            "message": ev.message,
            "payload": ev.payload,
            "created_at": ev.created_at.isoformat(),
          })
          yield f"id: {ev.seq}\nevent: {ev.event_type}\ndata: {data}\n\n"
          if ev.status in TERMINAL_STATUSES and ev.event_type == "job_status":
            return
      else:
        idle_ticks += 1
        if idle_ticks >= 15: # 15s keepalive for Cloud Run / proxy idle timers
          idle_ticks = 0
          yield ": keepalive\n\n"
        await asyncio.sleep(1.0)

  return StreamingResponse(
    event_generator(),
    media_type="text/event-stream",
    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
  )
```

### 5.5 Per-Shot Non-Causal `CameraPathSolver` (`backend/worker/stages/stage3_solver.py`)

```python
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
from scipy.signal import butter, sosfiltfilt

from app.models.enums import SmoothingPreset
from app.models.media import NormalizedBox


@dataclass(frozen=True)
class SolverParams:
  deadzone_ratio: float
  hold_frames_30fps: int
  cutoff_hz: float
  max_vel_wc_per_s: float
  max_accel_wc_per_s2: float
  nose_room_ratio: float
  motion_lead_sec: float


PRESET_PARAMS: dict[SmoothingPreset, SolverParams] = {
  SmoothingPreset.LOCKED: SolverParams(0.14, 8, 0.45, 0.30, 0.80, 0.06, 0.00),
  SmoothingPreset.CINEMATIC: SolverParams(0.10, 5, 0.85, 0.65, 1.80, 0.05, 0.12),
  SmoothingPreset.RESPONSIVE: SolverParams(0.04, 2, 2.20, 1.80, 6.00, 0.00, 0.20),
}


def apply_deadzone_hysteresis(
  raw: np.ndarray, half_band: float, hold_frames: int
) -> np.ndarray:
  """Locks virtual tripod while target stays inside deadzone."""
  out = np.empty_like(raw)
  anchor = float(raw[0])
  outside_count = 0
  for k, val in enumerate(raw):
    delta = float(val) - anchor
    if abs(delta) <= half_band:
      outside_count = 0
    else:
      outside_count += 1
      if outside_count >= hold_frames:
        anchor = float(val) - np.sign(delta) * half_band
    out[k] = anchor
  return out


def clamp_slew(arr: np.ndarray, max_step: float) -> np.ndarray:
  """Two-pass symmetric velocity clamp preserving zero-phase symmetry."""
  fwd = arr.copy()
  for i in range(1, len(fwd)):
    fwd[i] = np.clip(fwd[i], fwd[i - 1] - max_step, fwd[i - 1] + max_step)
  bwd = fwd.copy()
  for i in range(len(bwd) - 2, -1, -1):
    bwd[i] = np.clip(bwd[i], bwd[i + 1] - max_step, bwd[i + 1] + max_step)
  return bwd


def solve_shot_axis(
  raw_centers: np.ndarray,
  crop_span: float,
  active_min: float,
  active_max: float,
  fps: float,
  preset: SmoothingPreset,
) -> np.ndarray:
  """Solves one shot axis in isolation (Respect the Cut) in [0.0, 1.0] space."""
  p = PRESET_PARAMS[preset]
  hold = max(1, round(p.hold_frames_30fps * (fps / 30.0)))
  locked = apply_deadzone_hysteresis(raw_centers, p.deadzone_ratio * crop_span, hold)

  # Zero-phase 2nd-order Butterworth smoothing (zero phase lag)
  nyq = 0.5 * fps
  wn = min(0.95, max(0.01, p.cutoff_hz / nyq))
  if len(locked) >= 12:
    sos = butter(2, wn, btype="low", output="sos")
    smoothed = sosfiltfilt(sos, locked)
  else:
    smoothed = locked

  max_step = (p.max_vel_wc_per_s * crop_span) / fps
  clamped = clamp_slew(smoothed, max_step)
  lo = active_min + 0.5 * crop_span
  hi = active_max - 0.5 * crop_span
  return np.clip(clamped, min(lo, hi), max(lo, hi))
```

### 5.6 Single-Pass Pipe Compositor (`backend/worker/stages/stage4_compositor.py`)

Executes in `O(1)` frame memory (`~25 MB` at `1080p`), avoids `-filter_script:v` and `av_expr`, restricts FFmpeg to `-protocol_whitelist file,pipe`, drains stderr asynchronously, and cleans scratch in `finally:`.

```python
from __future__ import annotations

import asyncio
from pathlib import Path
import cv2
import numpy as np

from app.models.enums import FramingMode
from app.models.media import MediaProfile, NormalizedBox


def _box_to_roi(box: NormalizedBox) -> tuple[float, float, float, float]:
  """Converts canonical NormalizedBox {x_min,y_min,x_max,y_max} to (cx, cy, w_norm, h_norm)."""
  wn = max(1e-4, box.x_max - box.x_min)
  hn = max(1e-4, box.y_max - box.y_min)
  return (box.x_min + 0.5 * wn, box.y_min + 0.5 * hn, wn, hn)


def composite_frame(
  frame_bgr: np.ndarray,
  mode: FramingMode,
  *,
  out_w: int,
  out_h: int,
  roi: tuple[float, float, float, float], # (cx, cy, w_norm, h_norm)
  top_roi: NormalizedBox | None = None,
  bottom_roi: NormalizedBox | None = None,
  active_rect: NormalizedBox | None = None,
  blur_intensity: float = 0.7,
) -> np.ndarray:
  src_h, src_w = frame_bgr.shape[:2]

  def _warp_roi(r: tuple[float, float, float, float], tw: int, th: int) -> np.ndarray:
    cx, cy, wn, hn = r
    w_px, h_px = max(2.0, wn * src_w), max(2.0, hn * src_h)
    x0, y0 = cx * src_w - 0.5 * w_px, cy * src_h - 0.5 * h_px
    sx, sy = tw / w_px, th / h_px
    mat = np.array([[sx, 0.0, -x0 * sx], [0.0, sy, -y0 * sy]], dtype=np.float32)
    return cv2.warpAffine(
      frame_bgr, mat, (tw, th), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REPLICATE
    )

  if mode == FramingMode.SPLIT_SCREEN_2UP and top_roi and bottom_roi:
    divider = 4
    half_h = (out_h - divider) // 2
    canvas = np.full((out_h, out_w, 3), 20, dtype=np.uint8) # #141414 divider
    canvas[:half_h] = _warp_roi(_box_to_roi(top_roi), out_w, half_h)
    canvas[half_h + divider : half_h + divider + half_h] = _warp_roi(
      _box_to_roi(bottom_roi), out_w, half_h
    )
    return canvas

  if mode == FramingMode.FIT_WIDTH_BLUR_PAD:
    rect = active_rect or NormalizedBox(x_min=0.0, y_min=0.0, x_max=1.0, y_max=1.0)
    crop = frame_bgr[
      int(rect.y_min * src_h) : int(rect.y_max * src_h),
      int(rect.x_min * src_w) : int(rect.x_max * src_w),
    ]
    ch, cw = crop.shape[:2]
    if blur_intensity <= 0.01:
      bg = np.full((out_h, out_w, 3), 14, dtype=np.uint8)
    else:
      small = cv2.resize(crop, (out_w // 8, out_h // 8), interpolation=cv2.INTER_AREA)
      k = max(3, int(25 * blur_intensity) | 1)
      blurred = cv2.GaussianBlur(small, (k, k), 10.0 * blur_intensity)
      bg = (cv2.resize(blurred, (out_w, out_h), interpolation=cv2.INTER_LINEAR) * 0.55).astype(
        np.uint8
      )
    fit_h = max(2, (int(round(out_w * (ch / max(1, cw)))) // 2) * 2)
    fit_h = min(fit_h, out_h)
    fg = cv2.resize(crop, (out_w, fit_h), interpolation=cv2.INTER_LANCZOS4)
    y_off = (out_h - fit_h) // 2
    bg[y_off : y_off + fit_h] = fg
    return bg

  return _warp_roi(roi, out_w, out_h)


def build_decode_vf(profile: MediaProfile) -> str:
  base = "setpts=PTS-STARTPTS,scale=trunc(iw*sar/2)*2:trunc(ih/2)*2:flags=lanczos,setsar=1:1"
  if profile.is_hdr:
    # Prefix with setparams so HDR streams missing VUI matrix tags never crash zscale (code 3074).
    pin = profile.color_primaries if profile.color_primaries not in ("", "unknown") else "bt2020"
    tin = (
      profile.color_transfer
      if profile.color_transfer in ("smpte2084", "arib-std-b67")
      else "smpte2084"
    )
    min_mat = (
      profile.color_space if profile.color_space not in ("", "unknown") else "bt2020nc"
    )
    return (
      f"{base},setparams=color_primaries={pin}:color_trc={tin}:colorspace={min_mat}:range=tv,"
      "zscale=t=linear:npl=100,format=gbrpf32le,tonemap=hable:desat=0,"
      "zscale=p=bt709:t=bt709:m=bt709:r=tv,format=bgr24"
    )
  return f"{base},format=bgr24"


async def render_pipe(
  source_path: Path,
  output_path: Path,
  profile: MediaProfile,
  frame_plan: list[dict],
  out_w: int,
  out_h: int,
  *,
  include_audio: bool,
  start_sec: float | None = None,
  expected_frames: int | None = None,
) -> None:
  fps_str = f"{profile.target_fps_num}/{profile.target_fps_den}"
  fps_int = round(profile.target_fps_num / profile.target_fps_den)
  dec_cmd = ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe"]
  if start_sec is not None:
    t_pre = max(0.0, start_sec - 5.0)
    dec_cmd += ["-ss", f"{t_pre:.6f}", "-i", str(source_path), "-ss", f"{start_sec - t_pre:.6f}"]
  else:
    dec_cmd += ["-i", str(source_path)]
  dec_cmd += ["-map", "0:v:0", "-an", "-sn", "-dn", "-vf", build_decode_vf(profile), "-fps_mode", "cfr", "-r", fps_str]
  if expected_frames is not None:
    dec_cmd += ["-frames:v", str(expected_frames)]
  dec_cmd += ["-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]

  enc_cmd = [
    "ffmpeg", "-y", "-v", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
    "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{out_w}x{out_h}", "-r", fps_str, "-i", "pipe:0",
  ]
  if include_audio:
    enc_cmd += ["-i", str(source_path), "-map", "0:v:0", "-map", "1:a:0?"]
  else:
    enc_cmd += ["-map", "0:v:0", "-an"]
  enc_cmd += [
    "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-profile:v", "high", "-level", "4.1",
    "-vf", "setsar=1:1,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv",
    "-g", str(2 * fps_int), "-keyint_min", str(fps_int), "-sc_threshold", "40",
    "-video_track_timescale", "90000",
  ]
  if include_audio:
    enc_cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-af", "aresample=async=1:first_pts=0", "-shortest"]
  enc_cmd += ["-movflags", "+faststart", str(output_path)]

  dec = await asyncio.create_subprocess_exec(*dec_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
  enc = await asyncio.create_subprocess_exec(*enc_cmd, stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
  assert dec.stdout and dec.stderr and enc.stdin and enc.stderr

  dec_err_task = asyncio.create_task(dec.stderr.read())
  enc_err_task = asyncio.create_task(enc.stderr.read())
  frame_bytes = profile.display_width * profile.display_height * 3
  try:
    for spec in frame_plan:
      raw = await dec.stdout.readexactly(frame_bytes)
      src_frame = np.frombuffer(raw, dtype=np.uint8).reshape(
        (profile.display_height, profile.display_width, 3)
      )
      out_frame = await asyncio.to_thread(
        composite_frame, src_frame, spec["mode"], out_w=out_w, out_h=out_h, **spec["kwargs"]
      )
      enc.stdin.write(out_frame.tobytes())
      await enc.stdin.drain()
  finally:
    enc.stdin.close()
    await enc.stdin.wait_closed()
  timeout_sec = max(300.0, 2.5 * (len(frame_plan) / max(1, fps_int)))
  dec_rc, enc_rc = await asyncio.wait_for(asyncio.gather(dec.wait(), enc.wait()), timeout=timeout_sec)
  dec_err, enc_err = await asyncio.gather(dec_err_task, enc_err_task)
  if dec_rc != 0 or enc_rc != 0:
    raise RuntimeError(f"FFmpeg pipe failed (dec={dec_rc}, enc={enc_rc}): {dec_err.decode()} | {enc_err.decode()}")
```

---

## 6. API Contract, Database DDL, Cloud Workflows & Worker CLI

### 6.1 Complete REST & SSE API Contract (`/api/v1`)

All `/api/v1/*` routes require IAP/OIDC authentication (`401` if unauthenticated) and scope every lookup to `auth.tenant_id` (`404` on foreign tenant resources).

| Endpoint | Request Contract | Response Contract & Codes | Invariants & Error Rules |
|---|---|---|---|
| `GET /healthz` | None | `200 {"status": "ok"}` | Unauthenticated liveness probe. |
| `GET /readyz` | None | `200 {"db": "ok", "gcs": "ok"}` / `503` | Verifies `SELECT 1` on DB and GCS bucket metadata read. |
| `GET /api/v1/demos` | None | `200 {"demos": [{"demo_id", "title", "archetype", "duration_sec", "est_seconds", "thumbnail_url"}]}` | Server-allowlisted `demos/` catalog only; zero raw `gs://` URIs exposed. |
| `POST /api/v1/jobs` | `source_type` (`UPLOAD`/`DEMO`), `title`, `filename?`, `content_type?`, `size_bytes?`, `demo_id?`, `content_preset`, `smoothing_preset`, `wide_fallback`, `target_aspect`, `billing_tier` (`extra="forbid"`) | `UPLOAD`: `201 {"job_id", "status": "PENDING_UPLOAD", "upload_url", "upload_headers": {"x-goog-resumable": "start", "x-goog-content-length-range": "1,<declared_bytes>", "Content-Type": "<content_type>"}, "expires_at"}`; `DEMO`: `202 {"job_id", "status": "QUEUED_ANALYSIS"}` | Validates MIME (`video/mp4`, `video/quicktime`, `video/webm`, `video/x-matroska`), `size_bytes <= 10 GiB` (`10,737,418,240 bytes`, `413`), active tenant jobs `< limit` (`429`). Generates `gs://{RAW_BUCKET}/raw/{tenant_id}/{job_id}/source.{ext}` server-side and returns exact V4 signed `upload_headers`. |
| `POST /api/v1/jobs/{job_id}/upload-complete` | Empty body | `202 {"job_id", "status": "QUEUED_ANALYSIS"}` | Requires `status == PENDING_UPLOAD` (`409` otherwise). Verifies GCS object exists, `blob.size == declared_bytes`, and container magic bytes match MP4/MOV (`ftyp` or `moov` at byte offset `4..8`, after the 4-byte box size) or WebM/MKV (`\x1a\x45\xdf\xa3` at offset `0..4`) (`422` otherwise). Dispatches `analysis-workflow`. |
| `GET /api/v1/jobs` | Query: `cursor?`, `limit=20` (`<=100`), `status?`, `content_preset?`, `q?` | `200 {"items": [JobSummary], "next_cursor": str \| null}` | Tenant-scoped, excludes `deleted_at IS NOT NULL`, sorted `created_at DESC`. |
| `GET /api/v1/jobs/{job_id}` | None | `200 JobDetail` (`status`, `progress_pct`, `checkpoint_stage`, `active_edl_version`, `latest_render_run`, `last_good_render_run`, `cost_metrics`, `error`) | `404` if missing or wrong tenant. |
| `GET /api/v1/jobs/{job_id}/events` | Header `Last-Event-ID?` | `200 text/event-stream` (`job_status`, `stage_progress`, `job_error`, `: keepalive`) | Replays `job_events.seq > Last-Event-ID`; closes cleanly after terminal `job_status`. |
| `GET /api/v1/jobs/{job_id}/edl` | Query: `version?` | `200 {"edl": FramingPlan, "track_summaries": [...], "media_profile": MediaProfile, "signed_source_url", "signed_thumbnails": {...}, "expires_at"}` | Mints fresh 15-min V4 GET URLs dynamically on every call (`US-11`). |
| `PUT /api/v1/jobs/{job_id}/edl` | Header `If-Match: {edl_version}`; Body: `{smoothing_preset, wide_fallback, target_aspect, segments[]}` (`extra="forbid"`) | `200 {"edl_version": v+1, "segments": [...]}` | `409` if `If-Match != jobs.active_edl_version`; `422` on gaps/overlaps/invalid track IDs/missing `ManualCropKeyframe`. Recomputes `preview_path` via Stage 3 solver; never accepts `video_url`, paths, or `media_profile`. |
| `POST /api/v1/jobs/{job_id}/render` | Header `Idempotency-Key`; Body: `{edl_version, target_aspect, smoothing_preset}` | `202 {"render_run_id", "status": "QUEUED_RENDER"}` | Allowed only from `AWAITING_AUDIT`, `COMPLETED`, or `FAILED` (with `track_registry_gcs IS NOT NULL`). Duplicate `(job_id, idempotency_key)` returns existing `render_run_id`. `409` if already rendering. |
| `GET /api/v1/jobs/{job_id}/download` | Query: `render_run_id?` | `200 {"playback_url", "download_url", "filename", "bytes", "codec_summary", "expires_at"}` | Uses `render_run_id` or `last_good_render_id` (`404` if none). Sets `Content-Disposition` filename `{sanitized_title}_9x16_v{edl_version}.mp4` on `download_url`. |
| `POST /api/v1/jobs/{job_id}/retry` | Empty body | `202 {"job_id", "status", "resumed_from_stage"}` | Allowed only from `FAILED` (`409` otherwise). Dispatches `analysis-workflow` if `track_registry_gcs IS NULL`, else `render-workflow`. |
| `POST /api/v1/jobs/{job_id}/cancel` | Empty body | `200 {"job_id", "status": "CANCELLED"}` | Cancels `active_workflow_exec` via Cloud Workflows API and updates status atomically. |
| `DELETE /api/v1/jobs/{job_id}` | None | `204 No Content` | Soft-deletes (`deleted_at = NOW()`); returns `409` if `ANALYZING` or `RENDERING`. |

### 6.2 PostgreSQL / SQLite DDL (`alembic/versions/0001_initial_v3_schema.py`)

Uses the exact four tables from `02_global_tdd.md` Section 5.3 (`jobs`, `edl_versions`, `render_runs`, `job_events`). Dialect portability rules for local SQLite WAL vs. Cloud SQL PostgreSQL:
- Use SQLAlchemy `JSON().with_variant(JSONB(), "postgresql")` for `cost_metrics_json`, `edl_summary`, `codec_summary`, and `payload`.
- Use `Uuid(as_uuid=True)` for `UUID` primary/foreign keys and `BigInteger().with_variant(Integer(), "sqlite")` for `job_events.seq` auto-increment.
- On SQLite engine connect, execute `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;`.
- Enforce optimistic concurrency on `jobs`: every transition runs `UPDATE jobs SET status=:new, row_version=row_version+1, updated_at=NOW() WHERE id=:id AND status=:expected AND row_version=:ver`.

### 6.3 Cloud Workflows Specifications

#### `backend/workflows/analysis_workflow.yaml`

```yaml
main:
 params: [args]
 steps:
  - init:
    assign:
     - project: ${sys.get_env("GOOGLE_CLOUD_PROJECT_ID")}
     - region: ${sys.get_env("GOOGLE_CLOUD_LOCATION")}
     - stt_location: ${default(map.get(args, "stt_location"), "eu")}
     - job_id: ${args.job_id}
     - artifacts_bucket: ${args.artifacts_bucket}
     - has_audio: true
  - run_pipeline:
    try:
     steps:
      - check_stage01_checkpoint:
        try:
         call: googleapis.storage.v1.objects.get
         args:
          bucket: ${artifacts_bucket}
          object: ${"artifacts/" + job_id + "/cv_tracks.json"}
         result: cv_exists
        except:
         as: e
         assign:
          - cv_exists: null
      - run_stage0_1:
        switch:
         - condition: ${cv_exists == null}
          call: googleapis.run.v2.projects.locations.jobs.run
          args:
           name: ${"projects/" + project + "/locations/" + region + "/jobs/stage0-1-probe-mediapipe"}
           body:
            overrides:
             containerOverrides:
              - args:
                - "--phase"
                - "stage0_1"
                - "--job-id"
                - ${job_id}
          result: stage01_exec
      - load_media_manifest:
        call: googleapis.storage.v1.objects.get
        args:
         bucket: ${artifacts_bucket}
         object: ${"artifacts/" + job_id + "/media_manifest.json"}
         alt: "media"
        result: manifest
      - check_audio_flag:
        assign:
         - has_audio: ${manifest.media.has_audio}
      - check_diarization_checkpoint:
        call: googleapis.storage.v1.objects.list
        args:
         bucket: ${artifacts_bucket}
         prefix: ${"artifacts/" + job_id + "/diarization/"}
        result: diar_list
      - run_chirp3_diarization:
        switch:
         - condition: ${has_audio and (not ("items" in diar_list) or len(diar_list.items) == 0)}
          call: googleapis.speech.v2.projects.locations.recognizers.batchRecognize
          args:
           recognizer: ${"projects/" + project + "/locations/" + stt_location + "/recognizers/_"}
           body:
            config:
             model: "chirp_3"
             languageCodes: ["auto"]
             autoDecodingConfig: {}
             features:
              enableWordTimeOffsets: true
              diarizationConfig:
               minSpeakerCount: 1
               maxSpeakerCount: 6
            files:
             - uri: ${"gs://" + artifacts_bucket + "/artifacts/" + job_id + "/audio.flac"}
            recognitionOutputConfig:
             gcsOutputConfig:
              uri: ${"gs://" + artifacts_bucket + "/artifacts/" + job_id + "/diarization/"}
          result: stt_result
      - run_stage2_director:
        call: googleapis.run.v2.projects.locations.jobs.run
        args:
         name: ${"projects/" + project + "/locations/" + region + "/jobs/stage2-editorial-director"}
         body:
          overrides:
           containerOverrides:
            - args:
              - "--phase"
              - "stage2"
              - "--job-id"
              - ${job_id}
        result: stage2_exec
      - done:
        return:
         job_id: ${job_id}
         status: "AWAITING_AUDIT"
    except:
     as: err
     steps:
      - mark_failed:
        call: googleapis.run.v2.projects.locations.jobs.run
        args:
         name: ${"projects/" + project + "/locations/" + region + "/jobs/stage2-editorial-director"}
         body:
          overrides:
           containerOverrides:
            - args:
              - "--phase"
              - "mark_failed"
              - "--job-id"
              - ${job_id}
              - "--error"
              - ${err.message}
      - fail_workflow:
        raise: ${err}
```

#### `backend/workflows/render_workflow.yaml`

```yaml
main:
 params: [args]
 steps:
  - init:
    assign:
     - project: ${sys.get_env("GOOGLE_CLOUD_PROJECT_ID")}
     - region: ${sys.get_env("GOOGLE_CLOUD_LOCATION")}
     - job_id: ${args.job_id}
     - render_run_id: ${args.render_run_id}
     - edl_version: ${string(args.edl_version)}
     - duration_sec: ${args.duration_sec}
     - task_count: ${args.task_count}
  - execute_render:
    try:
     steps:
      - route_topology:
        switch:
         - condition: ${duration_sec <= 600}
          next: run_fast_path
        next: run_map_phase
      - run_fast_path:
        call: googleapis.run.v2.projects.locations.jobs.run
        args:
         name: ${"projects/" + project + "/locations/" + region + "/jobs/stage3-4-render-map"}
         body:
          overrides:
           taskCount: 1
           containerOverrides:
            - args:
              - "--phase"
              - "render_fast"
              - "--job-id"
              - ${job_id}
              - "--render-run-id"
              - ${render_run_id}
              - "--edl-version"
              - ${edl_version}
        next: finish
      - run_map_phase:
        call: googleapis.run.v2.projects.locations.jobs.run
        args:
         name: ${"projects/" + project + "/locations/" + region + "/jobs/stage3-4-render-map"}
         body:
          overrides:
           taskCount: ${task_count}
           containerOverrides:
            - args:
              - "--phase"
              - "render_map"
              - "--job-id"
              - ${job_id}
              - "--render-run-id"
              - ${render_run_id}
              - "--edl-version"
              - ${edl_version}
      - run_reduce_phase:
        call: googleapis.run.v2.projects.locations.jobs.run
        args:
         name: ${"projects/" + project + "/locations/" + region + "/jobs/stage4-render-reduce"}
         body:
          overrides:
           taskCount: 1
           containerOverrides:
            - args:
              - "--phase"
              - "render_reduce"
              - "--job-id"
              - ${job_id}
              - "--render-run-id"
              - ${render_run_id}
              - "--edl-version"
              - ${edl_version}
      - finish:
        return:
         job_id: ${job_id}
         render_run_id: ${render_run_id}
         status: "COMPLETED"
    except:
     as: err
     steps:
      - mark_render_failed:
        call: googleapis.run.v2.projects.locations.jobs.run
        args:
         name: ${"projects/" + project + "/locations/" + region + "/jobs/stage4-render-reduce"}
         body:
          overrides:
           containerOverrides:
            - args:
              - "--phase"
              - "mark_failed"
              - "--job-id"
              - ${job_id}
              - "--render-run-id"
              - ${render_run_id}
              - "--error"
              - ${err.message}
      - fail_workflow:
        raise: ${err}
```

### 6.4 Cloud Run Jobs Worker & Map-Reduce CLI Contract (`backend/worker/cli.py`)

```text
python -m worker.cli \
 --job-id <uuid> \
 --phase <stage0_1 | stage2 | render_fast | render_map | render_reduce | mark_failed> \
 [--render-run-id <uuid>] \
 [--edl-version <int>] \
 [--error <str>]
```

- **Environment variables read on Map tasks:** `CLOUD_RUN_TASK_INDEX` (default `0`), `CLOUD_RUN_TASK_COUNT` (default `1`), `CLOUD_RUN_EXECUTION` (logged for correlation).
- **Phase behaviors & idempotency:**
 - `stage0_1`: Downloads `source_gcs_uri` once to `/tmp/smartcrop/{job_id}/source`; runs `ffprobe`, `PySceneDetect`, `cropdetect`, extracts `audio.flac` (if `has_audio`), runs MediaPipe Face/Pose/Object + OpenCV signals, generates SoM JPEGs (`artifacts/{job_id}/som/{shot_id}.jpg`), writes `media_manifest.json` + `cv_tracks.json`, updates `checkpoint_stage="STAGE_1_PERCEPTION"`, emits `stage_progress`.
 - `stage2`: Fuses `cv_tracks.json` + `diarization/` (`chirp_3`) -> writes immutable `artifacts/{job_id}/track_registry.json`; executes `gemini-4-hydrogen` chapter planning + post-validation + deterministic fallback -> runs Stage 3 solver to attach `preview_path` -> writes `artifacts/{job_id}/edl_v1.json`, records `cost_metrics_json`, transitions `ANALYZING -> AWAITING_AUDIT`, emits `job_status`.
 - `render_fast`: Solves full EDL via Stage 3, runs `render_pipe(..., include_audio=profile.has_audio)`, uploads `outputs/{tenant_id}/{job_id}/{render_run_id}/final.mp4`, updates `render_runs=COMPLETED`, `jobs.status=COMPLETED`, `jobs.last_good_render_id=render_run_id`, emits `job_status`.
 - `render_map`: Reads or deterministically builds `artifacts/{job_id}/renders/{render_run_id}/chunks.json` (greedy whole-shot partition targeting `300s`, `N = clamp(ceil(dur/300), 2, 24)`). If `chunk_{i:04d}.mp4` already exists in GCS with matching `expected_frame_count` custom metadata, exits `0` immediately. Otherwise renders video-only (`include_audio=False`), uploads chunk atomically with `expected_frame_count` metadata, emits `stage_progress`.
 - `render_reduce`: Downloads all `N` chunks, verifies `sum(nb_frames) == profile.total_frames`, runs `-protocol_whitelist file,pipe -f concat -safe 0 -i concat_list.txt -i source -map 0:v:0 -map 1:a:0? -c:v copy -c:a aac -b:a 192k -ar 48000 -ac 2 -af aresample=async=1:first_pts=0 -shortest -movflags +faststart`, uploads `final.mp4`, deletes chunk intermediates, updates DB (`last_good_render_id`, `cost_metrics_json`), emits `job_status`.
 - `mark_failed`: Marks active `render_run` or `job` as `FAILED` while **never clearing `last_good_render_id`** (`US-08`), and appends a `job_error` SSE event.
- **Exit codes:** `0` = success; `1` = retryable transient error (triggers Cloud Run Jobs `--max-retries=2`); `2` = permanent media/validation failure (writes `FAILED` before exiting so retries do not loop).

---

## 7. Security Boundaries

1. **Authentication & Tenant Isolation (`US-12`):** Every `/api/v1/*` route depends on `get_auth_context`, which validates Cloud IAP (`X-Goog-IAP-JWT-Assertion`) or Identity Platform OIDC JWT signatures, issuer, and audience. `AuthContext(tenant_id, user_id)` scopes every DB query; cross-tenant ID lookups return `404 Not Found`.
2. **Strict CORS:** `CORSMiddleware` loads explicit origins from `Settings.allowed_origins`; wildcard `*` fails app startup (`Settings.reject_wildcard_origin`).
3. **Zero SSRF & Arbitrary GCS Read:** Clients never pass `gs://`, `http://`, or file paths. `POST /jobs` resolves storage paths solely from authenticated tenant ID + server UUID (`raw/{tenant_id}/{job_id}/source.{ext}`) or `demo_catalog.py`. `PUT /edl` uses `extra="forbid"` and accepts only shot framing fields.
4. **Upload Verification:** Signed PUT URLs bind `Content-Type` and `x-goog-content-length-range: 1,{declared_bytes}` (capped at `10 GiB` = `10,737,418,240 bytes`) and return exact `upload_headers` in the `201` response. `/upload-complete` verifies GCS object existence, byte size (`== declared_bytes`), and container magic bytes (`ftyp`/`moov` at offset `4..8` for MP4/MOV; `\x1a\x45\xdf\xa3` at offset `0..4` for WebM/MKV) before launching `analysis-workflow`.
5. **FFmpeg & Container Hardening:** Workers download source media strictly via the GCS Python SDK into `/tmp/smartcrop/{job_id}/`, invoke `ffmpeg` and `ffprobe` with `-protocol_whitelist file,pipe` on local files only, run as non-root UID `10001` with a read-only root filesystem (writable `/tmp` mount only), and delete `/tmp/smartcrop/{job_id}/` in `finally:`.
6. **Secret & Log Hygiene:** Zero CLI bearer tokens (`-headers Authorization: ...` forbidden). `core/logging.py` strips query parameters (`X-Goog-Signature`, `X-Goog-Credential`) and `Authorization` headers before writing structured JSON logs.
7. **Least-Privilege IAM:**
  - `sa-control-plane`: `roles/cloudsql.client`, `roles/workflows.invoker`, `roles/iam.serviceAccountTokenCreator` (self-only for `signBlob`), object viewer/creator on `raw/` and viewer on `artifacts/` + `outputs/`.
  - `sa-analysis-worker`: `roles/cloudsql.client`, `roles/aiplatform.user`, `roles/speech.client`, reader on `raw/`, writer on `artifacts/`.
  - `sa-render-worker`: `roles/cloudsql.client`, reader on `raw/` + `artifacts/`, writer on `artifacts/renders/` + `outputs/`.

---

## 8. Testing Strategy, Agent Boundaries, Success Criteria & Open Questions

### 8.1 Testing Strategy (4 Automated Suites)

| Suite | Command | Scope & Mocking |
|---|---|---|
| **1. Unit (`-m unit`)** | `uv run pytest -m unit` | Zero cloud creds, zero FFmpeg. Tests state-machine transition guards, `CameraPathSolver` (deadzone lock, cut reset, eye headroom, nose-room, active-rect clamping, `LOCKED`/`CINEMATIC`/`RESPONSIVE`), `stage2_director` post-validation (scenery `None` never overwritten, `MANUAL_CROP` rejected, `[0..1000]` conversion, deterministic fallback ladder), `cost_meter.py`, and AST check asserting zero imports of `google.cloud.videointelligence` and zero `thinking_budget`/`MINIMAL`/`temperature` args in Vertex AI calls. |
| **2. API & Security (`-m api`)** | `uv run pytest -m api` | `httpx.AsyncClient` against FastAPI + SQLite WAL + `FakeGcsSigner` + `FakeWorkflowsClient`. Tests `401` unauth, `404` cross-tenant isolation, `422` SSRF (`video_url` / `source_gs_url` injection), `413`/`429` quotas, `If-Match` `409` conflict, `Idempotency-Key` deduplication, Air Gap re-render (`0` `analysis-workflow` calls, preserved `last_good_render_id`), SSE `Last-Event-ID` replay, and `/readyz` `503` on DB outage. |
| **3. 9-Case Synthetic Media (`-m media`)** | `uv run pytest -m media` | Generates tiny deterministic fixtures via local `ffmpeg` (`testsrc2` + `sine`) in `tmp_path` (zero checked-in MP4s): (1) `90°` rotation + `1440x1080` SAR `4:3`, (2) VFR + `0.834s` `start_pts` offset, (3) 10-bit PQ & HLG HDR -> BT.709 SDR, (4) pillarboxed 4:3-in-16:9 `cropdetect`, (5) Opus, PCM s16le, and silent audio, (6) narrow `1080x2400` (`9:20`) mobile input, (7) 3,000-keyframe trajectory (`rc=0`, `0` cross-cut smears), (8) all 6 `FramingMode`s + `moov`-before-`mdat` `+faststart`, (9) `N=3` shot-aligned Map-Reduce concat parity (`sum(chunk_frames) == final_frames`, `< 20 ms` A/V drift). |
| **4. Staging E2E (Manual / Nightly)** | Cloud Run Staging | Full resumable upload -> `analysis-workflow` -> HITL `PUT /edl` -> `render-workflow` -> Air Gap re-render -> download; plus 60-min `1080p` archive verifying Map-Reduce `< 10 min` wall clock and TCO within `02_global_tdd.md` Section 7.2 bounds. |

### 8.2 Engineering Boundaries (Always / Ask First / Never)

- **Always:**
 - Read and conform to `02_global_tdd.md` enums, paths, and `NormalizedBox = {x_min, y_min, x_max, y_max}`.
 - Run `ruff check`, `ruff format --check`, `mypy`, and `pytest -m "unit or api"` before finishing any backend change.
 - Validate tenant ownership on every endpoint, enforce `extra="forbid"` on write DTOs, and clean `/tmp/smartcrop/{job_id}/` in `finally:`.
 - Guarantee even output dimensions (`W_out % 2 == 0` and `H_out % 2 == 0`), `yuv420p`, `bt709`, and `-movflags +faststart`.
- **Ask First:**
 - Changing any locked enum value, REST path, DB column, or GCS prefix from `02_global_tdd.md`.
 - Adding GPU dependencies, third-party non-1P AI APIs, or new managed infrastructure (e.g., Redis, Cloud Tasks, GKE).
 - Changing the default AI model from `gemini-4-hydrogen` or raising `max_upload_bytes` / `max_map_tasks` quotas.
- **Never:**
 - Import or call `google-cloud-videointelligence` or `gemini-2.5-flash`.
 - Pass `thinking_budget`, `thinking_level="MINIMAL"`, `temperature`, `top_p`, or `top_k` to `gemini-4-hydrogen`.
 - Pass `-filter_script:v`, compiled `av_expr` strings, client-supplied URLs, or CLI bearer tokens to `ffmpeg` or `ffprobe`.
 - Overwrite intentional `null` track selections (`STATIC_CENTER` / `FIT_WIDTH_BLUR_PAD`) with a previous shot's `last_track`.
 - Re-introduce in-memory `jobs_db`/`metadata_db`, FastAPI `BackgroundTasks` for media pipelines, wildcard CORS with credentials, or a FastAPI video byte-range proxy.

### 8.3 Testable Backend Success Criteria

| Gate | Pass Bar | Measurement |
|---|---|---|
| Static Quality | `0` `ruff` errors, `0` `mypy --strict` errors, `0` deprecated imports | CI lint/typecheck + AST guard test |
| Security Regression | `100%` pass on auth (`401`), cross-tenant (`404`), SSRF (`422`), CORS startup rejection, and signed URL log redaction | `pytest -m api` |
| Media & Mastering | `9/9` synthetic FFmpeg cases pass on FFmpeg 7/8/9+; `0` odd dimensions; `moov` before `mdat`; `< 20 ms` Map-Reduce A/V drift | `pytest -m media` |
| Air Gap Invariant | Re-rendering after `PUT /edl` executes `0` `analysis-workflow`, MediaPipe, `chirp_3`, or `gemini-4-hydrogen` calls | Integration test on `POST /render` from `COMPLETED` |
| Long-Form Performance | 60-min `1080p` archive completes Stage 3–4 Map-Reduce (`N=12`) in `< 10 min` wall clock at `<= 8 GiB` RAM/task | Staging Cloud Run Jobs benchmark |
| Cost & Telemetry | Every completed job populates `cost_metrics_json` (tokens, audio min, vCPU-s, USD); typical mixed 240-shot/hr broadcast `< $3.00/hr` (Dynamic Batch STT) / `< $3.04/hr` (Standard STT upper bound) Interactive, and `< $2.00/hr` (Dynamic Batch STT) / `< $2.29/hr` (Standard STT) Archive Batch/Flex | DB assertion + staging billing reconciliation |

### 8.4 Open Questions for Implementation Sign-Off

1. **Local MediaPipe Model Weight Packaging:** Should `docker/Dockerfile.worker` bake pinned `.task`/`.tflite` weights at image build time from a private GCS artifact bucket (recommended for air-gapped Cloud Build reproducibility) or download from public MediaPipe GCS URLs during `docker build`?
2. **Vertex AI Batch/Flex Orchestration in `analysis_workflow.yaml`:** When `billing_tier == ARCHIVE`, should `stage2-editorial-director` submit the Vertex AI Batch Prediction job and let Cloud Workflows poll the LRO (saving Cloud Run Job idle vCPU cost), or poll inside the Job? *(Recommended: split `stage2_submit_batch` + Cloud Workflows LRO poll + `stage2_finalize_edl` in `analysis_workflow.yaml` for `ARCHIVE` jobs.)*
3. **Optional SRT Export from `chirp_3`:** Should `GET /api/v1/jobs/{job_id}/download` include an optional signed `transcript_srt_url` generated from `diarization/` when `has_audio == true`? *(Zero extra API cost; ~40 LOC in `stage2`.)*
