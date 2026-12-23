data "google_project" "current" {
  project_id = var.project_id
}

locals {
  bucket_name = var.gcs_bucket != "" ? var.gcs_bucket : var.project_id

  deterministic_service_url = "https://${var.service_name}-${data.google_project.current.number}.${var.region}.run.app"
  effective_origins         = length(var.allowed_origins) > 0 ? var.allowed_origins : [local.deterministic_service_url]
  iap_audience              = "/projects/${data.google_project.current.number}/locations/${var.region}/services/${var.service_name}"
  iap_service_agent         = "service-${data.google_project.current.number}@gcp-sa-iap.iam.gserviceaccount.com"

  required_apis = toset([
    "run.googleapis.com",
    "iap.googleapis.com",
    "workflows.googleapis.com",
    "workflowexecutions.googleapis.com",
    "cloudbuild.googleapis.com",
    "artifactregistry.googleapis.com",
    "sqladmin.googleapis.com",
    "secretmanager.googleapis.com",
    "aiplatform.googleapis.com",
    "storage.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
  ])

  worker_common_env = {
    ENVIRONMENT           = "prod"
    WORKFLOW_MODE         = "cloud_workflows"
    AUTH_MODE             = "iap"
    IAP_AUDIENCE          = local.iap_audience
    GCP_PROJECT           = var.project_id
    GCP_REGION            = var.region
    GCS_BUCKET            = local.bucket_name
    RAW_BUCKET            = local.bucket_name
    ARTIFACTS_BUCKET      = local.bucket_name
    OUTPUTS_BUCKET        = local.bucket_name
    VERTEX_LOCATION       = "global"
    GEMINI_MODEL          = "gemini-helium"
    GEMINI_FALLBACK_MODEL = "gemini-4-hydrogen"
    DIRECTOR_CONCURRENCY  = "8"
    ENABLE_CONTENT_LAYERS = "true"
  }

  worker_jobs = {
    "stage0-probe" = {
      cpu     = "4"
      memory  = "8Gi"
      timeout = "3600s"
    }
    "stage2-video-director" = {
      cpu     = "2"
      memory  = "4Gi"
      timeout = "3600s"
    }
    "stage3-4-render-map" = {
      cpu     = "4"
      memory  = "8Gi"
      timeout = "3600s"
    }
    "stage4-render-reduce" = {
      cpu     = "2"
      memory  = "4Gi"
      timeout = "1800s"
    }
  }
}

# ---------------------------------------------------------------------------
# APIs & Artifact Registry
# ---------------------------------------------------------------------------

resource "google_project_service" "apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "studio" {
  project       = var.project_id
  location      = var.region
  repository_id = var.artifact_registry_repo
  format        = "DOCKER"
  description   = "Smart-Cropping Engine V3 container images"

  depends_on = [google_project_service.apis]
}

# ---------------------------------------------------------------------------
# Private GCS Bucket & CORS
# ---------------------------------------------------------------------------

resource "google_storage_bucket" "media" {
  project                     = var.project_id
  name                        = local.bucket_name
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"

  cors {
    origin = local.effective_origins
    method = ["GET", "POST", "PUT", "HEAD", "OPTIONS"]
    response_header = [
      "Location",
      "Range",
      "ETag",
      "Content-Type",
      "Content-Range",
      "Authorization",
      "x-goog-resumable",
      "x-goog-content-length-range",
    ]
    max_age_seconds = 3600
  }

  depends_on = [google_project_service.apis]
}

# ---------------------------------------------------------------------------
# Least-Privilege Service Accounts & IAM Bindings
# ---------------------------------------------------------------------------

resource "google_service_account" "api" {
  project      = var.project_id
  account_id   = "smart-crop-api"
  display_name = "Smart-Cropping Control Plane API"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account" "worker" {
  project      = var.project_id
  account_id   = "smart-crop-worker"
  display_name = "Smart-Cropping Media & AI Worker"
  depends_on   = [google_project_service.apis]
}

resource "google_service_account" "workflows" {
  project      = var.project_id
  account_id   = "smart-crop-workflows"
  display_name = "Smart-Cropping Cloud Workflows Orchestrator"
  depends_on   = [google_project_service.apis]
}

# Control Plane IAM
resource "google_project_iam_member" "api_cloudsql" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.api.email}"
}

resource "google_project_iam_member" "api_workflows" {
  project = var.project_id
  role    = "roles/workflows.invoker"
  member  = "serviceAccount:${google_service_account.api.email}"
}

resource "google_project_iam_member" "api_logging" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.api.email}"
}

resource "google_service_account_iam_member" "api_self_signblob" {
  service_account_id = google_service_account.api.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.api.email}"
}

resource "google_storage_bucket_iam_member" "api_bucket" {
  bucket = google_storage_bucket.media.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.api.email}"
}

# Worker IAM
resource "google_project_iam_member" "worker_cloudsql" {
  project = var.project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_project_iam_member" "worker_vertex" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_project_iam_member" "worker_logging" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.worker.email}"
}

resource "google_storage_bucket_iam_member" "worker_bucket" {
  bucket = google_storage_bucket.media.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.worker.email}"
}

# Workflows IAM
resource "google_project_iam_member" "workflows_run_jobs" {
  project = var.project_id
  role    = "roles/run.jobsExecutorWithOverrides"
  member  = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_project_iam_member" "workflows_run_viewer" {
  project = var.project_id
  role    = "roles/run.viewer"
  member  = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_project_iam_member" "workflows_logging" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.workflows.email}"
}

resource "google_storage_bucket_iam_member" "workflows_bucket_viewer" {
  bucket = google_storage_bucket.media.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.workflows.email}"
}

# ---------------------------------------------------------------------------
# Cloud SQL PostgreSQL 16 & Secret Manager DATABASE_URL
# ---------------------------------------------------------------------------

resource "google_sql_database_instance" "postgres" {
  project             = var.project_id
  name                = var.db_instance_name
  database_version    = "POSTGRES_16"
  region              = var.region
  deletion_protection = var.deletion_protection

  settings {
    edition           = "ENTERPRISE"
    tier              = var.db_tier
    disk_type         = "PD_SSD"
    disk_autoresize   = true
    availability_type = "ZONAL"
  }

  depends_on = [google_project_service.apis]
}

resource "google_sql_database" "app" {
  project  = var.project_id
  instance = google_sql_database_instance.postgres.name
  name     = var.db_name
}

resource "random_password" "db_password" {
  length  = 32
  special = false
}

resource "google_sql_user" "app" {
  project  = var.project_id
  instance = google_sql_database_instance.postgres.name
  name     = var.db_user
  password = random_password.db_password.result
}

resource "google_secret_manager_secret" "database_url" {
  project   = var.project_id
  secret_id = var.db_secret_name

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "database_url" {
  secret = google_secret_manager_secret.database_url.id
  secret_data = format(
    "postgresql+asyncpg://%s:%s@/%s?host=/cloudsql/%s",
    google_sql_user.app.name,
    random_password.db_password.result,
    google_sql_database.app.name,
    google_sql_database_instance.postgres.connection_name,
  )
}

resource "google_secret_manager_secret_iam_member" "api_secret" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.database_url.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.api.email}"
}

resource "google_secret_manager_secret_iam_member" "worker_secret" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.database_url.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.worker.email}"
}

# ---------------------------------------------------------------------------
# Cloud Run Jobs (Media & AI Worker Plane)
# ---------------------------------------------------------------------------

resource "google_cloud_run_v2_job" "workers" {
  for_each = local.worker_jobs

  project  = var.project_id
  name     = each.key
  location = var.region

  template {
    task_count = 1

    template {
      service_account = google_service_account.worker.email
      timeout         = each.value.timeout
      max_retries     = 2

      volumes {
        name = "cloudsql"
        cloud_sql_instance {
          instances = [google_sql_database_instance.postgres.connection_name]
        }
      }

      containers {
        image   = var.image_uri
        command = ["/app/.venv/bin/python"]

        resources {
          limits = {
            cpu    = each.value.cpu
            memory = each.value.memory
          }
        }

        volume_mounts {
          name       = "cloudsql"
          mount_path = "/cloudsql"
        }

        dynamic "env" {
          for_each = local.worker_common_env
          content {
            name  = env.key
            value = env.value
          }
        }

        env {
          name = "DATABASE_URL"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.database_url.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_version.database_url,
    google_secret_manager_secret_iam_member.worker_secret,
    google_project_iam_member.worker_cloudsql,
  ]
}

# ---------------------------------------------------------------------------
# Cloud Workflows (Decoupled Phase 1 Analysis & Phase 2 Render)
# ---------------------------------------------------------------------------

resource "google_workflows_workflow" "analysis" {
  project         = var.project_id
  name            = "analysis-workflow"
  region          = var.region
  description     = "Smart-Cropping Engine V3 Phase 1 Analysis Workflow (Stage 0 -> Stage 2)"
  service_account = google_service_account.workflows.email
  source_contents = file("${path.module}/../../backend/workflows/analysis_workflow.yaml")

  depends_on = [
    google_project_service.apis,
    google_cloud_run_v2_job.workers,
  ]
}

resource "google_workflows_workflow" "render" {
  project         = var.project_id
  name            = "render-workflow"
  region          = var.region
  description     = "Smart-Cropping Engine V3 Phase 2 Air Gap Render Workflow (Fast Path & Map-Reduce)"
  service_account = google_service_account.workflows.email
  source_contents = file("${path.module}/../../backend/workflows/render_workflow.yaml")

  depends_on = [
    google_project_service.apis,
    google_cloud_run_v2_job.workers,
  ]
}

# ---------------------------------------------------------------------------
# Cloud Run Service (Unified SPA + FastAPI Control Plane with Direct IAP)
# ---------------------------------------------------------------------------

resource "google_cloud_run_v2_service" "studio" {
  project              = var.project_id
  name                 = var.service_name
  location             = var.region
  ingress              = "INGRESS_TRAFFIC_ALL"
  iap_enabled          = true
  invoker_iam_disabled = false

  template {
    service_account = google_service_account.api.email
    timeout         = "3600s"

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.postgres.connection_name]
      }
    }

    containers {
      image = var.image_uri

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      env {
        name  = "ENVIRONMENT"
        value = "prod"
      }
      env {
        name  = "WORKFLOW_MODE"
        value = "cloud_workflows"
      }
      env {
        name  = "AUTH_MODE"
        value = "iap"
      }
      env {
        name  = "IAP_AUDIENCE"
        value = local.iap_audience
      }
      env {
        name  = "STATIC_DIST_DIR"
        value = "/app/static_dist"
      }
      env {
        name  = "SIGNING_SERVICE_ACCOUNT_EMAIL"
        value = google_service_account.api.email
      }
      env {
        name  = "GCP_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GCP_REGION"
        value = var.region
      }
      env {
        name  = "GCS_BUCKET"
        value = local.bucket_name
      }
      env {
        name  = "RAW_BUCKET"
        value = local.bucket_name
      }
      env {
        name  = "ARTIFACTS_BUCKET"
        value = local.bucket_name
      }
      env {
        name  = "OUTPUTS_BUCKET"
        value = local.bucket_name
      }
      env {
        name  = "VERTEX_LOCATION"
        value = "global"
      }
      env {
        name  = "ANALYSIS_WORKFLOW_NAME"
        value = google_workflows_workflow.analysis.name
      }
      env {
        name  = "RENDER_WORKFLOW_NAME"
        value = google_workflows_workflow.render.name
      }
      env {
        name  = "GEMINI_MODEL"
        value = "gemini-helium"
      }
      env {
        name  = "GEMINI_FALLBACK_MODEL"
        value = "gemini-4-hydrogen"
      }
      env {
        name  = "DIRECTOR_CONCURRENCY"
        value = "8"
      }
      env {
        name  = "ENABLE_CONTENT_LAYERS"
        value = "true"
      }
      env {
        name  = "ALLOWED_ORIGINS"
        value = jsonencode(local.effective_origins)
      }
      env {
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.database_url.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_service.apis,
    google_secret_manager_secret_version.database_url,
    google_secret_manager_secret_iam_member.api_secret,
    google_project_iam_member.api_cloudsql,
    google_workflows_workflow.analysis,
    google_workflows_workflow.render,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "iap_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.studio.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${local.iap_service_agent}"
}

resource "google_iap_web_cloud_run_service_iam_member" "iap_access" {
  for_each = toset(var.iap_members)

  project                = var.project_id
  location               = var.region
  cloud_run_service_name = google_cloud_run_v2_service.studio.name
  role                   = "roles/iap.httpsResourceAccessor"
  member                 = each.value
}
