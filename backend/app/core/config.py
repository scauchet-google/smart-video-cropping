from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime configuration for Smart-Cropping Engine V3 (Option B)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: Literal["local", "staging", "prod"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Database (SQLite WAL locally; Cloud SQL PostgreSQL in staging/prod)
    database_url: str = "sqlite+aiosqlite:///./smart_crop_local.db"

    # GCP Infrastructure (live project defaults)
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
    static_dist_dir: str = ""

    # Vertex AI (1P Stack — Option B Native Video Understanding; min floor gemini-4-hydrogen)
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
    analysis_proxy_threshold_bytes: int = 1_800 * 1024 * 1024
    transcript_prepass_min_duration_sec: int = 300
    enable_content_layers: bool = True
    enable_fast_track_refinement: bool = True
    fast_track_motion_threshold: float = 5.0
    subject_clipped_threshold: float = 0.70

    @field_validator("allowed_origins")
    @classmethod
    def reject_wildcard_origin(cls, origins: list[str]) -> list[str]:
        if any(origin.strip() == "*" for origin in origins):
            raise ValueError("Wildcard CORS origin '*' is forbidden.")
        return origins

    @model_validator(mode="after")
    def validate_safety_invariants(self) -> Settings:
        if self.environment != "local":
            if self.auth_mode == "dev_bypass":
                raise ValueError(
                    "auth_mode='dev_bypass' is permitted only when environment='local'."
                )
            if self.auth_mode == "iap" and not self.iap_audience.strip():
                raise ValueError("iap_audience is required when auth_mode='iap' outside local.")
            if self.auth_mode == "oidc" and not self.oidc_audience.strip():
                raise ValueError("oidc_audience is required when auth_mode='oidc' outside local.")

        forbidden_models = ("videointelligence", "gemini-2.", "gemini-3.")
        for candidate in (self.gemini_model, self.gemini_fallback_model):
            lower = candidate.lower()
            if any(bad in lower for bad in forbidden_models):
                raise ValueError(f"Deprecated model '{candidate}' is forbidden in V3.")
        return self


def get_settings() -> Settings:
    """Return a validated Settings instance."""
    return Settings()
