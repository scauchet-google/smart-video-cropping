from __future__ import annotations

import io
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from app.core.config import Settings
from app.models.contracts import (
    ContactSheetSpec,
    ContentPreset,
    EdlResponse,
    EdlShotPatch,
    EdlSolveRequest,
    EdlSolveResponse,
    FramingMode,
    FramingPlan,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    PreviewPathPoint,
    ShotDecision,
    ShotSegment,
    ShotThumbnailTile,
    SignedContactSheet,
    SmoothingPreset,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
)
from worker import cli
from worker.stages.stage0_probe import (
    CONTACT_SHEET_COLUMNS,
    CONTACT_SHEET_ROWS,
    CONTACT_SHEET_TILE_HEIGHT,
    CONTACT_SHEET_TILE_WIDTH,
    build_contact_sheets_from_midpoints_zip,
    run_stage0,
)
from worker.stages.stage2_fast_track import _merge_coarse_metadata_and_tails
from worker.stages.stage2_video_director import (
    VideoBox1000,
    VideoDirectorChapterOutput,
    VideoKeyframeOutput,
    VideoShotDirectorOutput,
    run_gemini_video_director,
)
from worker.stages.stage3_camera import (
    SUBJECT_CLIPPED_REASON,
    apply_subject_clipping_flags,
    solve_framing_plan,
    solve_shot_camera,
)


def _make_profile(duration_sec: float = 4.0, fps: int = 30) -> MediaProfile:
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
        audio_codec="aac",
    )


def _make_track(
    track_id: int,
    shot_id: str,
    frame_boxes: list[tuple[int, float, float]],
    *,
    fps: float = 30.0,
    speaking_scores: list[float] | None = None,
    active_speakers: list[bool | None] | None = None,
) -> Track:
    frames: list[TrackFrame] = []
    for idx, (f_idx, x_min, x_max) in enumerate(frame_boxes):
        spk = speaking_scores[idx] if speaking_scores is not None else 0.80
        act = active_speakers[idx] if active_speakers is not None else None
        frames.append(
            TrackFrame(
                frame_idx=f_idx,
                time_sec=round(f_idx / fps, 6),
                bbox=NormalizedBox(x_min=x_min, y_min=0.15, x_max=x_max, y_max=0.85),
                lip_activity=spk,
                speaking_score=spk,
                active_speaker=act,
            )
        )
    mean_spk = sum(f.speaking_score for f in frames) / len(frames) if frames else 0.0
    return Track(
        track_id=track_id,
        shot_id=shot_id,
        kind=TrackKind.PERSON,
        label=f"subject_{track_id}",
        confidence=0.95,
        mean_speaking_score=mean_spk,
        frames=frames,
    )


def _make_jpeg_bytes(bgr_color: tuple[int, int, int], width: int = 320, height: int = 180) -> bytes:
    img = np.full((height, width, 3), bgr_color, dtype=np.uint8)
    ok, encoded = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    assert ok
    return encoded.tobytes()


# ---------------------------------------------------------------------------
# Contracts tests (Items 2B, 7, 11)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_new_contracts_validation_and_backward_compatibility() -> None:
    """New DTOs enforce strict rules while legacy manifests/registries still validate."""
    patch = EdlShotPatch(
        segment_id="seg_0001",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=90,
        start_time=0.0,
        end_time=3.0,
        framing_mode=FramingMode.TRACK_SUBJECT,
        primary_track_id=1,
    )
    req = EdlSolveRequest(target_aspect=TargetAspect.PORTRAIT_9_16, segment=patch)
    assert req.segment.segment_id == "seg_0001"

    # Incomplete SPLIT_SCREEN_2UP is rejected by EdlShotPatch / EdlSolveRequest.
    with pytest.raises(ValidationError):
        EdlSolveRequest(
            target_aspect=TargetAspect.PORTRAIT_9_16,
            segment=EdlShotPatch(
                segment_id="seg_split",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=90,
                start_time=0.0,
                end_time=3.0,
                framing_mode=FramingMode.SPLIT_SCREEN_2UP,
                primary_track_id=1,
                secondary_track_id=None,
            ),
        )

    resp = EdlSolveResponse(
        segment_id="seg_0001",
        preview_path=[
            PreviewPathPoint(
                frame_idx=0,
                time_sec=0.0,
                cx=0.5,
                cy=0.5,
                w_norm=0.3164,
                h_norm=1.0,
            )
        ],
    )
    assert len(resp.preview_path) == 1

    # Backward-compatible defaults on EdlResponse, MediaManifest, ShotSegment, TrackFrame.
    profile = _make_profile()
    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=120, start_time=0.0, end_time=4.0
    )
    assert shot.thumbnail_tile is None
    manifest = MediaManifest(job_id="legacy-job", media=profile, shots=[shot])
    assert manifest.contact_sheets == []

    tf = TrackFrame(
        frame_idx=0,
        time_sec=0.0,
        bbox=NormalizedBox(x_min=0.2, y_min=0.2, x_max=0.4, y_max=0.8),
    )
    assert tf.active_speaker is None

    plan = FramingPlan(
        job_id="legacy-job",
        segments=[
            ShotDecision(
                segment_id="seg_0001",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=120,
                start_time=0.0,
                end_time=4.0,
                framing_mode=FramingMode.STATIC_CENTER,
            )
        ],
    )
    edl_resp = EdlResponse(
        edl=plan,
        track_summaries=[],
        media_profile=profile,
        signed_source_url="https://example.com/source.mp4",
        thumbnail_sheets=[
            SignedContactSheet(sheet_index=0, url="https://example.com/contact_sheet_0.jpg")
        ],
        shot_thumbnail_tiles={"shot_0001": ShotThumbnailTile(sheet_index=0, col=0, row=0)},
        expires_at=datetime.now(UTC),
    )
    assert edl_resp.thumbnail_sheets[0].columns == 10
    assert edl_resp.thumbnail_sheets[0].rows == 10
    assert edl_resp.thumbnail_sheets[0].tile_width == 160
    assert edl_resp.thumbnail_sheets[0].tile_height == 90
    assert edl_resp.shot_thumbnail_tiles["shot_0001"].col == 0


# ---------------------------------------------------------------------------
# Item 7 — Contact Sheets tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_build_contact_sheets_from_midpoints_zip_multi_sheet_over_100_shots() -> None:
    """125 shots produce two 10x10 (1600x900) sheets with exact tile positions and colors."""
    total_shots = 125
    shot_ids = [f"shot_{i + 1:04d}" for i in range(total_shots)]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
        for i, sid in enumerate(shot_ids):
            # Distinct colors for boundary tiles to verify placement.
            if i == 0:
                color = (0, 0, 240)  # red in BGR
            elif i == 99:
                color = (0, 240, 0)  # green in BGR
            elif i == 100:
                color = (240, 0, 0)  # blue in BGR
            elif i == 124:
                color = (0, 240, 240)  # yellow in BGR
            else:
                color = (80, 80, 80)
            zf.writestr(f"{sid}.jpg", _make_jpeg_bytes(color))

    sheets, tiles = build_contact_sheets_from_midpoints_zip(buf.getvalue(), shot_ids)
    assert len(sheets) == 2
    assert [idx for idx, _ in sheets] == [0, 1]
    assert len(tiles) == total_shots

    assert tiles["shot_0001"] == ShotThumbnailTile(sheet_index=0, col=0, row=0)
    assert tiles["shot_0100"] == ShotThumbnailTile(sheet_index=0, col=9, row=9)
    assert tiles["shot_0101"] == ShotThumbnailTile(sheet_index=1, col=0, row=0)
    assert tiles["shot_0125"] == ShotThumbnailTile(sheet_index=1, col=4, row=2)

    expected_w = CONTACT_SHEET_COLUMNS * CONTACT_SHEET_TILE_WIDTH
    expected_h = CONTACT_SHEET_ROWS * CONTACT_SHEET_TILE_HEIGHT

    sheet0_img = Image.open(io.BytesIO(sheets[0][1]))
    sheet1_img = Image.open(io.BytesIO(sheets[1][1]))
    assert sheet0_img.size == (expected_w, expected_h)
    assert sheet1_img.size == (expected_w, expected_h)

    # Verify tile pixel RGB centers match expected colors (allowing JPEG compression tolerance).
    px_s0_0 = sheet0_img.getpixel((80, 45))
    assert isinstance(px_s0_0, tuple) and px_s0_0[0] > 200 and px_s0_0[1] < 40 and px_s0_0[2] < 40
    px_s0_99 = sheet0_img.getpixel((9 * 160 + 80, 9 * 90 + 45))
    assert isinstance(px_s0_99, tuple) and px_s0_99[1] > 200 and px_s0_99[0] < 40
    px_s1_0 = sheet1_img.getpixel((80, 45))
    assert isinstance(px_s1_0, tuple) and px_s1_0[2] > 200 and px_s1_0[0] < 40
    px_s1_24 = sheet1_img.getpixel((4 * 160 + 80, 2 * 90 + 45))
    assert (
        isinstance(px_s1_24, tuple) and px_s1_24[0] > 200 and px_s1_24[1] > 200 and px_s1_24[2] < 40
    )


@pytest.mark.unit
def test_build_contact_sheets_handles_missing_and_corrupt_archives() -> None:
    """Missing members are skipped cleanly and corrupt zip bytes return empty results."""
    assert build_contact_sheets_from_midpoints_zip(b"not-a-zip", ["shot_0001"]) == ([], {})
    assert build_contact_sheets_from_midpoints_zip(b"", ["shot_0001"]) == ([], {})

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("shot_0001.jpg", _make_jpeg_bytes((120, 120, 120)))
        zf.writestr("shot_0002.jpg", b"corrupt-jpeg")

    sheets, tiles = build_contact_sheets_from_midpoints_zip(
        buf.getvalue(),
        ["shot_0001", "shot_0002", "shot_0003"],
    )
    assert len(sheets) == 1
    assert list(tiles.keys()) == ["shot_0001"]
    assert tiles["shot_0001"] == ShotThumbnailTile(sheet_index=0, col=0, row=0)


@pytest.mark.unit
def test_stage0_writes_contact_sheets_and_records_manifest_tiles(tmp_path: Path) -> None:
    """run_stage0 persists contact_sheet_0.jpg and populates contact_sheets + thumbnail_tile."""
    clip = tmp_path / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=10",
            "-t",
            "1.5",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )

    out_dir = tmp_path / "stage0_out"
    manifest = run_stage0(
        clip,
        output_dir=out_dir,
        job_id="job-sheets",
        settings=Settings(artifacts_bucket="test-bucket"),
    )

    sheet_path = out_dir / "contact_sheet_0.jpg"
    assert sheet_path.is_file()
    assert len(manifest.contact_sheets) == 1
    assert manifest.contact_sheets[0] == ContactSheetSpec(
        sheet_index=0,
        gcs_uri="gs://test-bucket/artifacts/job-sheets/contact_sheet_0.jpg",
        columns=10,
        rows=10,
        tile_width=160,
        tile_height=90,
    )
    for idx, shot in enumerate(manifest.shots):
        assert shot.thumbnail_tile == ShotThumbnailTile(
            sheet_index=0,
            col=idx % 10,
            row=idx // 10,
        )


# ---------------------------------------------------------------------------
# Item 8 — Subject Clipping Detection & Single-Shot Solve tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_apply_subject_clipping_flags_full_partial_moving_and_clear() -> None:
    """Verify full (not flagged), clipped (flagged), moving average, and clear_if_resolved."""
    profile = _make_profile(duration_sec=9.0, fps=30)
    shots = [
        ShotSegment(shot_id="shot_0001", start_frame=0, end_frame=90, start_time=0.0, end_time=3.0),
        ShotSegment(
            shot_id="shot_0002", start_frame=90, end_frame=180, start_time=3.0, end_time=6.0
        ),
        ShotSegment(
            shot_id="shot_0003", start_frame=180, end_frame=270, start_time=6.0, end_time=9.0
        ),
    ]
    manifest = MediaManifest(job_id="clip-test", media=profile, shots=shots)

    # 9:16 crop inside 16:9 has w_norm = (9/16) / (16/9) = 0.31640625.
    # Shot 1: Narrow subject (width 0.16) centered at 0.50 -> 100% visible -> NOT flagged.
    t_full = _make_track(1, "shot_0001", [(0, 0.42, 0.58), (89, 0.42, 0.58)])

    # Shot 2: Wide box (width 0.60) -> max visible <= 0.3164 / 0.60 = 52.7% -> FLAGGED.
    t_clipped = _make_track(2, "shot_0002", [(90, 0.20, 0.80), (179, 0.20, 0.80)])

    # Shot 3: Moving subject starts narrow (0.20, 100% visible) then widens (0.70, ~45% visible).
    # Average visible width drops below 0.70 when it stays wide for most of the shot.
    t_moving = _make_track(
        3,
        "shot_0003",
        [(180, 0.40, 0.60), (200, 0.15, 0.85), (269, 0.15, 0.85)],
    )

    registry = TrackRegistry(
        job_id="clip-test",
        media=profile,
        shots=shots,
        tracks=[t_full, t_clipped, t_moving],
    )
    plan = FramingPlan(
        job_id="clip-test",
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
            ShotDecision(
                segment_id="seg_3",
                shot_id="shot_0003",
                start_frame=180,
                end_frame=270,
                start_time=6.0,
                end_time=9.0,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                primary_track_id=3,
            ),
        ],
    )

    solved = solve_framing_plan(manifest, registry, plan)
    flagged = apply_subject_clipping_flags(solved, registry, manifest, threshold=0.70)

    # Shot 1: full subject -> not flagged
    assert flagged.segments[0].needs_review is False
    assert SUBJECT_CLIPPED_REASON not in flagged.segments[0].review_reasons

    # Shot 2: wide clipped subject -> flagged
    assert flagged.segments[1].needs_review is True
    assert flagged.segments[1].review_reasons == [SUBJECT_CLIPPED_REASON]

    # Shot 3: moving subject mostly clipped -> flagged
    assert flagged.segments[2].needs_review is True
    assert SUBJECT_CLIPPED_REASON in flagged.segments[2].review_reasons

    # Deduplication on repeated call
    flagged_again = apply_subject_clipping_flags(flagged, registry, manifest, threshold=0.70)
    assert flagged_again.segments[1].review_reasons.count(SUBJECT_CLIPPED_REASON) == 1

    # clear_if_resolved=True cases:
    # - Seg 2 switched to FIT_WIDTH_BLUR_PAD (reviewed=False) -> clears reason + needs_review
    # - Seg 3 switched to STATIC_CENTER (reviewed=True) -> clears reason, keeps needs_review=True
    edited = flagged.model_copy(
        update={
            "segments": [
                flagged.segments[0],
                flagged.segments[1].model_copy(
                    update={
                        "framing_mode": FramingMode.FIT_WIDTH_BLUR_PAD,
                        "primary_track_id": None,
                        "reviewed": False,
                    }
                ),
                flagged.segments[2].model_copy(
                    update={
                        "framing_mode": FramingMode.STATIC_CENTER,
                        "primary_track_id": None,
                        "reviewed": True,
                    }
                ),
            ]
        }
    )
    re_solved = solve_framing_plan(manifest, registry, edited)
    cleared = apply_subject_clipping_flags(
        re_solved, registry, manifest, threshold=0.70, clear_if_resolved=True
    )

    assert cleared.segments[1].review_reasons == []
    assert cleared.segments[1].needs_review is False

    assert cleared.segments[2].review_reasons == []
    assert cleared.segments[2].reviewed is True
    assert cleared.segments[2].needs_review is True


@pytest.mark.unit
def test_apply_subject_clipping_preserves_other_review_reasons_on_clear() -> None:
    """When a shot has another review reason alongside subject_clipped, needs_review stays True."""
    profile = _make_profile(duration_sec=3.0, fps=30)
    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=90, start_time=0.0, end_time=3.0
    )
    manifest = MediaManifest(job_id="multi-reason", media=profile, shots=[shot])
    registry = TrackRegistry(job_id="multi-reason", media=profile, shots=[shot], tracks=[])

    plan = FramingPlan(
        job_id="multi-reason",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=90,
                start_time=0.0,
                end_time=3.0,
                framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
                needs_review=True,
                reviewed=False,
                review_reasons=["director_flagged_review", SUBJECT_CLIPPED_REASON],
            )
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    cleaned = apply_subject_clipping_flags(
        solved, registry, manifest, threshold=0.70, clear_if_resolved=True
    )
    assert cleaned.segments[0].review_reasons == ["director_flagged_review"]
    assert cleaned.segments[0].needs_review is True


@pytest.mark.unit
def test_apply_subject_clipping_speaker_cut_evaluates_active_speaker_partitions() -> None:
    """SPEAKER_CUT evaluates each partition against its active speaker track (no false flags)."""
    profile = _make_profile(duration_sec=6.0, fps=30)
    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=180, start_time=0.0, end_time=6.0
    )
    manifest = MediaManifest(job_id="spk-cut-clip", media=profile, shots=[shot])

    # Two narrow speakers on opposite sides who alternate speaking for 3s each.
    t_left = _make_track(
        1,
        "shot_0001",
        [(0, 0.14, 0.28), (89, 0.14, 0.28), (90, 0.14, 0.28), (179, 0.14, 0.28)],
        speaking_scores=[0.95, 0.95, 0.05, 0.05],
        active_speakers=[True, True, False, False],
    )
    t_right = _make_track(
        2,
        "shot_0001",
        [(0, 0.72, 0.86), (89, 0.72, 0.86), (90, 0.72, 0.86), (179, 0.72, 0.86)],
        speaking_scores=[0.05, 0.05, 0.95, 0.95],
        active_speakers=[False, False, True, True],
    )
    registry = TrackRegistry(
        job_id="spk-cut-clip", media=profile, shots=[shot], tracks=[t_left, t_right]
    )
    plan = FramingPlan(
        job_id="spk-cut-clip",
        segments=[
            ShotDecision(
                segment_id="seg_1",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=180,
                start_time=0.0,
                end_time=6.0,
                framing_mode=FramingMode.SPEAKER_CUT,
                smoothing_preset=SmoothingPreset.LOCKED,
                primary_track_id=1,
                secondary_track_id=2,
            )
        ],
    )
    solved = solve_framing_plan(manifest, registry, plan)
    flagged = apply_subject_clipping_flags(solved, registry, manifest, threshold=0.70)
    assert flagged.segments[0].needs_review is False
    assert SUBJECT_CLIPPED_REASON not in flagged.segments[0].review_reasons


@pytest.mark.unit
def test_solve_shot_camera_accepts_edl_shot_patch_directly() -> None:
    """solve_shot_camera accepts EdlShotPatch directly for single-shot POST /edl/solve."""
    profile = _make_profile(duration_sec=2.0, fps=30)
    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=60, start_time=0.0, end_time=2.0
    )
    track = _make_track(1, "shot_0001", [(0, 0.25, 0.40), (59, 0.25, 0.40)])

    patch = EdlShotPatch(
        segment_id="seg_0001",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=60,
        start_time=0.0,
        end_time=2.0,
        framing_mode=FramingMode.TRACK_SUBJECT,
        smoothing_preset=SmoothingPreset.CINEMATIC,
        primary_track_id=1,
    )
    decision = ShotDecision(
        segment_id="seg_0001",
        shot_id="shot_0001",
        start_frame=0,
        end_frame=60,
        start_time=0.0,
        end_time=2.0,
        framing_mode=FramingMode.TRACK_SUBJECT,
        smoothing_preset=SmoothingPreset.CINEMATIC,
        primary_track_id=1,
    )

    path_from_patch = solve_shot_camera(
        shot,
        patch,
        [track],
        profile,
        smoothing=patch.smoothing_preset,
        target_aspect=TargetAspect.PORTRAIT_9_16,
    )
    path_from_decision = solve_shot_camera(
        shot,
        decision,
        [track],
        profile,
        smoothing=decision.smoothing_preset,
        target_aspect=TargetAspect.PORTRAIT_9_16,
    )
    assert path_from_patch == path_from_decision
    assert len(path_from_patch) == 60


# ---------------------------------------------------------------------------
# Item 11 — Active Speaker Flag & Camera Path Parity tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_stage2_active_speaker_flag_and_stage3_path_identity(
    tmp_path: Path,
    test_settings: Settings,
) -> None:
    """active_speaker is True only when AI names a speaker; 0.80 & camera paths stay identical."""
    profile = _make_profile(duration_sec=8.0, fps=24)
    shots = [
        ShotSegment(shot_id="shot_0001", start_frame=0, end_frame=96, start_time=0.0, end_time=4.0),
        ShotSegment(
            shot_id="shot_0002", start_frame=96, end_frame=192, start_time=4.0, end_time=8.0
        ),
    ]
    manifest = MediaManifest(job_id="spk-flag-test", media=profile, shots=shots)

    chapter_out = VideoDirectorChapterOutput(
        chapter_index=0,
        shots=[
            # Shot 1: Object / unnamed speaker -> active_speaker_slot is None
            VideoShotDirectorOutput(
                shot_id="shot_0001",
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                subject_label="bulldog",
                secondary_label="",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=0,
                        primary_box=VideoBox1000(y_min=200, x_min=300, y_max=700, x_max=500),
                        active_speaker_slot=None,
                    ),
                    VideoKeyframeOutput(
                        frame_index=2,
                        primary_box=VideoBox1000(y_min=200, x_min=340, y_max=700, x_max=540),
                        active_speaker_slot=None,
                    ),
                ],
                text_safe_zones=[],
                confidence=0.95,
                needs_review=False,
                rationale="Dog playing on floor.",
            ),
            # Shot 2: Multi-speaker shot with explicit active_speaker_slot
            VideoShotDirectorOutput(
                shot_id="shot_0002",
                framing_mode=FramingMode.SPEAKER_CUT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                subject_label="host",
                secondary_label="guest",
                keyframes=[
                    VideoKeyframeOutput(
                        frame_index=4,
                        primary_box=VideoBox1000(y_min=150, x_min=100, y_max=650, x_max=320),
                        secondary_box=VideoBox1000(y_min=150, x_min=680, y_max=650, x_max=900),
                        active_speaker_slot="primary",
                    ),
                    VideoKeyframeOutput(
                        frame_index=6,
                        primary_box=VideoBox1000(y_min=150, x_min=100, y_max=650, x_max=320),
                        secondary_box=VideoBox1000(y_min=150, x_min=680, y_max=650, x_max=900),
                        active_speaker_slot="secondary",
                    ),
                ],
                text_safe_zones=[],
                confidence=0.93,
                needs_review=False,
                rationale="Host asks a question, guest replies.",
            ),
        ],
    )

    fake_resp = SimpleNamespace(
        parsed=None,
        text=chapter_out.model_dump_json(),
        usage_metadata=SimpleNamespace(
            prompt_token_count=1000,
            candidates_token_count=300,
            thoughts_token_count=50,
            cached_content_token_count=0,
        ),
    )

    class _FakeModels:
        def generate_content(self, **_kwargs: Any) -> Any:
            return fake_resp

    registry, plan = run_gemini_video_director(
        tmp_path / "unused.mp4",
        manifest,
        test_settings,
        source_gcs_uri="gs://fsa-smart-crop/sample/clip.mp4",
        preset=ContentPreset.AUTO_DIRECTOR,
        smoothing=SmoothingPreset.CINEMATIC,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        genai_client=SimpleNamespace(models=_FakeModels()),
    )

    # Shot 1: active_speaker is False on every frame, while speaking_score stays 0.80!
    dog_track = next(t for t in registry.tracks if t.shot_id == "shot_0001")
    assert all(f.active_speaker is False for f in dog_track.frames)
    assert all(f.speaking_score == pytest.approx(0.80) for f in dog_track.frames)

    # Shot 2: primary is active on first frame, secondary is active on second frame.
    shot2_tracks = [t for t in registry.tracks if t.shot_id == "shot_0002"]
    assert len(shot2_tracks) == 2
    host_track, guest_track = shot2_tracks[0], shot2_tracks[1]
    assert [f.active_speaker for f in host_track.frames] == [True, False]
    assert [f.active_speaker for f in guest_track.frames] == [False, True]
    assert [f.speaking_score for f in host_track.frames] == [
        pytest.approx(0.95),
        pytest.approx(0.05),
    ]
    assert [f.speaking_score for f in guest_track.frames] == [
        pytest.approx(0.05),
        pytest.approx(0.95),
    ]

    # Verify Stage 3 camera paths are identical with active_speaker vs legacy active_speaker=None.
    legacy_tracks = [
        tr.model_copy(
            update={"frames": [fr.model_copy(update={"active_speaker": None}) for fr in tr.frames]}
        )
        for tr in registry.tracks
    ]
    legacy_registry = registry.model_copy(update={"tracks": legacy_tracks})

    solved_new = solve_framing_plan(manifest, registry, plan)
    solved_legacy = solve_framing_plan(manifest, legacy_registry, plan)
    assert solved_new.model_dump() == solved_legacy.model_dump()


@pytest.mark.unit
def test_fast_track_metadata_merge_preserves_active_speaker() -> None:
    """Fast-track refinement propagates active_speaker from nearest coarse frame."""
    box = NormalizedBox(x_min=0.3, y_min=0.2, x_max=0.5, y_max=0.8)
    coarse = [
        TrackFrame(frame_idx=0, time_sec=0.0, bbox=box, speaking_score=0.95, active_speaker=True),
        TrackFrame(frame_idx=30, time_sec=1.0, bbox=box, speaking_score=0.05, active_speaker=False),
    ]
    refined = [
        TrackFrame(frame_idx=5, time_sec=0.17, bbox=box),
        TrackFrame(frame_idx=25, time_sec=0.83, bbox=box),
    ]
    merged = _merge_coarse_metadata_and_tails(coarse, refined)
    by_idx = {f.frame_idx: f for f in merged}
    assert by_idx[5].active_speaker is True
    assert by_idx[25].active_speaker is False


# ---------------------------------------------------------------------------
# Item 17 — Export codec_summary ffprobe color metadata tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_export_codec_summary_reports_color_tags_only_when_probed(tmp_path: Path) -> None:
    """_build_export_codec_summary reports bt709 when ffprobe sees it and omits unknown tags."""
    profile = _make_profile(duration_sec=1.0, fps=10)
    shot = ShotSegment(
        shot_id="shot_0001", start_frame=0, end_frame=10, start_time=0.0, end_time=1.0
    )
    manifest = MediaManifest(job_id="codec-test", media=profile, shots=[shot])

    bt709_clip = tmp_path / "bt709.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=360x640:rate=10",
            "-t",
            "0.5",
            "-vf",
            "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(bt709_clip),
        ],
        check=True,
    )
    summary_bt709 = cli._build_export_codec_summary(bt709_clip, manifest)
    assert summary_bt709["video"] == "h264"
    assert summary_bt709["audio"] == "none"
    assert summary_bt709["width"] == 360
    assert summary_bt709["height"] == 640
    assert summary_bt709["color_primaries"] == "bt709"
    assert summary_bt709["color_space"] == "bt709"

    untagged_clip = tmp_path / "untagged.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=360x640:rate=10",
            "-t",
            "0.5",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(untagged_clip),
        ],
        check=True,
    )
    summary_untagged = cli._build_export_codec_summary(untagged_clip, manifest)
    assert summary_untagged["video"] == "h264"
    assert summary_untagged["width"] == 360
    assert summary_untagged["height"] == 640
    assert "color_primaries" not in summary_untagged
    assert "color_space" not in summary_untagged
