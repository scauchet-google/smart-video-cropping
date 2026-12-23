# Smart-Cropping Engine V3 — Backend

The backend powers the Smart-Cropping Engine V3 Control Plane and Media Worker Plane. It reframes arbitrary 16:9 videos into vertical `9:16` deliverables (`4:5` and `1:1` schema-ready) on Google Cloud Platform.

## Architecture Overview

The backend separates API orchestration from media compute across an immutable Air Gap (`track_registry.json` and versioned `edl_v{N}.json`).

1. **Control Plane (`app/`)**: Stateless FastAPI service that handles IAP/OIDC auth, tenant isolation, rate limits, SQLAlchemy storage, V4 signed URLs, and SSE streams.
2. **Worker Plane (`worker/`)**: Python CLI that runs Stage 0 probing (`ffprobe`, `PySceneDetect`, `<= 60 s` subdivision, single-handle NumPy active-rect + `midpoints.zip`, conditional `480p` `analysis_proxy.mp4`). It also runs Stage 2 Vertex AI `gemini-helium` direction (fallback `gemini-4-hydrogen`), Stage 3 camera solving with synthetic-boundary continuity, and Stage 4 single-pass FFmpeg-OpenCV-FFmpeg compositing.
3. **Orchestration (`workflows/`)**: Decoupled Cloud Workflows (`analysis_workflow.yaml`, `render_workflow.yaml`) run Cloud Run Jobs in GCP. `LocalSubprocessOrchestrator` runs the same CLI locally.

The V3 architecture forbids deprecated Cloud Video Intelligence API, `gemini-2.*`, `gemini-3.*`, `mediapipe`, and `google-cloud-speech`.

## Prerequisites

Install these tools before you run the backend:

- Python `3.13+` (`>=3.12,<3.14`) and `uv`
- `ffmpeg` and `ffprobe` on `PATH` (compatible with FFmpeg `7.x`, `8.x`, and `9.x`)
- Google Cloud Application Default Credentials (`gcloud auth application-default login`) for live Vertex AI (`gemini-helium` / `gemini-4-hydrogen`) and Cloud Storage calls

## Environment Variables

`app/core/config.py` loads typed settings from environment variables or `backend/.env`.

| Variable | Default | Purpose |
|---|---|---|
| `ENVIRONMENT` | `local` | Runtime environment (`local`, `staging`, `prod`). |
| `LOG_LEVEL` | `INFO` | Application log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `DATABASE_URL` | `sqlite+aiosqlite:///./smart_crop_local.db` | Async SQLAlchemy URL (SQLite WAL locally, PostgreSQL in cloud). |
| `GCP_PROJECT` | `fsa-smart-crop` | Google Cloud project ID. |
| `GCP_REGION` | `europe-west1` | Region for Cloud Run and Cloud Workflows. |
| `VERTEX_LOCATION` | `global` | Vertex AI endpoint location for `gemini-helium` and `gemini-4-hydrogen`. |
| `GCS_BUCKET` | `fsa-smart-crop` | Default Cloud Storage bucket name. |
| `RAW_BUCKET` | `fsa-smart-crop` | Bucket for uploaded source videos and allowlisted demos. |
| `ARTIFACTS_BUCKET` | `fsa-smart-crop` | Bucket for `media_manifest.json`, `midpoints.zip`, `analysis_proxy.mp4`, `chapters/`, `track_registry.json`, `edl_v{N}.json`, and map chunks. |
| `OUTPUTS_BUCKET` | `fsa-smart-crop` | Bucket for final mastered MP4 outputs. |
| `SIGNING_SERVICE_ACCOUNT_EMAIL` | `""` | Service account email for IAM `signBlob` V4 URL signing. |
| `ANALYSIS_WORKFLOW_NAME` | `analysis-workflow` | Cloud Workflows resource name for Phase 1 analysis. |
| `RENDER_WORKFLOW_NAME` | `render-workflow` | Cloud Workflows resource name for Phase 2 rendering. |
| `WORKFLOW_MODE` | `local_subprocess` | Execution backend (`local_subprocess` or `cloud_workflows`). |
| `LOCAL_STORAGE_DIR` | `./.local_data` | Root directory for `LocalDiskStorageService` in local mode. |
| `LOCAL_SKIP_AI` | `false` | Set `true` to use the deterministic fallback without Vertex AI calls. |
| `LOCAL_BASE_URL` | `http://127.0.0.1:8000` | Base URL for local HMAC-signed upload and download links (set `""` for relative proxy paths). |
| `GEMINI_MODEL` | `gemini-helium` | Primary Vertex AI Video Understanding model (`gemini-2.*` and `gemini-3.*` forbidden). |
| `GEMINI_FALLBACK_MODEL` | `gemini-4-hydrogen` | Fallback Vertex AI model on transient `429`/`5xx` timeouts. |
| `AUTH_MODE` | `dev_bypass` | Auth mode (`dev_bypass` in `local` only; `iap` or `oidc` in `staging`/`prod`). |
| `IAP_AUDIENCE` | `""` | Expected Cloud IAP JWT audience (required when `AUTH_MODE=iap` outside `local`). |
| `OIDC_ISSUER` | `""` | Expected OIDC JWT issuer claim. |
| `OIDC_AUDIENCE` | `""` | Expected OIDC JWT audience (required when `AUTH_MODE=oidc` outside `local`). |
| `ALLOWED_ORIGINS` | `["http://localhost:5173"]` | Explicit JSON list of CORS origins (wildcard `*` fails startup). |
| `MAX_UPLOAD_BYTES` | `10737418240` | Maximum upload size (`10 GiB`). |
| `MAX_DURATION_SEC` | `14400` | Maximum source video duration (`4 hours`). |
| `MAX_ACTIVE_JOBS_PER_TENANT` | `5` | Maximum concurrent active jobs per tenant (`429` when exceeded). |
| `RATE_LIMIT_RPM` | `120` | Per-tenant requests-per-minute limit (`429` with `Retry-After`). |
| `SIGNED_URL_TTL_MINUTES` | `15` | Expiration window for signed GET playback and download URLs. |
| `UPLOAD_URL_TTL_MINUTES` | `60` | Expiration window for signed resumable PUT upload URLs. |
| `MAP_REDUCE_THRESHOLD_SEC` | `600` | Duration threshold above which rendering uses Map-Reduce (`> 10 min`). |
| `MAP_CHUNK_TARGET_SEC` | `300` | Target shot-aligned duration per Map-Reduce chunk (`5 min`). |
| `MAX_MAP_TASKS` | `24` | Upper limit on parallel Cloud Run Job Map tasks. |
| `DIRECTOR_CONCURRENCY` | `8` | Maximum concurrent Vertex AI chapter requests. |
| `MAX_SHOT_DURATION_SEC` | `60.0` | Maximum uncut shot length before Stage 0 synthetic subdivision. |
| `ANALYSIS_PROXY_THRESHOLD_BYTES` | `1887436800` | File size threshold (`~1.8 GiB`) that triggers a `480p` `analysis_proxy.mp4` for Stage 2. |
| `TRANSCRIPT_PREPASS_MIN_DURATION_SEC` | `300` | Minimum clip duration (`5 min`) that activates the whole-video `TRANSCRIPT` pre-pass. |
| `ENABLE_CONTENT_LAYERS` | `true` | Enable `google-genai` `VideoMetadataContentLayer` (`FRAMES` / `TRANSCRIPT`) and `MediaProcessing.STATIC`. |

## Install Dependencies

Run this command from `backend/`:

```bash
uv sync --all-groups
```

## Run the Control Plane API Locally

Start FastAPI in `local_subprocess` mode to execute real `worker.cli` subprocesses against SQLite WAL and local disk storage.

1. Start the API with live Vertex AI `gemini-helium` (fallback `gemini-4-hydrogen`):

   ```bash
   ENVIRONMENT=local WORKFLOW_MODE=local_subprocess LOCAL_SKIP_AI=false \
     LOCAL_BASE_URL=http://127.0.0.1:8000 \
     uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

2. Or start the API completely offline without GCP credentials:

   ```bash
   ENVIRONMENT=local WORKFLOW_MODE=local_subprocess LOCAL_SKIP_AI=true \
     LOCAL_BASE_URL=http://127.0.0.1:8000 \
     uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```

3. Open the OpenAPI documentation at `http://127.0.0.1:8000/docs`.

Set `LOCAL_BASE_URL=""` when Vite proxies `/api` so local upload and download links stay same-origin.

## Run `worker.cli` Standalone

`worker/cli.py` exposes seven subcommands for local execution and Cloud Run Jobs.

1. Run the complete Stages 0–4 pipeline on a local video file:

   ```bash
   uv run python -m worker.cli run-local \
     --input /path/to/input.mp4 \
     --output /path/to/output_9x16.mp4 \
     --preset AUTO_DIRECTOR \
     --smoothing CINEMATIC \
     --aspect 9:16 \
     --work-dir /tmp/smartcrop_work
   ```

   Add `--skip-ai` to use the deterministic fallback without calling Vertex AI. Add `--source-gcs-uri gs://<bucket>/path.mp4` to stream directly from Cloud Storage to `gemini-helium`.

2. Run individual Cloud Run Job stages directly. Pass `--sync-db` to write status, chapter progress, real `CostMetrics`, and SSE events via `worker/db_reporter.py`, and `--local-root` to use local disk instead of GCS. When `source_gcs_uri` (or `analysis_proxy_gcs_uri`) and `midpoints.zip` exist, `stage2` skips downloading the source video completely and resumes from `artifacts/{job_id}/chapters/ch_XXXX.json` checkpoints:

   ```bash
   # Stage 0: Probe, PySceneDetect (<=60s subdivision), single-handle NumPy active-rect + midpoints.zip, conditional 480p proxy
   uv run python -m worker.cli stage0 \
     --job-id "$JOB_ID" --tenant-id dev-local --input "$SOURCE_URI" --local-root ./.local_data --sync-db

   # Stage 2 + Stage 3: Gemini Helium Video Director (content_layers + chapter checkpoints) and camera path solve
   uv run python -m worker.cli stage2 \
     --job-id "$JOB_ID" --tenant-id dev-local --input "$SOURCE_URI" --local-root ./.local_data --sync-db

   # Stage 4 (<= 600s): Single-task render
   uv run python -m worker.cli render-single \
     --job-id "$JOB_ID" --tenant-id dev-local --render-run-id "$RUN_ID" --edl-version 1 \
     --input "$SOURCE_URI" --output-gcs-uri "$OUTPUT_URI" --local-root ./.local_data --sync-db

   # Stage 4 (> 600s): Map-Reduce chunk render and lossless concat reduce
   CLOUD_RUN_TASK_INDEX=0 CLOUD_RUN_TASK_COUNT=2 uv run python -m worker.cli render-map \
     --job-id "$JOB_ID" --tenant-id dev-local --render-run-id "$RUN_ID" --edl-version 1 \
     --input "$SOURCE_URI" --local-root ./.local_data --sync-db

   uv run python -m worker.cli render-reduce \
     --job-id "$JOB_ID" --tenant-id dev-local --render-run-id "$RUN_ID" --edl-version 1 \
     --input "$SOURCE_URI" --output-gcs-uri "$OUTPUT_URI" --local-root ./.local_data --sync-db

   # Failure callback (invoked by Cloud Workflows except blocks)
   uv run python -m worker.cli mark-failed \
     --job-id "$JOB_ID" --tenant-id dev-local --error-code WORKFLOW_FAILED \
     --error-message "Stage failed" --sync-db
   ```

## API Endpoint Summary

All `/api/v1/*` routes enforce server-side authentication, tenant scoping (`404` on cross-tenant lookups), per-tenant rate limits (`429`), and strict security headers.

| Method & Path | Purpose |
|---|---|
| `GET /healthz`, `GET /readyz` | Liveness probe and database readiness check (`200` / `503`). |
| `GET /api/v1/demos` | Return server-allowlisted sample clips (zero raw `gs://` URIs). |
| `POST /api/v1/jobs` | Create an `UPLOAD` job (`201` + V4 signed `upload_url`/`upload_headers`) or start a `DEMO` job (`202`). |
| `POST /api/v1/jobs/{job_id}/upload-complete` | Verify exact byte size and container magic bytes (`ftyp`/`moov` or EBML) and launch analysis (`202`). |
| `GET /api/v1/jobs`, `GET /api/v1/jobs/{job_id}` | List tenant jobs with cursor pagination/filters or fetch job detail and cost telemetry. |
| `GET /api/v1/jobs/{job_id}/events` | Stream database-backed SSE telemetry (`job_status`, `stage_progress`, `job_error`) with `Last-Event-ID` replay. |
| `GET /api/v1/jobs/{job_id}/edl` | Return the active versioned EDL, tracks, `MediaProfile`, fresh 15-minute signed URLs, and `ETag`. |
| `PUT /api/v1/jobs/{job_id}/edl` | Save HITL edits with `If-Match` optimistic locking, recompute Stage 3 `preview_path`, and persist `edl_v{N+1}`. |
| `POST /api/v1/jobs/{job_id}/render` | Trigger Air Gap rendering (`Idempotency-Key` deduplicated; zero AI re-analysis). |
| `GET /api/v1/jobs/{job_id}/download` | Mint fresh 15-minute signed playback and `Content-Disposition: attachment` download URLs. |
| `POST /api/v1/jobs/{job_id}/retry`, `POST /api/v1/jobs/{job_id}/cancel`, `DELETE /api/v1/jobs/{job_id}` | Retry from the last checkpoint, cancel an active workflow, or soft-delete an idle job. |

In `ENVIRONMENT=local` + `WORKFLOW_MODE=local_subprocess` only, `app/api/v1/local_storage.py` also mounts HMAC-signed resumable upload and download routes under `/api/v1/local-storage/*`. These routes never mount in `staging` or `prod`.

## Cloud Workflows & Docker Build

1. Build the unified non-root container image (`python:3.13-slim-bookworm` + `uv` + `ffmpeg`, UID `10001`):

   ```bash
   docker build -t smartcrop-backend:v3 .
   ```

2. Validate and deploy the two Cloud Workflows (`workflows/analysis_workflow.yaml` and `workflows/render_workflow.yaml`):

   ```bash
   uv run python -c "import yaml; yaml.safe_load(open('workflows/analysis_workflow.yaml')); yaml.safe_load(open('workflows/render_workflow.yaml')); print('YAML OK')"

   gcloud workflows deploy analysis-workflow \
     --project="$GCP_PROJECT" --location="$GCP_REGION" \
     --source=workflows/analysis_workflow.yaml

   gcloud workflows deploy render-workflow \
     --project="$GCP_PROJECT" --location="$GCP_REGION" \
     --source=workflows/render_workflow.yaml
   ```

## Test, Lint, and Typecheck

Run the full backend verification gate from `backend/`:

```bash
uv run ruff check app worker tests
uv run ruff format --check app worker tests
uv run mypy app worker
uv run pytest -v
```

Run individual test suites by marker:

```bash
uv run pytest -m unit -v   # Contracts, DB repository, camera solver, Option B director, CLI
uv run pytest -m api -v    # REST/SSE contracts, security boundaries, local E2E worker bridge
uv run pytest -m media -v  # 10-case live FFmpeg golden mastering suite
```

## Documentation

Read the full backend architecture and contract specifications in [../docs/specs/03_backend_spec.md](../docs/specs/03_backend_spec.md) and [../docs/specs/02_global_tdd.md](../docs/specs/02_global_tdd.md).
