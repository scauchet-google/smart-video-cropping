from __future__ import annotations

import asyncio
import json
import math
from typing import Any, Protocol

from google.cloud.workflows import executions_v1

from app.core.config import Settings
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    SmoothingPreset,
    TargetAspect,
)


class JobOrchestrator(Protocol):
    async def start_analysis(
        self,
        *,
        job_id: str,
        tenant_id: str,
        source_gcs_uri: str,
        preset: ContentPreset,
        smoothing: SmoothingPreset,
        target_aspect: TargetAspect,
        billing_tier: BillingTier,
    ) -> str: ...

    async def start_render(
        self,
        *,
        job_id: str,
        tenant_id: str,
        render_run_id: str,
        edl_version: int,
        duration_sec: float | None,
        source_gcs_uri: str = "",
        output_gcs_uri: str = "",
    ) -> str: ...

    async def cancel_execution(self, execution_id: str) -> None: ...


class CloudWorkflowsOrchestrator:
    """1P Google Cloud Workflows dispatcher for decoupled analysis and render workflows."""

    def __init__(
        self,
        settings: Settings,
        client: executions_v1.ExecutionsClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = client

    def _get_client(self) -> executions_v1.ExecutionsClient:
        if self._client is None:
            self._client = executions_v1.ExecutionsClient()
        return self._client

    def _workflow_parent(self, workflow_name: str) -> str:
        return (
            f"projects/{self._settings.gcp_project}"
            f"/locations/{self._settings.gcp_region}"
            f"/workflows/{workflow_name}"
        )

    async def start_analysis(
        self,
        *,
        job_id: str,
        tenant_id: str,
        source_gcs_uri: str,
        preset: ContentPreset,
        smoothing: SmoothingPreset,
        target_aspect: TargetAspect,
        billing_tier: BillingTier,
    ) -> str:
        payload = {
            "job_id": job_id,
            "tenant_id": tenant_id,
            "source_gcs_uri": source_gcs_uri,
            "artifacts_bucket": self._settings.artifacts_bucket,
            "content_preset": preset.value,
            "smoothing_preset": smoothing.value,
            "target_aspect": target_aspect.value,
            "billing_tier": billing_tier.value,
        }
        parent = self._workflow_parent(self._settings.analysis_workflow_name)

        def _create() -> str:
            execution = executions_v1.Execution(argument=json.dumps(payload))
            resp = self._get_client().create_execution(parent=parent, execution=execution)
            return str(resp.name)

        return await asyncio.to_thread(_create)

    async def start_render(
        self,
        *,
        job_id: str,
        tenant_id: str,
        render_run_id: str,
        edl_version: int,
        duration_sec: float | None,
        source_gcs_uri: str = "",
        output_gcs_uri: str = "",
    ) -> str:
        dur = float(duration_sec or 0.0)
        if dur <= self._settings.map_reduce_threshold_sec:
            task_count = 1
        else:
            desired = max(2, math.ceil(dur / float(self._settings.map_chunk_target_sec)))
            task_count = min(self._settings.max_map_tasks, desired)

        resolved_output = (
            output_gcs_uri
            or f"gs://{self._settings.outputs_bucket}/outputs/{tenant_id}/{job_id}/{render_run_id}/final.mp4"
        )
        payload = {
            "job_id": job_id,
            "tenant_id": tenant_id,
            "render_run_id": render_run_id,
            "edl_version": edl_version,
            "source_gcs_uri": source_gcs_uri,
            "output_gcs_uri": resolved_output,
            "duration_sec": dur,
            "task_count": task_count,
            "artifacts_bucket": self._settings.artifacts_bucket,
            "outputs_bucket": self._settings.outputs_bucket,
        }
        parent = self._workflow_parent(self._settings.render_workflow_name)

        def _create() -> str:
            execution = executions_v1.Execution(argument=json.dumps(payload))
            resp = self._get_client().create_execution(parent=parent, execution=execution)
            return str(resp.name)

        return await asyncio.to_thread(_create)

    async def cancel_execution(self, execution_id: str) -> None:
        if not execution_id:
            return

        def _cancel() -> None:
            self._get_client().cancel_execution(name=execution_id)

        await asyncio.to_thread(_cancel)


class InMemoryRecordingOrchestrator:
    """Deterministic in-memory JobOrchestrator for API tests and offline development."""

    def __init__(self) -> None:
        self.analysis_calls: list[dict[str, Any]] = []
        self.render_calls: list[dict[str, Any]] = []
        self.cancelled_executions: list[str] = []

    async def start_analysis(
        self,
        *,
        job_id: str,
        tenant_id: str,
        source_gcs_uri: str,
        preset: ContentPreset,
        smoothing: SmoothingPreset,
        target_aspect: TargetAspect,
        billing_tier: BillingTier,
    ) -> str:
        exec_id = f"exec-analysis-{len(self.analysis_calls) + 1}"
        self.analysis_calls.append(
            {
                "execution_id": exec_id,
                "job_id": job_id,
                "tenant_id": tenant_id,
                "source_gcs_uri": source_gcs_uri,
                "preset": preset,
                "smoothing": smoothing,
                "target_aspect": target_aspect,
                "billing_tier": billing_tier,
            }
        )
        return exec_id

    async def start_render(
        self,
        *,
        job_id: str,
        tenant_id: str,
        render_run_id: str,
        edl_version: int,
        duration_sec: float | None,
        source_gcs_uri: str = "",
        output_gcs_uri: str = "",
    ) -> str:
        exec_id = f"exec-render-{len(self.render_calls) + 1}"
        self.render_calls.append(
            {
                "execution_id": exec_id,
                "job_id": job_id,
                "tenant_id": tenant_id,
                "render_run_id": render_run_id,
                "edl_version": edl_version,
                "duration_sec": duration_sec,
                "source_gcs_uri": source_gcs_uri,
                "output_gcs_uri": output_gcs_uri,
            }
        )
        return exec_id

    async def cancel_execution(self, execution_id: str) -> None:
        self.cancelled_executions.append(execution_id)
