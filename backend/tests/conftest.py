from __future__ import annotations

from pathlib import Path

import pytest

from app.core.config import Settings
from app.models.contracts import (
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    ShotSegment,
)


@pytest.fixture
def test_settings() -> Settings:
    """Return local-safe Settings for offline unit and media tests."""
    return Settings(
        environment="local",
        auth_mode="dev_bypass",
        gcp_project="fsa-smart-crop",
        gcp_region="europe-west1",
        stt_location="eu",
        vertex_location="global",
        gcs_bucket="fsa-smart-crop",
    )


@pytest.fixture
def sample_media_profile() -> MediaProfile:
    """Return a canonical 1080p 30fps SDR MediaProfile."""
    return MediaProfile(
        source_codec="h264",
        coded_width=1920,
        coded_height=1080,
        rotation_deg=0,
        sar="1:1",
        display_width=1920,
        display_height=1080,
        source_fps_avg="30.000000",
        is_vfr=False,
        target_fps_num=30,
        target_fps_den=1,
        video_start_time_sec=0.0,
        duration_sec=10.0,
        total_frames=300,
        pix_fmt="yuv420p",
        color_primaries="bt709",
        color_transfer="bt709",
        color_space="bt709",
        is_hdr=False,
        has_audio=True,
        audio_codec="aac",
        audio_sample_rate=48000,
        audio_channels=2,
        narrow_source=False,
        global_active_rect=NormalizedBox(x_min=0.0, y_min=0.0, x_max=1.0, y_max=1.0),
        warnings=[],
    )


@pytest.fixture
def sample_media_manifest(sample_media_profile: MediaProfile) -> MediaManifest:
    """Return a minimal 2-shot MediaManifest fixture."""
    return MediaManifest(
        job_id="00000000-0000-0000-0000-000000000001",
        media=sample_media_profile,
        shots=[
            ShotSegment(
                shot_id="shot_0001",
                start_frame=0,
                end_frame=150,
                start_time=0.0,
                end_time=5.0,
            ),
            ShotSegment(
                shot_id="shot_0002",
                start_frame=150,
                end_frame=300,
                start_time=5.0,
                end_time=10.0,
            ),
        ],
    )


@pytest.fixture
def backend_root() -> Path:
    return Path(__file__).resolve().parents[1]
