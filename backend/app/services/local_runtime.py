"""Local disk storage and subprocess worker runtime (gemini-helium / gemini-4-hydrogen)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.models.contracts import (
    ALLOWED_UPLOAD_MIME_TYPES,
    BillingTier,
    ContentPreset,
    SmoothingPreset,
    TargetAspect,
)
from app.services.gcs_signer import (
    SignedDownloadLink,
    SignedUploadSession,
    _sanitize_download_filename,
    validate_container_header,
)
from worker.db_reporter import report_failure
from worker.map_reduce import safe_resolve_path

logger = logging.getLogger("smartcrop.local_runtime")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(token_part: str) -> bytes:
    padding = "=" * (-len(token_part) % 4)
    return base64.urlsafe_b64decode(token_part + padding)


class LocalDiskStorageService:
    """Local disk MediaStorageService with HMAC-SHA256 signed upload/download tokens."""

    def __init__(
        self,
        root_dir: Path,
        base_url: str = "http://127.0.0.1:8000",
        signing_secret: str | None = None,
        *,
        max_upload_bytes: int = 10 * 1024**3,
    ) -> None:
        self._root_dir = root_dir.resolve()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._base_url = base_url.rstrip("/")
        self._secret = (signing_secret or secrets.token_hex(32)).encode("utf-8")
        self._max_upload_bytes = max_upload_bytes

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def base_url(self) -> str:
        return self._base_url

    def resolve_local_path(self, object_path: str) -> Path:
        cleaned = object_path.strip("/")
        if not cleaned:
            raise ValueError("object_path must be non-empty.")
        parts = cleaned.split("/")
        return safe_resolve_path(self._root_dir, *parts)

    def _mint_token(self, claims: dict[str, Any]) -> str:
        body = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")
        encoded = _b64url_encode(body)
        sig = hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest()
        return f"{encoded}.{_b64url_encode(sig)}"

    def verify_token(self, token: str, expected_op: str) -> dict[str, Any]:
        """Verify HMAC-SHA256 signature, expiration, operation type, and safe object path."""
        parts = token.split(".")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError("Malformed storage token.")
        encoded, sig_part = parts
        expected_sig = hmac.new(self._secret, encoded.encode("ascii"), hashlib.sha256).digest()
        try:
            provided_sig = _b64url_decode(sig_part)
        except Exception as exc:
            raise ValueError("Invalid token signature encoding.") from exc
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise ValueError("Invalid storage token signature.")

        try:
            claims = json.loads(_b64url_decode(encoded).decode("utf-8"))
        except Exception as exc:
            raise ValueError("Invalid token payload.") from exc
        if not isinstance(claims, dict):
            raise ValueError("Invalid token claims.")

        if claims.get("op") != expected_op:
            raise ValueError(f"Token operation mismatch: expected {expected_op!r}.")
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or float(exp) <= time.time():
            raise ValueError("Storage token expired.")

        object_path = claims.get("object_path")
        if not isinstance(object_path, str) or not object_path.strip():
            raise ValueError("Missing object_path in token.")
        # Enforce strict containment inside root_dir
        self.resolve_local_path(object_path)
        return claims

    def sign_resumable_upload(
        self, object_path: str, content_type: str, declared_bytes: int
    ) -> SignedUploadSession:
        if declared_bytes < 1 or declared_bytes > self._max_upload_bytes:
            raise ValueError("declared_bytes exceeds configured upload bounds.")
        if content_type not in ALLOWED_UPLOAD_MIME_TYPES:
            raise ValueError(f"Unsupported content_type: {content_type!r}")
        self.resolve_local_path(object_path)

        expires_at = datetime.now(UTC) + timedelta(minutes=60)
        token = self._mint_token(
            {
                "op": "upload",
                "object_path": object_path.strip("/"),
                "content_type": content_type,
                "max_bytes": declared_bytes,
                "exp": int(expires_at.timestamp()),
            }
        )
        headers = {
            "x-goog-resumable": "start",
            "x-goog-content-length-range": f"1,{declared_bytes}",
            "Content-Type": content_type,
        }
        return SignedUploadSession(
            upload_url=f"{self._base_url}/api/v1/local-storage/upload/{token}",
            upload_headers=headers,
            expires_at=expires_at,
        )

    def verify_uploaded_object(
        self, object_path: str, declared_bytes: int, content_type: str
    ) -> None:
        local_path = self.resolve_local_path(object_path)
        if not local_path.is_file():
            raise ValueError(f"Uploaded object not found: {object_path}")
        actual_size = local_path.stat().st_size
        if actual_size != declared_bytes:
            raise ValueError(
                f"Uploaded object size mismatch: expected {declared_bytes}, got {actual_size}."
            )
        with local_path.open("rb") as fh:
            header = fh.read(16)
        validate_container_header(header, content_type)

    def sign_read_url(
        self,
        object_path: str,
        *,
        ttl_seconds: int = 900,
        download_filename: str | None = None,
    ) -> SignedDownloadLink:
        self.resolve_local_path(object_path)
        ttl = max(60, ttl_seconds)
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl)
        safe_name = (
            _sanitize_download_filename(download_filename)
            if download_filename
            else _sanitize_download_filename(object_path.rsplit("/", 1)[-1])
        )
        token = self._mint_token(
            {
                "op": "read",
                "object_path": object_path.strip("/"),
                "filename": safe_name if download_filename else None,
                "exp": int(expires_at.timestamp()),
            }
        )
        return SignedDownloadLink(
            url=f"{self._base_url}/api/v1/local-storage/objects/{token}",
            filename=safe_name,
            expires_at=expires_at,
        )

    def read_json(self, object_path: str) -> dict[str, Any] | None:
        local_path = self.resolve_local_path(object_path)
        if not local_path.is_file():
            return None
        data = json.loads(local_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object at {object_path}")
        return data

    def write_json(self, object_path: str, payload: dict[str, Any]) -> None:
        local_path = self.resolve_local_path(object_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = local_path.with_name(f".{local_path.name}.{secrets.token_hex(6)}.tmp")
        tmp_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp_path, local_path)

    def read_bytes(self, object_path: str) -> bytes | None:
        local_path = self.resolve_local_path(object_path)
        if not local_path.is_file():
            return None
        return local_path.read_bytes()

    def write_bytes(
        self, object_path: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        _ = content_type
        local_path = self.resolve_local_path(object_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = local_path.with_name(f".{local_path.name}.{secrets.token_hex(6)}.tmp")
        tmp_path.write_bytes(data)
        os.replace(tmp_path, local_path)

    def list_prefix(self, prefix: str) -> list[str]:
        cleaned = prefix.strip("/")
        if not cleaned:
            return []
        try:
            target = self.resolve_local_path(cleaned)
        except ValueError:
            return []
        if not target.is_dir():
            return []
        return sorted(f"{cleaned}/{entry.name}" for entry in target.iterdir() if entry.is_file())

    def delete_prefix(self, prefix: str) -> int:
        cleaned = prefix.strip("/")
        if not cleaned:
            return 0
        target = self.resolve_local_path(cleaned)
        deleted = 0
        if target.is_file():
            target.unlink(missing_ok=True)
            return 1
        if target.is_dir():
            for file_path in sorted(target.rglob("*"), reverse=True):
                if file_path.is_file():
                    file_path.unlink(missing_ok=True)
                    deleted += 1
                elif file_path.is_dir():
                    with contextlib.suppress(OSError):
                        file_path.rmdir()
            with contextlib.suppress(OSError):
                target.rmdir()
        return deleted


class LocalSubprocessOrchestrator:
    """Real local JobOrchestrator executing worker.cli subprocesses asynchronously."""

    def __init__(self, settings: Settings, storage_root: Path) -> None:
        self._settings = settings
        self._storage_root = storage_root.resolve()
        self._storage_root.mkdir(parents=True, exist_ok=True)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._counter = 0
        self._backend_root = Path(__file__).resolve().parents[2]

    def _next_exec_id(self, kind: str) -> str:
        self._counter += 1
        return f"local-{kind}-{self._counter}-{secrets.token_hex(4)}"

    def _child_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = os.environ.copy()
        env["DATABASE_URL"] = self._settings.database_url
        env["LOCAL_STORAGE_DIR"] = str(self._storage_root)
        env["LOCAL_SKIP_AI"] = "true" if self._settings.local_skip_ai else "false"
        env["GEMINI_MODEL"] = self._settings.gemini_model
        env["GEMINI_FALLBACK_MODEL"] = self._settings.gemini_fallback_model
        env["DIRECTOR_CONCURRENCY"] = str(self._settings.director_concurrency)
        env["MAX_SHOT_DURATION_SEC"] = str(self._settings.max_shot_duration_sec)
        env["ENABLE_CONTENT_LAYERS"] = "true" if self._settings.enable_content_layers else "false"
        env["SUBJECT_CLIPPED_THRESHOLD"] = str(self._settings.subject_clipped_threshold)
        existing_pp = env.get("PYTHONPATH", "")
        backend_str = str(self._backend_root)
        env["PYTHONPATH"] = f"{backend_str}:{existing_pp}" if existing_pp else backend_str
        if extra:
            env.update(extra)
        return env

    async def _run_step(
        self,
        execution_id: str,
        cli_args: list[str],
        *,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "worker.cli",
            *cli_args,
            cwd=str(self._backend_root),
            env=self._child_env(extra_env),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._processes[execution_id] = proc
        try:
            _, stderr = await proc.communicate()
            if proc.returncode != 0:
                err_tail = stderr.decode("utf-8", errors="replace").strip()[-800:]
                raise RuntimeError(
                    f"worker.cli {' '.join(cli_args[:1])} exited {proc.returncode}: {err_tail}"
                )
        finally:
            if self._processes.get(execution_id) is proc:
                self._processes.pop(execution_id, None)

    async def start_analysis(
        self,
        *,
        job_id: str,
        tenant_id: str,
        source_gcs_uri: str,
        preset: ContentPreset,
        smoothing: SmoothingPreset,
        target_aspect: TargetAspect,
        billing_tier: BillingTier,
    ) -> str:
        del billing_tier
        exec_id = self._next_exec_id("analysis")

        async def _pipeline() -> None:
            try:
                await self._run_step(
                    exec_id,
                    [
                        "stage0",
                        "--job-id",
                        job_id,
                        "--tenant-id",
                        tenant_id,
                        "--input",
                        source_gcs_uri,
                        "--local-root",
                        str(self._storage_root),
                        "--sync-db",
                    ],
                )
                stage2_args = [
                    "stage2",
                    "--job-id",
                    job_id,
                    "--tenant-id",
                    tenant_id,
                    "--input",
                    source_gcs_uri,
                    "--preset",
                    preset.value,
                    "--smoothing",
                    smoothing.value,
                    "--aspect",
                    target_aspect.value,
                    "--local-root",
                    str(self._storage_root),
                    "--sync-db",
                ]
                if source_gcs_uri.startswith(f"gs://{self._settings.gcs_bucket}/sample/"):
                    stage2_args.extend(["--source-gcs-uri", source_gcs_uri])
                if self._settings.local_skip_ai:
                    stage2_args.append("--skip-ai")
                await self._run_step(exec_id, stage2_args)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Local analysis %s failed: %s", exec_id, exc)
                await asyncio.to_thread(
                    report_failure,
                    self._settings,
                    job_id,
                    tenant_id,
                    "LOCAL_ANALYSIS_FAILED",
                    str(exc),
                )

        self._tasks[exec_id] = asyncio.create_task(_pipeline(), name=exec_id)
        return exec_id

    async def start_render(
        self,
        *,
        job_id: str,
        tenant_id: str,
        render_run_id: str,
        edl_version: int,
        duration_sec: float | None,
        source_gcs_uri: str = "",
        output_gcs_uri: str = "",
    ) -> str:
        exec_id = self._next_exec_id("render")
        resolved_output = (
            output_gcs_uri
            or f"gs://{self._settings.outputs_bucket}/outputs/{tenant_id}/{job_id}/{render_run_id}/final.mp4"
        )
        dur = float(duration_sec or 0.0)

        async def _pipeline() -> None:
            try:
                if dur <= self._settings.map_reduce_threshold_sec:
                    await self._run_step(
                        exec_id,
                        [
                            "render-single",
                            "--job-id",
                            job_id,
                            "--tenant-id",
                            tenant_id,
                            "--render-run-id",
                            render_run_id,
                            "--edl-version",
                            str(edl_version),
                            "--input",
                            source_gcs_uri,
                            "--output-gcs-uri",
                            resolved_output,
                            "--local-root",
                            str(self._storage_root),
                            "--sync-db",
                        ],
                    )
                else:
                    desired = max(2, math.ceil(dur / float(self._settings.map_chunk_target_sec)))
                    task_count = min(self._settings.max_map_tasks, desired)
                    for idx in range(task_count):
                        await self._run_step(
                            exec_id,
                            [
                                "render-map",
                                "--job-id",
                                job_id,
                                "--tenant-id",
                                tenant_id,
                                "--render-run-id",
                                render_run_id,
                                "--edl-version",
                                str(edl_version),
                                "--input",
                                source_gcs_uri,
                                "--local-root",
                                str(self._storage_root),
                                "--sync-db",
                            ],
                            extra_env={
                                "CLOUD_RUN_TASK_INDEX": str(idx),
                                "CLOUD_RUN_TASK_COUNT": str(task_count),
                            },
                        )
                    await self._run_step(
                        exec_id,
                        [
                            "render-reduce",
                            "--job-id",
                            job_id,
                            "--tenant-id",
                            tenant_id,
                            "--render-run-id",
                            render_run_id,
                            "--edl-version",
                            str(edl_version),
                            "--input",
                            source_gcs_uri,
                            "--output-gcs-uri",
                            resolved_output,
                            "--local-root",
                            str(self._storage_root),
                            "--sync-db",
                        ],
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Local render %s failed: %s", exec_id, exc)
                await asyncio.to_thread(
                    report_failure,
                    self._settings,
                    job_id,
                    tenant_id,
                    "LOCAL_RENDER_FAILED",
                    str(exc),
                    render_run_id,
                )

        self._tasks[exec_id] = asyncio.create_task(_pipeline(), name=exec_id)
        return exec_id

    async def cancel_execution(self, execution_id: str) -> None:
        proc = self._processes.pop(execution_id, None)
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()

        task = self._tasks.pop(execution_id, None)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def wait_for(self, execution_id: str, timeout: float = 120.0) -> None:  # noqa: ASYNC109
        """Await completion of a local background execution (used by tests)."""
        task = self._tasks.get(execution_id)
        if task is None:
            return
        async with asyncio.timeout(timeout):
            await asyncio.shield(task)

    async def shutdown(self) -> None:
        """Terminate all running child subprocesses and cancel tasks cleanly."""
        exec_ids = list(set(self._tasks.keys()) | set(self._processes.keys()))
        for exec_id in exec_ids:
            await self.cancel_execution(exec_id)
