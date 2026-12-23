from __future__ import annotations

import asyncio
import json
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.main import create_app
from app.services.local_runtime import LocalDiskStorageService, LocalSubprocessOrchestrator

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _ffprobe_json(mp4_path: Path) -> dict[str, Any]:
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(mp4_path),
        ]
    )
    return dict(json.loads(raw))


def _generate_synthetic_16x9_mp4(out_path: Path) -> None:
    """Create a real 3-second 1280x720 24fps H.264 + AAC 2-shot test clip via FFmpeg."""
    filter_complex = (
        "color=c=#204080:s=1280x720:r=24:d=1.5,"
        "drawbox=x=220:y=160:w=220:h=360:color=yellow@1.0:t=fill[v0];"
        "color=c=#803020:s=1280x720:r=24:d=1.5,"
        "drawbox=x=780:y=160:w=220:h=360:color=white@1.0:t=fill[v1];"
        "[v0][v1]concat=n=2:v=1:a=0[v];"
        "sine=frequency=440:sample_rate=48000:duration=3.0[a]"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-filter_complex",
            filter_complex,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            str(out_path),
        ],
        check=True,
    )


def _check_moov_before_mdat(mp4_path: Path) -> bool:
    atoms: list[str] = []
    size = mp4_path.stat().st_size
    with mp4_path.open("rb") as fh:
        pos = 0
        while pos + 8 <= size:
            fh.seek(pos)
            hdr = fh.read(8)
            atom_size, atom_type = struct.unpack(">I4s", hdr)
            if atom_size == 1:
                atom_size = struct.unpack(">Q", fh.read(8))[0]
            elif atom_size == 0:
                atom_size = size - pos
            atoms.append(atom_type.decode("latin1"))
            if atom_size < 8:
                break
            pos += atom_size
    return "moov" in atoms and "mdat" in atoms and atoms.index("moov") < atoms.index("mdat")


def _parse_sse(body: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if all(ln.startswith(":") for ln in lines):
            continue
        ev_id = ""
        ev_name = ""
        data_lines: list[str] = []
        for ln in lines:
            if ln.startswith("id:"):
                ev_id = ln[3:].strip()
            elif ln.startswith("event:"):
                ev_name = ln[6:].strip()
            elif ln.startswith("data:"):
                data_lines.append(ln[5:].strip())
        if data_lines:
            out.append({"id": ev_id, "event": ev_name, "data": json.loads("\n".join(data_lines))})
    return out


async def _poll_job_until(
    client: httpx.AsyncClient,
    job_id: str,
    headers: dict[str, str],
    target_statuses: set[str],
    *,
    timeout_sec: float = 90.0,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_sec
    last_body: dict[str, Any] = {}
    while loop.time() < deadline:
        resp = await client.get(f"/api/v1/jobs/{job_id}", headers=headers)
        assert resp.status_code == 200
        last_body = resp.json()
        if last_body["status"] in target_statuses:
            return last_body
        await asyncio.sleep(0.25)
    raise AssertionError(
        f"Job {job_id} did not reach {target_statuses} within {timeout_sec}s; "
        f"last state: {last_body}"
    )


@pytest.mark.api
async def test_e2e_upload_chunked_analysis_edl_render_and_ffprobe_download(
    tmp_path: Path,
) -> None:
    """Real E2E: chunked HTTP upload -> worker.cli stage0/2 -> PUT /edl -> render -> ffprobe."""
    source_mp4 = tmp_path / "synthetic_16x9.mp4"
    _generate_synthetic_16x9_mp4(source_mp4)
    mp4_bytes = source_mp4.read_bytes()
    total_bytes = len(mp4_bytes)
    assert total_bytes > 1024

    db_file = tmp_path / "e2e_bridge.db"
    storage_dir = tmp_path / "local_storage"
    settings = Settings(
        environment="local",
        workflow_mode="local_subprocess",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{db_file}",
        local_storage_dir=str(storage_dir),
        local_skip_ai=True,
        local_base_url="http://127.0.0.1",
        rate_limit_rpm=600,
    )
    app = create_app(settings)
    assert isinstance(app.state.storage, LocalDiskStorageService)
    assert isinstance(app.state.orchestrator, LocalSubprocessOrchestrator)

    headers = {"X-Dev-Tenant-Id": "tenant-e2e"}

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client,
    ):
        # 1. Create UPLOAD job -> signed local resumable URL
        create_resp = await client.post(
            "/api/v1/jobs",
            headers=headers,
            json={
                "source_type": "UPLOAD",
                "title": "Bridge E2E Sample",
                "filename": "synthetic_16x9.mp4",
                "content_type": "video/mp4",
                "size_bytes": total_bytes,
                "content_preset": "AUTO_DIRECTOR",
                "smoothing_preset": "CINEMATIC",
                "wide_fallback": "FIT_WIDTH_BLUR_PAD",
                "target_aspect": "9:16",
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        job_id = created["job_id"]
        upload_url = created["upload_url"]
        upload_headers = created["upload_headers"]
        assert upload_url.startswith("http://127.0.0.1/api/v1/local-storage/upload/")

        # 2. Initiate GCS-compatible resumable session (POST -> 200 + Location)
        init_resp = await client.post(upload_url, headers=upload_headers)
        assert init_resp.status_code == 200
        session_uri = init_resp.headers["location"]
        assert session_uri.startswith("http://127.0.0.1/api/v1/local-storage/upload/")

        # 3. Upload real MP4 in 2 chunks (308 + Range, then 200)
        split_at = total_bytes // 2
        chunk1 = mp4_bytes[:split_at]
        chunk2 = mp4_bytes[split_at:]
        put1 = await client.put(
            session_uri,
            content=chunk1,
            headers={"Content-Range": f"bytes 0-{split_at - 1}/{total_bytes}"},
        )
        assert put1.status_code == 308
        assert put1.headers["range"] == f"bytes=0-{split_at - 1}"

        put2 = await client.put(
            session_uri,
            content=chunk2,
            headers={"Content-Range": f"bytes {split_at}-{total_bytes - 1}/{total_bytes}"},
        )
        assert put2.status_code == 200

        # 4. Trigger upload-complete -> real subprocess worker.cli stage0 + stage2
        up_complete = await client.post(
            f"/api/v1/jobs/{job_id}/upload-complete", headers=headers, json={}
        )
        assert up_complete.status_code == 202

        after_analysis = await _poll_job_until(
            client, job_id, headers, {"AWAITING_AUDIT", "FAILED"}, timeout_sec=90.0
        )
        assert after_analysis["status"] == "AWAITING_AUDIT", (
            f"Analysis failed unexpectedly: {after_analysis}"
        )
        assert after_analysis["active_edl_version"] == 1
        assert after_analysis["progress_pct"] == 100

        # Verify DB-backed SSE replayed real stage_progress + AWAITING_AUDIT events
        sse_analysis = await client.get(f"/api/v1/jobs/{job_id}/events?once=true", headers=headers)
        assert sse_analysis.status_code == 200
        analysis_events = _parse_sse(sse_analysis.text)
        stages = {ev["data"]["stage"] for ev in analysis_events}
        assert "STAGE0_PROBE" in stages
        assert "STAGE0_DONE" in stages
        assert "STAGE2_DIRECTOR" in stages
        assert analysis_events[-1]["data"]["status"] == "AWAITING_AUDIT"
        last_analysis_seq = int(analysis_events[-1]["id"])

        # 5. GET /edl and verify signed_source_url serves the real uploaded MP4
        edl_get = await client.get(f"/api/v1/jobs/{job_id}/edl", headers=headers)
        assert edl_get.status_code == 200
        assert edl_get.headers["etag"] == '"v1"'
        edl_body = edl_get.json()
        assert edl_body["media_profile"]["display_width"] == 1280
        assert edl_body["media_profile"]["display_height"] == 720
        assert len(edl_body["edl"]["segments"]) >= 1

        src_fetch = await client.get(edl_body["signed_source_url"])
        assert src_fetch.status_code == 200
        assert src_fetch.content == mp4_bytes

        # 6. PUT /edl with If-Match: "v1" changing shot 1 to FIT_WIDTH_BLUR_PAD -> v2
        patched_segments = []
        for idx, seg in enumerate(edl_body["edl"]["segments"]):
            patched_segments.append(
                {
                    "segment_id": seg["segment_id"],
                    "shot_id": seg["shot_id"],
                    "start_frame": seg["start_frame"],
                    "end_frame": seg["end_frame"],
                    "start_time": seg["start_time"],
                    "end_time": seg["end_time"],
                    "framing_mode": "FIT_WIDTH_BLUR_PAD" if idx == 0 else seg["framing_mode"],
                    "smoothing_preset": "LOCKED" if idx == 0 else seg["smoothing_preset"],
                    "primary_track_id": None if idx == 0 else seg["primary_track_id"],
                    "secondary_track_id": None if idx == 0 else seg["secondary_track_id"],
                    "reviewed": True,
                }
            )
        edl_put = await client.put(
            f"/api/v1/jobs/{job_id}/edl",
            headers={**headers, "If-Match": '"v1"'},
            json={
                "smoothing_preset": "CINEMATIC",
                "wide_fallback": "FIT_WIDTH_BLUR_PAD",
                "target_aspect": "9:16",
                "segments": patched_segments,
            },
        )
        assert edl_put.status_code == 200
        assert edl_put.headers["etag"] == '"v2"'
        assert edl_put.json()["edl"]["edl_version"] == 2
        assert edl_put.json()["edl"]["segments"][0]["framing_mode"] == "FIT_WIDTH_BLUR_PAD"
        assert len(edl_put.json()["edl"]["segments"][0]["preview_path"]) > 0

        # 7. POST /render -> real subprocess worker.cli render-single -> COMPLETED
        render_resp = await client.post(
            f"/api/v1/jobs/{job_id}/render",
            headers={**headers, "Idempotency-Key": "e2e-bridge-render-1"},
            json={"edl_version": 2, "target_aspect": "9:16", "smoothing_preset": "CINEMATIC"},
        )
        assert render_resp.status_code == 202
        render_run_id = render_resp.json()["render_run_id"]

        after_render = await _poll_job_until(
            client, job_id, headers, {"COMPLETED", "FAILED"}, timeout_sec=90.0
        )
        assert after_render["status"] == "COMPLETED", f"Render failed: {after_render}"
        assert after_render["last_good_render_run"]["id"] == render_run_id
        assert after_render["latest_render_run"]["status"] == "COMPLETED"

        # SSE stream from Last-Event-ID replays COMPLETED and terminates without once=true
        sse_render = await client.get(
            f"/api/v1/jobs/{job_id}/events",
            headers={**headers, "Last-Event-ID": str(last_analysis_seq)},
        )
        assert sse_render.status_code == 200
        render_events = _parse_sse(sse_render.text)
        assert any(ev["data"]["status"] == "COMPLETED" for ev in render_events)

        # 8. GET /download -> fetch real rendered MP4 -> inspect with ffprobe + atom order
        dl_meta = await client.get(f"/api/v1/jobs/{job_id}/download", headers=headers)
        assert dl_meta.status_code == 200
        dl_body = dl_meta.json()
        assert dl_body["filename"] == "Bridge_E2E_Sample_9x16_v2.mp4"
        assert dl_body["bytes"] > 1024

        dl_file_resp = await client.get(dl_body["download_url"])
        assert dl_file_resp.status_code == 200
        assert dl_file_resp.headers["x-content-type-options"] == "nosniff"
        assert "attachment" in dl_file_resp.headers.get("content-disposition", "")
        assert "Bridge_E2E_Sample_9x16_v2.mp4" in dl_file_resp.headers.get(
            "content-disposition", ""
        )

        rendered_mp4 = tmp_path / "downloaded_output.mp4"
        rendered_mp4.write_bytes(dl_file_resp.content)
        assert _check_moov_before_mdat(rendered_mp4), "Expected moov before mdat (+faststart)"

        probe = await asyncio.to_thread(_ffprobe_json, rendered_mp4)
        v_streams = [s for s in probe["streams"] if s["codec_type"] == "video"]
        a_streams = [s for s in probe["streams"] if s["codec_type"] == "audio"]
        assert len(v_streams) == 1
        assert len(a_streams) == 1
        v = v_streams[0]
        a = a_streams[0]
        assert v["width"] == 1080
        assert v["height"] == 1920
        assert v["codec_name"] == "h264"
        assert v["pix_fmt"] == "yuv420p"
        assert v["color_primaries"] == "bt709"
        assert v["color_transfer"] == "bt709"
        assert v["color_space"] == "bt709"
        assert a["codec_name"] == "aac"
        av_offset_ms = abs(float(v.get("start_time", 0.0)) - float(a.get("start_time", 0.0))) * 1000
        assert av_offset_ms <= 20.0


@pytest.mark.api
async def test_e2e_worker_failure_propagation_and_mark_failed_cli(tmp_path: Path) -> None:
    """Verify corrupted media propagates FAILED + job_error SSE and CLI mark-failed works."""
    db_file = tmp_path / "e2e_fail.db"
    storage_dir = tmp_path / "local_storage_fail"
    settings = Settings(
        environment="local",
        workflow_mode="local_subprocess",
        auth_mode="dev_bypass",
        database_url=f"sqlite+aiosqlite:///{db_file}",
        local_storage_dir=str(storage_dir),
        local_skip_ai=True,
        local_base_url="http://127.0.0.1",
    )
    app = create_app(settings)
    headers = {"X-Dev-Tenant-Id": "tenant-fail"}

    # Passes ftyp magic-byte check on upload-complete, then crashes real stage0 ffprobe
    corrupt_mp4 = b"\x00\x00\x00\x18ftypmp42" + (b"\xff\x00\xde\xad" * 256)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client,
    ):
        # 1. Corrupt upload -> worker subprocess crashes -> DB FAILED + SSE job_error
        c1 = await client.post(
            "/api/v1/jobs",
            headers=headers,
            json={
                "source_type": "UPLOAD",
                "title": "Corrupt Clip",
                "filename": "corrupt.mp4",
                "content_type": "video/mp4",
                "size_bytes": len(corrupt_mp4),
            },
        )
        assert c1.status_code == 201
        job_corrupt = c1.json()["job_id"]
        init_r = await client.post(c1.json()["upload_url"], headers=c1.json()["upload_headers"])
        assert init_r.status_code == 200
        put_r = await client.put(init_r.headers["location"], content=corrupt_mp4)
        assert put_r.status_code == 200

        assert (
            await client.post(
                f"/api/v1/jobs/{job_corrupt}/upload-complete", headers=headers, json={}
            )
        ).status_code == 202

        failed_detail = await _poll_job_until(
            client, job_corrupt, headers, {"FAILED", "AWAITING_AUDIT"}, timeout_sec=60.0
        )
        assert failed_detail["status"] == "FAILED"
        assert failed_detail["error"] is not None
        assert failed_detail["error"]["code"]

        sse_err = await client.get(f"/api/v1/jobs/{job_corrupt}/events", headers=headers)
        assert sse_err.status_code == 200
        err_events = _parse_sse(sse_err.text)
        assert any(
            ev["event"] == "job_error" and ev["data"]["status"] == "FAILED" for ev in err_events
        )

        # 2. Direct `worker.cli mark-failed` subcommand (used by Cloud Workflows except: blocks)
        c2 = await client.post(
            "/api/v1/jobs",
            headers=headers,
            json={
                "source_type": "UPLOAD",
                "title": "Workflow Fail Hook",
                "filename": "hook.mp4",
                "content_type": "video/mp4",
                "size_bytes": 64,
            },
        )
        assert c2.status_code == 201
        job_wf = c2.json()["job_id"]

        env = {"DATABASE_URL": settings.database_url, "PYTHONPATH": str(BACKEND_ROOT)}
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "worker.cli",
            "mark-failed",
            "--job-id",
            job_wf,
            "--tenant-id",
            "tenant-fail",
            "--error-code",
            "WORKFLOW_FAILED",
            "--error-message",
            "Cloud Run Job timed out",
            "--sync-db",
            cwd=str(BACKEND_ROOT),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        assert proc.returncode == 0, stderr.decode("utf-8", errors="replace")

        wf_detail = (await client.get(f"/api/v1/jobs/{job_wf}", headers=headers)).json()
        assert wf_detail["status"] == "FAILED"
        assert wf_detail["error"]["code"] == "WORKFLOW_FAILED"
        assert "timed out" in wf_detail["error"]["message"]
