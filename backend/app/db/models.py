from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def _utcnow() -> datetime:
    return datetime.now(UTC)


JSON_COLUMN = JSON().with_variant(JSONB(), "postgresql")
BIGINT_PK = BigInteger().with_variant(Integer(), "sqlite")


class Base(DeclarativeBase):
    """Declarative base for Smart-Cropping Engine V3 ORM models."""


class JobRow(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("source_type IN ('UPLOAD', 'DEMO')", name="ck_jobs_source_type"),
        CheckConstraint(
            "status IN ('PENDING_UPLOAD','QUEUED_ANALYSIS','ANALYZING','AWAITING_AUDIT',"
            "'QUEUED_RENDER','RENDERING','COMPLETED','FAILED','CANCELLED')",
            name="ck_jobs_status",
        ),
        CheckConstraint(
            "content_preset IN ('AUTO_DIRECTOR','SPEAKER_INTERVIEW','SPORTS_ACTION','SCREEN_DEMO')",
            name="ck_jobs_content_preset",
        ),
        CheckConstraint(
            "smoothing_preset IN ('LOCKED','CINEMATIC','RESPONSIVE')",
            name="ck_jobs_smoothing_preset",
        ),
        CheckConstraint(
            "wide_fallback IN ('FIT_WIDTH_BLUR_PAD','STATIC_CENTER')",
            name="ck_jobs_wide_fallback",
        ),
        CheckConstraint("target_aspect IN ('9:16','4:5','1:1')", name="ck_jobs_target_aspect"),
        CheckConstraint("billing_tier IN ('INTERACTIVE','ARCHIVE')", name="ck_jobs_billing_tier"),
        CheckConstraint("progress_pct BETWEEN 0 AND 100", name="ck_jobs_progress_pct"),
        Index("idx_jobs_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False)
    demo_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_gcs_uri: Mapped[str] = mapped_column(Text, nullable=False)
    declared_mime: Mapped[str] = mapped_column(String(128), nullable=False)
    declared_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    verified_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    content_preset: Mapped[str] = mapped_column(String(32), nullable=False)
    smoothing_preset: Mapped[str] = mapped_column(String(32), nullable=False)
    wide_fallback: Mapped[str] = mapped_column(
        String(32), nullable=False, default="FIT_WIDTH_BLUR_PAD"
    )
    target_aspect: Mapped[str] = mapped_column(String(8), nullable=False, default="9:16")
    billing_tier: Mapped[str] = mapped_column(String(16), nullable=False, default="INTERACTIVE")
    media_manifest_gcs: Mapped[str | None] = mapped_column(Text, nullable=True)
    track_registry_gcs: Mapped[str | None] = mapped_column(Text, nullable=True)
    active_edl_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latest_render_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    last_good_render_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    active_workflow_exec: Mapped[str | None] = mapped_column(Text, nullable=True)
    checkpoint_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    progress_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_metrics_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_COLUMN, nullable=False, default=dict
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    row_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class EdlVersionRow(Base):
    __tablename__ = "edl_versions"
    __table_args__ = (
        CheckConstraint("author_type IN ('SYSTEM', 'USER')", name="ck_edl_author_type"),
    )

    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    author_type: Mapped[str] = mapped_column(String(16), nullable=False)
    author_id: Mapped[str] = mapped_column(String(255), nullable=False)
    edl_gcs_uri: Mapped[str] = mapped_column(Text, nullable=False)
    edl_summary: Mapped[dict[str, Any]] = mapped_column(JSON_COLUMN, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class RenderRunRow(Base):
    __tablename__ = "render_runs"
    __table_args__ = (
        CheckConstraint("target_aspect IN ('9:16','4:5','1:1')", name="ck_render_aspect"),
        CheckConstraint(
            "smoothing_preset IN ('LOCKED','CINEMATIC','RESPONSIVE')",
            name="ck_render_smoothing",
        ),
        CheckConstraint(
            "status IN ('QUEUED_RENDER','RENDERING','COMPLETED','FAILED','CANCELLED')",
            name="ck_render_status",
        ),
        UniqueConstraint("job_id", "idempotency_key", name="uq_render_job_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    edl_version: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    target_aspect: Mapped[str] = mapped_column(String(8), nullable=False)
    smoothing_preset: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    task_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    output_gcs_uri: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    codec_summary: Mapped[dict[str, Any]] = mapped_column(JSON_COLUMN, nullable=False, default=dict)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    workflow_exec: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JobEventRow(Base):
    __tablename__ = "job_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('job_status', 'stage_progress', 'job_error')",
            name="ck_job_events_type",
        ),
        Index("idx_job_events_job_seq", "job_id", "seq"),
    )

    seq: Mapped[int] = mapped_column(BIGINT_PK, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    progress_pct: Mapped[int] = mapped_column(Integer, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_COLUMN, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
