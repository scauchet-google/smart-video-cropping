from __future__ import annotations

import argparse
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import google.cloud.storage as storage

from app.core.config import Settings, get_settings
from app.models.contracts import (
    ContactSheetSpec,
    ContentPreset,
    FramingPlan,
    MediaManifest,
    SmoothingPreset,
    TargetAspect,
    TrackRegistry,
)
from worker import db_reporter
from worker.map_reduce import (
    ChunkManifest,
    build_chunk_manifest,
    get_cloud_run_task_index,
    plan_render_chunks,
    safe_resolve_path,
    sanitize_identifier,
)

logger = logging.getLogger("smartcrop.worker.cli")

_SIGNED_QUERY_RE = re.compile(r"(X-Goog-(?:Signature|Credential)=)[^&\s]+", re.IGNORECASE)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_CHAPTER_CKPT_RE = re.compile(r"^ch_\d{4}\.json$")


class _SecretRedactingFilter(logging.Filter):
    """Strip signed URL signatures and bearer tokens from log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = _SIGNED_QUERY_RE.sub(r"\1[REDACTED]", msg)
        redacted = _BEARER_RE.sub(r"\1[REDACTED]", redacted)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )
    redactor = _SecretRedactingFilter()
    for handler in logging.getLogger().handlers:
        handler.addFilter(redactor)


@contextmanager
def _workspace_dir(explicit_dir: Path | None, prefix: str = "smartcrop_") -> Iterator[Path]:
    """Yield a persistent work_dir when provided or a cleaned TemporaryDirectory."""
    if explicit_dir is not None:
        resolved = explicit_dir.resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        yield resolved
        return
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        yield Path(tmp)


def _parse_gcs_uri(gcs_uri: str) -> tuple[str, str]:
    if not gcs_uri.startswith("gs://"):
        raise ValueError(f"Expected gs:// URI, got {gcs_uri!r}")
    rest = gcs_uri[5:]
    bucket_name, sep, blob_name = rest.partition("/")
    if not bucket_name or not sep or not blob_name:
        raise ValueError(f"Malformed gs:// URI: {gcs_uri!r}")
    return bucket_name, blob_name


def _resolve_local_root_path(local_root: Path, object_path: str) -> Path:
    parts = [p for p in object_path.strip("/").split("/") if p]
    if not parts:
        raise ValueError(f"Invalid object_path: {object_path!r}")
    return safe_resolve_path(local_root, *parts)


def _validate_local_input(path_str: str) -> Path:
    path = Path(path_str).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Input video not found: {path}")
    return path


def _stage_input_video(
    input_spec: str,
    scratch_dir: Path,
    settings: Settings,
    *,
    local_root: Path | None = None,
    storage_client: storage.Client | None = None,
) -> Path:
    if input_spec.startswith("gs://"):
        bucket_name, blob_name = _parse_gcs_uri(input_spec)
        if local_root is not None:
            resolved = _resolve_local_root_path(local_root, blob_name)
            if not resolved.is_file():
                raise FileNotFoundError(f"Local staged input not found: {resolved}")
            return resolved
        suffix = Path(blob_name).suffix or ".mp4"
        dest = safe_resolve_path(scratch_dir, f"source{suffix}")
        client = storage_client or storage.Client(project=settings.gcp_project)
        client.bucket(bucket_name).blob(blob_name).download_to_filename(str(dest))
        return dest
    return _validate_local_input(input_spec)


def _upload_file_to_gcs(
    local_path: Path,
    gcs_uri: str,
    settings: Settings,
    *,
    content_type: str = "application/octet-stream",
    metadata: dict[str, str] | None = None,
    storage_client: storage.Client | None = None,
) -> None:
    bucket_name, blob_name = _parse_gcs_uri(gcs_uri)
    client = storage_client or storage.Client(project=settings.gcp_project)
    blob = client.bucket(bucket_name).blob(blob_name)
    if metadata:
        blob.metadata = metadata
    blob.upload_from_filename(str(local_path), content_type=content_type)


def _download_json_if_gcs(
    spec: str | Path,
    scratch_dir: Path,
    filename: str,
    settings: Settings,
    *,
    local_root: Path | None = None,
    storage_client: storage.Client | None = None,
) -> Path:
    raw = str(spec)
    if raw.startswith("gs://"):
        bucket_name, blob_name = _parse_gcs_uri(raw)
        if local_root is not None:
            return _resolve_local_root_path(local_root, blob_name)
        dest = safe_resolve_path(scratch_dir, filename)
        client = storage_client or storage.Client(project=settings.gcp_project)
        client.bucket(bucket_name).blob(blob_name).download_to_filename(str(dest))
        return dest
    return Path(raw).resolve()


def _download_binary_if_gcs(
    spec: str | Path,
    scratch_dir: Path,
    filename: str,
    settings: Settings,
    *,
    local_root: Path | None = None,
    storage_client: storage.Client | None = None,
) -> Path | None:
    """Download a binary artifact from GCS (or resolve under local_root); return None if absent."""
    raw = str(spec)
    if raw.startswith("gs://"):
        bucket_name, blob_name = _parse_gcs_uri(raw)
        if local_root is not None:
            resolved = _resolve_local_root_path(local_root, blob_name)
            return resolved if resolved.is_file() else None
        dest = safe_resolve_path(scratch_dir, filename)
        try:
            client = storage_client or storage.Client(project=settings.gcp_project)
            blob = client.bucket(bucket_name).blob(blob_name)
            if not blob.exists():
                return None
            blob.download_to_filename(str(dest))
            return dest
        except Exception:
            logger.warning("Failed to download optional binary artifact %s", raw, exc_info=True)
            return None
    local_path = Path(raw).resolve()
    return local_path if local_path.is_file() else None


def _sync_chapter_checkpoints_from_gcs(
    job_id: str,
    chapters_dir: Path,
    settings: Settings,
    *,
    storage_client: storage.Client | None = None,
) -> int:
    """Fetch any existing per-chapter checkpoints artifacts/{job_id}/chapters/ch_*.json from GCS."""
    prefix = f"artifacts/{job_id}/chapters/"
    downloaded = 0
    try:
        client = storage_client or storage.Client(project=settings.gcp_project)
        bucket = client.bucket(settings.artifacts_bucket)
        for blob in client.list_blobs(bucket, prefix=prefix):
            basename = Path(blob.name).name
            if not _CHAPTER_CKPT_RE.match(basename):
                continue
            dest = safe_resolve_path(chapters_dir, basename)
            blob.download_to_filename(str(dest))
            downloaded += 1
    except Exception:
        logger.warning(
            "Unable to sync existing chapter checkpoints from gs://%s/%s; starting fresh.",
            settings.artifacts_bucket,
            prefix,
            exc_info=True,
        )
    return downloaded


def _artifact_root(work_dir: Path, job_id: str, local_root: Path | None = None) -> Path:
    safe_job = sanitize_identifier(job_id, "job_id")
    base = local_root.resolve() if local_root is not None else work_dir
    root = safe_resolve_path(base, "artifacts", safe_job)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _write_json_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _build_export_codec_summary(
    out_path: Path,
    manifest: MediaManifest,
    *,
    fallback_width: int | None = None,
    fallback_height: int | None = None,
) -> dict[str, Any]:
    """Build export codec metadata from ffprobe on the rendered output when available."""
    if out_path.is_file():
        try:
            from worker.stages import stage0_probe

            probe_fn = getattr(stage0_probe, "probe_media", None)
            if callable(probe_fn):
                probed = probe_fn(out_path)
                summary: dict[str, Any] = {
                    "video": probed.source_codec,
                    "audio": (
                        probed.audio_codec if probed.has_audio and probed.audio_codec else "none"
                    ),
                    "width": probed.display_width,
                    "height": probed.display_height,
                    "faststart": True,
                }
                if probed.color_primaries and probed.color_primaries.lower() != "unknown":
                    summary["color_primaries"] = probed.color_primaries
                if probed.color_space and probed.color_space.lower() != "unknown":
                    summary["color_space"] = probed.color_space
                return summary
        except Exception:
            logger.debug(
                "Unable to ffprobe rendered output %s; using fallback codec summary.",
                out_path.name,
                exc_info=True,
            )

    fallback: dict[str, Any] = {
        "video": "h264",
        "audio": "aac" if manifest.media.has_audio else "none",
        "faststart": True,
    }
    if fallback_width is not None:
        fallback["width"] = fallback_width
    if fallback_height is not None:
        fallback["height"] = fallback_height
    return fallback


def _cmd_run_local(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage0_probe import run_stage0
    from worker.stages.stage2_video_director import run_gemini_video_director_with_metrics
    from worker.stages.stage3_camera import (
        DEFAULT_SUBJECT_CLIPPED_THRESHOLD,
        apply_subject_clipping_flags,
        solve_framing_plan,
    )
    from worker.stages.stage4_compositor import concat_and_mux_audio, render_video

    input_path = _validate_local_input(args.input)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    preset = ContentPreset(args.preset)
    smoothing = SmoothingPreset(args.smoothing)
    aspect = TargetAspect(args.aspect)
    job_id = sanitize_identifier(args.job_id, "job_id")

    with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
        logger.info("Stage 0: probing and segmenting %s", input_path.name)
        manifest = run_stage0(input_path, output_dir=work_dir, job_id=job_id, settings=settings)
        manifest = manifest.model_copy(update={"job_id": job_id})
        _write_json_atomic(
            safe_resolve_path(work_dir, "media_manifest.json"),
            manifest.model_dump_json(indent=2),
        )

        midpoints_candidate = safe_resolve_path(work_dir, "midpoints.zip")
        midpoints_zip = midpoints_candidate if midpoints_candidate.is_file() else None
        track_proxy_candidate = safe_resolve_path(work_dir, "track_proxy.mp4")
        local_track_video = track_proxy_candidate if track_proxy_candidate.is_file() else input_path
        chapters_dir = safe_resolve_path(work_dir, "chapters")
        chapters_dir.mkdir(parents=True, exist_ok=True)

        logger.info(
            "Stage 2 (%s): running native video director (skip_ai=%s)",
            settings.gemini_model,
            args.skip_ai,
        )
        registry, plan, cost_metrics = run_gemini_video_director_with_metrics(
            input_path,
            manifest,
            settings,
            source_gcs_uri=args.source_gcs_uri,
            preset=preset,
            smoothing=smoothing,
            target_aspect=aspect,
            fps=args.video_fps,
            skip_ai=args.skip_ai,
            midpoints_zip_path=midpoints_zip,
            checkpoint_dir=chapters_dir,
            resolve_tracking_video=lambda: local_track_video,
        )
        _write_json_atomic(
            safe_resolve_path(work_dir, "track_registry.json"),
            registry.model_dump_json(indent=2),
        )
        _write_json_atomic(
            safe_resolve_path(work_dir, "edl_v1.json"),
            plan.model_dump_json(indent=2),
        )

        logger.info("Stage 3: solving per-shot camera trajectories")
        solved_plan = solve_framing_plan(manifest, registry, plan)
        clip_threshold = float(
            getattr(settings, "subject_clipped_threshold", DEFAULT_SUBJECT_CLIPPED_THRESHOLD)
        )
        solved_plan = apply_subject_clipping_flags(
            solved_plan,
            registry,
            manifest,
            threshold=clip_threshold,
        )
        _write_json_atomic(
            safe_resolve_path(work_dir, "edl_v1_solved.json"),
            solved_plan.model_dump_json(indent=2),
        )

        chunks = plan_render_chunks(
            manifest.shots,
            target_chunk_sec=float(settings.map_chunk_target_sec),
            single_task_max_sec=float(settings.map_reduce_threshold_sec),
            max_tasks=settings.max_map_tasks,
        )
        if len(chunks) <= 1:
            logger.info("Stage 4: rendering single-pass output -> %s", output_path)
            render_video(
                input_path,
                output_path,
                manifest,
                solved_plan,
                start_shot_idx=0,
                end_shot_idx=None,
                video_only=False,
            )
        else:
            logger.info("Stage 4: rendering %d shot-aligned chunks + reduce", len(chunks))
            chunk_paths: list[Path] = []
            for idx, (start_idx, end_idx) in enumerate(chunks):
                chunk_file = safe_resolve_path(work_dir, f"chunk_{idx:04d}.mp4")
                render_video(
                    input_path,
                    chunk_file,
                    manifest,
                    solved_plan,
                    start_shot_idx=start_idx,
                    end_shot_idx=end_idx,
                    video_only=True,
                )
                chunk_paths.append(chunk_file)
            concat_and_mux_audio(chunk_paths, input_path, output_path, manifest.media)

    summary = {
        "job_id": job_id,
        "engine": "gemini-video",
        "output": str(output_path),
        "shots": len(manifest.shots),
        "tracks": len(registry.tracks),
        "segments": len(solved_plan.segments),
        "chunks": len(chunks),
        "cost_metrics": cost_metrics.model_dump(),
    }
    print(json.dumps(summary))
    return 0


def _cmd_stage0(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage0_probe import run_stage0

    job_id = sanitize_identifier(args.job_id, "job_id")
    tenant_id = args.tenant_id
    local_root = Path(args.local_root).resolve() if args.local_root else None
    gcs_prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"
    manifest_uri = f"{gcs_prefix}/media_manifest.json"

    try:
        if args.sync_db:
            db_reporter.report_stage0_started(settings, job_id, tenant_id)

        with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
            artifacts_dir = _artifact_root(work_dir, job_id, local_root=local_root)
            input_path = _stage_input_video(args.input, work_dir, settings, local_root=local_root)

            manifest = run_stage0(
                input_path,
                output_dir=artifacts_dir,
                job_id=job_id,
                settings=settings,
            )
            manifest = manifest.model_copy(update={"job_id": job_id})

            midpoints_path = safe_resolve_path(artifacts_dir, "midpoints.zip")
            if midpoints_path.is_file():
                midpoints_uri = f"{gcs_prefix}/midpoints.zip"
                manifest = manifest.model_copy(update={"midpoints_archive_gcs_uri": midpoints_uri})
                if args.upload_gcs and local_root is None:
                    _upload_file_to_gcs(
                        midpoints_path,
                        midpoints_uri,
                        settings,
                        content_type="application/zip",
                    )

            normalized_sheets: list[ContactSheetSpec] = []
            for sheet_spec in manifest.contact_sheets:
                sheet_name = f"contact_sheet_{sheet_spec.sheet_index}.jpg"
                sheet_path = safe_resolve_path(artifacts_dir, sheet_name)
                if not sheet_path.is_file():
                    continue
                sheet_uri = f"{gcs_prefix}/{sheet_name}"
                normalized_sheets.append(sheet_spec.model_copy(update={"gcs_uri": sheet_uri}))
                if args.upload_gcs and local_root is None:
                    _upload_file_to_gcs(
                        sheet_path,
                        sheet_uri,
                        settings,
                        content_type="image/jpeg",
                    )
            if normalized_sheets != manifest.contact_sheets:
                manifest = manifest.model_copy(update={"contact_sheets": normalized_sheets})

            thumb_path = safe_resolve_path(artifacts_dir, "thumbnail.jpg")
            if thumb_path.is_file() and args.upload_gcs and local_root is None:
                _upload_file_to_gcs(
                    thumb_path,
                    f"{gcs_prefix}/thumbnail.jpg",
                    settings,
                    content_type="image/jpeg",
                )

            proxy_path = safe_resolve_path(artifacts_dir, "analysis_proxy.mp4")
            if proxy_path.is_file():
                proxy_uri = f"{gcs_prefix}/analysis_proxy.mp4"
                manifest = manifest.model_copy(update={"analysis_proxy_gcs_uri": proxy_uri})
                if args.upload_gcs and local_root is None:
                    _upload_file_to_gcs(
                        proxy_path,
                        proxy_uri,
                        settings,
                        content_type="video/mp4",
                    )

            track_proxy_path = safe_resolve_path(artifacts_dir, "track_proxy.mp4")
            if track_proxy_path.is_file():
                track_proxy_uri = f"{gcs_prefix}/track_proxy.mp4"
                manifest = manifest.model_copy(update={"tracking_proxy_gcs_uri": track_proxy_uri})
                if args.upload_gcs and local_root is None:
                    _upload_file_to_gcs(
                        track_proxy_path,
                        track_proxy_uri,
                        settings,
                        content_type="video/mp4",
                    )

            manifest_path = safe_resolve_path(artifacts_dir, "media_manifest.json")
            _write_json_atomic(manifest_path, manifest.model_dump_json(indent=2))

            if args.upload_gcs and local_root is None:
                _upload_file_to_gcs(
                    manifest_path,
                    manifest_uri,
                    settings,
                    content_type="application/json",
                )

        if args.sync_db:
            db_reporter.report_stage0_complete(settings, job_id, tenant_id, manifest, manifest_uri)
        return 0
    except Exception as exc:
        if args.sync_db:
            db_reporter.report_failure(settings, job_id, tenant_id, "STAGE0_FAILED", str(exc))
        raise


def _cmd_stage2(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage2_video_director import (
        ChapterProgressEvent,
        run_gemini_video_director_with_metrics,
    )
    from worker.stages.stage3_camera import (
        DEFAULT_SUBJECT_CLIPPED_THRESHOLD,
        apply_subject_clipping_flags,
        solve_framing_plan,
    )

    job_id = sanitize_identifier(args.job_id, "job_id")
    tenant_id = args.tenant_id
    preset = ContentPreset(args.preset)
    smoothing = SmoothingPreset(args.smoothing)
    aspect = TargetAspect(args.aspect)
    local_root = Path(args.local_root).resolve() if args.local_root else None
    gcs_prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"

    try:
        if args.sync_db:
            db_reporter.report_stage2_started(
                settings,
                job_id,
                tenant_id,
                model_name=settings.gemini_model,
            )

        with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
            artifacts_dir = _artifact_root(work_dir, job_id, local_root=local_root)
            use_gcs = args.from_gcs and local_root is None

            # 1. Download media_manifest.json FIRST to check midpoints.zip & GCS proxy URIs.
            manifest_spec: str | Path = (
                f"{gcs_prefix}/media_manifest.json"
                if use_gcs
                else safe_resolve_path(artifacts_dir, "media_manifest.json")
            )
            manifest = MediaManifest.model_validate_json(
                _download_json_if_gcs(
                    manifest_spec,
                    work_dir,
                    "media_manifest.json",
                    settings,
                    local_root=local_root,
                ).read_text(encoding="utf-8")
            )

            # 2. Resolve midpoints.zip from GCS or local artifacts directory.
            midpoints_zip: Path | None = None
            local_midpoints = safe_resolve_path(artifacts_dir, "midpoints.zip")
            if local_midpoints.is_file():
                midpoints_zip = local_midpoints
            elif manifest.midpoints_archive_gcs_uri:
                midpoints_zip = _download_binary_if_gcs(
                    manifest.midpoints_archive_gcs_uri,
                    work_dir,
                    "midpoints.zip",
                    settings,
                    local_root=local_root,
                )

            # 3. Prefer GCS analysis proxy; skip source download when GCS + midpoints.zip exist.
            effective_gcs_uri = (
                manifest.analysis_proxy_gcs_uri if local_root is None else None
            ) or args.source_gcs_uri
            input_path: Path | None = None
            if effective_gcs_uri and midpoints_zip is not None and midpoints_zip.is_file():
                logger.info(
                    "Stage 2 skipping source video download: using GCS URI %s + %s",
                    effective_gcs_uri,
                    midpoints_zip.name,
                )
            else:
                input_path = _stage_input_video(
                    args.input, work_dir, settings, local_root=local_root
                )

            # 4. Sync existing per-chapter checkpoints for resumable long-video retries.
            chapters_dir = safe_resolve_path(artifacts_dir, "chapters")
            chapters_dir.mkdir(parents=True, exist_ok=True)
            if use_gcs:
                _sync_chapter_checkpoints_from_gcs(job_id, chapters_dir, settings)

            def _on_checkpoint_written(_chapter_idx: int, ckpt_path: Path) -> None:
                if args.upload_gcs and local_root is None:
                    ckpt_uri = f"{gcs_prefix}/chapters/{ckpt_path.name}"
                    _upload_file_to_gcs(
                        ckpt_path,
                        ckpt_uri,
                        settings,
                        content_type="application/json",
                    )

            def _on_chapter_done(event: ChapterProgressEvent) -> None:
                if args.sync_db:
                    db_reporter.report_stage2_chapter_progress(
                        settings,
                        job_id,
                        tenant_id,
                        completed_chapters=event.completed_chapters,
                        total_chapters=event.total_chapters,
                        completed_shots=event.completed_shots,
                        total_shots=event.total_shots,
                        resumed=event.resumed,
                    )

            cached_track_video: list[Path | None] = []

            def _resolve_tracking_video() -> Path | None:
                if cached_track_video:
                    return cached_track_video[0]
                resolved: Path | None = None
                local_tp = safe_resolve_path(artifacts_dir, "track_proxy.mp4")
                if local_tp.is_file():
                    resolved = local_tp
                elif manifest.tracking_proxy_gcs_uri:
                    resolved = _download_binary_if_gcs(
                        manifest.tracking_proxy_gcs_uri,
                        work_dir,
                        "track_proxy.mp4",
                        settings,
                        local_root=local_root,
                    )
                elif manifest.analysis_proxy_gcs_uri:
                    resolved = _download_binary_if_gcs(
                        manifest.analysis_proxy_gcs_uri,
                        work_dir,
                        "analysis_proxy.mp4",
                        settings,
                        local_root=local_root,
                    )
                elif input_path is not None and input_path.is_file():
                    resolved = input_path
                cached_track_video.append(resolved)
                return resolved

            registry, plan, cost_metrics = run_gemini_video_director_with_metrics(
                input_path,
                manifest,
                settings,
                source_gcs_uri=effective_gcs_uri,
                preset=preset,
                smoothing=smoothing,
                target_aspect=aspect,
                fps=args.video_fps,
                skip_ai=args.skip_ai,
                midpoints_zip_path=midpoints_zip,
                checkpoint_dir=chapters_dir,
                resolve_tracking_video=_resolve_tracking_video,
                on_chapter_done=_on_chapter_done if args.sync_db else None,
                on_checkpoint_written=(
                    _on_checkpoint_written if (args.upload_gcs and local_root is None) else None
                ),
            )
            registry_path = safe_resolve_path(artifacts_dir, "track_registry.json")
            _write_json_atomic(registry_path, registry.model_dump_json(indent=2))

            solved_plan = solve_framing_plan(manifest, registry, plan)
            clip_threshold = float(
                getattr(settings, "subject_clipped_threshold", DEFAULT_SUBJECT_CLIPPED_THRESHOLD)
            )
            solved_plan = apply_subject_clipping_flags(
                solved_plan,
                registry,
                manifest,
                threshold=clip_threshold,
            )
            edl_filename = f"edl_v{solved_plan.edl_version}.json"
            edl_path = safe_resolve_path(artifacts_dir, edl_filename)
            _write_json_atomic(edl_path, solved_plan.model_dump_json(indent=2))

            registry_uri = f"{gcs_prefix}/track_registry.json"
            edl_uri = f"{gcs_prefix}/{edl_filename}"
            if args.upload_gcs and local_root is None:
                _upload_file_to_gcs(
                    registry_path,
                    registry_uri,
                    settings,
                    content_type="application/json",
                )
                _upload_file_to_gcs(
                    edl_path,
                    edl_uri,
                    settings,
                    content_type="application/json",
                )

        if args.sync_db:
            db_reporter.report_stage2_complete(
                settings,
                job_id,
                tenant_id,
                registry_uri,
                solved_plan,
                edl_uri,
                cost_metrics=cost_metrics.model_dump(),
            )
        return 0
    except Exception as exc:
        if args.sync_db:
            db_reporter.report_failure(settings, job_id, tenant_id, "STAGE2_FAILED", str(exc))
        raise


def _load_render_inputs(
    artifacts_dir: Path,
    scratch_dir: Path,
    job_id: str,
    edl_version: int,
    from_gcs: bool,
    settings: Settings,
    *,
    local_root: Path | None = None,
) -> tuple[MediaManifest, TrackRegistry, FramingPlan]:
    use_gcs = from_gcs and local_root is None
    gcs_prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"
    manifest_src: str | Path = (
        f"{gcs_prefix}/media_manifest.json"
        if use_gcs
        else safe_resolve_path(artifacts_dir, "media_manifest.json")
    )
    registry_src: str | Path = (
        f"{gcs_prefix}/track_registry.json"
        if use_gcs
        else safe_resolve_path(artifacts_dir, "track_registry.json")
    )
    edl_src: str | Path = (
        f"{gcs_prefix}/edl_v{edl_version}.json"
        if use_gcs
        else safe_resolve_path(artifacts_dir, f"edl_v{edl_version}.json")
    )
    manifest_file = _download_json_if_gcs(
        manifest_src, scratch_dir, "media_manifest.json", settings, local_root=local_root
    )
    manifest = MediaManifest.model_validate_json(manifest_file.read_text(encoding="utf-8"))
    registry = TrackRegistry.model_validate_json(
        _download_json_if_gcs(
            registry_src, scratch_dir, "track_registry.json", settings, local_root=local_root
        ).read_text(encoding="utf-8")
    )
    plan = FramingPlan.model_validate_json(
        _download_json_if_gcs(
            edl_src, scratch_dir, f"edl_v{edl_version}.json", settings, local_root=local_root
        ).read_text(encoding="utf-8")
    )
    return manifest, registry, plan


def _resolve_render_output_path(
    args: argparse.Namespace,
    artifacts_dir: Path,
    run_id: str,
    local_root: Path | None,
) -> Path:
    if args.output:
        out_path = Path(args.output).expanduser().resolve()
    elif local_root is not None and args.output_gcs_uri:
        _, blob_name = _parse_gcs_uri(args.output_gcs_uri)
        out_path = _resolve_local_root_path(local_root, blob_name)
    else:
        out_path = safe_resolve_path(artifacts_dir, f"final_{run_id}.mp4")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return out_path


def _cmd_render_single(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    job_id = sanitize_identifier(args.job_id, "job_id")
    run_id = sanitize_identifier(args.render_run_id, "render_run_id")
    tenant_id = args.tenant_id
    local_root = Path(args.local_root).resolve() if args.local_root else None
    t0 = time.monotonic()

    try:
        if args.sync_db:
            db_reporter.report_render_started(
                settings, job_id, tenant_id, run_id, label="Rendering video"
            )

        with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
            artifacts_dir = _artifact_root(work_dir, job_id, local_root=local_root)
            input_path = _stage_input_video(args.input, work_dir, settings, local_root=local_root)
            manifest, registry, plan = _load_render_inputs(
                artifacts_dir,
                work_dir,
                job_id,
                args.edl_version,
                args.from_gcs,
                settings,
                local_root=local_root,
            )
            solved_plan = solve_framing_plan(manifest, registry, plan)
            out_path = _resolve_render_output_path(args, artifacts_dir, run_id, local_root)
            render_video(
                input_path,
                out_path,
                manifest,
                solved_plan,
                start_shot_idx=0,
                end_shot_idx=None,
                video_only=False,
            )
            output_bytes = out_path.stat().st_size if out_path.is_file() else 0
            output_uri = (
                args.output_gcs_uri
                or f"gs://{settings.outputs_bucket}/outputs/{tenant_id}/{job_id}/{run_id}/final.mp4"
            )
            if args.output_gcs_uri and local_root is None:
                _upload_file_to_gcs(
                    out_path, args.output_gcs_uri, settings, content_type="video/mp4"
                )
            active_h_px = manifest.media.display_height * manifest.media.global_active_rect.height
            low_res = active_h_px < 720.0
            out_w, out_h = solved_plan.target_aspect.canvas_size(low_res=low_res)
            codec_summary = _build_export_codec_summary(
                out_path,
                manifest,
                fallback_width=out_w,
                fallback_height=out_h,
            )

        if args.sync_db:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            db_reporter.report_render_complete(
                settings,
                job_id,
                tenant_id,
                run_id,
                output_uri,
                output_bytes=output_bytes,
                codec_summary=codec_summary,
                duration_ms=elapsed_ms,
            )
        return 0
    except Exception as exc:
        if args.sync_db:
            db_reporter.report_failure(
                settings, job_id, tenant_id, "RENDER_FAILED", str(exc), render_run_id=run_id
            )
        raise


def _cmd_render_map(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    job_id = sanitize_identifier(args.job_id, "job_id")
    run_id = sanitize_identifier(args.render_run_id, "render_run_id")
    tenant_id = args.tenant_id
    local_root = Path(args.local_root).resolve() if args.local_root else None
    task_index, task_count = get_cloud_run_task_index()

    try:
        if args.sync_db:
            db_reporter.report_render_started(
                settings,
                job_id,
                tenant_id,
                run_id,
                label=f"Rendering part {task_index + 1} of {task_count}",
            )

        with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
            artifacts_dir = _artifact_root(work_dir, job_id, local_root=local_root)
            render_dir = safe_resolve_path(artifacts_dir, "renders", run_id)
            render_dir.mkdir(parents=True, exist_ok=True)

            input_path = _stage_input_video(args.input, work_dir, settings, local_root=local_root)
            manifest, registry, plan = _load_render_inputs(
                artifacts_dir,
                work_dir,
                job_id,
                args.edl_version,
                args.from_gcs,
                settings,
                local_root=local_root,
            )
            chunk_manifest = build_chunk_manifest(
                job_id=job_id,
                render_run_id=run_id,
                edl_version=args.edl_version,
                shots=manifest.shots,
                target_chunk_sec=float(settings.map_chunk_target_sec),
                single_task_max_sec=float(settings.map_reduce_threshold_sec),
                max_tasks=min(settings.max_map_tasks, max(1, task_count)),
            )
            chunks_json = safe_resolve_path(render_dir, "chunks.json")
            _write_json_atomic(chunks_json, chunk_manifest.model_dump_json(indent=2))

            if task_index >= len(chunk_manifest.chunks):
                logger.info(
                    "Task index %d >= chunk count %d; exiting cleanly.",
                    task_index,
                    len(chunk_manifest.chunks),
                )
                return 0

            spec = chunk_manifest.chunks[task_index]
            chunk_path = safe_resolve_path(render_dir, f"chunk_{task_index:04d}.mp4")
            solved_plan = solve_framing_plan(manifest, registry, plan)
            render_video(
                input_path,
                chunk_path,
                manifest,
                solved_plan,
                start_shot_idx=spec.start_shot_idx,
                end_shot_idx=spec.end_shot_idx,
                video_only=True,
            )

            if args.upload_gcs and local_root is None:
                gcs_render = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}/renders/{run_id}"
                _upload_file_to_gcs(
                    chunks_json,
                    f"{gcs_render}/chunks.json",
                    settings,
                    content_type="application/json",
                )
                _upload_file_to_gcs(
                    chunk_path,
                    f"{gcs_render}/chunk_{task_index:04d}.mp4",
                    settings,
                    content_type="video/mp4",
                    metadata={"expected_frame_count": str(spec.expected_frames)},
                )
        return 0
    except Exception as exc:
        if args.sync_db:
            db_reporter.report_failure(
                settings, job_id, tenant_id, "RENDER_MAP_FAILED", str(exc), render_run_id=run_id
            )
        raise


def _cmd_render_reduce(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage4_compositor import concat_and_mux_audio

    job_id = sanitize_identifier(args.job_id, "job_id")
    run_id = sanitize_identifier(args.render_run_id, "render_run_id")
    tenant_id = args.tenant_id
    local_root = Path(args.local_root).resolve() if args.local_root else None
    t0 = time.monotonic()

    try:
        if args.sync_db:
            db_reporter.report_render_started(
                settings, job_id, tenant_id, run_id, label="Combining video and audio"
            )

        with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
            artifacts_dir = _artifact_root(work_dir, job_id, local_root=local_root)
            render_dir = safe_resolve_path(artifacts_dir, "renders", run_id)
            render_dir.mkdir(parents=True, exist_ok=True)

            input_path = _stage_input_video(args.input, work_dir, settings, local_root=local_root)
            use_gcs = args.from_gcs and local_root is None
            gcs_prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"
            manifest_src: str | Path = (
                f"{gcs_prefix}/media_manifest.json"
                if use_gcs
                else safe_resolve_path(artifacts_dir, "media_manifest.json")
            )
            chunks_src: str | Path = (
                f"{gcs_prefix}/renders/{run_id}/chunks.json"
                if use_gcs
                else safe_resolve_path(render_dir, "chunks.json")
            )
            manifest = MediaManifest.model_validate_json(
                _download_json_if_gcs(
                    manifest_src, work_dir, "media_manifest.json", settings, local_root=local_root
                ).read_text(encoding="utf-8")
            )
            chunk_manifest = ChunkManifest.model_validate_json(
                _download_json_if_gcs(
                    chunks_src, render_dir, "chunks.json", settings, local_root=local_root
                ).read_text(encoding="utf-8")
            )

            chunk_paths: list[Path] = []
            client = storage.Client(project=settings.gcp_project) if use_gcs else None
            for spec in chunk_manifest.chunks:
                chunk_name = f"chunk_{spec.chunk_index:04d}.mp4"
                local_chunk = safe_resolve_path(render_dir, chunk_name)
                if use_gcs and client is not None:
                    blob_path = f"artifacts/{job_id}/renders/{run_id}/{chunk_name}"
                    client.bucket(settings.artifacts_bucket).blob(blob_path).download_to_filename(
                        str(local_chunk)
                    )
                if not local_chunk.is_file():
                    raise FileNotFoundError(f"Missing rendered map chunk: {local_chunk}")
                chunk_paths.append(local_chunk)

            out_path = _resolve_render_output_path(args, artifacts_dir, run_id, local_root)
            concat_and_mux_audio(chunk_paths, input_path, out_path, manifest.media)
            output_bytes = out_path.stat().st_size if out_path.is_file() else 0
            output_uri = (
                args.output_gcs_uri
                or f"gs://{settings.outputs_bucket}/outputs/{tenant_id}/{job_id}/{run_id}/final.mp4"
            )
            if args.output_gcs_uri and local_root is None:
                _upload_file_to_gcs(
                    out_path, args.output_gcs_uri, settings, content_type="video/mp4"
                )
            codec_summary = _build_export_codec_summary(out_path, manifest)

        if args.sync_db:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            db_reporter.report_render_complete(
                settings,
                job_id,
                tenant_id,
                run_id,
                output_uri,
                output_bytes=output_bytes,
                codec_summary=codec_summary,
                duration_ms=elapsed_ms,
            )
        return 0
    except Exception as exc:
        if args.sync_db:
            db_reporter.report_failure(
                settings,
                job_id,
                tenant_id,
                "RENDER_REDUCE_FAILED",
                str(exc),
                render_run_id=run_id,
            )
        raise


def _cmd_mark_failed(args: argparse.Namespace, settings: Settings) -> int:
    job_id = sanitize_identifier(args.job_id, "job_id")
    run_id = (
        sanitize_identifier(args.render_run_id, "render_run_id") if args.render_run_id else None
    )
    if args.sync_db:
        db_reporter.report_failure(
            settings,
            job_id,
            args.tenant_id,
            args.error_code,
            args.error_message,
            render_run_id=run_id,
        )
    return 0


def _add_bridge_flags(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("--tenant-id", default="dev-local")
    subparser.add_argument("--sync-db", action="store_true")
    subparser.add_argument("--local-root", default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smartcrop-worker",
        description="Smart-Cropping Engine V3 Media & AI Worker CLI (Option B)",
    )
    parser.add_argument(
        "--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"]
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. Local end-to-end CLI
    p_local = subparsers.add_parser("run-local", help="Run full Option B pipeline locally")
    p_local.add_argument("--input", required=True, help="Local source video path")
    p_local.add_argument("--output", required=True, help="Output MP4 path")
    p_local.add_argument(
        "--preset",
        default=ContentPreset.AUTO_DIRECTOR.value,
        choices=[p.value for p in ContentPreset],
    )
    p_local.add_argument(
        "--smoothing",
        default=SmoothingPreset.CINEMATIC.value,
        choices=[s.value for s in SmoothingPreset],
    )
    p_local.add_argument(
        "--aspect",
        default=TargetAspect.PORTRAIT_9_16.value,
        choices=[a.value for a in TargetAspect],
    )
    p_local.add_argument(
        "--video-fps",
        type=float,
        default=None,
        help="Optional native video sampling FPS override",
    )
    p_local.add_argument("--skip-ai", action="store_true", help="Use deterministic fallback")
    p_local.add_argument("--work-dir", default=None, help="Optional scratch/artifact directory")
    p_local.add_argument("--job-id", default="local-run", help="Job identifier")
    p_local.add_argument(
        "--source-gcs-uri", default=None, help="Optional gs:// URI for direct Gemini video input"
    )

    # 2. Cloud Run Job: stage0
    p_s0 = subparsers.add_parser("stage0", help="Run Stage 0 probe, PySceneDetect, and cropdetect")
    p_s0.add_argument("--job-id", required=True)
    p_s0.add_argument("--input", required=True, help="Local path or gs:// source URI")
    p_s0.add_argument("--work-dir", default=None)
    p_s0.add_argument("--upload-gcs", action="store_true")
    _add_bridge_flags(p_s0)

    # 3. Cloud Run Job: stage2
    p_s2 = subparsers.add_parser(
        "stage2", help="Run Stage 2 Gemini Helium Video Director + Stage 3 preview solve"
    )
    p_s2.add_argument("--job-id", required=True)
    p_s2.add_argument("--input", required=True)
    p_s2.add_argument("--work-dir", default=None)
    p_s2.add_argument("--video-fps", type=float, default=None)
    p_s2.add_argument(
        "--preset",
        default=ContentPreset.AUTO_DIRECTOR.value,
        choices=[p.value for p in ContentPreset],
    )
    p_s2.add_argument(
        "--smoothing",
        default=SmoothingPreset.CINEMATIC.value,
        choices=[s.value for s in SmoothingPreset],
    )
    p_s2.add_argument(
        "--aspect",
        default=TargetAspect.PORTRAIT_9_16.value,
        choices=[a.value for a in TargetAspect],
    )
    p_s2.add_argument("--source-gcs-uri", default=None)
    p_s2.add_argument("--skip-ai", action="store_true")
    p_s2.add_argument("--from-gcs", action="store_true")
    p_s2.add_argument("--upload-gcs", action="store_true")
    _add_bridge_flags(p_s2)

    # 4. Cloud Run Job: render-single
    p_rs = subparsers.add_parser("render-single", help="Single-task render fast path")
    p_rs.add_argument("--job-id", required=True)
    p_rs.add_argument("--render-run-id", required=True)
    p_rs.add_argument("--edl-version", type=int, default=1)
    p_rs.add_argument("--input", required=True)
    p_rs.add_argument("--output", default=None)
    p_rs.add_argument("--output-gcs-uri", default=None)
    p_rs.add_argument("--work-dir", default=None)
    p_rs.add_argument("--from-gcs", action="store_true")
    _add_bridge_flags(p_rs)

    # 5. Cloud Run Job: render-map
    p_rm = subparsers.add_parser("render-map", help="Map task for shot-aligned chunk rendering")
    p_rm.add_argument("--job-id", required=True)
    p_rm.add_argument("--render-run-id", required=True)
    p_rm.add_argument("--edl-version", type=int, default=1)
    p_rm.add_argument("--input", required=True)
    p_rm.add_argument("--work-dir", default=None)
    p_rm.add_argument("--from-gcs", action="store_true")
    p_rm.add_argument("--upload-gcs", action="store_true")
    _add_bridge_flags(p_rm)

    # 6. Cloud Run Job: render-reduce
    p_rr = subparsers.add_parser("render-reduce", help="Reduce task: lossless concat + audio mux")
    p_rr.add_argument("--job-id", required=True)
    p_rr.add_argument("--render-run-id", required=True)
    p_rr.add_argument("--edl-version", type=int, default=1)
    p_rr.add_argument("--input", required=True)
    p_rr.add_argument("--output", default=None)
    p_rr.add_argument("--output-gcs-uri", default=None)
    p_rr.add_argument("--work-dir", default=None)
    p_rr.add_argument("--from-gcs", action="store_true")
    _add_bridge_flags(p_rr)

    # 7. Cloud Workflows failure reporter: mark-failed
    p_mf = subparsers.add_parser("mark-failed", help="Record workflow/worker failure in DB")
    p_mf.add_argument("--job-id", required=True)
    p_mf.add_argument("--tenant-id", default="dev-local")
    p_mf.add_argument("--error-code", default="WORKFLOW_FAILED")
    p_mf.add_argument("--error-message", default="Processing failed.")
    p_mf.add_argument("--render-run-id", default=None)
    p_mf.add_argument("--sync-db", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    cfg = settings or get_settings()

    dispatch = {
        "run-local": _cmd_run_local,
        "stage0": _cmd_stage0,
        "stage2": _cmd_stage2,
        "render-single": _cmd_render_single,
        "render-map": _cmd_render_map,
        "render-reduce": _cmd_render_reduce,
        "mark-failed": _cmd_mark_failed,
    }
    return dispatch[args.command](args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
