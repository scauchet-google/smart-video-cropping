"""Unit tests for Wave 2 long-video slicing, midpoints archive, pre-pass, checkpoints, and cost."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest
from google.genai import types

from app.core.config import Settings
from app.models.contracts import (
    ChapterCheckpoint,
    ContentPreset,
    FramingMode,
    GlobalContextBrief,
    MediaManifest,
    MediaProfile,
    ShotSegment,
    SmoothingPreset,
)
from worker.stages.stage2_video_director import (
    ChapterProgressEvent,
    VideoBox1000,
    VideoDirectorChapterOutput,
    VideoKeyframeOutput,
    VideoShotDirectorOutput,
    _resolve_content_layers,
    run_gemini_video_director_with_metrics,
)
from worker.stages.stage3_camera import solve_framing_plan


def _make_profile(duration_sec: float, *, has_audio: bool = True, fps: int = 24) -> MediaProfile:
    return MediaProfile(
        source_codec="h264",
        coded_width=1920,
        coded_height=1080,
        display_width=1920,
        display_height=1080,
        source_fps_avg=f"{fps}/1",
        target_fps_num=fps,
        target_fps_den=1,
        duration_sec=duration_sec,
        total_frames=int(round(duration_sec * fps)),
        pix_fmt="yuv420p",
        has_audio=has_audio,
        audio_codec="aac" if has_audio else None,
    )


def _create_midpoints_zip(zip_path: Path, shot_ids: list[str]) -> Path:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for idx, sid in enumerate(shot_ids):
            img = np.full((180, 320, 3), (40 + 30 * idx) % 255, dtype=np.uint8)
            ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            assert ok
            zf.writestr(f"{sid}.jpg", buf.tobytes())
    return zip_path


@pytest.mark.unit
def test_resolve_content_layers_matrix(test_settings: Settings) -> None:
    """Verify content_layers policy across presets, audio flag, and kill-switch."""
    assert _resolve_content_layers(ContentPreset.SCREEN_DEMO, True, test_settings) == [
        types.VideoMetadataContentLayer.FRAMES
    ]
    assert _resolve_content_layers(ContentPreset.SPORTS_ACTION, True, test_settings) == [
        types.VideoMetadataContentLayer.FRAMES
    ]
    assert _resolve_content_layers(ContentPreset.AUTO_DIRECTOR, False, test_settings) == [
        types.VideoMetadataContentLayer.FRAMES
    ]
    assert _resolve_content_layers(ContentPreset.AUTO_DIRECTOR, True, test_settings) is None
    assert _resolve_content_layers(ContentPreset.SPEAKER_INTERVIEW, True, test_settings) is None

    disabled = test_settings.model_copy(update={"enable_content_layers": False})
    assert _resolve_content_layers(ContentPreset.SCREEN_DEMO, False, disabled) is None


@pytest.mark.unit
def test_zero_download_midpoints_zip_anchor_grid_with_input_none(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """When input_path=None and midpoints.zip exists, anchor grid is attached with zero decode."""
    shots = [
        ShotSegment(shot_id="shot_0001", start_frame=0, end_frame=72, start_time=0.0, end_time=3.0),
        ShotSegment(
            shot_id="shot_0002", start_frame=72, end_frame=144, start_time=3.0, end_time=6.0
        ),
    ]
    manifest = MediaManifest(job_id="job-zip", media=_make_profile(6.0), shots=shots)
    midpoints_zip = _create_midpoints_zip(tmp_path / "midpoints.zip", ["shot_0001", "shot_0002"])

    chapter_out = VideoDirectorChapterOutput(
        chapter_index=0,
        shots=[
            VideoShotDirectorOutput(
                shot_id="shot_0001",
                framing_mode=FramingMode.STATIC_CENTER,
                smoothing_preset=SmoothingPreset.LOCKED,
                subject_label="scenery",
                secondary_label="",
                keyframes=[],
                text_safe_zones=[],
                confidence=0.9,
                needs_review=False,
                rationale="Wide landscape shot.",
            ),
            VideoShotDirectorOutput(
                shot_id="shot_0002",
                framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
                smoothing_preset=SmoothingPreset.LOCKED,
                subject_label="slide",
                secondary_label="",
                keyframes=[],
                text_safe_zones=[],
                confidence=0.95,
                needs_review=False,
                rationale="Full-width slide deck.",
            ),
        ],
    )

    recorded: list[dict[str, Any]] = []

    class _FakeModels:
        def generate_content(self, **kwargs: Any) -> Any:
            recorded.append(kwargs)
            return SimpleNamespace(
                parsed=None,
                text=chapter_out.model_dump_json(),
                usage_metadata=SimpleNamespace(
                    prompt_token_count=2000,
                    cached_content_token_count=500,
                    candidates_token_count=300,
                    thoughts_token_count=100,
                ),
            )

    registry, plan, metrics = run_gemini_video_director_with_metrics(
        None,
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/raw/t/j/source.mp4",
        midpoints_zip_path=midpoints_zip,
        genai_client=SimpleNamespace(models=_FakeModels()),
    )

    assert len(recorded) == 1
    contents = recorded[0]["contents"]
    # contents = [video_part, anchor_grid_jpeg_part, prompt_json]
    assert len(contents) == 3
    assert contents[0].media_processing == types.MediaProcessing.STATIC
    assert contents[1].inline_data.mime_type == "image/jpeg"
    assert len(contents[1].inline_data.data) > 500
    prompt_payload = json.loads(contents[2])
    assert prompt_payload["anchor_grid_attached"] is True
    assert len(registry.shots) == 2
    assert len(plan.segments) == 2
    # Cost math: uncached=1500 @ $1.50/M + cached=500 @ $0.15/M + output=400 @ $7.50/M
    expected_usd = round((1500 * 1.50 + 500 * 0.15 + 400 * 7.50) / 1_000_000.0, 6)
    assert metrics.prompt_tokens == 2000
    assert metrics.cached_tokens == 500
    assert metrics.output_tokens == 400
    assert metrics.estimated_usd == pytest.approx(expected_usd)
    assert metrics.model == "gemini-helium"


@pytest.mark.unit
def test_transcript_prepass_on_long_video_and_non_fatal_failure(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """Videos >=300s with audio run one TRANSCRIPT pre-pass injected into static system prefix."""
    shots = [
        ShotSegment(
            shot_id="shot_0001", start_frame=0, end_frame=1200, start_time=0.0, end_time=50.0
        ),
        ShotSegment(
            shot_id="shot_0002", start_frame=7200, end_frame=8400, start_time=300.0, end_time=350.0
        ),
    ]
    manifest = MediaManifest(
        job_id="job-long", media=_make_profile(360.0, has_audio=True), shots=shots
    )
    brief = GlobalContextBrief(
        speakers=["Host", "Guest"],
        topic_summary="Deep dive on distributed systems architecture.",
        visual_cues=["Architecture diagram slide at 04:00"],
        primary_speaker_hint="Host",
    )

    calls: list[dict[str, Any]] = []

    class _FakeModels:
        def generate_content(self, **kwargs: Any) -> Any:
            calls.append(kwargs)
            part0 = kwargs["contents"][0]
            vm = part0.video_metadata
            if vm.content_layers == [types.VideoMetadataContentLayer.TRANSCRIPT]:
                return SimpleNamespace(
                    parsed=None,
                    text=brief.model_dump_json(),
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=1000,
                        cached_content_token_count=0,
                        candidates_token_count=150,
                        thoughts_token_count=50,
                    ),
                )
            prompt_data = json.loads(kwargs["contents"][-1])
            ch_idx = prompt_data["chapter_index"]
            sid = prompt_data["shots"][0]["shot_id"]
            out = VideoDirectorChapterOutput(
                chapter_index=ch_idx,
                shots=[
                    VideoShotDirectorOutput(
                        shot_id=sid,
                        framing_mode=FramingMode.STATIC_CENTER,
                        smoothing_preset=SmoothingPreset.LOCKED,
                        subject_label="scenery",
                        secondary_label="",
                        keyframes=[],
                        text_safe_zones=[],
                        confidence=0.9,
                        needs_review=False,
                        rationale="Wide establishing view.",
                    )
                ],
            )
            return SimpleNamespace(
                parsed=None,
                text=out.model_dump_json(),
                usage_metadata=SimpleNamespace(
                    prompt_token_count=4000,
                    cached_content_token_count=2000,
                    candidates_token_count=250,
                    thoughts_token_count=50,
                ),
            )

    _, plan, metrics = run_gemini_video_director_with_metrics(
        None,
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/raw/t/j/long.mp4",
        genai_client=SimpleNamespace(models=_FakeModels()),
    )

    # 1 transcript pre-pass + 2 chapters = 3 calls
    assert len(calls) == 3
    prepass_call = calls[0]
    assert prepass_call["contents"][0].video_metadata.content_layers == [
        types.VideoMetadataContentLayer.TRANSCRIPT
    ]
    assert prepass_call["contents"][0].media_processing == types.MediaProcessing.STATIC
    # Chapter system_instruction includes the formatted GlobalContextBrief
    for ch_call in calls[1:]:
        sys_inst = str(ch_call["config"].system_instruction)
        assert "Deep dive on distributed systems architecture." in sys_inst
        assert "Primary Speaker Hint: Host" in sys_inst
    assert len(plan.segments) == 2
    # Pre-pass (1000 prompt, 200 out) + 2 chapters (8000 prompt, 4000 cached, 600 out)
    assert metrics.prompt_tokens == 9000
    assert metrics.cached_tokens == 4000
    assert metrics.output_tokens == 800

    # Non-fatal pre-pass failure: chapters still succeed cleanly
    class _FailingPrepassModels(_FakeModels):
        def generate_content(self, **kwargs: Any) -> Any:
            vm = kwargs["contents"][0].video_metadata
            if vm.content_layers == [types.VideoMetadataContentLayer.TRANSCRIPT]:
                raise RuntimeError("Transcript layer unavailable")
            return super().generate_content(**kwargs)

    _, plan2, _ = run_gemini_video_director_with_metrics(
        None,
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/raw/t/j/long.mp4",
        genai_client=SimpleNamespace(models=_FailingPrepassModels()),
    )
    assert len(plan2.segments) == 2
    assert all(not seg.needs_review for seg in plan2.segments)


@pytest.mark.unit
def test_defensive_legacy_long_shot_virtual_subwindow_merge(
    test_settings: Settings,
) -> None:
    """A single legacy 150s uncut shot splits into 3 <=60s chapters and merges back cleanly."""
    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=3600, start_time=0.0, end_time=150.0
    )
    manifest = MediaManifest(
        job_id="job-legacy-long", media=_make_profile(150.0, has_audio=True), shots=[shot]
    )

    chapter_calls: list[dict[str, Any]] = []

    class _FakeModels:
        def generate_content(self, **kwargs: Any) -> Any:
            chapter_calls.append(kwargs)
            prompt_data = json.loads(kwargs["contents"][-1])
            ch_idx = prompt_data["chapter_index"]
            s_info = prompt_data["shots"][0]
            sid = s_info["shot_id"]
            # Emit a sampled-frame keyframe near the midpoint of each 50s virtual window
            sampled_indices = s_info["sampled_frame_indices"]
            mid_k = int(sampled_indices[len(sampled_indices) // 2])
            x_min = 150 + ch_idx * 200
            out = VideoDirectorChapterOutput(
                chapter_index=ch_idx,
                shots=[
                    VideoShotDirectorOutput(
                        shot_id=sid,
                        framing_mode=FramingMode.TRACK_SUBJECT,
                        smoothing_preset=SmoothingPreset.CINEMATIC,
                        subject_label="speaker",
                        secondary_label="",
                        keyframes=[
                            VideoKeyframeOutput(
                                frame_index=mid_k,
                                primary_box=VideoBox1000(
                                    y_min=120, x_min=x_min, y_max=680, x_max=x_min + 220
                                ),
                                eye_x=x_min + 110,
                                eye_y=260,
                            )
                        ],
                        text_safe_zones=[],
                        confidence=0.92,
                        needs_review=False,
                        rationale=f"Tracking speaker in virtual window {ch_idx}.",
                    )
                ],
            )
            return SimpleNamespace(parsed=None, text=out.model_dump_json(), usage_metadata=None)

    registry, plan, _ = run_gemini_video_director_with_metrics(
        None,
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/raw/t/j/podcast.mp4",
        genai_client=SimpleNamespace(models=_FakeModels()),
    )

    # 150s -> 3 bounded 50s chapters
    assert len(chapter_calls) == 3
    offsets = sorted(
        (
            c["contents"][0].video_metadata.start_offset,
            c["contents"][0].video_metadata.end_offset,
        )
        for c in chapter_calls
    )
    assert offsets == [("0s", "50s"), ("100s", "150s"), ("50s", "100s")]

    # Merged back onto the single original shot_0001 with 3 chronologically ordered keyframes
    assert len(plan.segments) == 1
    assert plan.segments[0].shot_id == "shot_0001"
    assert plan.segments[0].framing_mode == FramingMode.TRACK_SUBJECT
    assert len(registry.tracks) == 1
    assert registry.tracks[0].shot_id == "shot_0001"
    kf_times = [fr.time_sec for fr in registry.tracks[0].frames]
    assert kf_times == sorted(kf_times)
    assert kf_times[0] == pytest.approx(25.5, abs=0.05)
    assert kf_times[1] == pytest.approx(75.5, abs=0.05)
    assert kf_times[2] == pytest.approx(125.5, abs=0.05)

    # Plugs cleanly into Stage 3 solve_framing_plan
    solved = solve_framing_plan(manifest, registry, plan)
    assert len(solved.segments[0].preview_path) == 3600


@pytest.mark.unit
def test_per_chapter_checkpoint_resume_and_progress_callbacks(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """Resumes completed chapters from checkpoint_dir without re-calling Vertex AI."""
    shots = [
        ShotSegment(
            shot_id="shot_0001", start_frame=0, end_frame=1200, start_time=0.0, end_time=50.0
        ),
        ShotSegment(
            shot_id="shot_0002", start_frame=1200, end_frame=2400, start_time=50.0, end_time=100.0
        ),
    ]
    manifest = MediaManifest(
        job_id="job-ckpt", media=_make_profile(100.0, has_audio=True), shots=shots
    )
    ckpt_dir = tmp_path / "chapters"
    ckpt_dir.mkdir()

    # Pre-seed chapter 0 checkpoint on disk
    ch0_out = VideoDirectorChapterOutput(
        chapter_index=0,
        shots=[
            VideoShotDirectorOutput(
                shot_id="shot_0001",
                framing_mode=FramingMode.STATIC_CENTER,
                smoothing_preset=SmoothingPreset.LOCKED,
                subject_label="scenery",
                secondary_label="",
                keyframes=[],
                text_safe_zones=[],
                confidence=0.91,
                needs_review=False,
                rationale="Cached chapter 0 establishing shot.",
            )
        ],
    )
    ch0_ckpt = ChapterCheckpoint(
        chapter_index=0,
        shot_ids=["shot_0001"],
        video_start_offset=0,
        sample_fps=1.0,
        model_name="gemini-helium",
        prompt_tokens=3000,
        cached_tokens=1000,
        output_tokens=400,
        chapter_output=ch0_out.model_dump(mode="json"),
    )
    (ckpt_dir / "ch_0000.json").write_text(ch0_ckpt.model_dump_json(), encoding="utf-8")

    # Mock Vertex AI: should ONLY be called for chapter 1
    called_chapters: list[int] = []

    class _FakeModels:
        def generate_content(self, **kwargs: Any) -> Any:
            prompt_data = json.loads(kwargs["contents"][-1])
            ch_idx = prompt_data["chapter_index"]
            called_chapters.append(ch_idx)
            out = VideoDirectorChapterOutput(
                chapter_index=ch_idx,
                shots=[
                    VideoShotDirectorOutput(
                        shot_id="shot_0002",
                        framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
                        smoothing_preset=SmoothingPreset.LOCKED,
                        subject_label="slide",
                        secondary_label="",
                        keyframes=[],
                        text_safe_zones=[],
                        confidence=0.96,
                        needs_review=False,
                        rationale="Fresh chapter 1 presentation slide.",
                    )
                ],
            )
            return SimpleNamespace(
                parsed=None,
                text=out.model_dump_json(),
                usage_metadata=SimpleNamespace(
                    prompt_token_count=2500,
                    cached_content_token_count=1500,
                    candidates_token_count=200,
                    thoughts_token_count=100,
                ),
            )

    progress_events: list[ChapterProgressEvent] = []
    written_ckpts: list[tuple[int, Path]] = []

    _, plan, metrics = run_gemini_video_director_with_metrics(
        None,
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/raw/t/j/video.mp4",
        checkpoint_dir=ckpt_dir,
        on_chapter_done=progress_events.append,
        on_checkpoint_written=lambda idx, path: written_ckpts.append((idx, path)),
        genai_client=SimpleNamespace(models=_FakeModels()),
    )

    assert called_chapters == [1]  # Chapter 0 skipped via checkpoint!
    assert len(written_ckpts) == 1 and written_ckpts[0][0] == 1
    assert (ckpt_dir / "ch_0001.json").is_file()

    assert len(progress_events) == 2
    assert progress_events[0].chapter_index == 0 and progress_events[0].resumed is True
    assert progress_events[1].chapter_index == 1 and progress_events[1].resumed is False
    assert progress_events[-1].completed_chapters == 2
    assert progress_events[-1].total_chapters == 2
    assert progress_events[-1].completed_shots == 2
    assert progress_events[-1].total_shots == 2

    assert plan.segments[0].framing_mode == FramingMode.STATIC_CENTER
    assert plan.segments[1].framing_mode == FramingMode.FIT_WIDTH_BLUR_PAD
    # CostMetrics sums both resumed chapter 0 and fresh chapter 1
    assert metrics.prompt_tokens == 5500
    assert metrics.cached_tokens == 2500
    assert metrics.output_tokens == 700
    expected_usd = round((3000 * 1.50 + 2500 * 0.15 + 700 * 7.50) / 1_000_000.0, 6)
    assert metrics.estimated_usd == pytest.approx(expected_usd)
