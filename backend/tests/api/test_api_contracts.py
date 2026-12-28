from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.repository import JobRepository
from app.db.session import create_engine_for_url, create_session_factory, init_db
from app.main import create_app
from app.models.contracts import (
    ContentPreset,
    FramingMode,
    FramingPlan,
    JobStatus,
    MediaManifest,
    MediaProfile,
    NormalizedBox,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    TargetAspect,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
    WideFallback,
)
from app.services.gcs_signer import InMemoryStorageService
from app.services.orchestrator import InMemoryRecordingOrchestrator

VALID_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 1000)


def _sample_artifacts(job_id: str) -> tuple[MediaManifest, TrackRegistry, FramingPlan]:
    media = MediaProfile(
        source_codec="h264",
        coded_width=1280,
        coded_height=720,
        display_width=1280,
        display_height=720,
        source_fps_avg="24/1",
        target_fps_num=24,
        target_fps_den=1,
        duration_sec=4.0,
        total_frames=96,
        pix_fmt="yuv420p",
        has_audio=True,
        audio_codec="aac",
        audio_sample_rate=48000,
        audio_channels=2,
    )
    shots = [
        ShotSegment(
            shot_id="shot_0001",
            start_frame=0,
            end_frame=48,
            start_time=0.0,
            end_time=2.0,
            som_keyframe_gcs_uri=f"gs://fsa-smart-crop/artifacts/{job_id}/thumbs/shot_0001.jpg",
            track_ids=[1],
        ),
        ShotSegment(
            shot_id="shot_0002",
            start_frame=48,
            end_frame=96,
            start_time=2.0,
            end_time=4.0,
            som_keyframe_gcs_uri=f"gs://fsa-smart-crop/artifacts/{job_id}/thumbs/shot_0002.jpg",
            track_ids=[2],
        ),
    ]
    manifest = MediaManifest(job_id=job_id, media=media, shots=shots)
    tracks = [
        Track(
            track_id=1,
            shot_id="shot_0001",
            kind=TrackKind.FACE,
            label="speaker",
            confidence=0.95,
            frames=[
                TrackFrame(
                    frame_idx=0,
                    time_sec=0.0,
                    bbox=NormalizedBox(x_min=0.35, y_min=0.20, x_max=0.55, y_max=0.60),
                ),
                TrackFrame(
                    frame_idx=47,
                    time_sec=1.958,
                    bbox=NormalizedBox(x_min=0.40, y_min=0.20, x_max=0.60, y_max=0.60),
                ),
            ],
        ),
        Track(
            track_id=2,
            shot_id="shot_0002",
            kind=TrackKind.PERSON,
            label="presenter",
            confidence=0.92,
            frames=[
                TrackFrame(
                    frame_idx=48,
                    time_sec=2.0,
                    bbox=NormalizedBox(x_min=0.55, y_min=0.15, x_max=0.75, y_max=0.75),
                ),
            ],
        ),
    ]
    registry = TrackRegistry(job_id=job_id, media=media, shots=shots, tracks=tracks)
    plan = FramingPlan(
        job_id=job_id,
        edl_version=1,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        content_preset=ContentPreset.AUTO_DIRECTOR,
        smoothing_preset=SmoothingPreset.CINEMATIC,
        wide_fallback=WideFallback.FIT_WIDTH_BLUR_PAD,
        segments=[
            ShotDecision(
                segment_id="seg_0001",
                shot_id="shot_0001",
                start_frame=0,
                end_frame=48,
                start_time=0.0,
                end_time=2.0,
                framing_mode=FramingMode.TRACK_SUBJECT,
                smoothing_preset=SmoothingPreset.CINEMATIC,
                primary_track_id=1,
                confidence=0.95,
                rationale="Tracks main speaker.",
            ),
            ShotDecision(
                segment_id="seg_0002",
                shot_id="shot_0002",
                start_frame=48,
                end_frame=96,
                start_time=2.0,
                end_time=4.0,
                framing_mode=FramingMode.FIT_WIDTH_BLUR_PAD,
                smoothing_preset=SmoothingPreset.LOCKED,
                confidence=0.92,
                rationale="Preserves wide slide deck.",
            ),
        ],
    )
    return manifest, registry, plan


def _parse_sse_events(body: str) -> tuple[list[dict[str, Any]], int]:
    """Parse text/event-stream frames into structured dicts and count keepalive comments."""
    parsed: list[dict[str, Any]] = []
    keepalives = 0
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if all(ln.startswith(":") for ln in lines):
            keepalives += 1
            continue
        event_id: str | None = None
        event_name: str | None = None
        data_lines: list[str] = []
        for ln in lines:
            if ln.startswith("id:"):
                event_id = ln[3:].strip()
            elif ln.startswith("event:"):
                event_name = ln[6:].strip()
            elif ln.startswith("data:"):
                data_lines.append(ln[5:].strip())
        if data_lines:
            parsed.append(
                {
                    "id": event_id,
                    "event": event_name,
                    "data": json.loads("\n".join(data_lines)),
                }
            )
    return parsed, keepalives


class _AppHarness:
    def __init__(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        storage: InMemoryStorageService,
        orchestrator: InMemoryRecordingOrchestrator,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.app = app
        self.client = client
        self.storage = storage
        self.orchestrator = orchestrator
        self.session_factory = session_factory


@pytest_asyncio.fixture
async def harness(tmp_path: Path) -> AsyncIterator[_AppHarness]:
    db_file = tmp_path / "control_plane.db"
    settings = Settings(
        environment="local",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{db_file}",
        rate_limit_rpm=300,
        max_active_jobs_per_tenant=20,
    )
    engine = create_engine_for_url(settings.database_url)
    await init_db(engine)
    session_factory = create_session_factory(engine)
    storage = InMemoryStorageService(
        bucket_name=settings.gcs_bucket,
        max_upload_bytes=settings.max_upload_bytes,
    )
    orchestrator = InMemoryRecordingOrchestrator()
    app = create_app(
        settings,
        storage=storage,
        orchestrator=orchestrator,
        session_factory=session_factory,
    )
    app.state.sse_poll_interval = 0.01
    app.state.sse_keepalive_ticks = 1

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        yield _AppHarness(app, client, storage, orchestrator, session_factory)

    await engine.dispose()


async def _simulate_analysis_complete(
    harness: _AppHarness,
    *,
    job_id: str,
    tenant_id: str,
) -> tuple[MediaManifest, TrackRegistry, FramingPlan]:
    manifest, registry, plan = _sample_artifacts(job_id)
    man_path = f"artifacts/{job_id}/media_manifest.json"
    reg_path = f"artifacts/{job_id}/track_registry.json"
    edl_path = f"artifacts/{job_id}/edl_v1.json"
    harness.storage.write_json(man_path, manifest.model_dump(mode="json"))
    harness.storage.write_json(reg_path, registry.model_dump(mode="json"))
    harness.storage.write_json(edl_path, plan.model_dump(mode="json"))

    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.transition_status(
            job_id,
            tenant_id,
            expected_status=JobStatus.QUEUED_ANALYSIS,
            new_status=JobStatus.ANALYZING,
            stage="STAGE_0_PROBE",
            progress_pct=25,
            message="Probing source media.",
            media_manifest_gcs=f"gs://fsa-smart-crop/{man_path}",
            duration_sec=manifest.media.duration_sec,
        )
        await repo.save_edl_version(
            job_id,
            tenant_id,
            expected_edl_version=0,
            author_type="SYSTEM",
            author_id="gemini-4-hydrogen",
            edl_gcs_uri=f"gs://fsa-smart-crop/{edl_path}",
            edl_summary={"segment_count": len(plan.segments)},
        )
        await repo.transition_status(
            job_id,
            tenant_id,
            expected_status=JobStatus.ANALYZING,
            new_status=JobStatus.AWAITING_AUDIT,
            stage="STAGE_2_DIRECTOR",
            progress_pct=100,
            message="Editorial plan ready for HITL audit.",
            track_registry_gcs=f"gs://fsa-smart-crop/{reg_path}",
            checkpoint_stage="STAGE_2_DIRECTOR",
            cost_metrics_json={
                "prompt_tokens": 39637,
                "cached_tokens": 16292,
                "output_tokens": 13131,
                "compute_vcpu_sec": 42.0,
                "estimated_usd": 0.08,
                "model": "gemini-4-hydrogen",
            },
        )
    return manifest, registry, plan


@pytest.mark.api
async def test_health_ready_and_demos_catalog(harness: _AppHarness, tmp_path: Path) -> None:
    health = await harness.client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    ready = await harness.client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["db"] == "ok"

    demos = await harness.client.get("/api/v1/demos", headers={"X-Dev-Tenant-Id": "tenant-a"})
    assert demos.status_code == 200
    body = demos.json()
    assert len(body["demos"]) >= 1
    assert any(d["demo_id"] == "for_bigger_fun" for d in body["demos"])
    # Never expose raw gs:// URIs in public catalog payload
    assert "gs://" not in demos.text

    # Readiness returns 503 if DB query raises
    class _BrokenSession:
        async def __aenter__(self) -> _BrokenSession:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def execute(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError("Simulated DB outage")

    broken_app = create_app(
        Settings(environment="local", auth_mode="dev_bypass"),
        storage=InMemoryStorageService(),
        orchestrator=InMemoryRecordingOrchestrator(),
        session_factory=lambda: _BrokenSession(),  # type: ignore[arg-type]
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=broken_app), base_url="http://127.0.0.1"
    ) as broken_client:
        res_503 = await broken_client.get("/readyz")
        assert res_503.status_code == 503
        assert res_503.json()["db"] == "error"


@pytest.mark.api
async def test_full_upload_edl_air_gap_render_and_download_lifecycle(harness: _AppHarness) -> None:
    headers = {"X-Dev-Tenant-Id": "tenant-alpha"}

    # 1. POST /api/v1/jobs (UPLOAD -> 201 + signed resumable session)
    create_resp = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={
            "source_type": "UPLOAD",
            "title": "Q4 Keynote: Demo!",
            "filename": "keynote.mp4",
            "content_type": "video/mp4",
            "size_bytes": len(VALID_MP4_BYTES),
            "content_preset": "AUTO_DIRECTOR",
            "smoothing_preset": "CINEMATIC",
            "wide_fallback": "FIT_WIDTH_BLUR_PAD",
            "target_aspect": "9:16",
            "billing_tier": "INTERACTIVE",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    job_id = created["job_id"]
    assert created["status"] == "PENDING_UPLOAD"
    assert created["upload_url"].startswith("https://storage.googleapis.com/")
    assert created["upload_headers"]["x-goog-resumable"] == "start"
    assert created["upload_headers"]["x-goog-content-length-range"] == f"1,{len(VALID_MP4_BYTES)}"
    assert created["upload_headers"]["Content-Type"] == "video/mp4"

    # Seed the uploaded MP4 object at the canonical GCS path
    harness.storage.seed_object(f"raw/tenant-alpha/{job_id}/source.mp4", VALID_MP4_BYTES)

    # 2. POST /api/v1/jobs/{job_id}/upload-complete (202 QUEUED_ANALYSIS)
    complete_resp = await harness.client.post(
        f"/api/v1/jobs/{job_id}/upload-complete", headers=headers, json={}
    )
    assert complete_resp.status_code == 202
    assert complete_resp.json() == {"job_id": job_id, "status": "QUEUED_ANALYSIS"}
    assert len(harness.orchestrator.analysis_calls) == 1
    assert harness.orchestrator.analysis_calls[0]["job_id"] == job_id

    # Duplicate upload-complete rejected with 409
    dup_complete = await harness.client.post(
        f"/api/v1/jobs/{job_id}/upload-complete", headers=headers, json={}
    )
    assert dup_complete.status_code == 409

    # 3. Simulate analysis workflow completing across the Air Gap
    await _simulate_analysis_complete(harness, job_id=job_id, tenant_id="tenant-alpha")

    # 4. GET /api/v1/jobs/{job_id}/edl -> fresh V4 signed URLs + ETag "v1"
    edl_resp = await harness.client.get(f"/api/v1/jobs/{job_id}/edl", headers=headers)
    assert edl_resp.status_code == 200
    assert edl_resp.headers["etag"] == '"v1"'
    edl_body = edl_resp.json()
    assert edl_body["edl"]["edl_version"] == 1
    assert len(edl_body["track_summaries"]) == 2
    assert edl_body["signed_source_url"].startswith("https://storage.googleapis.com/")
    assert set(edl_body["signed_thumbnails"].keys()) == {"shot_0001", "shot_0002"}

    # 5. PUT /api/v1/jobs/{job_id}/edl -> 409 on missing/stale If-Match
    edl_patch_body = {
        "smoothing_preset": "LOCKED",
        "wide_fallback": "FIT_WIDTH_BLUR_PAD",
        "target_aspect": "9:16",
        "segments": [
            {
                "segment_id": "seg_0001",
                "shot_id": "shot_0001",
                "start_frame": 0,
                "end_frame": 48,
                "start_time": 0.0,
                "end_time": 2.0,
                "framing_mode": "TRACK_SUBJECT",
                "smoothing_preset": "LOCKED",
                "primary_track_id": 1,
                "reviewed": True,
            },
            {
                "segment_id": "seg_0002",
                "shot_id": "shot_0002",
                "start_frame": 48,
                "end_frame": 96,
                "start_time": 2.0,
                "end_time": 4.0,
                "framing_mode": "STATIC_CENTER",
                "smoothing_preset": "LOCKED",
                "reviewed": True,
            },
        ],
    }
    missing_if_match = await harness.client.put(
        f"/api/v1/jobs/{job_id}/edl", headers=headers, json=edl_patch_body
    )
    assert missing_if_match.status_code == 409

    stale_if_match = await harness.client.put(
        f"/api/v1/jobs/{job_id}/edl",
        headers={**headers, "If-Match": '"v99"'},
        json=edl_patch_body,
    )
    assert stale_if_match.status_code == 409

    # Valid If-Match: "v1" -> produces immutable v2 with Stage 3 preview_path solved
    put_ok = await harness.client.put(
        f"/api/v1/jobs/{job_id}/edl",
        headers={**headers, "If-Match": '"v1"'},
        json=edl_patch_body,
    )
    assert put_ok.status_code == 200
    assert put_ok.headers["etag"] == '"v2"'
    put_body = put_ok.json()
    assert put_body["edl"]["edl_version"] == 2
    assert len(put_body["edl"]["segments"][0]["preview_path"]) > 0
    assert harness.storage.read_json(f"artifacts/{job_id}/edl_v1.json") is not None
    assert harness.storage.read_json(f"artifacts/{job_id}/edl_v2.json") is not None

    # 6. POST /api/v1/jobs/{job_id}/render with Idempotency-Key deduplication + Air Gap check
    analysis_count_before_render = len(harness.orchestrator.analysis_calls)
    r1 = await harness.client.post(
        f"/api/v1/jobs/{job_id}/render",
        headers={**headers, "Idempotency-Key": "render-key-001"},
        json={"edl_version": 2, "target_aspect": "9:16", "smoothing_preset": "LOCKED"},
    )
    assert r1.status_code == 202
    run1_id = r1.json()["render_run_id"]
    assert r1.json()["status"] == "QUEUED_RENDER"
    assert len(harness.orchestrator.render_calls) == 1
    assert harness.orchestrator.render_calls[0]["source_gcs_uri"].startswith("gs://")
    assert harness.orchestrator.render_calls[0]["output_gcs_uri"].endswith(f"/{run1_id}/final.mp4")
    assert len(harness.orchestrator.analysis_calls) == analysis_count_before_render

    # Replay same Idempotency-Key -> deduplicated (same render_run_id, zero extra dispatch)
    r1_dup = await harness.client.post(
        f"/api/v1/jobs/{job_id}/render",
        headers={**headers, "Idempotency-Key": "render-key-001"},
        json={"edl_version": 2, "target_aspect": "9:16", "smoothing_preset": "LOCKED"},
    )
    assert r1_dup.status_code == 202
    assert r1_dup.json()["render_run_id"] == run1_id
    assert len(harness.orchestrator.render_calls) == 1

    # Different Idempotency-Key while QUEUED_RENDER -> 409 Conflict
    r1_conflict = await harness.client.post(
        f"/api/v1/jobs/{job_id}/render",
        headers={**headers, "Idempotency-Key": "render-key-other"},
        json={"edl_version": 2, "target_aspect": "9:16", "smoothing_preset": "LOCKED"},
    )
    assert r1_conflict.status_code == 409

    # Complete render 1 in DB and verify GET /download
    out1_gcs = f"gs://fsa-smart-crop/outputs/tenant-alpha/{job_id}/{run1_id}/final.mp4"
    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.complete_render_run(
            job_id,
            "tenant-alpha",
            run1_id,
            output_gcs_uri=out1_gcs,
            output_bytes=4_200_000,
            codec_summary={"video": "h264", "color": "bt709"},
            duration_ms=11500,
        )

    dl = await harness.client.get(f"/api/v1/jobs/{job_id}/download", headers=headers)
    assert dl.status_code == 200
    dl_body = dl.json()
    assert dl_body["filename"] == "Q4_Keynote_Demo_9x16_v2.mp4"
    assert dl_body["bytes"] == 4_200_000
    assert "response-content-disposition" not in dl_body["playback_url"]
    assert "response-content-disposition=attachment" in dl_body["download_url"]
    assert "Q4_Keynote_Demo_9x16_v2.mp4" in dl_body["download_url"]

    # Attempting to cancel a COMPLETED job returns 409 WITHOUT calling orchestrator.cancel_execution
    cancels_before = len(harness.orchestrator.cancelled_executions)
    cancel_completed = await harness.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=headers)
    assert cancel_completed.status_code == 409
    assert len(harness.orchestrator.cancelled_executions) == cancels_before

    # 7. AIR GAP INVARIANT: Re-render from COMPLETED after v3 edit -> ZERO new analysis calls!
    put_v3 = await harness.client.put(
        f"/api/v1/jobs/{job_id}/edl",
        headers={**headers, "If-Match": '"v2"'},
        json={**edl_patch_body, "smoothing_preset": "RESPONSIVE"},
    )
    assert put_v3.status_code == 200
    assert put_v3.headers["etag"] == '"v3"'

    r2 = await harness.client.post(
        f"/api/v1/jobs/{job_id}/render",
        headers={**headers, "Idempotency-Key": "render-key-002"},
        json={"edl_version": 3, "target_aspect": "9:16", "smoothing_preset": "RESPONSIVE"},
    )
    assert r2.status_code == 202
    run2_id = r2.json()["render_run_id"]
    assert run2_id != run1_id
    assert len(harness.orchestrator.render_calls) == 2
    assert len(harness.orchestrator.analysis_calls) == analysis_count_before_render

    # If render 2 fails, last_good_render_run stays run1 and download still serves run1
    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.fail_render_run(
            job_id,
            "tenant-alpha",
            run2_id,
            error_code="FFMPEG_OOM",
            error_message="Simulated transient render error",
        )

    detail = await harness.client.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["status"] == "FAILED"
    assert detail_body["latest_render_run"]["id"] == run2_id
    assert detail_body["last_good_render_run"]["id"] == run1_id
    assert detail_body["cost_metrics"]["prompt_tokens"] == 39637

    dl_after_fail = await harness.client.get(f"/api/v1/jobs/{job_id}/download", headers=headers)
    assert dl_after_fail.status_code == 200
    assert dl_after_fail.json()["filename"] == "Q4_Keynote_Demo_9x16_v2.mp4"


@pytest.mark.api
async def test_sse_events_last_event_id_replay_and_terminal_close(harness: _AppHarness) -> None:
    headers = {"X-Dev-Tenant-Id": "tenant-sse"}
    demo_resp = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={
            "source_type": "DEMO",
            "title": "SSE Demo Clip",
            "demo_id": "for_bigger_fun",
        },
    )
    assert demo_resp.status_code == 202
    job_id = demo_resp.json()["job_id"]
    await _simulate_analysis_complete(harness, job_id=job_id, tenant_id="tenant-sse")

    # 1. Full replay with once=true
    sse_full = await harness.client.get(f"/api/v1/jobs/{job_id}/events?once=true", headers=headers)
    assert sse_full.status_code == 200
    assert sse_full.headers["content-type"].startswith("text/event-stream")
    events, _ = _parse_sse_events(sse_full.text)
    assert len(events) >= 3
    seqs = [int(ev["id"]) for ev in events]
    assert seqs == sorted(seqs)
    for ev in events:
        assert ev["data"]["job_id"] == job_id
        assert ev["data"]["event_type"] == ev["event"]
        assert ev["data"]["seq"] == int(ev["id"])

    # 2. Replay via Last-Event-ID header returns strictly newer events only
    midpoint_seq = seqs[0]
    sse_header = await harness.client.get(
        f"/api/v1/jobs/{job_id}/events?once=true",
        headers={**headers, "Last-Event-ID": str(midpoint_seq)},
    )
    assert sse_header.status_code == 200
    replayed_h, _ = _parse_sse_events(sse_header.text)
    assert [int(ev["id"]) for ev in replayed_h] == seqs[1:]

    # 3. Replay via ?last_event_id= query fallback matches header behavior
    sse_query = await harness.client.get(
        f"/api/v1/jobs/{job_id}/events?once=true&last_event_id={midpoint_seq}",
        headers=headers,
    )
    assert sse_query.status_code == 200
    replayed_q, _ = _parse_sse_events(sse_query.text)
    assert [int(ev["id"]) for ev in replayed_q] == seqs[1:]

    # 4. At head with once=true emits keepalive comment
    sse_idle = await harness.client.get(
        f"/api/v1/jobs/{job_id}/events?once=true&last_event_id={seqs[-1]}",
        headers=headers,
    )
    assert sse_idle.status_code == 200
    _, keepalives = _parse_sse_events(sse_idle.text)
    assert keepalives == 1

    # 5. Terminal CANCELLED status closes stream cleanly without once=true
    cancel = await harness.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=headers)
    assert cancel.status_code == 200
    sse_terminal = await harness.client.get(
        f"/api/v1/jobs/{job_id}/events",
        headers={**headers, "Last-Event-ID": str(seqs[-1])},
    )
    assert sse_terminal.status_code == 200
    term_events, _ = _parse_sse_events(sse_terminal.text)
    assert len(term_events) == 1
    assert term_events[0]["data"]["status"] == "CANCELLED"


@pytest.mark.api
async def test_demo_pagination_retry_cancel_and_delete(harness: _AppHarness) -> None:
    headers = {"X-Dev-Tenant-Id": "tenant-ops"}

    # Unknown demo_id returns 404
    bad_demo = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={"source_type": "DEMO", "title": "Bad", "demo_id": "nonexistent_demo"},
    )
    assert bad_demo.status_code == 404

    # Seed 3 demo jobs for pagination & search testing
    created_ids: list[str] = []
    for title, preset in [
        ("Sports Highlight", "SPORTS_ACTION"),
        ("Interview Keynote", "SPEAKER_INTERVIEW"),
        ("Product Demo Screen", "SCREEN_DEMO"),
    ]:
        r = await harness.client.post(
            "/api/v1/jobs",
            headers=headers,
            json={
                "source_type": "DEMO",
                "title": title,
                "demo_id": "for_bigger_fun",
                "content_preset": preset,
            },
        )
        assert r.status_code == 202
        created_ids.append(r.json()["job_id"])

    # Cursor pagination (limit=2 -> 2 items + next_cursor -> remaining 1)
    page1 = await harness.client.get("/api/v1/jobs?limit=2", headers=headers)
    assert page1.status_code == 200
    p1 = page1.json()
    assert len(p1["items"]) == 2
    assert p1["next_cursor"] is not None

    page2 = await harness.client.get(
        f"/api/v1/jobs?limit=2&cursor={p1['next_cursor']}", headers=headers
    )
    assert page2.status_code == 200
    p2 = page2.json()
    assert len(p2["items"]) == 1
    assert p2["next_cursor"] is None
    assert len({i["job_id"] for i in p1["items"] + p2["items"]}) == 3

    # Filter by preset & search query
    filtered = await harness.client.get(
        "/api/v1/jobs?content_preset=SPEAKER_INTERVIEW&q=Keynote", headers=headers
    )
    assert filtered.status_code == 200
    assert [i["title"] for i in filtered.json()["items"]] == ["Interview Keynote"]

    # Invalid pagination cursor -> 400
    bad_cursor = await harness.client.get("/api/v1/jobs?cursor=not-a-timestamp", headers=headers)
    assert bad_cursor.status_code == 400

    # Retry flow: 409 if not FAILED; FAILED before track_registry -> QUEUED_ANALYSIS
    job_retry_id = created_ids[0]
    retry_early = await harness.client.post(f"/api/v1/jobs/{job_retry_id}/retry", headers=headers)
    assert retry_early.status_code == 409

    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.transition_status(
            job_retry_id,
            "tenant-ops",
            new_status=JobStatus.FAILED,
            stage="STAGE_0_PROBE",
            message="Simulated probe failure",
            error_code="PROBE_ERR",
        )
    analysis_before = len(harness.orchestrator.analysis_calls)
    retry_ok = await harness.client.post(f"/api/v1/jobs/{job_retry_id}/retry", headers=headers)
    assert retry_ok.status_code == 202
    assert retry_ok.json()["status"] == "QUEUED_ANALYSIS"
    assert retry_ok.json()["resumed_from_stage"] == "STAGE_0_PROBE"
    assert len(harness.orchestrator.analysis_calls) == analysis_before + 1

    # Retry flow when FAILED after track_registry + edl_v1 -> QUEUED_RENDER (0 analysis calls!)
    job_render_retry_id = created_ids[1]
    await _simulate_analysis_complete(harness, job_id=job_render_retry_id, tenant_id="tenant-ops")
    r_init = await harness.client.post(
        f"/api/v1/jobs/{job_render_retry_id}/render",
        headers={**headers, "Idempotency-Key": "init-fail-run"},
        json={"edl_version": 1, "target_aspect": "9:16", "smoothing_preset": "CINEMATIC"},
    )
    assert r_init.status_code == 202
    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.fail_render_run(
            job_render_retry_id,
            "tenant-ops",
            r_init.json()["render_run_id"],
            error_code="PREEMPTED",
            error_message="Worker preempted",
        )
    analysis_before_r = len(harness.orchestrator.analysis_calls)
    renders_before_r = len(harness.orchestrator.render_calls)
    retry_render = await harness.client.post(
        f"/api/v1/jobs/{job_render_retry_id}/retry", headers=headers
    )
    assert retry_render.status_code == 202
    assert retry_render.json()["status"] == "QUEUED_RENDER"
    assert retry_render.json()["resumed_from_stage"] == "STAGE_3_4_RENDER"
    assert len(harness.orchestrator.analysis_calls) == analysis_before_r
    assert len(harness.orchestrator.render_calls) == renders_before_r + 1

    # Delete guard: 409 while ANALYZING; cancel stops workflow execution; then 204 delete
    job_del_id = created_ids[2]
    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.transition_status(
            job_del_id,
            "tenant-ops",
            new_status=JobStatus.ANALYZING,
            stage="STAGE_2",
            message="Analyzing",
        )

    del_running = await harness.client.delete(f"/api/v1/jobs/{job_del_id}", headers=headers)
    assert del_running.status_code == 409

    cancel_resp = await harness.client.post(f"/api/v1/jobs/{job_del_id}/cancel", headers=headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"
    assert len(harness.orchestrator.cancelled_executions) >= 1

    del_ok = await harness.client.delete(f"/api/v1/jobs/{job_del_id}", headers=headers)
    assert del_ok.status_code == 204
    after_del = await harness.client.get(f"/api/v1/jobs/{job_del_id}", headers=headers)
    assert after_del.status_code == 404


@pytest.mark.api
async def test_spa_static_serving_traversal_guard_and_api_404(tmp_path: Path) -> None:
    dist_dir = tmp_path / "static_dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<!doctype html><html><body>Studio SPA</body></html>")
    (dist_dir / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (assets_dir / "app.js").write_text("console.log('smart-crop-studio');")
    (tmp_path / "secret.txt").write_text("TOP_SECRET_OUTSIDE_DIST")

    db_file = tmp_path / "spa_test.db"
    settings = Settings(
        environment="local",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{db_file}",
        static_dist_dir=str(dist_dir),
    )
    engine = create_engine_for_url(settings.database_url)
    await init_db(engine)
    app = create_app(
        settings,
        storage=InMemoryStorageService(),
        orchestrator=InMemoryRecordingOrchestrator(),
        session_factory=create_session_factory(engine),
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            root_res = await client.get("/")
            assert root_res.status_code == 200
            assert "Studio SPA" in root_res.text

            route_res = await client.get("/job/123")
            assert route_res.status_code == 200
            assert "Studio SPA" in route_res.text

            asset_res = await client.get("/assets/app.js")
            assert asset_res.status_code == 200
            assert "smart-crop-studio" in asset_res.text

            icon_res = await client.get("/favicon.svg")
            assert icon_res.status_code == 200
            assert "<svg" in icon_res.text

            for traversal in ("/..%2Fsecret.txt", "/%2e%2e/secret.txt"):
                trav_res = await client.get(traversal)
                assert trav_res.status_code == 404
                assert "TOP_SECRET" not in trav_res.text

            api_404 = await client.get("/api/v1/unknown")
            assert api_404.status_code == 404
            assert api_404.json() == {"detail": "Not Found"}

            api_root_404 = await client.get("/api")
            assert api_root_404.status_code == 404
            assert api_root_404.json() == {"detail": "Not Found"}

            health_res = await client.get("/healthz")
            assert health_res.status_code == 200
            assert health_res.json() == {"status": "ok"}
    finally:
        await engine.dispose()


@pytest.mark.api
async def test_dynamic_sample_prefix_discovery_and_traversal_safety(
    harness: _AppHarness,
) -> None:
    headers = {"X-Dev-Tenant-Id": "tenant-samples"}
    harness.storage.seed_object("sample/ForBiggerFun.mp4", b"mp4")
    harness.storage.seed_object("sample/pixel8.mp4", b"mp4")
    harness.storage.seed_object("sample/readme.txt", b"ignored")
    harness.storage.seed_object("sample/nested/hidden.mp4", b"ignored")
    harness.storage.seed_object("raw/other-tenant/secret.mp4", b"ignored")

    demos_res = await harness.client.get("/api/v1/demos", headers=headers)
    assert demos_res.status_code == 200
    demos = demos_res.json()["demos"]
    by_id = {d["demo_id"]: d for d in demos}

    assert set(by_id) == {"for_bigger_fun", "pixel8"}
    assert by_id["for_bigger_fun"]["title"] == "For Bigger Fun"
    assert by_id["for_bigger_fun"]["duration_sec"] == 60.0
    assert by_id["pixel8"]["title"] == "Pixel8"
    assert by_id["pixel8"]["archetype"] == "Sample Clip"

    launch_res = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={"source_type": "DEMO", "title": "Pixel 8 Test", "demo_id": "pixel8"},
    )
    assert launch_res.status_code == 202
    assert harness.orchestrator.analysis_calls[-1]["source_gcs_uri"].endswith("/sample/pixel8.mp4")

    for bad_id in ("../raw/other-tenant/secret", "hidden", "readme"):
        bad_res = await harness.client.post(
            "/api/v1/jobs",
            headers=headers,
            json={"source_type": "DEMO", "title": "Bad", "demo_id": bad_id},
        )
        assert bad_res.status_code == 404


@pytest.mark.api
async def test_job_thumbnail_direct_and_midpoints_zip_backfill(harness: _AppHarness) -> None:
    import io
    import zipfile

    from PIL import Image

    def _make_jpg(rgb: tuple[int, int, int]) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (64, 36), rgb).save(buf, format="JPEG", quality=85)
        return buf.getvalue()

    headers = {"X-Dev-Tenant-Id": "tenant-thumbs"}
    create_res = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={"source_type": "DEMO", "title": "Cover Test", "demo_id": "for_bigger_fun"},
    )
    assert create_res.status_code == 202
    job_id = create_res.json()["job_id"]

    # Before Stage 0 finishes: thumbnail_url is null and endpoint returns 404
    pre_list = await harness.client.get("/api/v1/jobs", headers=headers)
    assert pre_list.json()["items"][0]["thumbnail_url"] is None
    assert (
        await harness.client.get(f"/api/v1/jobs/{job_id}/thumbnail", headers=headers)
    ).status_code == 404

    # Simulate Stage 0 complete with only midpoints.zip (existing job backfill).
    await _simulate_analysis_complete(harness, job_id=job_id, tenant_id="tenant-thumbs")
    black_jpg = _make_jpg((0, 0, 0))
    bright_jpg = _make_jpg((200, 120, 60))
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("shot_0001.jpg", black_jpg)
        zf.writestr("shot_0002.jpg", bright_jpg)
    harness.storage.seed_object(f"artifacts/{job_id}/midpoints.zip", zbuf.getvalue())

    post_list = await harness.client.get("/api/v1/jobs", headers=headers)
    thumb_url = post_list.json()["items"][0]["thumbnail_url"]
    assert thumb_url == f"/api/v1/jobs/{job_id}/thumbnail"

    # First fetch extracts the non-black shot_0002.jpg and caches artifacts/{job_id}/thumbnail.jpg
    thumb_res = await harness.client.get(thumb_url, headers=headers)
    assert thumb_res.status_code == 200
    assert thumb_res.headers["content-type"] == "image/jpeg"
    assert thumb_res.headers["cache-control"] == "private, max-age=3600"
    assert thumb_res.content == bright_jpg
    assert harness.storage.read_bytes(f"artifacts/{job_id}/thumbnail.jpg") == bright_jpg


@pytest.mark.api
async def test_edl_solve_endpoint_modes_validation_and_no_version_bump(
    harness: _AppHarness,
) -> None:
    headers = {"X-Dev-Tenant-Id": "tenant-solve"}
    create_res = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={"source_type": "DEMO", "title": "Solve Preview Test", "demo_id": "for_bigger_fun"},
    )
    assert create_res.status_code == 202
    job_id = create_res.json()["job_id"]

    # Before analysis artifacts exist -> 409 Conflict
    pre_solve = await harness.client.post(
        f"/api/v1/jobs/{job_id}/edl/solve",
        headers=headers,
        json={
            "target_aspect": "9:16",
            "segment": {
                "segment_id": "seg_0001",
                "shot_id": "shot_0001",
                "start_frame": 0,
                "end_frame": 48,
                "start_time": 0.0,
                "end_time": 2.0,
                "framing_mode": "STATIC_CENTER",
            },
        },
    )
    assert pre_solve.status_code == 409

    await _simulate_analysis_complete(harness, job_id=job_id, tenant_id="tenant-solve")

    # Incomplete split (missing secondary_track_id) -> 422
    bad_split = await harness.client.post(
        f"/api/v1/jobs/{job_id}/edl/solve",
        headers=headers,
        json={
            "target_aspect": "9:16",
            "segment": {
                "segment_id": "seg_0001",
                "shot_id": "shot_0001",
                "start_frame": 0,
                "end_frame": 48,
                "start_time": 0.0,
                "end_time": 2.0,
                "framing_mode": "SPLIT_SCREEN_2UP",
                "primary_track_id": 1,
                "secondary_track_id": None,
            },
        },
    )
    assert bad_split.status_code == 422

    # Valid solves across TRACK_SUBJECT, STATIC_CENTER, FIT_WIDTH_BLUR_PAD, MANUAL_CROP
    modes_payloads: list[dict[str, Any]] = [
        {
            "segment_id": "seg_0001",
            "shot_id": "shot_0001",
            "start_frame": 0,
            "end_frame": 48,
            "start_time": 0.0,
            "end_time": 2.0,
            "framing_mode": "TRACK_SUBJECT",
            "smoothing_preset": "RESPONSIVE",
            "primary_track_id": 1,
        },
        {
            "segment_id": "seg_0001",
            "shot_id": "shot_0001",
            "start_frame": 0,
            "end_frame": 48,
            "start_time": 0.0,
            "end_time": 2.0,
            "framing_mode": "STATIC_CENTER",
            "smoothing_preset": "LOCKED",
        },
        {
            "segment_id": "seg_0001",
            "shot_id": "shot_0001",
            "start_frame": 0,
            "end_frame": 48,
            "start_time": 0.0,
            "end_time": 2.0,
            "framing_mode": "FIT_WIDTH_BLUR_PAD",
            "smoothing_preset": "LOCKED",
        },
        {
            "segment_id": "seg_0001",
            "shot_id": "shot_0001",
            "start_frame": 0,
            "end_frame": 48,
            "start_time": 0.0,
            "end_time": 2.0,
            "framing_mode": "MANUAL_CROP",
            "smoothing_preset": "LOCKED",
            "manual_keyframes": [
                {"frame_idx": 0, "time_sec": 0.0, "cx": 0.3, "cy": 0.5, "zoom": 1.2}
            ],
        },
    ]

    results = []
    for seg_patch in modes_payloads:
        res = await harness.client.post(
            f"/api/v1/jobs/{job_id}/edl/solve",
            headers=headers,
            json={"target_aspect": "9:16", "segment": seg_patch},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["segment_id"] == "seg_0001"
        assert len(body["preview_path"]) == 48
        results.append(body["preview_path"])

    track_path, static_path, blur_path, manual_path = results
    assert static_path[0]["cx"] == pytest.approx(0.5, abs=1e-4)
    assert blur_path[0]["w_norm"] == pytest.approx(1.0, abs=1e-4)
    assert manual_path[0]["cx"] == pytest.approx(0.3, abs=1e-4)
    assert track_path[0]["cx"] != pytest.approx(manual_path[0]["cx"], abs=0.05)

    # Verify solving did NOT bump active_edl_version or write edl_v2.json
    detail = (await harness.client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()
    assert detail["active_edl_version"] == 1
    assert harness.storage.read_json(f"artifacts/{job_id}/edl_v2.json") is None


@pytest.mark.api
async def test_put_edl_preserves_needs_review_copies_split_metadata_and_updates_clipping(
    harness: _AppHarness,
) -> None:
    headers = {"X-Dev-Tenant-Id": "tenant-review"}
    create_res = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={"source_type": "DEMO", "title": "Review Queue Test", "demo_id": "for_bigger_fun"},
    )
    assert create_res.status_code == 202
    job_id = create_res.json()["job_id"]

    # Seed manifest/registry/plan with wide clipped subject (shot_0001) and clean subject
    manifest, registry, plan = _sample_artifacts(job_id)
    wide_track = registry.tracks[0].model_copy(
        update={
            "frames": [
                TrackFrame(
                    frame_idx=0,
                    time_sec=0.0,
                    bbox=NormalizedBox(x_min=0.10, y_min=0.15, x_max=0.90, y_max=0.80),
                ),
                TrackFrame(
                    frame_idx=47,
                    time_sec=1.958,
                    bbox=NormalizedBox(x_min=0.10, y_min=0.15, x_max=0.90, y_max=0.80),
                ),
            ]
        }
    )
    registry = registry.model_copy(update={"tracks": [wide_track, registry.tracks[1]]})
    flagged_seg0 = plan.segments[0].model_copy(
        update={
            "confidence": 0.62,
            "needs_review": True,
            "review_reasons": ["director_flagged_review", "subject_clipped"],
            "rationale": "Wide two-person frame.",
        }
    )
    plan = plan.model_copy(update={"segments": [flagged_seg0, plan.segments[1]]})

    man_path = f"artifacts/{job_id}/media_manifest.json"
    reg_path = f"artifacts/{job_id}/track_registry.json"
    edl_path = f"artifacts/{job_id}/edl_v1.json"
    harness.storage.write_json(man_path, manifest.model_dump(mode="json"))
    harness.storage.write_json(reg_path, registry.model_dump(mode="json"))
    harness.storage.write_json(edl_path, plan.model_dump(mode="json"))

    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.transition_status(
            job_id,
            "tenant-review",
            expected_status=JobStatus.QUEUED_ANALYSIS,
            new_status=JobStatus.ANALYZING,
            stage="STAGE_0_PROBE",
            progress_pct=30,
            message="Probing source.",
            media_manifest_gcs=f"gs://fsa-smart-crop/{man_path}",
            duration_sec=manifest.media.duration_sec,
        )
        await repo.save_edl_version(
            job_id,
            "tenant-review",
            expected_edl_version=0,
            author_type="SYSTEM",
            author_id="gemini-helium",
            edl_gcs_uri=f"gs://fsa-smart-crop/{edl_path}",
            edl_summary={"segment_count": 2},
        )
        await repo.transition_status(
            job_id,
            "tenant-review",
            expected_status=JobStatus.ANALYZING,
            new_status=JobStatus.AWAITING_AUDIT,
            stage="AWAITING_AUDIT",
            progress_pct=100,
            message="Ready for review.",
            track_registry_gcs=f"gs://fsa-smart-crop/{reg_path}",
        )

    # 1. Approve seg_0001 (reviewed=True) -> needs_review stays True so count survives reload
    put_v2 = await harness.client.put(
        f"/api/v1/jobs/{job_id}/edl",
        headers={**headers, "If-Match": '"v1"'},
        json={
            "smoothing_preset": "CINEMATIC",
            "wide_fallback": "FIT_WIDTH_BLUR_PAD",
            "target_aspect": "9:16",
            "segments": [
                {
                    "segment_id": "seg_0001",
                    "shot_id": "shot_0001",
                    "start_frame": 0,
                    "end_frame": 48,
                    "start_time": 0.0,
                    "end_time": 2.0,
                    "framing_mode": "TRACK_SUBJECT",
                    "smoothing_preset": "CINEMATIC",
                    "primary_track_id": 1,
                    "reviewed": True,
                },
                {
                    "segment_id": "seg_0002",
                    "shot_id": "shot_0002",
                    "start_frame": 48,
                    "end_frame": 96,
                    "start_time": 2.0,
                    "end_time": 4.0,
                    "framing_mode": "FIT_WIDTH_BLUR_PAD",
                    "smoothing_preset": "LOCKED",
                    "reviewed": False,
                },
            ],
        },
    )
    assert put_v2.status_code == 200
    seg0_v2 = put_v2.json()["edl"]["segments"][0]
    assert seg0_v2["reviewed"] is True
    assert seg0_v2["needs_review"] is True
    assert "director_flagged_review" in seg0_v2["review_reasons"]
    assert "subject_clipped" in seg0_v2["review_reasons"]

    # 2. Switch seg_0001 to FIT_WIDTH_BLUR_PAD AND split shot_0001 into two segments ->
    #    a) subject_clipped is cleared on both halves
    #    b) new split segment inherits confidence, needs_review, review_reasons, and rationale
    put_v3 = await harness.client.put(
        f"/api/v1/jobs/{job_id}/edl",
        headers={**headers, "If-Match": '"v2"'},
        json={
            "smoothing_preset": "CINEMATIC",
            "wide_fallback": "FIT_WIDTH_BLUR_PAD",
            "target_aspect": "9:16",
            "segments": [
                {
                    "segment_id": "seg_0001",
                    "shot_id": "shot_0001",
                    "start_frame": 0,
                    "end_frame": 24,
                    "start_time": 0.0,
                    "end_time": 1.0,
                    "framing_mode": "FIT_WIDTH_BLUR_PAD",
                    "smoothing_preset": "LOCKED",
                    "reviewed": True,
                },
                {
                    "segment_id": "seg_0001_split_b",
                    "shot_id": "shot_0001",
                    "start_frame": 24,
                    "end_frame": 48,
                    "start_time": 1.0,
                    "end_time": 2.0,
                    "framing_mode": "FIT_WIDTH_BLUR_PAD",
                    "smoothing_preset": "LOCKED",
                    "reviewed": False,
                },
                {
                    "segment_id": "seg_0002",
                    "shot_id": "shot_0002",
                    "start_frame": 48,
                    "end_frame": 96,
                    "start_time": 2.0,
                    "end_time": 4.0,
                    "framing_mode": "FIT_WIDTH_BLUR_PAD",
                    "smoothing_preset": "LOCKED",
                    "reviewed": False,
                },
            ],
        },
    )
    assert put_v3.status_code == 200
    segs_v3 = put_v3.json()["edl"]["segments"]
    assert len(segs_v3) == 3
    first_half, split_half = segs_v3[0], segs_v3[1]
    assert "subject_clipped" not in first_half["review_reasons"]
    assert first_half["needs_review"] is True
    assert first_half["reviewed"] is True
    assert split_half["confidence"] == pytest.approx(0.62)
    assert split_half["needs_review"] is True
    assert "director_flagged_review" in split_half["review_reasons"]
    assert "subject_clipped" not in split_half["review_reasons"]
    assert split_half["rationale"] == "Wide two-person frame."

    # 3. Switching split_half back to TRACK_SUBJECT on the wide subject re-adds subject_clipped
    put_v4 = await harness.client.put(
        f"/api/v1/jobs/{job_id}/edl",
        headers={**headers, "If-Match": '"v3"'},
        json={
            "smoothing_preset": "CINEMATIC",
            "wide_fallback": "FIT_WIDTH_BLUR_PAD",
            "target_aspect": "9:16",
            "segments": [
                {
                    "segment_id": "seg_0001",
                    "shot_id": "shot_0001",
                    "start_frame": 0,
                    "end_frame": 24,
                    "start_time": 0.0,
                    "end_time": 1.0,
                    "framing_mode": "FIT_WIDTH_BLUR_PAD",
                    "smoothing_preset": "LOCKED",
                    "reviewed": True,
                },
                {
                    "segment_id": "seg_0001_split_b",
                    "shot_id": "shot_0001",
                    "start_frame": 24,
                    "end_frame": 48,
                    "start_time": 1.0,
                    "end_time": 2.0,
                    "framing_mode": "TRACK_SUBJECT",
                    "smoothing_preset": "CINEMATIC",
                    "primary_track_id": 1,
                    "reviewed": False,
                },
                {
                    "segment_id": "seg_0002",
                    "shot_id": "shot_0002",
                    "start_frame": 48,
                    "end_frame": 96,
                    "start_time": 2.0,
                    "end_time": 4.0,
                    "framing_mode": "FIT_WIDTH_BLUR_PAD",
                    "smoothing_preset": "LOCKED",
                    "reviewed": False,
                },
            ],
        },
    )
    assert put_v4.status_code == 200
    assert "subject_clipped" in put_v4.json()["edl"]["segments"][1]["review_reasons"]


@pytest.mark.api
async def test_contact_sheets_lazy_build_and_423_shot_signing_cap(
    harness: _AppHarness,
) -> None:
    import io
    import zipfile
    from unittest.mock import patch

    from PIL import Image

    headers = {"X-Dev-Tenant-Id": "tenant-sheets"}
    create_res = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={"source_type": "DEMO", "title": "423 Shot Broadcast", "demo_id": "for_bigger_fun"},
    )
    assert create_res.status_code == 202
    job_id = create_res.json()["job_id"]

    shot_count = 423
    fps = 24
    media = MediaProfile(
        source_codec="h264",
        coded_width=1280,
        coded_height=720,
        display_width=1280,
        display_height=720,
        source_fps_avg="24/1",
        target_fps_num=fps,
        target_fps_den=1,
        duration_sec=float(shot_count),
        total_frames=shot_count * fps,
        pix_fmt="yuv420p",
    )

    sample_jpg_buf = io.BytesIO()
    Image.new("RGB", (64, 36), (40, 120, 200)).save(sample_jpg_buf, format="JPEG", quality=75)
    sample_jpg = sample_jpg_buf.getvalue()

    shots: list[ShotSegment] = []
    decisions: list[ShotDecision] = []
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_STORED) as zf:
        for i in range(shot_count):
            sid = f"shot_{i + 1:04d}"
            sf = i * fps
            ef = (i + 1) * fps
            shots.append(
                ShotSegment(
                    shot_id=sid,
                    start_frame=sf,
                    end_frame=ef,
                    start_time=float(i),
                    end_time=float(i + 1),
                    # Even if legacy som_keyframe_gcs_uri is present, sheets must prevent 423 signs
                    som_keyframe_gcs_uri=f"gs://fsa-smart-crop/artifacts/{job_id}/thumbs/{sid}.jpg",
                )
            )
            decisions.append(
                ShotDecision(
                    segment_id=f"seg_{i + 1:04d}",
                    shot_id=sid,
                    start_frame=sf,
                    end_frame=ef,
                    start_time=float(i),
                    end_time=float(i + 1),
                    framing_mode=FramingMode.STATIC_CENTER,
                )
            )
            zf.writestr(f"{sid}.jpg", sample_jpg)

    midpoints_path = f"artifacts/{job_id}/midpoints.zip"
    man_path = f"artifacts/{job_id}/media_manifest.json"
    reg_path = f"artifacts/{job_id}/track_registry.json"
    edl_path = f"artifacts/{job_id}/edl_v1.json"

    manifest = MediaManifest(
        job_id=job_id,
        media=media,
        shots=shots,
        midpoints_archive_gcs_uri=f"gs://fsa-smart-crop/{midpoints_path}",
    )
    registry = TrackRegistry(job_id=job_id, media=media, shots=shots, tracks=[])
    plan = FramingPlan(job_id=job_id, edl_version=1, segments=decisions)

    harness.storage.seed_object(midpoints_path, zbuf.getvalue())
    harness.storage.write_json(man_path, manifest.model_dump(mode="json"))
    harness.storage.write_json(reg_path, registry.model_dump(mode="json"))
    harness.storage.write_json(edl_path, plan.model_dump(mode="json"))

    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.transition_status(
            job_id,
            "tenant-sheets",
            expected_status=JobStatus.QUEUED_ANALYSIS,
            new_status=JobStatus.ANALYZING,
            stage="STAGE_0_PROBE",
            progress_pct=30,
            message="Probing.",
            media_manifest_gcs=f"gs://fsa-smart-crop/{man_path}",
            duration_sec=media.duration_sec,
        )
        await repo.save_edl_version(
            job_id,
            "tenant-sheets",
            expected_edl_version=0,
            author_type="SYSTEM",
            author_id="gemini-helium",
            edl_gcs_uri=f"gs://fsa-smart-crop/{edl_path}",
            edl_summary={"segment_count": shot_count},
        )
        await repo.transition_status(
            job_id,
            "tenant-sheets",
            expected_status=JobStatus.ANALYZING,
            new_status=JobStatus.AWAITING_AUDIT,
            stage="AWAITING_AUDIT",
            progress_pct=100,
            message="Ready for review.",
            track_registry_gcs=f"gs://fsa-smart-crop/{reg_path}",
        )

    orig_sign = harness.storage.sign_read_url
    with patch.object(harness.storage, "sign_read_url", wraps=orig_sign) as sign_spy:
        res1 = await harness.client.get(f"/api/v1/jobs/{job_id}/edl", headers=headers)
        assert res1.status_code == 200
        body1 = res1.json()
        assert len(body1["thumbnail_sheets"]) == 5
        assert len(body1["shot_thumbnail_tiles"]) == 423
        assert body1["signed_thumbnails"] == {}
        # 1 source video URL + 5 contact sheet URLs = 6 total (<= 5 sheet signatures!)
        sheet_calls = [c for c in sign_spy.call_args_list if "contact_sheet_" in str(c.args[0])]
        assert len(sheet_calls) == 5
        assert sign_spy.call_count == 6

    # Verify sheets and updated manifest were persisted
    for idx in range(5):
        sheet_bytes = harness.storage.read_bytes(f"artifacts/{job_id}/contact_sheet_{idx}.jpg")
        assert sheet_bytes is not None and sheet_bytes.startswith(b"\xff\xd8")
    updated_manifest = harness.storage.read_json(man_path)
    assert updated_manifest is not None
    assert len(updated_manifest["contact_sheets"]) == 5

    # Second open signs only the 5 cached sheets + 1 source video without rebuilding
    with patch.object(harness.storage, "sign_read_url", wraps=orig_sign) as sign_spy_2:
        res2 = await harness.client.get(f"/api/v1/jobs/{job_id}/edl", headers=headers)
        assert res2.status_code == 200
        assert len(res2.json()["thumbnail_sheets"]) == 5
        assert len(res2.json()["shot_thumbnail_tiles"]) == 423
        assert sign_spy_2.call_count == 6


@pytest.mark.api
async def test_demos_thumbnail_url_generation_and_caching(
    harness: _AppHarness, tmp_path: Path
) -> None:
    import asyncio
    import io
    import subprocess

    from PIL import Image

    headers = {"X-Dev-Tenant-Id": "tenant-demo-thumbs"}

    # Generate a real 1-second colored synthetic MP4 and seed it in storage
    sample_mp4 = tmp_path / "ForBiggerFun.mp4"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=#336699:s=640x360:r=24:d=1.0",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(sample_mp4),
        ],
        check=True,
    )
    harness.storage.seed_object("sample/ForBiggerFun.mp4", sample_mp4.read_bytes())

    demos_res = await harness.client.get("/api/v1/demos", headers=headers)
    assert demos_res.status_code == 200
    assert "gs://" not in demos_res.text
    demos = demos_res.json()["demos"]
    assert len(demos) >= 1
    for demo in demos:
        assert demo["thumbnail_url"] == f"/api/v1/demos/{demo['demo_id']}/thumbnail"

    # First fetch extracts a real JPEG poster and caches sample/.posters/for_bigger_fun.jpg
    thumb_res = await harness.client.get("/api/v1/demos/for_bigger_fun/thumbnail", headers=headers)
    assert thumb_res.status_code == 200
    assert thumb_res.headers["content-type"] == "image/jpeg"
    assert thumb_res.headers["cache-control"] == "private, max-age=3600"
    assert thumb_res.content.startswith(b"\xff\xd8")
    with Image.open(io.BytesIO(thumb_res.content)) as img:
        assert img.width > 0 and img.height > 0

    cached = harness.storage.read_bytes("sample/.posters/for_bigger_fun.jpg")
    assert cached == thumb_res.content

    # Unknown or traversal demo_id returns 404
    assert (
        await harness.client.get("/api/v1/demos/nonexistent_clip/thumbnail", headers=headers)
    ).status_code == 404


@pytest.mark.api
async def test_utc_timezone_serialization_and_clean_event_messages(
    harness: _AppHarness,
) -> None:
    headers = {"X-Dev-Tenant-Id": "tenant-utc"}

    def _assert_utc_iso(value: str | None) -> None:
        assert value is not None
        assert value.endswith("Z") or value.endswith("+00:00"), f"Not UTC ISO: {value!r}"

    create_res = await harness.client.post(
        "/api/v1/jobs",
        headers=headers,
        json={"source_type": "DEMO", "title": "UTC Test", "demo_id": "for_bigger_fun"},
    )
    assert create_res.status_code == 202
    job_id = create_res.json()["job_id"]
    await _simulate_analysis_complete(harness, job_id=job_id, tenant_id="tenant-utc")

    # Trigger and complete a render so render_run timestamps are exercised too
    r_res = await harness.client.post(
        f"/api/v1/jobs/{job_id}/render",
        headers={**headers, "Idempotency-Key": "utc-render-1"},
        json={"edl_version": 1, "target_aspect": "9:16", "smoothing_preset": "CINEMATIC"},
    )
    assert r_res.status_code == 202
    run_id = r_res.json()["render_run_id"]
    async with harness.session_factory() as session:
        repo = JobRepository(session)
        await repo.complete_render_run(
            job_id,
            "tenant-utc",
            run_id,
            output_gcs_uri=f"gs://fsa-smart-crop/outputs/tenant-utc/{job_id}/{run_id}/final.mp4",
            output_bytes=1024,
            codec_summary={"video": "h264", "audio": "aac", "width": 1080, "height": 1920},
            duration_ms=2500,
        )

    # 1. GET /jobs
    list_body = (await harness.client.get("/api/v1/jobs", headers=headers)).json()
    _assert_utc_iso(list_body["items"][0]["created_at"])
    _assert_utc_iso(list_body["items"][0]["updated_at"])

    # 2. GET /jobs/{id}
    detail = (await harness.client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()
    _assert_utc_iso(detail["created_at"])
    _assert_utc_iso(detail["updated_at"])
    _assert_utc_iso(detail["latest_render_run"]["created_at"])
    _assert_utc_iso(detail["latest_render_run"]["completed_at"])

    # 3. GET /jobs/{id}/edl & /download
    edl_body = (await harness.client.get(f"/api/v1/jobs/{job_id}/edl", headers=headers)).json()
    _assert_utc_iso(edl_body["expires_at"])
    dl_body = (await harness.client.get(f"/api/v1/jobs/{job_id}/download", headers=headers)).json()
    _assert_utc_iso(dl_body["expires_at"])

    # 4. GET /jobs/{id}/events -> UTC timestamps, QUEUED_ANALYSIS present, zero raw jargon
    sse = await harness.client.get(f"/api/v1/jobs/{job_id}/events?once=true", headers=headers)
    assert sse.status_code == 200
    events, _ = _parse_sse_events(sse.text)
    queued_events = [ev for ev in events if ev["data"]["status"] == "QUEUED_ANALYSIS"]
    assert len(queued_events) >= 1
    for ev in events:
        _assert_utc_iso(ev["data"]["created_at"])
        msg = ev["data"]["message"]
        assert "HITL" not in msg
        assert "Air Gap" not in msg
        assert "EDL" not in msg
