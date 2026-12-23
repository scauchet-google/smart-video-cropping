"""Unit tests for Option B native Gemini Video Understanding Director."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types

from app.core.config import Settings
from app.models.contracts import (
    ContentPreset,
    FramingMode,
    MediaManifest,
    MediaProfile,
    ShotSegment,
    SmoothingPreset,
    TargetAspect,
    TrackKind,
)
from worker.stages.stage2_video_director import (
    VideoBox1000,
    VideoDirectorChapterOutput,
    VideoKeyframeOutput,
    VideoShotDirectorOutput,
    run_gemini_video_director,
)
from worker.stages.stage3_camera import solve_framing_plan


class _RecordingModels:
    def __init__(
        self,
        response_obj: Any = None,
        error: Exception | None = None,
        responses: list[Any] | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._response_obj = response_obj
        self._responses = list(responses) if responses is not None else None
        self._error = error

    def generate_content(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        if self._responses is not None:
            return self._responses.pop(0)
        return self._response_obj


def _make_manifest(duration_sec: float = 12.0) -> MediaManifest:
    fps = 24
    total = int(duration_sec * fps)
    profile = MediaProfile(
        source_codec="h264",
        coded_width=1280,
        coded_height=720,
        display_width=1280,
        display_height=720,
        source_fps_avg="24/1",
        target_fps_num=fps,
        target_fps_den=1,
        duration_sec=duration_sec,
        total_frames=total,
        pix_fmt="yuv420p",
        has_audio=True,
        audio_codec="aac",
    )
    shots = [
        ShotSegment(shot_id="shot_0001", start_frame=0, end_frame=72, start_time=0.0, end_time=3.0),
        ShotSegment(
            shot_id="shot_0002", start_frame=72, end_frame=144, start_time=3.0, end_time=6.0
        ),
        ShotSegment(
            shot_id="shot_0003", start_frame=144, end_frame=216, start_time=6.0, end_time=9.0
        ),
        ShotSegment(
            shot_id="shot_0004", start_frame=216, end_frame=288, start_time=9.0, end_time=12.0
        ),
    ]
    return MediaManifest(job_id="job-opt-b", media=profile, shots=shots)


@pytest.mark.unit
def test_video_director_schema_requires_all_critical_fields() -> None:
    """P0 #1 guard: JSON schema MUST require keyframes, rationale, smoothing_preset, etc."""
    schema = VideoDirectorChapterOutput.model_json_schema()
    shot_def = schema["$defs"]["VideoShotDirectorOutput"]
    required = set(shot_def["required"])
    for field_name in (
        "shot_id",
        "framing_mode",
        "smoothing_preset",
        "subject_label",
        "secondary_label",
        "keyframes",
        "text_safe_zones",
        "confidence",
        "needs_review",
        "rationale",
    ):
        assert field_name in required, f"Missing required schema field: {field_name}"

    kf_def = schema["$defs"]["VideoKeyframeOutput"]
    assert "frame_index" in kf_def["required"]
    assert "time_sec" not in kf_def["properties"]


@pytest.mark.unit
def test_video_director_gcs_payload_coords_and_stage3_compatibility(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """Verify integer offsets, MediaProcessing.STATIC, [0..1000] conversion, and Stage 3 solve."""
    manifest = _make_manifest(12.0)
    chapter_out = VideoDirectorChapterOutput(
        chapter_index=0,
        shots=[
            VideoShotDirectorOutput(
                shot_id="shot_0001",
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                subject_label="presenter",
                secondary_label="",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=0,
                        primary_box=VideoBox1000(y_min=100, x_min=200, y_max=700, x_max=450),
                        eye_x=325,
                        eye_y=240,
                        gaze_dir_x=0.4,
                    ),
                    VideoKeyframeOutput(
                        frame_index=2,
                        primary_box=VideoBox1000(y_min=110, x_min=240, y_max=710, x_max=490),
                        eye_x=365,
                        eye_y=250,
                        gaze_dir_x=0.3,
                    ),
                ],
                text_safe_zones=[VideoBox1000(y_min=800, x_min=100, y_max=920, x_max=500)],
                confidence=0.94,
                needs_review=False,
                rationale="Single presenter speaking on left.",
            ),
            VideoShotDirectorOutput(
                shot_id="shot_0002",
                framing_mode=FramingMode.SPLIT_SCREEN_2UP,
                smoothing_preset=SmoothingPreset.LOCKED,
                subject_label="left speaker",
                secondary_label="right speaker",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=3,
                        primary_box=VideoBox1000(y_min=150, x_min=100, y_max=650, x_max=360),
                        secondary_box=VideoBox1000(y_min=150, x_min=640, y_max=650, x_max=900),
                    ),
                    VideoKeyframeOutput(
                        frame_index=5,
                        primary_box=VideoBox1000(y_min=150, x_min=110, y_max=650, x_max=370),
                        secondary_box=VideoBox1000(y_min=150, x_min=630, y_max=650, x_max=890),
                    ),
                ],
                text_safe_zones=[],
                confidence=0.92,
                needs_review=False,
                rationale="Couch two-shot; split screen preserves both faces.",
            ),
            VideoShotDirectorOutput(
                shot_id="shot_0003",
                framing_mode=FramingMode.SPEAKER_CUT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                subject_label="host",
                secondary_label="guest",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=6,
                        primary_box=VideoBox1000(y_min=140, x_min=120, y_max=620, x_max=350),
                        secondary_box=VideoBox1000(y_min=140, x_min=650, y_max=620, x_max=880),
                        active_speaker_slot="primary",
                    ),
                    VideoKeyframeOutput(
                        frame_index=7,
                        primary_box=VideoBox1000(y_min=140, x_min=120, y_max=620, x_max=350),
                        secondary_box=VideoBox1000(y_min=140, x_min=650, y_max=620, x_max=880),
                        active_speaker_slot="secondary",
                    ),
                ],
                text_safe_zones=[],
                confidence=0.90,
                needs_review=False,
                rationale="Host asks question then guest answers.",
            ),
            VideoShotDirectorOutput(
                shot_id="shot_0004",
                framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
                smoothing_preset=SmoothingPreset.LOCKED,
                subject_label="wide_graphic",
                secondary_label="",
                keyframes=[],
                text_safe_zones=[],
                confidence=0.97,
                needs_review=False,
                rationale="Brand end-card with full-width URL.",
            ),
        ],
    )
    fake_resp = SimpleNamespace(
        parsed=None,
        text=chapter_out.model_dump_json(),
        usage_metadata=SimpleNamespace(
            prompt_token_count=3200,
            candidates_token_count=650,
            thoughts_token_count=200,
            cached_content_token_count=0,
        ),
    )
    models_mock = _RecordingModels(response_obj=fake_resp)
    fake_client = SimpleNamespace(models=models_mock)

    registry, plan = run_gemini_video_director(
        tmp_path / "unused_local.mp4",
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/sample/ForBiggerFun.mp4",
        preset=ContentPreset.AUTO_DIRECTOR,
        smoothing=SmoothingPreset.CINEMATIC,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        genai_client=fake_client,
    )

    assert len(models_mock.calls) == 1
    call = models_mock.calls[0]
    assert call["model"] == "gemini-helium"
    cfg = call["config"]
    assert cfg.response_schema is None
    assert isinstance(cfg.response_json_schema, dict)
    assert cfg.max_output_tokens == 16384
    assert cfg.http_options is not None and cfg.http_options.timeout == 120_000
    assert cfg.temperature is None and cfg.top_p is None and cfg.top_k is None
    assert cfg.thinking_config is not None
    assert cfg.thinking_config.thinking_budget is None
    assert cfg.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM

    video_part = call["contents"][0]
    assert video_part.file_data.file_uri == "gs://fsa-smart-crop/sample/ForBiggerFun.mp4"
    assert video_part.video_metadata.fps == 1.0
    assert video_part.video_metadata.start_offset == "0s"
    assert video_part.video_metadata.end_offset == "12s"
    assert video_part.video_metadata.content_layers is None
    assert video_part.media_processing == types.MediaProcessing.STATIC
    assert (
        video_part.media_resolution.level == types.PartMediaResolutionLevel.MEDIA_RESOLUTION_MEDIUM
    )

    prompt_payload = json.loads(call["contents"][-1])
    assert prompt_payload["video_start_offset_sec"] == 0
    assert prompt_payload["sample_fps"] == 1.0
    assert prompt_payload["sampled_frame_count"] == 12
    assert prompt_payload["shots"][0]["sampled_frame_indices"] == [0, 1, 2]
    assert prompt_payload["shots"][1]["clip_start_sec"] == 3.0

    by_shot = {seg.shot_id: seg for seg in plan.segments}
    assert by_shot["shot_0001"].framing_mode == FramingMode.TRACK_SUBJECT
    t1 = next(t for t in registry.tracks if t.track_id == by_shot["shot_0001"].primary_track_id)
    assert t1.kind == TrackKind.FACE
    assert t1.frames[0].bbox.x_min == pytest.approx(0.20)
    assert t1.frames[0].bbox.y_min == pytest.approx(0.10)
    assert t1.frames[0].bbox.x_max == pytest.approx(0.45)
    assert t1.frames[0].bbox.y_max == pytest.approx(0.70)
    assert t1.frames[0].eye_anchor is not None
    assert t1.frames[0].eye_anchor.x == pytest.approx(0.325)
    assert t1.frames[0].eye_anchor.y == pytest.approx(0.240)
    assert len(by_shot["shot_0001"].protected_text_boxes) == 1
    assert by_shot["shot_0001"].protected_text_boxes[0].y_min == pytest.approx(0.80)

    assert by_shot["shot_0002"].framing_mode == FramingMode.SPLIT_SCREEN_2UP
    assert by_shot["shot_0002"].primary_track_id != by_shot["shot_0002"].secondary_track_id
    assert by_shot["shot_0003"].framing_mode == FramingMode.SPEAKER_CUT
    assert by_shot["shot_0004"].framing_mode == FramingMode.FIT_WIDTH_BLUR_PAD
    assert by_shot["shot_0004"].primary_track_id is None

    solved = solve_framing_plan(manifest, registry, plan)
    assert len(solved.segments) == 4
    assert all(len(seg.preview_path) == 72 for seg in solved.segments)
    split_pt = solved.segments[1].preview_path[0]
    assert split_pt.top_roi is not None and split_pt.bottom_roi is not None
    assert split_pt.top_roi.center_x < 0.45 and split_pt.bottom_roi.center_x > 0.55


@pytest.mark.unit
def test_video_director_adaptive_fps_clip_relative_mapping_and_retry(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """P0 #2 guard: rapid <1.2s cuts bump fps to 3.0, use integer offsets, and retry empty kfs."""
    profile = MediaProfile(
        source_codec="h264",
        coded_width=1280,
        coded_height=720,
        display_width=1280,
        display_height=720,
        source_fps_avg="24/1",
        target_fps_num=24,
        target_fps_den=1,
        duration_sec=40.0,
        total_frames=960,
        pix_fmt="yuv420p",
        has_audio=True,
        audio_codec="aac",
    )
    shots = [
        ShotSegment(
            shot_id="shot_0030", start_frame=684, end_frame=702, start_time=28.49, end_time=29.24
        ),
        ShotSegment(
            shot_id="shot_0031", start_frame=702, end_frame=720, start_time=29.24, end_time=29.99
        ),
    ]
    manifest = MediaManifest(job_id="job-rapid", media=profile, shots=shots)

    first_bad = VideoDirectorChapterOutput(
        chapter_index=0,
        shots=[
            VideoShotDirectorOutput(
                shot_id="shot_0030",
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.RESPONSIVE,
                subject_label="jumper",
                secondary_label="",
                keyframes=[],
                text_safe_zones=[],
                confidence=0.9,
                needs_review=False,
                rationale="Girl jumping on bed.",
            ),
            VideoShotDirectorOutput(
                shot_id="shot_0031",
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                subject_label="drummer",
                secondary_label="",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=4,
                        primary_box=VideoBox1000(y_min=150, x_min=350, y_max=850, x_max=650),
                    )
                ],
                text_safe_zones=[],
                confidence=0.92,
                needs_review=False,
                rationale="Drummer playing solo on TV.",
            ),
        ],
    )
    second_good = VideoDirectorChapterOutput(
        chapter_index=0,
        shots=[
            VideoShotDirectorOutput(
                shot_id="shot_0030",
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.RESPONSIVE,
                subject_label="jumper",
                secondary_label="",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=2,
                        primary_box=VideoBox1000(y_min=200, x_min=400, y_max=800, x_max=620),
                    )
                ],
                text_safe_zones=[],
                confidence=0.91,
                needs_review=False,
                rationale="Girl jumping on bed.",
            ),
            first_bad.shots[1],
        ],
    )
    models_mock = _RecordingModels(
        responses=[
            SimpleNamespace(parsed=None, text=first_bad.model_dump_json(), usage_metadata=None),
            SimpleNamespace(parsed=None, text=second_good.model_dump_json(), usage_metadata=None),
        ]
    )
    reg, plan = run_gemini_video_director(
        tmp_path / "missing.mp4",
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/sample/ForBiggerFun.mp4",
        genai_client=SimpleNamespace(models=models_mock),
    )

    assert len(models_mock.calls) == 2
    vpart = models_mock.calls[0]["contents"][0]
    assert vpart.video_metadata.fps == 3.0
    assert vpart.video_metadata.start_offset == "28s"
    assert vpart.video_metadata.end_offset == "30s"
    assert len(reg.tracks) == 2
    assert reg.tracks[0].frames[0].time_sec == pytest.approx(28.0 + 2.5 / 3.0, abs=0.01)
    assert reg.tracks[1].frames[0].time_sec == pytest.approx(29.5, abs=0.01)
    assert all(seg.framing_mode == FramingMode.TRACK_SUBJECT for seg in plan.segments)
    assert all(not seg.needs_review for seg in plan.segments)


@pytest.mark.unit
def test_video_director_inline_bytes_sports_fps_and_fallback(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """Verify inline <20MiB local path, SPORTS_ACTION fps=2.0 + HIGH res + FRAMES layer."""
    manifest = _make_manifest(6.0)
    manifest = manifest.model_copy(update={"shots": manifest.shots[:2]})
    local_mp4 = tmp_path / "tiny.mp4"
    local_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 512)

    failing_models = _RecordingModels(error=RuntimeError("503 Service Unavailable"))
    failing_client = SimpleNamespace(models=failing_models)
    reg, plan = run_gemini_video_director(
        local_mp4,
        manifest,
        test_settings,
        source_gcs_uri=None,
        preset=ContentPreset.SPORTS_ACTION,
        genai_client=failing_client,
    )
    assert len(failing_models.calls) >= 1
    part = failing_models.calls[0]["contents"][0]
    assert part.inline_data is not None and part.inline_data.mime_type == "video/mp4"
    assert part.video_metadata.fps == 2.0
    assert part.video_metadata.content_layers == [types.VideoMetadataContentLayer.FRAMES]
    assert part.media_processing == types.MediaProcessing.STATIC
    assert part.media_resolution.level == types.PartMediaResolutionLevel.MEDIA_RESOLUTION_HIGH
    assert len(plan.segments) == 2
    assert all(seg.needs_review for seg in plan.segments)
    assert all(seg.framing_mode == FramingMode.STATIC_CENTER for seg in plan.segments)
    assert len(reg.tracks) == 0

    idle_models = _RecordingModels()
    _, det_plan = run_gemini_video_director(
        local_mp4,
        manifest,
        test_settings,
        preset=ContentPreset.SCREEN_DEMO,
        skip_ai=True,
        genai_client=SimpleNamespace(models=idle_models),
    )
    assert len(idle_models.calls) == 0
    assert det_plan.source_model == "deterministic"
    assert all(seg.framing_mode == FramingMode.FIT_WIDTH_BLUR_PAD for seg in det_plan.segments)


@pytest.mark.unit
def test_video_director_forbids_deprecated_params_and_manual_crop(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """AST guard + runtime guard rejecting forbidden kwargs, legacy models, and MANUAL_CROP."""
    src_file = (
        Path(__file__).resolve().parents[2] / "worker" / "stages" / "stage2_video_director.py"
    )
    tree = ast.parse(src_file.read_text(encoding="utf-8"), filename=str(src_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in (
            "thinking_budget",
            "temperature",
            "top_p",
            "top_k",
            "response_schema",
        ):
            raise AssertionError(f"Forbidden Gemini 4+ kwarg '{node.arg}'")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "gemini-2." not in node.value
            assert "gemini-3." not in node.value
            assert node.value != "MINIMAL"

    manifest = _make_manifest(6.0)
    manifest = manifest.model_copy(update={"shots": manifest.shots[:2]})
    bad_out = VideoDirectorChapterOutput(
        chapter_index=0,
        shots=[
            VideoShotDirectorOutput(
                shot_id="shot_0001",
                framing_mode=FramingMode.MANUAL_CROP,
                smoothing_preset=SmoothingPreset.LOCKED,
                subject_label="x",
                secondary_label="",
                keyframes=[],
                text_safe_zones=[],
                confidence=0.9,
                needs_review=False,
                rationale="Should be rejected.",
            ),
            VideoShotDirectorOutput(
                shot_id="shot_0002",
                framing_mode=FramingMode.SPLIT_SCREEN_2UP,
                smoothing_preset=SmoothingPreset.LOCKED,
                subject_label="left",
                secondary_label="right",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=4,
                        primary_box=VideoBox1000(y_min=100, x_min=400, y_max=600, x_max=550),
                        secondary_box=VideoBox1000(y_min=100, x_min=430, y_max=600, x_max=580),
                    )
                ],
                text_safe_zones=[],
                confidence=0.9,
                needs_review=False,
                rationale="Overlapping boxes should downgrade to TRACK_SUBJECT.",
            ),
        ],
    )
    fake_resp = SimpleNamespace(parsed=None, text=bad_out.model_dump_json(), usage_metadata=None)
    _, plan = run_gemini_video_director(
        tmp_path / "x.mp4",
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/sample/ForBiggerFun.mp4",
        genai_client=SimpleNamespace(models=_RecordingModels(response_obj=fake_resp)),
    )
    assert plan.segments[0].framing_mode == FramingMode.STATIC_CENTER
    assert plan.segments[0].needs_review is True
    assert plan.segments[1].framing_mode == FramingMode.TRACK_SUBJECT
    assert plan.segments[1].secondary_track_id is None
    assert plan.segments[1].needs_review is True


@pytest.mark.unit
def test_video_director_timeout_retries_and_falls_back_to_hydrogen(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """TimeoutError retries once on gemini-helium, then falls back cleanly to gemini-4-hydrogen."""
    manifest = _make_manifest(3.0)
    manifest = manifest.model_copy(update={"shots": manifest.shots[:1]})
    ok_out = VideoDirectorChapterOutput(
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
                rationale="Wide landscape establishing shot.",
            )
        ],
    )

    class _TimeoutThenFallback:
        def __init__(self) -> None:
            self.models_called: list[str] = []

        def generate_content(self, **kwargs: Any) -> Any:
            self.models_called.append(str(kwargs["model"]))
            if len(self.models_called) <= 2:
                raise TimeoutError("Read timed out after 120s")
            return SimpleNamespace(parsed=None, text=ok_out.model_dump_json(), usage_metadata=None)

    models_mock = _TimeoutThenFallback()
    _, plan = run_gemini_video_director(
        tmp_path / "unused.mp4",
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/sample/ForBiggerFun.mp4",
        genai_client=SimpleNamespace(models=models_mock),
    )
    assert models_mock.models_called == [
        "gemini-helium",
        "gemini-helium",
        "gemini-4-hydrogen",
    ]
    assert plan.source_model == "gemini-4-hydrogen"
    assert plan.segments[0].framing_mode == FramingMode.STATIC_CENTER
    assert not plan.segments[0].needs_review
