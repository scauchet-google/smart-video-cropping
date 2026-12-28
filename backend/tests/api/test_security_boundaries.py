from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
import yaml
from pydantic import ValidationError

from app.core.config import Settings
from app.db.repository import JobRepository
from app.db.session import create_engine_for_url, create_session_factory, init_db
from app.main import create_app
from app.models.contracts import (
    BillingTier,
    ContentPreset,
    FramingMode,
    FramingPlan,
    JobStatus,
    MediaManifest,
    MediaProfile,
    ShotDecision,
    ShotSegment,
    SmoothingPreset,
    TargetAspect,
    TrackRegistry,
)
from app.services.gcs_signer import InMemoryStorageService
from app.services.orchestrator import CloudWorkflowsOrchestrator, InMemoryRecordingOrchestrator

BACKEND_ROOT = Path(__file__).resolve().parents[2]
VALID_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 512)
VALID_WEBM_BYTES = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01" + (b"\x00" * 512)


def _b64url(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _fake_jwt(header: dict[str, Any], payload: dict[str, Any], sig: str = "sig") -> str:
    return f"{_b64url(header)}.{_b64url(payload)}.{sig}"


async def _make_test_app(
    tmp_path: Path,
    *,
    settings: Settings,
    storage: InMemoryStorageService | None = None,
    orchestrator: InMemoryRecordingOrchestrator | None = None,
) -> tuple[Any, Any, InMemoryStorageService, InMemoryRecordingOrchestrator, Any]:
    engine = create_engine_for_url(settings.database_url)
    await init_db(engine)
    session_factory = create_session_factory(engine)
    st = storage or InMemoryStorageService(
        bucket_name=settings.gcs_bucket,
        max_upload_bytes=settings.max_upload_bytes,
    )
    orch = orchestrator or InMemoryRecordingOrchestrator()
    app = create_app(settings, storage=st, orchestrator=orch, session_factory=session_factory)
    return app, engine, st, orch, session_factory


@pytest.mark.api
def test_settings_fail_closed_in_prod_and_wildcard_cors() -> None:
    with pytest.raises(ValidationError):
        Settings(environment="prod", auth_mode="dev_bypass")
    with pytest.raises(ValidationError):
        Settings(environment="prod", auth_mode="iap", iap_audience="")
    with pytest.raises(ValidationError):
        Settings(environment="prod", auth_mode="oidc", oidc_audience="")
    with pytest.raises(ValidationError):
        Settings(allowed_origins=["*"])


@pytest.mark.api
async def test_iap_auth_rejects_missing_alg_none_wrong_alg_expired_and_accepts_valid_es256(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        environment="prod",
        auth_mode="iap",
        iap_audience="/projects/123/global/backendServices/456",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'iap.db'}",
    )
    app, engine, _, _, _ = await _make_test_app(tmp_path, settings=settings)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            # 1. Missing IAP header -> 401
            assert (await client.get("/api/v1/demos")).status_code == 401
            assert (await client.get("/api/v1/demos/for_bigger_fun/thumbnail")).status_code == 401
            assert (await client.get("/api/v1/jobs")).status_code == 401

            # 2. alg: none -> 401
            alg_none = _fake_jwt(
                {"alg": "none", "typ": "JWT"},
                {"sub": "u1", "exp": int(time.time()) + 3600},
            )
            assert (
                await client.get("/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": alg_none})
            ).status_code == 401

            # 3. Wrong alg (RS256/HS256 instead of hardcoded ES256) -> 401
            for bad_alg in ("HS256", "RS256", ""):
                tok = _fake_jwt(
                    {"alg": bad_alg, "typ": "JWT"},
                    {"sub": "u1", "exp": int(time.time()) + 3600},
                )
                res = await client.get("/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": tok})
                assert res.status_code == 401

            # 4. Malformed JWT -> 401
            assert (
                await client.get("/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": "not-a-jwt"})
            ).status_code == 401

            # 5. Expired ES256 claims -> 401
            es256_tok = _fake_jwt({"alg": "ES256", "typ": "JWT"}, {"sub": "u1"})
            monkeypatch.setattr(
                "app.core.auth.google_id_token.verify_token",
                lambda *_a, **_kw: {
                    "iss": "https://cloud.google.com/iap",
                    "sub": "accounts.google.com:123",
                    "email": "alice@corp.example",
                    "hd": "corp.example",
                    "exp": int(time.time()) - 10,
                },
            )
            assert (
                await client.get("/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": es256_tok})
            ).status_code == 401

            # 6. Wrong issuer -> 401
            monkeypatch.setattr(
                "app.core.auth.google_id_token.verify_token",
                lambda *_a, **_kw: {
                    "iss": "https://evil.example",
                    "sub": "accounts.google.com:123",
                    "exp": int(time.time()) + 600,
                },
            )
            assert (
                await client.get("/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": es256_tok})
            ).status_code == 401

            # 7. Valid ES256 IAP claims -> 200
            monkeypatch.setattr(
                "app.core.auth.google_id_token.verify_token",
                lambda *_a, **_kw: {
                    "iss": "https://cloud.google.com/iap",
                    "sub": "accounts.google.com:123",
                    "email": "alice@corp.example",
                    "hd": "corp.example",
                    "exp": int(time.time()) + 600,
                },
            )
            ok = await client.get("/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": es256_tok})
            assert ok.status_code == 200
    finally:
        await engine.dispose()


@pytest.mark.api
async def test_iap_real_es256_jwk_verification_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the real google-auth + PyJWT + cryptography ES256 JWK code path."""
    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec

    private_key = ec.generate_private_key(ec.SECP256R1())
    pub_numbers = private_key.public_key().public_numbers()

    def _coord(val: int) -> str:
        return base64.urlsafe_b64encode(val.to_bytes(32, "big")).decode("ascii").rstrip("=")

    jwk_set = {
        "keys": [
            {
                "kty": "EC",
                "crv": "P-256",
                "alg": "ES256",
                "use": "sig",
                "kid": "test-iap-kid",
                "x": _coord(pub_numbers.x),
                "y": _coord(pub_numbers.y),
            }
        ]
    }
    monkeypatch.setattr("google.oauth2.id_token._fetch_certs", lambda *_a, **_kw: jwk_set)

    expected_aud = "/projects/123456789/locations/europe-west1/services/smart-crop-studio"
    settings = Settings(
        environment="prod",
        auth_mode="iap",
        iap_audience=expected_aud,
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'iap_real.db'}",
    )
    app, engine, _, _, _ = await _make_test_app(tmp_path, settings=settings)

    now = int(time.time())
    valid_token = jwt.encode(
        {
            "iss": "https://cloud.google.com/iap",
            "aud": expected_aud,
            "sub": "accounts.google.com:987654321",
            "email": "editor@corp.example",
            "hd": "corp.example",
            "iat": now - 10,
            "exp": now + 600,
        },
        private_key,
        algorithm="ES256",
        headers={"kid": "test-iap-kid"},
    )
    wrong_aud_token = jwt.encode(
        {
            "iss": "https://cloud.google.com/iap",
            "aud": "/projects/123456789/locations/europe-west1/services/other-service",
            "sub": "accounts.google.com:987654321",
            "iat": now - 10,
            "exp": now + 600,
        },
        private_key,
        algorithm="ES256",
        headers={"kid": "test-iap-kid"},
    )
    other_key = ec.generate_private_key(ec.SECP256R1())
    bad_sig_token = jwt.encode(
        {
            "iss": "https://cloud.google.com/iap",
            "aud": expected_aud,
            "sub": "accounts.google.com:987654321",
            "iat": now - 10,
            "exp": now + 600,
        },
        other_key,
        algorithm="ES256",
        headers={"kid": "test-iap-kid"},
    )

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            ok = await client.get(
                "/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": valid_token}
            )
            assert ok.status_code == 200

            bad_aud = await client.get(
                "/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": wrong_aud_token}
            )
            assert bad_aud.status_code == 401

            bad_sig = await client.get(
                "/api/v1/demos", headers={"X-Goog-IAP-JWT-Assertion": bad_sig_token}
            )
            assert bad_sig.status_code == 401
    finally:
        await engine.dispose()


@pytest.mark.api
async def test_oidc_auth_enforces_rs256_exp_and_issuer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        environment="prod",
        auth_mode="oidc",
        oidc_audience="https://smartcrop.example",
        oidc_issuer="https://accounts.google.com",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'oidc.db'}",
    )
    app, engine, _, _, _ = await _make_test_app(tmp_path, settings=settings)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            assert (await client.get("/api/v1/demos")).status_code == 401
            assert (
                await client.get("/api/v1/demos", headers={"Authorization": "Basic abc"})
            ).status_code == 401

            for bad_alg in ("none", "HS256", "ES256"):
                tok = _fake_jwt({"alg": bad_alg}, {"sub": "u1"})
                res = await client.get("/api/v1/demos", headers={"Authorization": f"Bearer {tok}"})
                assert res.status_code == 401

            rs256_tok = _fake_jwt({"alg": "RS256"}, {"sub": "u1"})
            monkeypatch.setattr(
                "app.core.auth.google_id_token.verify_oauth2_token",
                lambda *_a, **_kw: {
                    "iss": "https://accounts.google.com",
                    "sub": "user-42",
                    "email": "bob@acme.example",
                    "hd": "acme.example",
                    "exp": int(time.time()) - 5,
                },
            )
            assert (
                await client.get("/api/v1/demos", headers={"Authorization": f"Bearer {rs256_tok}"})
            ).status_code == 401

            monkeypatch.setattr(
                "app.core.auth.google_id_token.verify_oauth2_token",
                lambda *_a, **_kw: {
                    "iss": "https://accounts.google.com",
                    "sub": "user-42",
                    "email": "bob@acme.example",
                    "hd": "acme.example",
                    "exp": int(time.time()) + 600,
                },
            )
            ok = await client.get("/api/v1/demos", headers={"Authorization": f"Bearer {rs256_tok}"})
            assert ok.status_code == 200
    finally:
        await engine.dispose()


@pytest.mark.api
async def test_cross_tenant_isolation_returns_404_on_every_job_route(tmp_path: Path) -> None:
    settings = Settings(
        environment="local",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'tenants.db'}",
    )
    app, engine, storage, _, session_factory = await _make_test_app(tmp_path, settings=settings)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            headers_a = {"X-Dev-Tenant-Id": "tenant-a"}
            headers_b = {"X-Dev-Tenant-Id": "tenant-b"}

            create = await client.post(
                "/api/v1/jobs",
                headers=headers_a,
                json={
                    "source_type": "DEMO",
                    "title": "Tenant A Secret",
                    "demo_id": "for_bigger_fun",
                },
            )
            assert create.status_code == 202
            job_id = create.json()["job_id"]

            # Seed minimal EDL/manifest so tenant-a has full artifacts
            media = MediaProfile(
                source_codec="h264",
                coded_width=1280,
                coded_height=720,
                display_width=1280,
                display_height=720,
                source_fps_avg="24/1",
                target_fps_num=24,
                duration_sec=2.0,
                total_frames=48,
                pix_fmt="yuv420p",
            )
            shot = ShotSegment(
                shot_id="shot_0001", start_frame=0, end_frame=48, start_time=0.0, end_time=2.0
            )
            storage.write_json(
                f"artifacts/{job_id}/media_manifest.json",
                MediaManifest(job_id=job_id, media=media, shots=[shot]).model_dump(mode="json"),
            )
            storage.write_json(
                f"artifacts/{job_id}/track_registry.json",
                TrackRegistry(job_id=job_id, media=media, shots=[shot]).model_dump(mode="json"),
            )
            storage.write_json(
                f"artifacts/{job_id}/edl_v1.json",
                FramingPlan(
                    job_id=job_id,
                    segments=[
                        ShotDecision(
                            segment_id="seg_0001",
                            shot_id="shot_0001",
                            start_frame=0,
                            end_frame=48,
                            start_time=0.0,
                            end_time=2.0,
                            framing_mode=FramingMode.STATIC_CENTER,
                        )
                    ],
                ).model_dump(mode="json"),
            )
            async with session_factory() as session:
                repo = JobRepository(session)
                await repo.transition_status(
                    job_id,
                    "tenant-a",
                    new_status=JobStatus.ANALYZING,
                    stage="S0",
                    message="s0",
                    media_manifest_gcs=f"gs://fsa-smart-crop/artifacts/{job_id}/media_manifest.json",
                )
                await repo.save_edl_version(
                    job_id,
                    "tenant-a",
                    expected_edl_version=0,
                    author_type="SYSTEM",
                    author_id="gemini-4-hydrogen",
                    edl_gcs_uri=f"gs://fsa-smart-crop/artifacts/{job_id}/edl_v1.json",
                    edl_summary={},
                )
                await repo.transition_status(
                    job_id,
                    "tenant-a",
                    new_status=JobStatus.AWAITING_AUDIT,
                    stage="S2",
                    message="ready",
                    track_registry_gcs=f"gs://fsa-smart-crop/artifacts/{job_id}/track_registry.json",
                )

            # Tenant B list sees zero items
            list_b = await client.get("/api/v1/jobs", headers=headers_b)
            assert list_b.status_code == 200
            assert list_b.json()["items"] == []

            # Every single job-scoped endpoint MUST return 404 (NEVER 403) to Tenant B
            probes = [
                client.get(f"/api/v1/jobs/{job_id}", headers=headers_b),
                client.get(f"/api/v1/jobs/{job_id}/thumbnail", headers=headers_b),
                client.post(f"/api/v1/jobs/{job_id}/upload-complete", headers=headers_b, json={}),
                client.get(f"/api/v1/jobs/{job_id}/edl", headers=headers_b),
                client.post(
                    f"/api/v1/jobs/{job_id}/edl/solve",
                    headers=headers_b,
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
                ),
                client.put(
                    f"/api/v1/jobs/{job_id}/edl",
                    headers={**headers_b, "If-Match": '"v1"'},
                    json={
                        "smoothing_preset": "LOCKED",
                        "wide_fallback": "STATIC_CENTER",
                        "target_aspect": "9:16",
                        "segments": [
                            {
                                "segment_id": "seg_0001",
                                "shot_id": "shot_0001",
                                "start_frame": 0,
                                "end_frame": 48,
                                "start_time": 0.0,
                                "end_time": 2.0,
                                "framing_mode": "STATIC_CENTER",
                            }
                        ],
                    },
                ),
                client.post(
                    f"/api/v1/jobs/{job_id}/render",
                    headers={**headers_b, "Idempotency-Key": "steal-1"},
                    json={"edl_version": 1},
                ),
                client.get(f"/api/v1/jobs/{job_id}/download", headers=headers_b),
                client.get(f"/api/v1/jobs/{job_id}/events?once=true", headers=headers_b),
                client.post(f"/api/v1/jobs/{job_id}/retry", headers=headers_b),
                client.post(f"/api/v1/jobs/{job_id}/cancel", headers=headers_b),
                client.delete(f"/api/v1/jobs/{job_id}", headers=headers_b),
            ]
            for coro in probes:
                resp = await coro
                assert resp.status_code == 404, f"Expected 404, got {resp.status_code}: {resp.text}"
    finally:
        await engine.dispose()


@pytest.mark.api
async def test_ssrf_extra_forbid_upload_quotas_and_magic_bytes(tmp_path: Path) -> None:
    settings = Settings(
        environment="local",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'ssrf.db'}",
        max_upload_bytes=2048,
        max_active_jobs_per_tenant=2,
    )
    app, engine, storage, _, _ = await _make_test_app(tmp_path, settings=settings)
    headers = {"X-Dev-Tenant-Id": "tenant-sec"}

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            # 1. SSRF / arbitrary gs:// or video_url fields rejected with 422 (extra="forbid")
            ssrf_1 = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "source_type": "DEMO",
                    "title": "SSRF",
                    "demo_id": "for_bigger_fun",
                    "source_gcs_uri": "gs://attacker-bucket/payload.mp4",
                },
            )
            assert ssrf_1.status_code == 422

            ssrf_2 = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "source_type": "DEMO",
                    "title": "Metadata SSRF",
                    "demo_id": "for_bigger_fun",
                    "video_url": "http://169.254.169.254/computeMetadata/v1/",
                },
            )
            assert ssrf_2.status_code == 422

            # Unsupported MIME rejected with 422
            bad_mime = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "source_type": "UPLOAD",
                    "title": "HTML",
                    "filename": "index.html",
                    "content_type": "text/html",
                    "size_bytes": 100,
                },
            )
            assert bad_mime.status_code == 422

            # Exceeding max_upload_bytes returns 413
            too_big = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "source_type": "UPLOAD",
                    "title": "Too Large",
                    "filename": "huge.mp4",
                    "content_type": "video/mp4",
                    "size_bytes": 4096,
                },
            )
            assert too_big.status_code == 413

            # Create valid MP4 upload job -> test missing / size mismatch / bad magic bytes
            up1 = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "source_type": "UPLOAD",
                    "title": "Magic Test",
                    "filename": "clip.mp4",
                    "content_type": "video/mp4",
                    "size_bytes": len(VALID_MP4_BYTES),
                },
            )
            assert up1.status_code == 201
            job1 = up1.json()["job_id"]
            obj1 = f"raw/tenant-sec/{job1}/source.mp4"

            # Missing object -> 422
            assert (
                await client.post(f"/api/v1/jobs/{job1}/upload-complete", headers=headers, json={})
            ).status_code == 422

            # Size mismatch -> 422
            storage.seed_object(obj1, VALID_MP4_BYTES[:64])
            assert (
                await client.post(f"/api/v1/jobs/{job1}/upload-complete", headers=headers, json={})
            ).status_code == 422

            # Spoofed HTML bytes of exact declared length -> 422
            storage.seed_object(obj1, b"<html>" + b"A" * (len(VALID_MP4_BYTES) - 6))
            assert (
                await client.post(f"/api/v1/jobs/{job1}/upload-complete", headers=headers, json={})
            ).status_code == 422

            # Create valid WebM upload job -> verify EBML magic bytes pass
            up2 = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={
                    "source_type": "UPLOAD",
                    "title": "WebM Test",
                    "filename": "clip.webm",
                    "content_type": "video/webm",
                    "size_bytes": len(VALID_WEBM_BYTES),
                },
            )
            assert up2.status_code == 201
            job2 = up2.json()["job_id"]
            obj2 = f"raw/tenant-sec/{job2}/source.webm"

            # MP4 magic bytes masquerading as WebM -> 422
            storage.seed_object(obj2, VALID_MP4_BYTES[: len(VALID_WEBM_BYTES)])
            assert (
                await client.post(f"/api/v1/jobs/{job2}/upload-complete", headers=headers, json={})
            ).status_code == 422

            # Real WebM EBML header -> 202
            storage.seed_object(obj2, VALID_WEBM_BYTES)
            assert (
                await client.post(f"/api/v1/jobs/{job2}/upload-complete", headers=headers, json={})
            ).status_code == 202

            # Active job concurrency quota (max_active_jobs_per_tenant=2) -> 3rd job returns 429
            up3 = await client.post(
                "/api/v1/jobs",
                headers=headers,
                json={"source_type": "DEMO", "title": "Over Quota", "demo_id": "for_bigger_fun"},
            )
            assert up3.status_code == 429

            # PUT /edl extra="forbid" rejects video_url override
            bad_edl = await client.put(
                f"/api/v1/jobs/{job1}/edl",
                headers={**headers, "If-Match": '"v1"'},
                json={
                    "smoothing_preset": "LOCKED",
                    "wide_fallback": "STATIC_CENTER",
                    "video_url": "gs://evil/hijack.mp4",
                    "segments": [
                        {
                            "segment_id": "seg_0001",
                            "shot_id": "shot_0001",
                            "start_frame": 0,
                            "end_frame": 24,
                            "start_time": 0.0,
                            "end_time": 1.0,
                            "framing_mode": "STATIC_CENTER",
                        }
                    ],
                },
            )
            assert bad_edl.status_code == 422
    finally:
        await engine.dispose()


@pytest.mark.api
async def test_per_tenant_rate_limit_cors_and_security_headers(tmp_path: Path) -> None:
    settings = Settings(
        environment="local",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'rate_cors.db'}",
        rate_limit_rpm=3,
        allowed_origins=["http://localhost:5173"],
    )
    app, engine, _, _, _ = await _make_test_app(tmp_path, settings=settings)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            # 1. Security headers + strict CORS on allowed origin
            ok = await client.get(
                "/api/v1/demos",
                headers={"X-Dev-Tenant-Id": "tenant-rl", "Origin": "http://localhost:5173"},
            )
            assert ok.status_code == 200
            assert ok.headers["x-content-type-options"] == "nosniff"
            assert ok.headers["x-frame-options"] == "DENY"
            assert ok.headers["referrer-policy"] == "no-referrer"
            assert "camera=()" in ok.headers["permissions-policy"]
            assert ok.headers["cache-control"] == "no-store"
            assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"

            # 2. Disallowed CORS origin receives NO Access-Control-Allow-Origin
            evil_cors = await client.get(
                "/api/v1/demos",
                headers={"X-Dev-Tenant-Id": "tenant-rl", "Origin": "https://evil.example"},
            )
            assert evil_cors.status_code == 200
            assert "access-control-allow-origin" not in evil_cors.headers

            # 3. Third request succeeds; fourth request from same tenant hits 429 + Retry-After
            assert (
                await client.get("/api/v1/demos", headers={"X-Dev-Tenant-Id": "tenant-rl"})
            ).status_code == 200
            throttled = await client.get("/api/v1/demos", headers={"X-Dev-Tenant-Id": "tenant-rl"})
            assert throttled.status_code == 429
            assert int(throttled.headers["retry-after"]) >= 1

            # 4. Different tenant is unaffected by tenant-rl rate limit
            other = await client.get("/api/v1/demos", headers={"X-Dev-Tenant-Id": "tenant-other"})
            assert other.status_code == 200
    finally:
        await engine.dispose()


@pytest.mark.api
async def test_workflows_yaml_dockerfile_and_orchestrator_contract_parity() -> None:
    workflows_dir = BACKEND_ROOT / "workflows"
    analysis_path = workflows_dir / "analysis_workflow.yaml"
    render_path = workflows_dir / "render_workflow.yaml"
    dockerfile_path = BACKEND_ROOT / "Dockerfile"

    assert analysis_path.is_file()
    assert render_path.is_file()
    assert dockerfile_path.is_file()

    # 1. Valid YAML, zero quoted "${...}", zero retired Option A tools, --sync-db & mark-failed
    required_args_pattern = re.compile(r"\$\{[^}]*\bargs\.([A-Za-z0-9_]+)\b")
    for wf_path in (analysis_path, render_path):
        raw = wf_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw)
        assert isinstance(parsed, dict) and "main" in parsed
        assert '"${' not in raw and "'${" not in raw
        assert "--sync-db" in raw
        assert "--tenant-id" in raw
        assert "mark-failed" in raw
        lower = raw.lower()
        assert "chirp_3" not in lower
        assert "mediapipe" not in lower
        assert "videointelligence" not in lower

    # 2. Dockerfile multi-stage non-root hardening
    docker_text = dockerfile_path.read_text(encoding="utf-8")
    assert docker_text.count("FROM ") >= 2
    assert "USER 10001:10001" in docker_text
    assert "USER root" not in docker_text
    assert "ffmpeg" in docker_text
    assert "HEALTHCHECK" in docker_text

    # 3. Cross-artifact parity: CloudWorkflowsOrchestrator supplies every required ${args.X}
    fake_client = MagicMock()
    captured_args: dict[str, dict[str, Any]] = {}

    def _capture_exec(*, parent: str, execution: Any) -> Any:
        wf_name = parent.rsplit("/", 1)[-1]
        captured_args[wf_name] = json.loads(execution.argument)
        resp = MagicMock()
        resp.name = f"{parent}/executions/exec-1"
        return resp

    fake_client.create_execution.side_effect = _capture_exec
    orch = CloudWorkflowsOrchestrator(Settings(environment="local"), client=fake_client)
    await orch.start_analysis(
        job_id="job-1",
        tenant_id="tenant-1",
        source_gcs_uri="gs://fsa-smart-crop/raw/tenant-1/job-1/source.mp4",
        preset=ContentPreset.AUTO_DIRECTOR,
        smoothing=SmoothingPreset.CINEMATIC,
        target_aspect=TargetAspect.PORTRAIT_9_16,
        billing_tier=BillingTier.INTERACTIVE,
    )
    await orch.start_render(
        job_id="job-1",
        tenant_id="tenant-1",
        render_run_id="run-1",
        edl_version=1,
        duration_sec=900.0,
        source_gcs_uri="gs://fsa-smart-crop/raw/tenant-1/job-1/source.mp4",
    )

    analysis_req = set(required_args_pattern.findall(analysis_path.read_text(encoding="utf-8")))
    render_req = set(required_args_pattern.findall(render_path.read_text(encoding="utf-8")))
    missing_analysis = analysis_req - set(captured_args["analysis-workflow"])
    missing_render = render_req - set(captured_args["render-workflow"])
    assert not missing_analysis, f"analysis_workflow.yaml missing args: {missing_analysis}"
    assert not missing_render, f"render_workflow.yaml missing args: {missing_render}"
    assert captured_args["render-workflow"]["source_gcs_uri"].startswith("gs://")
    assert captured_args["render-workflow"]["output_gcs_uri"].endswith("/run-1/final.mp4")


@pytest.mark.api
async def test_local_storage_routes_disabled_in_prod_and_reject_tampered_tokens(
    tmp_path: Path,
) -> None:
    # 1. Prod / Cloud Workflows app MUST NOT mount /api/v1/local-storage/* routes
    prod_settings = Settings(
        environment="prod",
        workflow_mode="cloud_workflows",
        auth_mode="iap",
        iap_audience="/projects/123/global/backendServices/456",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'prod_nolocal.db'}",
    )
    prod_app, prod_engine, _, _, _ = await _make_test_app(tmp_path, settings=prod_settings)
    try:
        route_paths = {getattr(r, "path", "") for r in prod_app.routes}
        assert not any("/local-storage/" in p for p in route_paths)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=prod_app), base_url="http://127.0.0.1"
        ) as client:
            assert (await client.post("/api/v1/local-storage/upload/fake.tok")).status_code == 404
            assert (await client.put("/api/v1/local-storage/upload/fake.tok")).status_code == 404
            assert (await client.get("/api/v1/local-storage/objects/fake.tok")).status_code == 404
    finally:
        await prod_engine.dispose()

    # 2. Local mode mounts /local-storage/* but strictly rejects tampered HMAC tokens (403)
    local_settings = Settings(
        environment="local",
        workflow_mode="local_subprocess",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'local_tok.db'}",
        local_storage_dir=str(tmp_path / "store"),
        local_base_url="http://127.0.0.1",
    )
    local_app = create_app(local_settings)
    async with (
        local_app.router.lifespan_context(local_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=local_app), base_url="http://127.0.0.1"
        ) as client,
    ):
        assert (
            await client.post(
                "/api/v1/local-storage/upload/tampered.signature",
                headers={"x-goog-resumable": "start", "x-goog-content-length-range": "1,100"},
            )
        ).status_code == 403
        assert (
            await client.get("/api/v1/local-storage/objects/tampered.signature")
        ).status_code == 403
