# Smart-Cropping Engine V3 — Terraform Infrastructure

This Terraform module provisions the complete Google Cloud Platform stack for Smart-Cropping Engine V3:

- **Unified Cloud Run Service (`smart-crop-studio`)**: Serves both the built Vite React SPA (`/app/static_dist`) and the FastAPI Control Plane behind Direct Cloud Run IAP (`iap_enabled = true`, `invoker_iam_disabled = false`).
- **Four Cloud Run Jobs**: Runs `stage0-probe`, `stage2-video-director`, `stage3-4-render-map`, and `stage4-render-reduce` with `command = ["/app/.venv/bin/python"]` for Cloud Workflows argument overrides.
- **Two Cloud Workflows**: Orchestrates `analysis-workflow` and `render-workflow` across the durable Air Gap.
- **Cloud SQL PostgreSQL 16 & Secret Manager**: Stores job state, EDL versions, render runs, and SSE events using a Unix socket `DATABASE_URL` secret.
- **Private GCS Bucket & Least-Privilege IAM**: Configures UBLA, Public Access Prevention, resumable upload CORS, Artifact Registry, and three scoped service accounts (`smart-crop-api`, `smart-crop-worker`, `smart-crop-workflows`).

## Prerequisites

- Terraform `>= 1.7.0`
- Google Cloud CLI (`gcloud`) authenticated with project admin permissions
- A container image built from `infra/Dockerfile.studio` and pushed to Artifact Registry

## Build the Container Image

Build and push the unified image from the repository root before you run `terraform apply`:

```bash
export GCP_PROJECT="your-gcp-project"
export GCP_REGION="europe-west1"
export IMAGE_URI="${GCP_REGION}-docker.pkg.dev/${GCP_PROJECT}/smart-crop/engine:v3"

gcloud artifacts repositories create smart-crop \
  --project="${GCP_PROJECT}" --location="${GCP_REGION}" --repository-format=docker || true

gcloud builds submit . \
  --project="${GCP_PROJECT}" --region="${GCP_REGION}" \
  --config=infra/cloudbuild.yaml \
  --substitutions="_IMAGE_URI=${IMAGE_URI}"
```

## Deploy with Terraform

1. Open `infra/terraform/` and initialize providers:

   ```bash
   cd infra/terraform
   terraform init
   ```

2. Create a local `terraform.tfvars` file (do not commit this file):

   ```hcl
   project_id  = "your-gcp-project"
   region      = "europe-west1"
   image_uri   = "europe-west1-docker.pkg.dev/your-gcp-project/smart-crop/engine:v3"
   iap_members = [
     "user:alice@example.com",
     "group:editors@example.com",
   ]
   ```

3. Preview and apply the infrastructure plan:

   ```bash
   terraform plan -out=tfplan
   terraform apply tfplan
   ```

4. Read the deployed HTTPS URL from Terraform outputs:

   ```bash
   terraform output service_url
   ```

## Production State Guidance

Configure a remote GCS backend (`backend "gcs"`) with bucket versioning enabled before deploying shared staging or production environments. Enable `deletion_protection = true` to protect the Cloud SQL PostgreSQL instance from accidental removal.
