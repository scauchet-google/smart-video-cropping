from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from app.core.config import Settings
from app.models.contracts import (
    CostMetrics,
    FramingMode,
    FramingPlan,
    MediaManifest,
    MediaProfile,
    PreviewPathPoint,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    TrackRegistry,
)
from worker import cli
from worker.map_reduce import (
    build_chunk_manifest,
    get_cloud_run_task_index,
    plan_render_chunks,
    safe_resolve_path,
    sanitize_identifier,
)


def _make_shots(durations: list[float], fps: int = 30) -> list[ShotSegment]:
    shots: list[ShotSegment] = []
    cur_frame = 0
    cur_time = 0.0
    for idx, dur in enumerate(durations, start=1):
        n_frames = max(1, round(dur * fps))
        end_frame = cur_frame + n_frames
        end_time = cur_time + dur
        shots.append(
            ShotSegment(
                shot_id=f"shot_{idx:04d}",
                start_frame=cur_frame,
                end_frame=end_frame,
                start_time=cur_time,
                end_time=end_time,
            )
        )
        cur_frame = end_frame
        cur_time = end_time
    return shots


@pytest.mark.unit
def test_plan_render_chunks_fast_path_and_empty() -> None:
    assert plan_render_chunks([]) == []

    short_shots = _make_shots([60.0] * 10)
    assert plan_render_chunks(short_shots, target_chunk_sec=300.0, single_task_max_sec=600.0) == [
        (0, 10)
    ]

    single_long = _make_shots([1200.0])
    assert plan_render_chunks(single_long) == [(0, 1)]


@pytest.mark.unit
def test_plan_render_chunks_shot_aligned_coverage_and_max_tasks() -> None:
    shots = _make_shots([6.0] * 120)
    chunks = plan_render_chunks(shots, target_chunk_sec=300.0, single_task_max_sec=600.0)
    assert chunks == [(0, 40), (40, 80), (80, 120)]

    archive_shots = _make_shots([10.0] * 1080)
    archive_chunks = plan_render_chunks(
        archive_shots, target_chunk_sec=300.0, single_task_max_sec=600.0, max_tasks=24
    )
    assert len(archive_chunks) == 24
    assert archive_chunks[0][0] == 0
    assert archive_chunks[-1][1] == len(archive_shots)
    for prev, nxt in zip(archive_chunks, archive_chunks[1:], strict=False):
        assert prev[1] == nxt[0]
        assert prev[1] > prev[0]


@pytest.mark.unit
def test_plan_render_chunks_unbalanced_shot_lengths() -> None:
    shots = _make_shots([500.0, 50.0, 50.0, 50.0])
    chunks = plan_render_chunks(shots, target_chunk_sec=300.0, single_task_max_sec=600.0)
    assert chunks[0][0] == 0
    assert chunks[-1][1] == len(shots)
    assert all(end > start for start, end in chunks)
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        assert prev[1] == nxt[0]


@pytest.mark.unit
def test_plan_render_chunks_invalid_params() -> None:
    shots = _make_shots([10.0])
    with pytest.raises(ValueError):
        plan_render_chunks(shots, target_chunk_sec=0.0)
    with pytest.raises(ValueError):
        plan_render_chunks(shots, single_task_max_sec=-1.0)
    with pytest.raises(ValueError):
        plan_render_chunks(shots, max_tasks=0)


@pytest.mark.unit
def test_build_chunk_manifest_frame_totals() -> None:
    shots = _make_shots([100.0] * 8, fps=30)
    manifest = build_chunk_manifest(
        job_id="job-123",
        render_run_id="run-1",
        edl_version=2,
        shots=shots,
        target_chunk_sec=300.0,
        single_task_max_sec=600.0,
    )
    assert manifest.total_frames == 24000
    assert len(manifest.chunks) == 3
    assert sum(c.expected_frames for c in manifest.chunks) == manifest.total_frames


@pytest.mark.unit
def test_cloud_run_task_index_parsing() -> None:
    assert get_cloud_run_task_index({}) == (0, 1)
    assert get_cloud_run_task_index({"CLOUD_RUN_TASK_INDEX": "2", "CLOUD_RUN_TASK_COUNT": "4"}) == (
        2,
        4,
    )
    with pytest.raises(ValueError):
        get_cloud_run_task_index({"CLOUD_RUN_TASK_INDEX": "4", "CLOUD_RUN_TASK_COUNT": "4"})
    with pytest.raises(ValueError):
        get_cloud_run_task_index({"CLOUD_RUN_TASK_INDEX": "-1", "CLOUD_RUN_TASK_COUNT": "2"})
    with pytest.raises(ValueError):
        get_cloud_run_task_index({"CLOUD_RUN_TASK_INDEX": "abc", "CLOUD_RUN_TASK_COUNT": "2"})


@pytest.mark.unit
def test_path_traversal_and_identifier_guards(tmp_path: Path) -> None:
    ok = safe_resolve_path(tmp_path, "artifacts", "job-1", "edl_v1.json")
    assert ok.is_relative_to(tmp_path.resolve())
    with pytest.raises(ValueError):
        safe_resolve_path(tmp_path, "..", "etc", "passwd")
    with pytest.raises(ValueError):
        safe_resolve_path(tmp_path, "/etc/passwd")
    assert sanitize_identifier("job_abc-123") == "job_abc-123"
    with pytest.raises(ValueError):
        sanitize_identifier("../evil")


def _install_fake_stages(
    monkeypatch: pytest.MonkeyPatch,
    sample_media_profile: MediaProfile,
    shots: list[ShotSegment],
    call_log: list[str],
) -> None:
    """Register stub Option B stage modules to test CLI orchestration offline."""
    s0 = types.ModuleType("worker.stages.stage0_probe")
    s2v = types.ModuleType("worker.stages.stage2_video_director")
    s3 = types.ModuleType("worker.stages.stage3_camera")
    s4 = types.ModuleType("worker.stages.stage4_compositor")

    def run_stage0(
        input_path: Path,
        output_dir: Path | None = None,
        *,
        job_id: str = "tmp",
        settings: Settings | None = None,
    ) -> MediaManifest:
        del input_path, output_dir, settings
        call_log.append("stage0")
        return MediaManifest(job_id=job_id, media=sample_media_profile, shots=shots)

    class ChapterProgressEvent:
        pass

    def run_gemini_video_director_with_metrics(
        input_path: Path | None,
        manifest: MediaManifest,
        settings: Settings,
        *,
        source_gcs_uri: str | None = None,
        preset: object = None,
        smoothing: object = None,
        target_aspect: object = None,
        fps: float | None = None,
        skip_ai: bool = False,
        genai_client: object | None = None,
        midpoints_zip_path: Path | None = None,
        checkpoint_dir: Path | None = None,
        resolve_tracking_video: object | None = None,
        on_chapter_done: object | None = None,
        on_checkpoint_written: object | None = None,
    ) -> tuple[TrackRegistry, FramingPlan, CostMetrics]:
        del (
            input_path,
            source_gcs_uri,
            preset,
            smoothing,
            target_aspect,
            genai_client,
            midpoints_zip_path,
            checkpoint_dir,
            resolve_tracking_video,
            on_chapter_done,
            on_checkpoint_written,
        )
        call_log.append(f"stage2_video:skip_ai={skip_ai}:fps={fps}")
        reg = TrackRegistry(
            job_id=manifest.job_id,
            media=manifest.media,
            shots=manifest.shots,
            tracks=[],
            transcript_segments=[],
        )
        plan = FramingPlan(
            job_id=manifest.job_id,
            source_model=settings.gemini_model,
            segments=[
                ShotDecision(
                    segment_id=f"seg_{i + 1:04d}",
                    shot_id=sh.shot_id,
                    start_frame=sh.start_frame,
                    end_frame=sh.end_frame,
                    start_time=sh.start_time,
                    end_time=sh.end_time,
                    framing_mode=FramingMode.STATIC_CENTER,
                    smoothing_preset=SmoothingPreset.LOCKED,
                )
                for i, sh in enumerate(manifest.shots)
            ],
        )
        return reg, plan, CostMetrics(model=settings.gemini_model)

    def run_gemini_video_director(
        input_path: Path | None,
        manifest: MediaManifest,
        settings: Settings,
        *,
        source_gcs_uri: str | None = None,
        preset: object = None,
        smoothing: object = None,
        target_aspect: object = None,
        fps: float | None = None,
        skip_ai: bool = False,
        genai_client: object | None = None,
    ) -> tuple[TrackRegistry, FramingPlan]:
        reg, plan, _ = run_gemini_video_director_with_metrics(
            input_path,
            manifest,
            settings,
            source_gcs_uri=source_gcs_uri,
            preset=preset,
            smoothing=smoothing,
            target_aspect=target_aspect,
            fps=fps,
            skip_ai=skip_ai,
            genai_client=genai_client,
        )
        return reg, plan

    def solve_framing_plan(
        manifest: MediaManifest, registry: TrackRegistry, plan: FramingPlan
    ) -> FramingPlan:
        call_log.append("stage3")
        updated = [
            seg.model_copy(
                update={
                    "preview_path": [
                        PreviewPathPoint(
                            frame_idx=seg.start_frame,
                            time_sec=seg.start_time,
                            cx=0.5,
                            cy=0.5,
                            w_norm=0.3164,
                            h_norm=1.0,
                        )
                    ]
                }
            )
            for seg in plan.segments
        ]
        return plan.model_copy(update={"segments": updated})

    def apply_subject_clipping_flags(
        plan: FramingPlan,
        registry: TrackRegistry,
        manifest: MediaManifest,
        *,
        threshold: float = 0.70,
        clear_if_resolved: bool = False,
    ) -> FramingPlan:
        del registry, manifest, threshold, clear_if_resolved
        call_log.append("stage3_clip")
        return plan

    def render_video(
        input_path: Path,
        output_path: Path,
        manifest: MediaManifest,
        solved_plan: FramingPlan,
        *,
        start_shot_idx: int = 0,
        end_shot_idx: int | None = None,
        video_only: bool = False,
    ) -> Path:
        call_log.append(f"render:{start_shot_idx}-{end_shot_idx}:vo={video_only}")
        output_path.write_bytes(b"fake-mp4-data")
        return output_path

    def concat_and_mux_audio(
        chunk_paths: list[Path],
        source_audio_path: Path,
        output_path: Path,
        profile: MediaProfile,
    ) -> Path:
        call_log.append(f"reduce:{len(chunk_paths)}")
        output_path.write_bytes(b"fake-concat-mp4")
        return output_path

    s0.run_stage0 = run_stage0  # type: ignore[attr-defined]
    s2v.ChapterProgressEvent = ChapterProgressEvent  # type: ignore[attr-defined]
    s2v.run_gemini_video_director = run_gemini_video_director  # type: ignore[attr-defined]
    s2v.run_gemini_video_director_with_metrics = (  # type: ignore[attr-defined]
        run_gemini_video_director_with_metrics
    )
    s3.DEFAULT_SUBJECT_CLIPPED_THRESHOLD = 0.70  # type: ignore[attr-defined]
    s3.solve_framing_plan = solve_framing_plan  # type: ignore[attr-defined]
    s3.apply_subject_clipping_flags = apply_subject_clipping_flags  # type: ignore[attr-defined]
    s4.render_video = render_video  # type: ignore[attr-defined]
    s4.concat_and_mux_audio = concat_and_mux_audio  # type: ignore[attr-defined]

    for name, mod in [
        ("worker.stages.stage0_probe", s0),
        ("worker.stages.stage2_video_director", s2v),
        ("worker.stages.stage3_camera", s3),
        ("worker.stages.stage4_compositor", s4),
    ]:
        monkeypatch.setitem(sys.modules, name, mod)


@pytest.mark.unit
def test_cli_run_local_option_b_sole_engine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    test_settings: Settings,
    sample_media_profile: MediaProfile,
) -> None:
    src = tmp_path / "in.mp4"
    src.write_bytes(b"0000ftypmp42")
    out = tmp_path / "out_video.mp4"
    work = tmp_path / "work_video"
    calls: list[str] = []
    _install_fake_stages(monkeypatch, sample_media_profile, _make_shots([5.0, 5.0]), calls)

    rc = cli.main(
        [
            "run-local",
            "--input",
            str(src),
            "--output",
            str(out),
            "--skip-ai",
            "--video-fps",
            "2.0",
            "--work-dir",
            str(work),
        ],
        settings=test_settings,
    )
    assert rc == 0
    assert out.is_file()
    assert calls == [
        "stage0",
        "stage2_video:skip_ai=True:fps=2.0",
        "stage3",
        "stage3_clip",
        "render:0-None:vo=False",
    ]
    payload = json.loads(capsys.readouterr().out)
    assert payload["engine"] == "gemini-video"
    assert (work / "media_manifest.json").is_file()
    assert (work / "track_registry.json").is_file()
    assert (work / "edl_v1_solved.json").is_file()


@pytest.mark.unit
def test_cli_cloud_run_subcommands_map_reduce_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    test_settings: Settings,
    sample_media_profile: MediaProfile,
) -> None:
    src = tmp_path / "long.mp4"
    src.write_bytes(b"0000ftypmp42")
    work = tmp_path / "shared_work"
    out = tmp_path / "final.mp4"
    single_out = tmp_path / "single.mp4"
    calls: list[str] = []
    shots = _make_shots([100.0] * 7)
    _install_fake_stages(monkeypatch, sample_media_profile, shots, calls)

    assert (
        cli.main(
            ["stage0", "--job-id", "job-mr", "--input", str(src), "--work-dir", str(work)],
            settings=test_settings,
        )
        == 0
    )
    assert (
        cli.main(
            [
                "stage2",
                "--job-id",
                "job-mr",
                "--input",
                str(src),
                "--work-dir",
                str(work),
                "--skip-ai",
            ],
            settings=test_settings,
        )
        == 0
    )
    assert (
        cli.main(
            [
                "render-single",
                "--job-id",
                "job-mr",
                "--render-run-id",
                "run-single",
                "--edl-version",
                "1",
                "--input",
                str(src),
                "--output",
                str(single_out),
                "--work-dir",
                str(work),
            ],
            settings=test_settings,
        )
        == 0
    )
    assert single_out.is_file()

    for idx in range(3):
        monkeypatch.setenv("CLOUD_RUN_TASK_INDEX", str(idx))
        monkeypatch.setenv("CLOUD_RUN_TASK_COUNT", "3")
        assert (
            cli.main(
                [
                    "render-map",
                    "--job-id",
                    "job-mr",
                    "--render-run-id",
                    "run-01",
                    "--edl-version",
                    "1",
                    "--input",
                    str(src),
                    "--work-dir",
                    str(work),
                ],
                settings=test_settings,
            )
            == 0
        )

    assert (
        cli.main(
            [
                "render-reduce",
                "--job-id",
                "job-mr",
                "--render-run-id",
                "run-01",
                "--edl-version",
                "1",
                "--input",
                str(src),
                "--output",
                str(out),
                "--work-dir",
                str(work),
            ],
            settings=test_settings,
        )
        == 0
    )
    assert out.is_file()
    assert "reduce:3" in calls
    assert sum(1 for c in calls if c.startswith("render:") and c.endswith("vo=True")) == 3
    # Subject clipping check runs ONLY in stage2 analysis, NEVER in render-single / render-map.
    assert calls.count("stage3_clip") == 1
    assert calls.count("stage3") == 5
