from __future__ import annotations

import math
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import Field

from app.models.contracts import ShotSegment, StrictModel


class ChunkSpec(StrictModel):
    """Single shot-aligned Map-Reduce render partition."""

    chunk_index: int = Field(ge=0)
    start_shot_idx: int = Field(ge=0)
    end_shot_idx: int = Field(gt=0)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    expected_frames: int = Field(gt=0)


class ChunkManifest(StrictModel):
    """Manifest persisted alongside Map-Reduce chunk artifacts."""

    schema_version: str = "3.0"
    job_id: str = Field(min_length=1)
    render_run_id: str = Field(min_length=1)
    edl_version: int = Field(ge=1)
    total_frames: int = Field(gt=0)
    chunks: list[ChunkSpec] = Field(min_length=1)


def plan_render_chunks(
    shots: list[ShotSegment],
    target_chunk_sec: float = 300.0,
    single_task_max_sec: float = 600.0,
    *,
    max_tasks: int = 24,
) -> list[tuple[int, int]]:
    """Partition whole shots into contiguous half-open [start_idx, end_idx) render chunks.

    Clips with total duration <= ``single_task_max_sec`` run on the single-task fast path.
    Longer clips partition strictly along shot boundaries into balanced chunks targeting
    ``target_chunk_sec`` up to ``max_tasks`` parallel tasks.
    """
    if target_chunk_sec <= 0.0:
        raise ValueError("target_chunk_sec must be strictly positive.")
    if single_task_max_sec <= 0.0:
        raise ValueError("single_task_max_sec must be strictly positive.")
    if max_tasks < 1:
        raise ValueError("max_tasks must be at least 1.")
    if not shots:
        return []

    total_duration = sum(shot.duration_sec for shot in shots)
    if total_duration <= single_task_max_sec or len(shots) == 1 or max_tasks == 1:
        return [(0, len(shots))]

    desired_chunks = max(2, math.ceil(total_duration / target_chunk_sec))
    num_chunks = min(len(shots), max_tasks, desired_chunks)
    effective_target = total_duration / num_chunks

    chunks: list[tuple[int, int]] = []
    start_idx = 0
    accumulated_sec = 0.0

    for idx, shot in enumerate(shots):
        accumulated_sec += shot.duration_sec
        remaining_shots = len(shots) - (idx + 1)
        remaining_slots = num_chunks - len(chunks) - 1
        if remaining_slots <= 0:
            continue
        if accumulated_sec >= effective_target or remaining_shots == remaining_slots:
            chunks.append((start_idx, idx + 1))
            start_idx = idx + 1
            accumulated_sec = 0.0

    if start_idx < len(shots):
        chunks.append((start_idx, len(shots)))

    return chunks


def build_chunk_manifest(
    job_id: str,
    render_run_id: str,
    edl_version: int,
    shots: list[ShotSegment],
    *,
    target_chunk_sec: float = 300.0,
    single_task_max_sec: float = 600.0,
    max_tasks: int = 24,
) -> ChunkManifest:
    """Build a serializable ChunkManifest from Stage 0 shot segments."""
    if not shots:
        raise ValueError("Cannot build ChunkManifest from empty shots list.")

    ranges = plan_render_chunks(
        shots,
        target_chunk_sec=target_chunk_sec,
        single_task_max_sec=single_task_max_sec,
        max_tasks=max_tasks,
    )
    specs: list[ChunkSpec] = []
    for chunk_idx, (start_idx, end_idx) in enumerate(ranges):
        start_frame = shots[start_idx].start_frame
        end_frame = shots[end_idx - 1].end_frame
        specs.append(
            ChunkSpec(
                chunk_index=chunk_idx,
                start_shot_idx=start_idx,
                end_shot_idx=end_idx,
                start_frame=start_frame,
                end_frame=end_frame,
                expected_frames=end_frame - start_frame,
            )
        )
    total_frames = sum(spec.expected_frames for spec in specs)
    return ChunkManifest(
        job_id=job_id,
        render_run_id=render_run_id,
        edl_version=edl_version,
        total_frames=total_frames,
        chunks=specs,
    )


def get_cloud_run_task_index(env: Mapping[str, str] | None = None) -> tuple[int, int]:
    """Parse Cloud Run Jobs CLOUD_RUN_TASK_INDEX and CLOUD_RUN_TASK_COUNT safely."""
    source = os.environ if env is None else env
    raw_idx = source.get("CLOUD_RUN_TASK_INDEX", "0").strip()
    raw_count = source.get("CLOUD_RUN_TASK_COUNT", "1").strip()
    try:
        task_index = int(raw_idx)
        task_count = int(raw_count)
    except ValueError as exc:
        raise ValueError(
            f"Invalid Cloud Run task env vars: INDEX={raw_idx!r}, COUNT={raw_count!r}"
        ) from exc

    if task_count < 1:
        raise ValueError(f"CLOUD_RUN_TASK_COUNT must be >= 1, got {task_count}.")
    if task_index < 0 or task_index >= task_count:
        raise ValueError(
            f"CLOUD_RUN_TASK_INDEX ({task_index}) out of bounds for count ({task_count})."
        )
    return task_index, task_count


def safe_resolve_path(base_dir: Path, *relative_parts: str) -> Path:
    """Resolve a path strictly inside base_dir, rejecting traversal attempts."""
    base_resolved = base_dir.resolve()
    for part in relative_parts:
        if not part or "\x00" in part:
            raise ValueError(f"Invalid path segment: {part!r}")
        if Path(part).is_absolute():
            raise ValueError(f"Absolute path segment forbidden: {part!r}")
    candidate = (base_resolved.joinpath(*relative_parts)).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"Path traversal blocked outside {base_resolved}: {candidate}") from exc
    return candidate


def sanitize_identifier(value: str, label: str = "identifier") -> str:
    """Ensure job/run IDs contain only safe filename/GCS characters."""
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 128:
        raise ValueError(f"Invalid {label}: {value!r}")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
    if any(ch not in allowed for ch in cleaned):
        raise ValueError(f"Invalid characters in {label}: {value!r}")
    return cleaned
