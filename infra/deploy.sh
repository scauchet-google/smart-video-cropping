#!/usr/bin/env bash
# Idempotent GCP deployment script for Smart-Cropping Engine V3.
# Deploys:
#   - Artifact Registry Docker repository
#   - Private GCS bucket with CORS for direct browser resumable uploads
#   - Three least-privilege Service Accounts (API, Worker, Workflows)
#   - Cloud SQL PostgreSQL 16 + Secret Manager DATABASE_URL
#   - Unified Cloud Build image (Vite SPA + FastAPI Control Plane + Media Worker)
#   - Four Cloud Run Jobs (stage0-probe, stage2-video-director, stage3-4-render-map, stage4-render-reduce)
#   - Two Cloud Workflows (analysis-workflow, render-workflow)
#   - Direct Cloud Run IAP Service (smart-crop-studio) serving SPA + API
#
# Usage:
#   GCP_PROJECT=my-gcp-project IAP_MEMBERS="user:alice@example.com" ./infra/deploy.sh

set -euo pipefail

if [[ -z "${GCP_PROJECT:-}" ]]; then
  echo "ERROR: GCP_PROJECT environment variable is required." >&2
  echo "Usage: GCP_PROJECT=<project-id> [GCP_REGION=europe-west1] [IAP_MEMBERS=user:alice@example.com] $0" >&2
  exit 1
fi

GCP_REGION="${GCP_REGION:-europe-west1}"
GCS_BUCKET="${GCS_BUCKET:-${GCP_PROJECT}}"
AR_REPO="${AR_REPO:-smart-crop}"
IMAGE_TAG="${IMAGE_TAG:-v3}"
DB_INSTANCE="${DB_INSTANCE:-smart-crop-pg}"
DB_TIER="${DB_TIER:-db-f1-micro}"
DB_NAME="${DB_NAME:-smartcrop}"
DB_USER="${DB_USER:-smartcrop}"
DB_SECRET_NAME="${DB_SECRET_NAME:-smart-crop-database-url}"
SERVICE_NAME="${SERVICE_NAME:-smart-crop-studio}"
IAP_MEMBERS="${IAP_MEMBERS:-}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

log() {
  printf '[deploy] %s\n' "$*"
}

API_SA="smart-crop-api@${GCP_PROJECT}.iam.gserviceaccount.com"
WORKER_SA="smart-crop-worker@${GCP_PROJECT}.iam.gserviceaccount.com"
WORKFLOWS_SA="smart-crop-workflows@${GCP_PROJECT}.iam.gserviceaccount.com"
IMAGE_URI="${GCP_REGION}-docker.pkg.dev/${GCP_PROJECT}/${AR_REPO}/engine:${IMAGE_TAG}"
INSTANCE_CONNECTION_NAME="${GCP_PROJECT}:${GCP_REGION}:${DB_INSTANCE}"

log "1/11 Enabling required Google Cloud APIs in ${GCP_PROJECT}..."
gcloud services enable \
  run.googleapis.com \
  iap.googleapis.com \
  workflows.googleapis.com \
  workflowexecutions.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  sqladmin.googleapis.com \
  secretmanager.googleapis.com \
  aiplatform.googleapis.com \
  storage.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  --project="${GCP_PROJECT}"

PROJECT_NUMBER="$(gcloud projects describe "${GCP_PROJECT}" --format='value(projectNumber)')"
IAP_SERVICE_AGENT="service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com"
IAP_AUDIENCE="/projects/${PROJECT_NUMBER}/locations/${GCP_REGION}/services/${SERVICE_NAME}"

# Ensure IAP and Workflows service identities exist immediately after enabling APIs.
gcloud beta services identity create \
  --service=iap.googleapis.com \
  --project="${GCP_PROJECT}" >/dev/null 2>&1 || true
gcloud beta services identity create \
  --service=workflows.googleapis.com \
  --project="${GCP_PROJECT}" >/dev/null 2>&1 || true

log "2/11 Ensuring Artifact Registry repository ${AR_REPO} (${GCP_REGION})..."
if ! gcloud artifacts repositories describe "${AR_REPO}" \
  --project="${GCP_PROJECT}" \
  --location="${GCP_REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --project="${GCP_PROJECT}" \
    --location="${GCP_REGION}" \
    --repository-format=docker \
    --description="Smart-Cropping Engine V3 container images"
fi

log "3/11 Ensuring private GCS bucket gs://${GCS_BUCKET}..."
if ! gcloud storage buckets describe "gs://${GCS_BUCKET}" --project="${GCP_PROJECT}" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://${GCS_BUCKET}" \
    --project="${GCP_PROJECT}" \
    --location="${GCP_REGION}" \
    --uniform-bucket-level-access \
    --public-access-prevention
else
  gcloud storage buckets update "gs://${GCS_BUCKET}" \
    --uniform-bucket-level-access \
    --public-access-prevention >/dev/null
fi

log "4/11 Ensuring least-privilege service accounts and IAM bindings..."
ensure_sa() {
  local name="$1"
  local display_name="$2"
  local email="${name}@${GCP_PROJECT}.iam.gserviceaccount.com"
  if ! gcloud iam service-accounts describe "${email}" --project="${GCP_PROJECT}" >/dev/null 2>&1; then
    gcloud iam service-accounts create "${name}" \
      --project="${GCP_PROJECT}" \
      --display-name="${display_name}"
  fi
}

ensure_sa "smart-crop-api" "Smart-Cropping Control Plane API"
ensure_sa "smart-crop-worker" "Smart-Cropping Media & AI Worker"
ensure_sa "smart-crop-workflows" "Smart-Cropping Cloud Workflows Orchestrator"

bind_project_role() {
  local member="$1"
  local role="$2"
  gcloud projects add-iam-policy-binding "${GCP_PROJECT}" \
    --member="${member}" \
    --role="${role}" \
    --condition=None \
    --quiet >/dev/null
}

# Control Plane SA bindings
bind_project_role "serviceAccount:${API_SA}" "roles/cloudsql.client"
bind_project_role "serviceAccount:${API_SA}" "roles/workflows.invoker"
bind_project_role "serviceAccount:${API_SA}" "roles/logging.logWriter"
gcloud iam service-accounts add-iam-policy-binding "${API_SA}" \
  --project="${GCP_PROJECT}" \
  --member="serviceAccount:${API_SA}" \
  --role="roles/iam.serviceAccountTokenCreator" \
  --condition=None \
  --quiet >/dev/null
gcloud storage buckets add-iam-policy-binding "gs://${GCS_BUCKET}" \
  --member="serviceAccount:${API_SA}" \
  --role="roles/storage.objectAdmin" \
  --quiet >/dev/null

# Worker SA bindings
bind_project_role "serviceAccount:${WORKER_SA}" "roles/cloudsql.client"
bind_project_role "serviceAccount:${WORKER_SA}" "roles/aiplatform.user"
bind_project_role "serviceAccount:${WORKER_SA}" "roles/logging.logWriter"
gcloud storage buckets add-iam-policy-binding "gs://${GCS_BUCKET}" \
  --member="serviceAccount:${WORKER_SA}" \
  --role="roles/storage.objectAdmin" \
  --quiet >/dev/null

# Workflows SA bindings
bind_project_role "serviceAccount:${WORKFLOWS_SA}" "roles/run.jobsExecutorWithOverrides"
bind_project_role "serviceAccount:${WORKFLOWS_SA}" "roles/run.viewer"
bind_project_role "serviceAccount:${WORKFLOWS_SA}" "roles/logging.logWriter"
gcloud storage buckets add-iam-policy-binding "gs://${GCS_BUCKET}" \
  --member="serviceAccount:${WORKFLOWS_SA}" \
  --role="roles/storage.objectViewer" \
  --quiet >/dev/null

log "5/11 Provisioning Cloud SQL PostgreSQL 16 (${DB_INSTANCE}) and Secret Manager DSN..."
if ! gcloud sql instances describe "${DB_INSTANCE}" --project="${GCP_PROJECT}" >/dev/null 2>&1; then
  gcloud sql instances create "${DB_INSTANCE}" \
    --project="${GCP_PROJECT}" \
    --database-version=POSTGRES_16 \
    --edition=ENTERPRISE \
    --tier="${DB_TIER}" \
    --region="${GCP_REGION}" \
    --storage-type=SSD \
    --storage-auto-increase
fi

if ! gcloud sql databases describe "${DB_NAME}" \
  --instance="${DB_INSTANCE}" \
  --project="${GCP_PROJECT}" >/dev/null 2>&1; then
  gcloud sql databases create "${DB_NAME}" \
    --instance="${DB_INSTANCE}" \
    --project="${GCP_PROJECT}"
fi

if ! gcloud secrets describe "${DB_SECRET_NAME}" --project="${GCP_PROJECT}" >/dev/null 2>&1; then
  gcloud secrets create "${DB_SECRET_NAME}" \
    --project="${GCP_PROJECT}" \
    --replication-policy=automatic
fi

EXISTING_SECRET_VERSION="$(
  gcloud secrets versions list "${DB_SECRET_NAME}" \
    --project="${GCP_PROJECT}" \
    --filter="state=ENABLED" \
    --limit=1 \
    --format="value(name)" 2>/dev/null || true
)"

if [[ -z "${EXISTING_SECRET_VERSION}" ]]; then
  DB_PASSWORD="$(openssl rand -hex 24)"
  if gcloud sql users list \
    --instance="${DB_INSTANCE}" \
    --project="${GCP_PROJECT}" \
    --filter="name=${DB_USER}" \
    --format="value(name)" | grep -qx "${DB_USER}"; then
    gcloud sql users set-password "${DB_USER}" \
      --instance="${DB_INSTANCE}" \
      --project="${GCP_PROJECT}" \
      --password="${DB_PASSWORD}"
  else
    gcloud sql users create "${DB_USER}" \
      --instance="${DB_INSTANCE}" \
      --project="${GCP_PROJECT}" \
      --password="${DB_PASSWORD}"
  fi
  printf 'postgresql+asyncpg://%s:%s@/%s?host=/cloudsql/%s' \
    "${DB_USER}" "${DB_PASSWORD}" "${DB_NAME}" "${INSTANCE_CONNECTION_NAME}" \
    | gcloud secrets versions add "${DB_SECRET_NAME}" \
        --project="${GCP_PROJECT}" \
        --data-file=- >/dev/null
  unset DB_PASSWORD
  log "Created initial database user and Secret Manager DSN version."
else
  log "Reusing existing enabled Secret Manager DSN version (${DB_SECRET_NAME})."
fi

for sa in "${API_SA}" "${WORKER_SA}"; do
  gcloud secrets add-iam-policy-binding "${DB_SECRET_NAME}" \
    --project="${GCP_PROJECT}" \
    --member="serviceAccount:${sa}" \
    --role="roles/secretmanager.secretAccessor" \
    --condition=None \
    --quiet >/dev/null
done

log "6/11 Building unified Studio + Worker image via Cloud Build (${IMAGE_URI})..."
gcloud builds submit "${REPO_ROOT}" \
  --project="${GCP_PROJECT}" \
  --region="${GCP_REGION}" \
  --config="${REPO_ROOT}/infra/cloudbuild.yaml" \
  --substitutions="_IMAGE_URI=${IMAGE_URI}"

log "7/11 Deploying 4 Cloud Run Jobs (with --command=/app/.venv/bin/python for Workflows overrides)..."
WORKER_ENV_FILE="${TMP_DIR}/worker-env.yaml"
cat > "${WORKER_ENV_FILE}" <<EOF
ENVIRONMENT: "prod"
WORKFLOW_MODE: "cloud_workflows"
AUTH_MODE: "iap"
IAP_AUDIENCE: "${IAP_AUDIENCE}"
GCP_PROJECT: "${GCP_PROJECT}"
GCP_REGION: "${GCP_REGION}"
GCS_BUCKET: "${GCS_BUCKET}"
RAW_BUCKET: "${GCS_BUCKET}"
ARTIFACTS_BUCKET: "${GCS_BUCKET}"
OUTPUTS_BUCKET: "${GCS_BUCKET}"
VERTEX_LOCATION: "global"
GEMINI_MODEL: "gemini-helium"
GEMINI_FALLBACK_MODEL: "gemini-4-hydrogen"
DIRECTOR_CONCURRENCY: "8"
ENABLE_CONTENT_LAYERS: "true"
EOF

deploy_worker_job() {
  local job_name="$1"
  local cpu="$2"
  local memory="$3"
  local timeout="$4"
  gcloud run jobs deploy "${job_name}" \
    --project="${GCP_PROJECT}" \
    --region="${GCP_REGION}" \
    --image="${IMAGE_URI}" \
    --command="/app/.venv/bin/python" \
    --service-account="${WORKER_SA}" \
    --cpu="${cpu}" \
    --memory="${memory}" \
    --task-timeout="${timeout}" \
    --max-retries=2 \
    --set-cloudsql-instances="${INSTANCE_CONNECTION_NAME}" \
    --set-secrets="DATABASE_URL=${DB_SECRET_NAME}:latest" \
    --env-vars-file="${WORKER_ENV_FILE}"
}

deploy_worker_job "stage0-probe" "4" "8Gi" "3600s"
deploy_worker_job "stage2-video-director" "2" "4Gi" "3600s"
deploy_worker_job "stage3-4-render-map" "4" "8Gi" "3600s"
deploy_worker_job "stage4-render-reduce" "2" "4Gi" "1800s"

log "8/11 Deploying Cloud Workflows (analysis-workflow and render-workflow)..."
gcloud workflows deploy "analysis-workflow" \
  --project="${GCP_PROJECT}" \
  --location="${GCP_REGION}" \
  --source="${REPO_ROOT}/backend/workflows/analysis_workflow.yaml" \
  --service-account="${WORKFLOWS_SA}"

gcloud workflows deploy "render-workflow" \
  --project="${GCP_PROJECT}" \
  --location="${GCP_REGION}" \
  --source="${REPO_ROOT}/backend/workflows/render_workflow.yaml" \
  --service-account="${WORKFLOWS_SA}"

log "9/11 Deploying Direct Cloud Run IAP service (${SERVICE_NAME})..."
DETERMINISTIC_URL="https://${SERVICE_NAME}-${PROJECT_NUMBER}.${GCP_REGION}.run.app"
EXISTING_SERVICE_URL="$(
  gcloud run services describe "${SERVICE_NAME}" \
    --project="${GCP_PROJECT}" \
    --region="${GCP_REGION}" \
    --format='value(status.url)' 2>/dev/null || true
)"

build_origins_json() {
  local primary="$1"
  local secondary="$2"
  if [[ -n "${primary}" && "${primary}" != "${secondary}" ]]; then
    printf '["%s","%s"]' "${primary}" "${secondary}"
  else
    printf '["%s"]' "${secondary}"
  fi
}

BOOTSTRAP_ORIGINS_JSON="$(build_origins_json "${EXISTING_SERVICE_URL}" "${DETERMINISTIC_URL}")"

write_api_env_file() {
  local target_file="$1"
  local origins_json="$2"
  cat > "${target_file}" <<EOF
ENVIRONMENT: "prod"
WORKFLOW_MODE: "cloud_workflows"
AUTH_MODE: "iap"
IAP_AUDIENCE: "${IAP_AUDIENCE}"
STATIC_DIST_DIR: "/app/static_dist"
SIGNING_SERVICE_ACCOUNT_EMAIL: "${API_SA}"
GCP_PROJECT: "${GCP_PROJECT}"
GCP_REGION: "${GCP_REGION}"
GCS_BUCKET: "${GCS_BUCKET}"
RAW_BUCKET: "${GCS_BUCKET}"
ARTIFACTS_BUCKET: "${GCS_BUCKET}"
OUTPUTS_BUCKET: "${GCS_BUCKET}"
VERTEX_LOCATION: "global"
ANALYSIS_WORKFLOW_NAME: "analysis-workflow"
RENDER_WORKFLOW_NAME: "render-workflow"
GEMINI_MODEL: "gemini-helium"
GEMINI_FALLBACK_MODEL: "gemini-4-hydrogen"
DIRECTOR_CONCURRENCY: "8"
ENABLE_CONTENT_LAYERS: "true"
ALLOWED_ORIGINS: '${origins_json}'
EOF
}

API_ENV_FILE="${TMP_DIR}/api-env.yaml"
write_api_env_file "${API_ENV_FILE}" "${BOOTSTRAP_ORIGINS_JSON}"

gcloud run deploy "${SERVICE_NAME}" \
  --project="${GCP_PROJECT}" \
  --region="${GCP_REGION}" \
  --image="${IMAGE_URI}" \
  --service-account="${API_SA}" \
  --iap \
  --invoker-iam-check \
  --cpu=2 \
  --memory=2Gi \
  --min-instances=0 \
  --max-instances=5 \
  --timeout=3600 \
  --set-cloudsql-instances="${INSTANCE_CONNECTION_NAME}" \
  --set-secrets="DATABASE_URL=${DB_SECRET_NAME}:latest" \
  --env-vars-file="${API_ENV_FILE}"

SERVICE_URL="$(
  gcloud run services describe "${SERVICE_NAME}" \
    --project="${GCP_PROJECT}" \
    --region="${GCP_REGION}" \
    --format='value(status.url)'
)"
FINAL_ORIGINS_JSON="$(build_origins_json "${SERVICE_URL}" "${DETERMINISTIC_URL}")"

if [[ "${FINAL_ORIGINS_JSON}" != "${BOOTSTRAP_ORIGINS_JSON}" ]]; then
  log "Updating ALLOWED_ORIGINS on ${SERVICE_NAME} to deployed URLs (${FINAL_ORIGINS_JSON})..."
  write_api_env_file "${API_ENV_FILE}" "${FINAL_ORIGINS_JSON}"
  gcloud run services update "${SERVICE_NAME}" \
    --project="${GCP_PROJECT}" \
    --region="${GCP_REGION}" \
    --set-secrets="DATABASE_URL=${DB_SECRET_NAME}:latest" \
    --env-vars-file="${API_ENV_FILE}"
fi

# Allow the IAP service agent to invoke the --invoker-iam-check Cloud Run service.
gcloud run services add-iam-policy-binding "${SERVICE_NAME}" \
  --project="${GCP_PROJECT}" \
  --region="${GCP_REGION}" \
  --member="serviceAccount:${IAP_SERVICE_AGENT}" \
  --role="roles/run.invoker" \
  --quiet >/dev/null

log "10/11 Configuring IAP access bindings..."
if [[ -n "${IAP_MEMBERS}" ]]; then
  IFS=',' read -r -a MEMBERS_ARRAY <<< "${IAP_MEMBERS}"
  for raw_member in "${MEMBERS_ARRAY[@]}"; do
    member="$(printf '%s' "${raw_member}" | xargs)"
    if [[ -n "${member}" ]]; then
      gcloud iap web add-iam-policy-binding \
        --project="${GCP_PROJECT}" \
        --region="${GCP_REGION}" \
        --resource-type=cloud-run \
        --service="${SERVICE_NAME}" \
        --member="${member}" \
        --role="roles/iap.httpsResourceAccessor" \
        --quiet >/dev/null
      log "Granted roles/iap.httpsResourceAccessor to ${member}."
    fi
  done
else
  log "IAP_MEMBERS not set; skipping IAP user/group bindings."
fi

log "11/11 Configuring GCS CORS on gs://${GCS_BUCKET} for ${FINAL_ORIGINS_JSON}..."
CORS_FILE="${TMP_DIR}/gcs-cors.json"
cat > "${CORS_FILE}" <<EOF
[
  {
    "origin": ${FINAL_ORIGINS_JSON},
    "method": ["GET", "POST", "PUT", "HEAD", "OPTIONS"],
    "responseHeader": [
      "Location",
      "Range",
      "ETag",
      "Content-Type",
      "Content-Range",
      "Authorization",
      "x-goog-resumable",
      "x-goog-content-length-range"
    ],
    "maxAgeSeconds": 3600
  }
]
EOF

gcloud storage buckets update "gs://${GCS_BUCKET}" --cors-file="${CORS_FILE}"

log "Deployment complete."
printf '\n'
printf '  Service URL:  %s\n' "${SERVICE_URL}"
printf '  IAP Audience: %s\n' "${IAP_AUDIENCE}"
printf '  GCS Bucket:   gs://%s\n' "${GCS_BUCKET}"
printf '  Cloud SQL:    %s\n' "${INSTANCE_CONNECTION_NAME}"
printf '  Image URI:    %s\n' "${IMAGE_URI}"
