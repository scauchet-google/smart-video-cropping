from __future__ import annotations

import asyncio
import io
import subprocess
import types
import zipfile
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from app.core.config import Settings
from app.db.repository import JobRepository
from app.db.session import create_engine_for_url, create_session_factory, init_db
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    CostMetrics,
    FramingMode,
    FramingPlan,
    JobStatus,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    SourceType,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
    WideFallback,
)
from worker import cli
from worker.stages.stage0_probe import (
    _sample_shots_single_pass,
    detect_active_rect,
    probe_media,
    run_stage0,
)
from worker.stages.stage3_camera import solve_framing_plan


def _ffmpeg_make_clip(output_path: Path, vf: str, *, duration: float = 1.0, fps: int = 10) -> None:
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        vf,
        "-r",
        str(fps),
        "-t",
        f"{duration:.2f}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        str(output_path),
    ]
    subprocess.run(cmd, check=True)


def _make_profile(duration_sec: float = 6.0, fps: int = 30) -> MediaProfile:
    return MediaProfile(
        source_codec="h264",
        coded_width=1920,
        coded_height=1080,
        display_width=1920,
        display_height=1080,
        source_fps_avg=f"{fps}.000000",
        target_fps_num=fps,
        target_fps_den=1,
        duration_sec=duration_sec,
        total_frames=int(round(duration_sec * fps)),
        pix_fmt="yuv420p",
        has_audio=True,
    )


def _make_static_track(
    track_id: int,
    shot_id: str,
    start_frame: int,
    end_frame: int,
    cx: float,
    cy: float = 0.5,
    fps: float = 30.0,
) -> Track:
    w = 0.14
    h = 0.36
    x_min = max(0.0, cx - 0.5 * w)
    x_max = min(1.0, cx + 0.5 * w)
    y_min = max(0.0, cy - 0.5 * h)
    y_max = min(1.0, cy + 0.5 * h)
    frames = [
        TrackFrame(
            frame_idx=f,
            time_sec=round(f / fps, 6),
            bbox=NormalizedBox(x_min=x_min, y_min=y_min, x_max=x_max, y_max=y_max),
        )
        for f in range(start_frame, end_frame, 5)
    ]
    return Track(
        track_id=track_id,
        shot_id=shot_id,
        kind=TrackKind.OBJECT,
        label="subject",
        confidence=0.95,
        frames=frames,
    )


@pytest.mark.unit
def test_stage0_subdivides_185s_uncut_video_and_writes_midpoints_zip(tmp_path: Path) -> None:
    """A 185 s uncut clip splits into 4 sub-shots [False, True, True, True] + 4 midpoints."""
    src = tmp_path / "uncut_185s.mp4"
    _ffmpeg_make_clip(src, "color=c=0x336699:s=320x180:r=2", duration=185.0, fps=2)

    out_dir = tmp_path / "stage0_out"
    manifest = run_stage0(
        src,
        output_dir=out_dir,
        job_id="job-185s",
        settings=Settings(max_shot_duration_sec=60.0),
    )

    assert len(manifest.shots) == 4
    assert [s.is_synthetic_boundary for s in manifest.shots] == [False, True, True, True]
    assert manifest.shots[0].start_frame == 0
    assert manifest.shots[-1].end_frame == manifest.media.total_frames
    for prev, cur in zip(manifest.shots, manifest.shots[1:], strict=False):
        assert cur.start_frame == prev.end_frame
    for shot in manifest.shots:
        assert shot.duration_sec <= 60.0 + 1e-3

    zip_path = out_dir / "midpoints.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert names == [f"shot_{i:04d}.jpg" for i in range(1, 5)]
        for name in names:
            img = Image.open(io.BytesIO(zf.read(name)))
            assert img.size == (320, 180)


@pytest.mark.unit
def test_stage0_numpy_active_rect_parity_with_ffmpeg_across_aspect_ratios(tmp_path: Path) -> None:
    """Single-handle NumPy active_rect matches FFmpeg cropdetect on 16:9, 2.39:1, and 4:3."""
    cases = [
        ("full_16x9.mp4", "testsrc2=size=640x360:rate=10", (0.0, 0.0, 1.0, 1.0)),
        (
            "letterbox_239.mp4",
            "testsrc2=size=640x268:rate=10,pad=640:360:0:46:black",
            (0.0, 46 / 360, 1.0, 314 / 360),
        ),
        (
            "pillarbox_4x3.mp4",
            "testsrc2=size=480x360:rate=10,pad=640:360:80:0:black",
            (80 / 640, 0.0, 560 / 640, 1.0),
        ),
    ]

    for filename, vf, expected in cases:
        clip = tmp_path / filename
        _ffmpeg_make_clip(clip, vf, duration=1.0, fps=10)
        profile = probe_media(clip)
        ff_rect = detect_active_rect(clip, profile)
        np_rects = _sample_shots_single_pass(
            clip,
            profile,
            [("shot_0001", 0.0, profile.duration_sec)],
            output_dir=None,
        )
        assert len(np_rects) == 1
        np_rect = np_rects[0]

        for attr, exp_val in zip(("x_min", "y_min", "x_max", "y_max"), expected, strict=True):
            assert getattr(np_rect, attr) == pytest.approx(getattr(ff_rect, attr), abs=0.025)
            assert getattr(np_rect, attr) == pytest.approx(exp_val, abs=0.025)


@pytest.mark.unit
def test_stage0_analysis_proxy_triggers_on_mkv_and_byte_threshold(tmp_path: Path) -> None:
    """run_stage0 builds 480p analysis_proxy.mp4 for .mkv and >threshold .mp4, skips small .mp4."""
    mp4_small = tmp_path / "small.mp4"
    _ffmpeg_make_clip(mp4_small, "testsrc2=size=640x360:rate=10", duration=1.0, fps=10)

    out_no_proxy = tmp_path / "out_no_proxy"
    run_stage0(
        mp4_small,
        output_dir=out_no_proxy,
        settings=Settings(analysis_proxy_threshold_bytes=10 * 1024 * 1024),
    )
    assert not (out_no_proxy / "analysis_proxy.mp4").exists()

    out_size_proxy = tmp_path / "out_size_proxy"
    run_stage0(
        mp4_small,
        output_dir=out_size_proxy,
        settings=Settings(analysis_proxy_threshold_bytes=100),
    )
    proxy_from_size = out_size_proxy / "analysis_proxy.mp4"
    assert proxy_from_size.is_file()
    proxy_prof = probe_media(proxy_from_size)
    assert proxy_prof.display_height == 480
    assert proxy_prof.source_codec == "h264"

    mkv_clip = tmp_path / "source.mkv"
    _ffmpeg_make_clip(mkv_clip, "testsrc2=size=640x360:rate=10", duration=1.0, fps=10)
    out_mkv = tmp_path / "out_mkv"
    run_stage0(
        mkv_clip,
        output_dir=out_mkv,
        settings=Settings(analysis_proxy_threshold_bytes=10 * 1024 * 1024),
    )
    proxy_from_mkv = out_mkv / "analysis_proxy.mp4"
    assert proxy_from_mkv.is_file()
    assert probe_media(proxy_from_mkv).display_height == 480


@pytest.mark.unit
def test_stage3_synthetic_boundary_smooth_continuity_vs_real_cut_hard_reset() -> None:
    """Synthetic splits smoothly Hermite-blend over 0.5 s; real cuts instantaneously snap."""
    profile = _make_profile(duration_sec=6.0, fps=30)
    t1 = _make_static_track(1, "shot_0001", 0, 90, cx=0.25)
    t2 = _make_static_track(2, "shot_0002", 90, 180, cx=0.75)

    def _run(is_synthetic: bool) -> FramingPlan:
        shots = [
            ShotSegment(
                shot_id="shot_0001",
                start_frame=0,
                end_frame=90,
                start_time=0.0,
                end_time=3.0,
                is_synthetic_boundary=False,
            ),
            ShotSegment(
                shot_id="shot_0002",
                start_frame=90,
                end_frame=180,
                start_time=3.0,
                end_time=6.0,
                is_synthetic_boundary=is_synthetic,
            ),
        ]
        manifest = MediaManifest(job_id="cont-test", media=profile, shots=shots)
        registry = TrackRegistry(job_id="cont-test", media=profile, shots=shots, tracks=[t1, t2])
        plan = FramingPlan(
            job_id="cont-test",
            segments=[
                ShotDecision(
                    segment_id="seg_1",
                    shot_id="shot_0001",
                    start_frame=0,
                    end_frame=90,
                    start_time=0.0,
                    end_time=3.0,
                    framing_mode=FramingMode.TRACK_SUBJECT,
                    smoothing_preset=SmoothingPreset.CINEMATIC,
                    primary_track_id=1,
                ),
                ShotDecision(
                    segment_id="seg_2",
                    shot_id="shot_0002",
                    start_frame=90,
                    end_frame=180,
                    start_time=3.0,
                    end_time=6.0,
                    framing_mode=FramingMode.TRACK_SUBJECT,
                    smoothing_preset=SmoothingPreset.CINEMATIC,
                    primary_track_id=2,
                ),
            ],
        )
        return solve_framing_plan(manifest, registry, plan)

    smooth_plan = _run(is_synthetic=True)
    end_cx = smooth_plan.segments[0].preview_path[-1].cx
    s2_path = smooth_plan.segments[1].preview_path
    # Frame 0 of synthetic sub-shot carries over ending cx exactly (zero jump)
    assert s2_path[0].cx == pytest.approx(end_cx, abs=1e-6)
    # Midpoint of 0.5 s (15 frames) blend is halfway between 0.25 and 0.75
    assert s2_path[7].cx == pytest.approx(0.50, abs=0.05)
    # After 0.5 s blend settles onto new target cx (~0.75)
    assert s2_path[20].cx == pytest.approx(0.75, abs=0.02)

    hard_plan = _run(is_synthetic=False)
    hard_s2_path = hard_plan.segments[1].preview_path
    # Real cut snaps immediately to target (~0.75) with zero blend from previous shot
    assert hard_s2_path[0].cx == pytest.approx(0.75, abs=0.02)


@pytest.mark.unit
def test_stage3_synthetic_boundary_blends_split_screen_2up_rois() -> None:
    """Synthetic splits also smoothly carry over top_roi and bottom_roi for SPLIT_SCREEN_2UP."""
    profile = _make_profile(duration_sec=4.0, fps=30)
    shots = [
        ShotSegment(
            shot_id="shot_0001",
            start_frame=0,
            end_frame=60,
            start_time=0.0,
            end_time=2.0,
            is_synthetic_boundary=False,
        ),
        ShotSegment(
            shot_id="shot_0002",
            start_frame=60,
            end_frame=120,
            start_time=2.0,
            end_time=4.0,
            is_synthetic_boundary=True,
        ),
    ]
    tracks = [
        _make_static_track(1, "shot_0001", 0, 60, cx=0.25),
        _make_static_track(2, "shot_0001", 0, 60, cx=0.75),
        _make_static_track(3, "shot_0002", 60, 120, cx=0.40),
        _make_static_track(4, "shot_0002", 60, 120, cx=0.60),
    ]
    manifest = MediaManifest(job_id="split-cont", media=profile, shots=shots)
    registry = TrackRegistry(job_id="split-cont", media=profile, shots=shots, tracks=tracks)
    plan = FramingPlan(
        job_id="split-cont",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=60,
                start_time=0.0,
                end_time=2.0,
                framing_mode=FramingMode.SPLIT_SCREEN_2UP,
                primary_track_id=1,
                secondary_track_id=2,
            ),
            ShotDecision(
                segment_id="seg_2",
                shot_id="shot_0002",
                start_frame=60,
                end_frame=120,
                start_time=2.0,
                end_time=4.0,
                framing_mode=FramingMode.SPLIT_SCREEN_2UP,
                primary_track_id=3,
                secondary_track_id=4,
            ),
        ],
    )

    solved = solve_framing_plan(manifest, registry, plan)
    prev_end = solved.segments[0].preview_path[-1]
    next_start = solved.segments[1].preview_path[0]
    next_settled = solved.segments[1].preview_path[20]
    assert prev_end.top_roi is not None and next_start.top_roi is not None
    assert prev_end.bottom_roi is not None and next_start.bottom_roi is not None
    assert next_settled.top_roi is not None and next_settled.bottom_roi is not None
    assert next_start.top_roi.center_x == pytest.approx(prev_end.top_roi.center_x, abs=1e-5)
    assert next_start.bottom_roi.center_x == pytest.approx(prev_end.bottom_roi.center_x, abs=1e-5)
    assert next_settled.top_roi.center_x != pytest.approx(prev_end.top_roi.center_x, abs=0.05)


@pytest.mark.unit
def test_cli_stage2_skips_video_download_when_gcs_and_midpoints_exist_and_syncs_cost_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_cmd_stage2 skips _stage_input_video with GCS + midpoints.zip and persists CostMetrics."""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'cli_stage2.db'}"
    cfg = Settings(database_url=db_url, artifacts_bucket="fsa-smart-crop")

    async def _seed() -> str:
        engine = create_engine_for_url(db_url)
        try:
            await init_db(engine)
            factory = create_session_factory(engine)
            async with factory() as session:
                repo = JobRepository(session)
                job = await repo.create_job(
                    tenant_id="tenant-cli",
                    created_by="tester",
                    source_type=SourceType.DEMO,
                    title="2h Keynote",
                    source_gcs_uri="gs://fsa-smart-crop/raw/tenant-cli/keynote.mkv",
                    declared_mime="video/x-matroska",
                    declared_bytes=2_500_000_000,
                    content_preset=ContentPreset.AUTO_DIRECTOR,
                    smoothing_preset=SmoothingPreset.CINEMATIC,
                    wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
                    target_aspect=TargetAspect.PORTRAIT_9_16,
                    billing_tier=BillingTier.ARCHIVE,
                )
                return job.id
        finally:
            await engine.dispose()

    job_id = asyncio.run(_seed())
    profile = _make_profile(duration_sec=4.0, fps=30)
    shot = ShotSegment(
        shot_id="shot_0001",
        start_frame=0,
        end_frame=120,
        start_time=0.0,
        end_time=4.0,
    )
    proxy_uri = f"gs://fsa-smart-crop/artifacts/{job_id}/analysis_proxy.mp4"
    midpoints_uri = f"gs://fsa-smart-crop/artifacts/{job_id}/midpoints.zip"
    manifest = MediaManifest(
        job_id=job_id,
        media=profile,
        shots=[shot],
        midpoints_archive_gcs_uri=midpoints_uri,
        analysis_proxy_gcs_uri=proxy_uri,
    )

    remote_dir = tmp_path / "fake_gcs"
    remote_dir.mkdir()
    manifest_file = remote_dir / "media_manifest.json"
    manifest_file.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    midpoints_file = remote_dir / "midpoints.zip"
    with zipfile.ZipFile(midpoints_file, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("shot_0001.jpg", b"\xff\xd8\xff\xd9")

    uploaded_uris: list[str] = []
    director_kwargs: dict[str, Any] = {}

    def _fail_if_video_downloaded(*_a: Any, **_kw: Any) -> Path:
        raise AssertionError("_stage_input_video must NOT be called when GCS + midpoints.zip exist")

    def _fake_download_json(
        spec: str | Path,
        scratch_dir: Path,
        filename: str,
        *_a: Any,
        **_kw: Any,
    ) -> Path:
        assert str(spec).endswith("media_manifest.json")
        dest = scratch_dir / filename
        dest.write_text(manifest_file.read_text(encoding="utf-8"), encoding="utf-8")
        return dest

    def _fake_download_bin(
        spec: str | Path,
        scratch_dir: Path,
        filename: str,
        *_a: Any,
        **_kw: Any,
    ) -> Path | None:
        assert str(spec) == midpoints_uri
        dest = scratch_dir / filename
        dest.write_bytes(midpoints_file.read_bytes())
        return dest

    def _fake_upload(local_path: Path, gcs_uri: str, *_a: Any, **_kw: Any) -> None:
        assert local_path.is_file()
        uploaded_uris.append(gcs_uri)

    def _fake_director(
        input_path: Path | None,
        manifest_arg: MediaManifest,
        settings_arg: Settings,
        **kwargs: Any,
    ) -> tuple[TrackRegistry, FramingPlan, CostMetrics]:
        del settings_arg
        director_kwargs["input_path"] = input_path
        director_kwargs.update(kwargs)

        ckpt_dir: Path | None = kwargs.get("checkpoint_dir")
        on_ckpt = kwargs.get("on_checkpoint_written")
        if ckpt_dir is not None and on_ckpt is not None:
            ckpt_file = ckpt_dir / "ch_0000.json"
            ckpt_file.write_text('{"chapter_index": 0}', encoding="utf-8")
            on_ckpt(0, ckpt_file)

        on_done = kwargs.get("on_chapter_done")
        if on_done is not None:
            event = types.SimpleNamespace(
                chapter_index=0,
                completed_chapters=1,
                total_chapters=2,
                completed_shots=1,
                total_shots=2,
                resumed=False,
                model_name="gemini-helium",
            )
            on_done(event)

        registry = TrackRegistry(
            job_id=manifest_arg.job_id,
            media=manifest_arg.media,
            shots=manifest_arg.shots,
            tracks=[],
        )
        plan = FramingPlan(
            job_id=manifest_arg.job_id,
            source_model="gemini-helium",
            segments=[
                ShotDecision(
                    segment_id="seg_1",
                    shot_id="shot_0001",
                    start_frame=0,
                    end_frame=120,
                    start_time=0.0,
                    end_time=4.0,
                    framing_mode=FramingMode.STATIC_CENTER,
                )
            ],
        )
        metrics = CostMetrics(
            prompt_tokens=4200,
            cached_tokens=1200,
            output_tokens=310,
            compute_vcpu_sec=12.5,
            estimated_usd=0.014,
            model="gemini-helium",
        )
        return registry, plan, metrics

    import worker.stages.stage2_video_director as s2_mod

    monkeypatch.setattr(cli, "_stage_input_video", _fail_if_video_downloaded)
    monkeypatch.setattr(cli, "_download_json_if_gcs", _fake_download_json)
    monkeypatch.setattr(cli, "_download_binary_if_gcs", _fake_download_bin)
    monkeypatch.setattr(cli, "_sync_chapter_checkpoints_from_gcs", lambda *_a, **_kw: 0)
    monkeypatch.setattr(cli, "_upload_file_to_gcs", _fake_upload)
    monkeypatch.setattr(
        s2_mod,
        "run_gemini_video_director_with_metrics",
        _fake_director,
        raising=False,
    )
    if not hasattr(s2_mod, "ChapterProgressEvent"):
        monkeypatch.setattr(s2_mod, "ChapterProgressEvent", object, raising=False)

    rc = cli.main(
        [
            "stage2",
            "--job-id",
            job_id,
            "--tenant-id",
            "tenant-cli",
            "--input",
            "gs://fsa-smart-crop/raw/tenant-cli/keynote.mkv",
            "--source-gcs-uri",
            "gs://fsa-smart-crop/raw/tenant-cli/keynote.mkv",
            "--from-gcs",
            "--upload-gcs",
            "--sync-db",
        ],
        settings=cfg,
    )
    assert rc == 0
    assert director_kwargs["input_path"] is None
    assert director_kwargs["source_gcs_uri"] == proxy_uri
    assert director_kwargs["midpoints_zip_path"] is not None
    assert f"gs://fsa-smart-crop/artifacts/{job_id}/chapters/ch_0000.json" in uploaded_uris
    assert f"gs://fsa-smart-crop/artifacts/{job_id}/track_registry.json" in uploaded_uris
    assert f"gs://fsa-smart-crop/artifacts/{job_id}/edl_v1.json" in uploaded_uris

    async def _verify_db() -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
        engine = create_engine_for_url(db_url)
        try:
            factory = create_session_factory(engine)
            async with factory() as session:
                repo = JobRepository(session)
                job = await repo.require_job(job_id, "tenant-cli")
                events = await repo.list_events_since(job_id, after_seq=0, limit=50)
                return (
                    job.status,
                    dict(job.cost_metrics_json or {}),
                    [dict(e.payload or {}) for e in events],
                )
        finally:
            await engine.dispose()

    status_val, persisted_cost, event_payloads = asyncio.run(_verify_db())
    assert status_val == JobStatus.AWAITING_AUDIT.value
    assert persisted_cost["prompt_tokens"] == 4200
    assert persisted_cost["cached_tokens"] == 1200
    assert persisted_cost["output_tokens"] == 310
    assert persisted_cost["model"] == "gemini-helium"
    assert any(
        p.get("completed_chapters") == 1 and p.get("total_chapters") == 2 for p in event_payloads
    )
