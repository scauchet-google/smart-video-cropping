output "service_url" {
  description = "HTTPS URL of the Direct Cloud Run IAP Studio + API service."
  value       = google_cloud_run_v2_service.studio.uri
}

output "deterministic_service_url" {
  description = "Deterministic Cloud Run HTTPS URL used for default CORS configuration."
  value       = local.deterministic_service_url
}

output "iap_audience" {
  description = "Expected ES256 IAP JWT audience claim for the Cloud Run service."
  value       = local.iap_audience
}

output "gcs_bucket" {
  description = "Private GCS bucket hosting raw/, artifacts/, and outputs/ prefixes."
  value       = google_storage_bucket.media.name
}

output "cloudsql_connection_name" {
  description = "Cloud SQL PostgreSQL 16 instance connection name."
  value       = google_sql_database_instance.postgres.connection_name
}

output "database_secret_id" {
  description = "Secret Manager secret ID storing the asyncpg DATABASE_URL."
  value       = google_secret_manager_secret.database_url.secret_id
}

output "artifact_registry_repository" {
  description = "Artifact Registry Docker repository path."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.studio.repository_id}"
}

output "workflow_names" {
  description = "Deployed Cloud Workflows names."
  value = {
    analysis = google_workflows_workflow.analysis.name
    render   = google_workflows_workflow.render.name
  }
}

output "service_accounts" {
  description = "Least-privilege service account emails created for the deployment."
  value = {
    api       = google_service_account.api.email
    worker    = google_service_account.worker.email
    workflows = google_service_account.workflows.email
  }
}
