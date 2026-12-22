from __future__ import annotations

import argparse
import json
import logging
import re
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from google.cloud import storage  # type: ignore[attr-defined]

from app.core.config import Settings, get_settings
from app.models.contracts import (
    ContentPreset,
    FramingPlan,
    MediaManifest,
    SmoothingPreset,
    SpeakerTurn,
    TargetAspect,
    TrackRegistry,
)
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


def _validate_local_input(path_str: str) -> Path:
    path = Path(path_str).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Input video not found: {path}")
    return path


def _stage_input_video(
    input_spec: str,
    scratch_dir: Path,
    settings: Settings,
    storage_client: storage.Client | None = None,
) -> Path:
    if input_spec.startswith("gs://"):
        bucket_name, blob_name = _parse_gcs_uri(input_spec)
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
    storage_client: storage.Client | None = None,
) -> Path:
    raw = str(spec)
    if raw.startswith("gs://"):
        bucket_name, blob_name = _parse_gcs_uri(raw)
        dest = safe_resolve_path(scratch_dir, filename)
        client = storage_client or storage.Client(project=settings.gcp_project)
        client.bucket(bucket_name).blob(blob_name).download_to_filename(str(dest))
        return dest
    return Path(raw).resolve()


def _artifact_root(work_dir: Path, job_id: str) -> Path:
    safe_job = sanitize_identifier(job_id, "job_id")
    root = safe_resolve_path(work_dir, "artifacts", safe_job)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cmd_run_local(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage0_probe import run_stage0
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import concat_and_mux_audio, render_video

    input_path = _validate_local_input(args.input)
    output_path = Path(args.output).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    preset = ContentPreset(args.preset)
    smoothing = SmoothingPreset(args.smoothing)
    aspect = TargetAspect(args.aspect)
    engine: str = args.engine
    job_id = sanitize_identifier(args.job_id, "job_id")

    with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
        logger.info("Stage 0: probing and segmenting %s", input_path.name)
        manifest = run_stage0(input_path, output_dir=work_dir)
        manifest = manifest.model_copy(update={"job_id": job_id})
        safe_resolve_path(work_dir, "media_manifest.json").write_text(
            manifest.model_dump_json(indent=2), encoding="utf-8"
        )

        if engine == "gemini-video":
            from worker.stages.stage2_video_director import run_gemini_video_director

            logger.info(
                "Stage 2 (gemini-video): running native video director (skip_ai=%s)",
                args.skip_ai,
            )
            registry, plan = run_gemini_video_director(
                input_path,
                manifest,
                settings,
                source_gcs_uri=args.source_gcs_uri,
                preset=preset,
                smoothing=smoothing,
                target_aspect=aspect,
                fps=args.video_fps,
                skip_ai=args.skip_ai,
            )
            safe_resolve_path(work_dir, "track_registry.json").write_text(
                registry.model_dump_json(indent=2), encoding="utf-8"
            )
        else:
            from worker.stages.stage1_perception import extract_track_registry
            from worker.stages.stage2_director import run_stage2_director

            logger.info(
                "Stage 1 (hybrid): extracting track registry (%d shots)", len(manifest.shots)
            )
            registry = extract_track_registry(
                input_path,
                manifest,
                speaker_turns=None,
                model_cache_dir=safe_resolve_path(work_dir, "models"),
                enable_mediapipe=not args.no_mediapipe,
            )
            safe_resolve_path(work_dir, "track_registry.json").write_text(
                registry.model_dump_json(indent=2), encoding="utf-8"
            )

            logger.info(
                "Stage 2 (hybrid): running SoM editorial director (skip_ai=%s)", args.skip_ai
            )
            plan = run_stage2_director(
                input_path,
                manifest,
                registry,
                settings,
                work_dir=work_dir,
                source_gcs_uri=args.source_gcs_uri,
                preset=preset,
                smoothing=smoothing,
                target_aspect=aspect,
                skip_ai=args.skip_ai,
            )

        safe_resolve_path(work_dir, "edl_v1.json").write_text(
            plan.model_dump_json(indent=2), encoding="utf-8"
        )

        logger.info("Stage 3: solving per-shot camera trajectories")
        solved_plan = solve_framing_plan(manifest, registry, plan)
        safe_resolve_path(work_dir, "edl_v1_solved.json").write_text(
            solved_plan.model_dump_json(indent=2), encoding="utf-8"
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
        "engine": engine,
        "output": str(output_path),
        "shots": len(manifest.shots),
        "tracks": len(registry.tracks),
        "segments": len(solved_plan.segments),
        "chunks": len(chunks),
    }
    print(json.dumps(summary))
    return 0


def _cmd_stage0_1(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage0_probe import run_stage0

    job_id = sanitize_identifier(args.job_id, "job_id")
    engine: str = args.engine
    with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
        artifacts_dir = _artifact_root(work_dir, job_id)
        input_path = _stage_input_video(args.input, artifacts_dir, settings)

        manifest = run_stage0(input_path, output_dir=artifacts_dir)
        manifest = manifest.model_copy(update={"job_id": job_id})
        manifest_path = safe_resolve_path(artifacts_dir, "media_manifest.json")
        manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

        audio_path: Path | None = None
        registry_path: Path | None = None
        if engine == "hybrid":
            from worker.stages.stage1_perception import extract_track_registry
            from worker.stages.stt_chirp import extract_audio_wav

            if manifest.media.has_audio and args.extract_audio:
                audio_path = extract_audio_wav(
                    input_path, safe_resolve_path(artifacts_dir, "audio.wav")
                )

            registry = extract_track_registry(
                input_path,
                manifest,
                speaker_turns=None,
                model_cache_dir=safe_resolve_path(artifacts_dir, "models"),
                enable_mediapipe=not args.no_mediapipe,
            )
            registry_path = safe_resolve_path(artifacts_dir, "track_registry.json")
            registry_path.write_text(registry.model_dump_json(indent=2), encoding="utf-8")

        if args.upload_gcs:
            prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"
            _upload_file_to_gcs(
                manifest_path,
                f"{prefix}/media_manifest.json",
                settings,
                content_type="application/json",
            )
            if registry_path is not None and registry_path.exists():
                _upload_file_to_gcs(
                    registry_path,
                    f"{prefix}/track_registry.json",
                    settings,
                    content_type="application/json",
                )
            if audio_path is not None and audio_path.exists():
                _upload_file_to_gcs(
                    audio_path,
                    f"{prefix}/audio.wav",
                    settings,
                    content_type="audio/wav",
                )
    return 0


def _cmd_stage2(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage3_camera import solve_framing_plan

    job_id = sanitize_identifier(args.job_id, "job_id")
    preset = ContentPreset(args.preset)
    smoothing = SmoothingPreset(args.smoothing)
    aspect = TargetAspect(args.aspect)
    engine: str = args.engine

    with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
        artifacts_dir = _artifact_root(work_dir, job_id)
        input_path = _stage_input_video(args.input, artifacts_dir, settings)

        gcs_prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"
        manifest_spec = (
            f"{gcs_prefix}/media_manifest.json"
            if args.from_gcs
            else safe_resolve_path(artifacts_dir, "media_manifest.json")
        )
        manifest = MediaManifest.model_validate_json(
            _download_json_if_gcs(
                manifest_spec, artifacts_dir, "media_manifest.json", settings
            ).read_text(encoding="utf-8")
        )

        registry_path = safe_resolve_path(artifacts_dir, "track_registry.json")
        if engine == "gemini-video":
            from worker.stages.stage2_video_director import run_gemini_video_director

            registry, plan = run_gemini_video_director(
                input_path,
                manifest,
                settings,
                source_gcs_uri=args.source_gcs_uri,
                preset=preset,
                smoothing=smoothing,
                target_aspect=aspect,
                fps=args.video_fps,
                skip_ai=args.skip_ai,
            )
            registry_path.write_text(registry.model_dump_json(indent=2), encoding="utf-8")
        else:
            from worker.stages.stage2_director import run_stage2_director
            from worker.stages.stt_chirp import diarize_audio_gcs

            registry_spec = f"{gcs_prefix}/track_registry.json" if args.from_gcs else registry_path
            registry = TrackRegistry.model_validate_json(
                _download_json_if_gcs(
                    registry_spec, artifacts_dir, "track_registry.json", settings
                ).read_text(encoding="utf-8")
            )

            if args.diarize_gcs_uri and manifest.media.has_audio:
                turns: list[SpeakerTurn] = diarize_audio_gcs(args.diarize_gcs_uri, settings)
                registry = registry.model_copy(update={"transcript_segments": turns})

            plan = run_stage2_director(
                input_path,
                manifest,
                registry,
                settings,
                work_dir=artifacts_dir,
                source_gcs_uri=args.source_gcs_uri,
                preset=preset,
                smoothing=smoothing,
                target_aspect=aspect,
                skip_ai=args.skip_ai,
            )

        solved_plan = solve_framing_plan(manifest, registry, plan)
        edl_path = safe_resolve_path(artifacts_dir, f"edl_v{solved_plan.edl_version}.json")
        edl_path.write_text(solved_plan.model_dump_json(indent=2), encoding="utf-8")

        if args.upload_gcs:
            if engine == "gemini-video":
                _upload_file_to_gcs(
                    registry_path,
                    f"{gcs_prefix}/track_registry.json",
                    settings,
                    content_type="application/json",
                )
            _upload_file_to_gcs(
                edl_path,
                f"{gcs_prefix}/edl_v{solved_plan.edl_version}.json",
                settings,
                content_type="application/json",
            )
    return 0


def _load_render_inputs(
    artifacts_dir: Path,
    job_id: str,
    edl_version: int,
    from_gcs: bool,
    settings: Settings,
) -> tuple[MediaManifest, TrackRegistry, FramingPlan]:
    gcs_prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"
    manifest_src: str | Path = (
        f"{gcs_prefix}/media_manifest.json"
        if from_gcs
        else safe_resolve_path(artifacts_dir, "media_manifest.json")
    )
    registry_src: str | Path = (
        f"{gcs_prefix}/track_registry.json"
        if from_gcs
        else safe_resolve_path(artifacts_dir, "track_registry.json")
    )
    edl_src: str | Path = (
        f"{gcs_prefix}/edl_v{edl_version}.json"
        if from_gcs
        else safe_resolve_path(artifacts_dir, f"edl_v{edl_version}.json")
    )
    manifest = MediaManifest.model_validate_json(
        _download_json_if_gcs(
            manifest_src, artifacts_dir, "media_manifest.json", settings
        ).read_text(encoding="utf-8")
    )
    registry = TrackRegistry.model_validate_json(
        _download_json_if_gcs(
            registry_src, artifacts_dir, "track_registry.json", settings
        ).read_text(encoding="utf-8")
    )
    plan = FramingPlan.model_validate_json(
        _download_json_if_gcs(
            edl_src, artifacts_dir, f"edl_v{edl_version}.json", settings
        ).read_text(encoding="utf-8")
    )
    return manifest, registry, plan


def _cmd_render_single(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    job_id = sanitize_identifier(args.job_id, "job_id")
    run_id = sanitize_identifier(args.render_run_id, "render_run_id")

    with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
        artifacts_dir = _artifact_root(work_dir, job_id)
        input_path = _stage_input_video(args.input, artifacts_dir, settings)
        manifest, registry, plan = _load_render_inputs(
            artifacts_dir, job_id, args.edl_version, args.from_gcs, settings
        )
        solved_plan = solve_framing_plan(manifest, registry, plan)
        out_path = (
            Path(args.output).expanduser().resolve()
            if args.output
            else safe_resolve_path(artifacts_dir, f"final_{run_id}.mp4")
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        render_video(
            input_path,
            out_path,
            manifest,
            solved_plan,
            start_shot_idx=0,
            end_shot_idx=None,
            video_only=False,
        )
        if args.output_gcs_uri:
            _upload_file_to_gcs(out_path, args.output_gcs_uri, settings, content_type="video/mp4")
    return 0


def _cmd_render_map(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage3_camera import solve_framing_plan
    from worker.stages.stage4_compositor import render_video

    job_id = sanitize_identifier(args.job_id, "job_id")
    run_id = sanitize_identifier(args.render_run_id, "render_run_id")
    task_index, task_count = get_cloud_run_task_index()

    with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
        artifacts_dir = _artifact_root(work_dir, job_id)
        render_dir = safe_resolve_path(artifacts_dir, "renders", run_id)
        render_dir.mkdir(parents=True, exist_ok=True)

        input_path = _stage_input_video(args.input, artifacts_dir, settings)
        manifest, registry, plan = _load_render_inputs(
            artifacts_dir, job_id, args.edl_version, args.from_gcs, settings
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
        chunks_json.write_text(chunk_manifest.model_dump_json(indent=2), encoding="utf-8")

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

        if args.upload_gcs:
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


def _cmd_render_reduce(args: argparse.Namespace, settings: Settings) -> int:
    from worker.stages.stage4_compositor import concat_and_mux_audio

    job_id = sanitize_identifier(args.job_id, "job_id")
    run_id = sanitize_identifier(args.render_run_id, "render_run_id")

    with _workspace_dir(Path(args.work_dir) if args.work_dir else None) as work_dir:
        artifacts_dir = _artifact_root(work_dir, job_id)
        render_dir = safe_resolve_path(artifacts_dir, "renders", run_id)
        render_dir.mkdir(parents=True, exist_ok=True)

        input_path = _stage_input_video(args.input, artifacts_dir, settings)
        gcs_prefix = f"gs://{settings.artifacts_bucket}/artifacts/{job_id}"
        manifest_src: str | Path = (
            f"{gcs_prefix}/media_manifest.json"
            if args.from_gcs
            else safe_resolve_path(artifacts_dir, "media_manifest.json")
        )
        chunks_src: str | Path = (
            f"{gcs_prefix}/renders/{run_id}/chunks.json"
            if args.from_gcs
            else safe_resolve_path(render_dir, "chunks.json")
        )
        manifest = MediaManifest.model_validate_json(
            _download_json_if_gcs(
                manifest_src, artifacts_dir, "media_manifest.json", settings
            ).read_text(encoding="utf-8")
        )
        chunk_manifest = ChunkManifest.model_validate_json(
            _download_json_if_gcs(chunks_src, render_dir, "chunks.json", settings).read_text(
                encoding="utf-8"
            )
        )

        chunk_paths: list[Path] = []
        client = storage.Client(project=settings.gcp_project) if args.from_gcs else None
        for spec in chunk_manifest.chunks:
            chunk_name = f"chunk_{spec.chunk_index:04d}.mp4"
            local_chunk = safe_resolve_path(render_dir, chunk_name)
            if args.from_gcs and client is not None:
                blob_path = f"artifacts/{job_id}/renders/{run_id}/{chunk_name}"
                client.bucket(settings.artifacts_bucket).blob(blob_path).download_to_filename(
                    str(local_chunk)
                )
            if not local_chunk.is_file():
                raise FileNotFoundError(f"Missing rendered map chunk: {local_chunk}")
            chunk_paths.append(local_chunk)

        out_path = (
            Path(args.output).expanduser().resolve()
            if args.output
            else safe_resolve_path(artifacts_dir, f"final_{run_id}.mp4")
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        concat_and_mux_audio(chunk_paths, input_path, out_path, manifest.media)

        if args.output_gcs_uri:
            _upload_file_to_gcs(out_path, args.output_gcs_uri, settings, content_type="video/mp4")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smartcrop-worker",
        description="Smart-Cropping Engine V3 Media & AI Worker CLI",
    )
    parser.add_argument(
        "--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"]
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. Local end-to-end Milestone 1 CLI
    p_local = subparsers.add_parser("run-local", help="Run full Stages 0-4 locally")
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
        "--engine",
        default="gemini-video",
        choices=["gemini-video", "hybrid"],
        help="Analysis engine: gemini-video (default, Option B) or hybrid (Option A)",
    )
    p_local.add_argument(
        "--video-fps",
        type=float,
        default=None,
        help="Optional native video sampling FPS override for gemini-video engine",
    )
    p_local.add_argument("--skip-ai", action="store_true", help="Use deterministic director")
    p_local.add_argument("--no-mediapipe", action="store_true", help="Disable MediaPipe tracker")
    p_local.add_argument("--work-dir", default=None, help="Optional scratch/artifact directory")
    p_local.add_argument("--job-id", default="local-run", help="Job identifier")
    p_local.add_argument(
        "--source-gcs-uri", default=None, help="Optional gs:// URI for video escalation"
    )

    # 2. Cloud Run Job: stage0-1
    p_s01 = subparsers.add_parser("stage0-1", help="Run Stage 0 probe (+ Stage 1 in hybrid mode)")
    p_s01.add_argument("--job-id", required=True)
    p_s01.add_argument("--input", required=True, help="Local path or gs:// source URI")
    p_s01.add_argument("--work-dir", default=None)
    p_s01.add_argument(
        "--engine",
        default="gemini-video",
        choices=["gemini-video", "hybrid"],
    )
    p_s01.add_argument("--no-mediapipe", action="store_true")
    p_s01.add_argument("--extract-audio", action="store_true")
    p_s01.add_argument("--upload-gcs", action="store_true")

    # 3. Cloud Run Job: stage2
    p_s2 = subparsers.add_parser("stage2", help="Run Stage 2 Gemini Director + preview solve")
    p_s2.add_argument("--job-id", required=True)
    p_s2.add_argument("--input", required=True)
    p_s2.add_argument("--work-dir", default=None)
    p_s2.add_argument(
        "--engine",
        default="gemini-video",
        choices=["gemini-video", "hybrid"],
    )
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
    p_s2.add_argument("--diarize-gcs-uri", default=None)
    p_s2.add_argument("--skip-ai", action="store_true")
    p_s2.add_argument("--from-gcs", action="store_true")
    p_s2.add_argument("--upload-gcs", action="store_true")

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

    # 5. Cloud Run Job: render-map
    p_rm = subparsers.add_parser("render-map", help="Map task for shot-aligned chunk rendering")
    p_rm.add_argument("--job-id", required=True)
    p_rm.add_argument("--render-run-id", required=True)
    p_rm.add_argument("--edl-version", type=int, default=1)
    p_rm.add_argument("--input", required=True)
    p_rm.add_argument("--work-dir", default=None)
    p_rm.add_argument("--from-gcs", action="store_true")
    p_rm.add_argument("--upload-gcs", action="store_true")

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

    return parser


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)
    cfg = settings or get_settings()

    dispatch = {
        "run-local": _cmd_run_local,
        "stage0-1": _cmd_stage0_1,
        "stage2": _cmd_stage2,
        "render-single": _cmd_render_single,
        "render-map": _cmd_render_map,
        "render-reduce": _cmd_render_reduce,
    }
    return dispatch[args.command](args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
