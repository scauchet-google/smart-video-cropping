variable "project_id" {
  type        = string
  description = "Google Cloud project ID for Smart-Cropping Engine V3."
}

variable "region" {
  type        = string
  default     = "europe-west1"
  description = "Google Cloud region for Cloud Run, Cloud SQL, Artifact Registry, and Cloud Workflows."
}

variable "gcs_bucket" {
  type        = string
  default     = ""
  description = "Private GCS bucket name for raw, artifacts, and outputs prefixes. Defaults to project_id when empty."
}

variable "artifact_registry_repo" {
  type        = string
  default     = "smart-crop"
  description = "Artifact Registry Docker repository ID."
}

variable "image_uri" {
  type        = string
  description = "Full container image URI built from infra/Dockerfile.studio (for example, europe-west1-docker.pkg.dev/<project>/smart-crop/engine:v3)."
}

variable "db_instance_name" {
  type        = string
  default     = "smart-crop-pg"
  description = "Cloud SQL PostgreSQL 16 instance name."
}

variable "db_tier" {
  type        = string
  default     = "db-f1-micro"
  description = "Cloud SQL machine tier."
}

variable "db_name" {
  type        = string
  default     = "smartcrop"
  description = "PostgreSQL application database name."
}

variable "db_user" {
  type        = string
  default     = "smartcrop"
  description = "PostgreSQL application user name."
}

variable "db_secret_name" {
  type        = string
  default     = "smart-crop-database-url"
  description = "Secret Manager secret ID storing the asyncpg DATABASE_URL."
}

variable "service_name" {
  type        = string
  default     = "smart-crop-studio"
  description = "Cloud Run service name serving both the built Vite SPA and FastAPI Control Plane."
}

variable "iap_members" {
  type        = list(string)
  default     = []
  description = "IAM members granted roles/iap.httpsResourceAccessor (for example, [\"user:alice@example.com\", \"group:editors@example.com\"])."
}

variable "allowed_origins" {
  type        = list(string)
  default     = []
  description = "Explicit CORS origins for the API and GCS bucket. Defaults to the deterministic Cloud Run HTTPS URL when empty."
}

variable "deletion_protection" {
  type        = bool
  default     = false
  description = "Set true in production to prevent accidental Cloud SQL instance deletion."
}
