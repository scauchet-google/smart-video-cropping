from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote

import google.auth
import google.cloud.storage as storage
from google.auth.transport.requests import Request as GoogleAuthRequest

from app.core.config import Settings
from app.models.contracts import ALLOWED_UPLOAD_MIME_TYPES

_MP4_MIME_TYPES: frozenset[str] = frozenset({"video/mp4", "video/quicktime"})
_EBML_MIME_TYPES: frozenset[str] = frozenset({"video/webm", "video/x-matroska"})
_EBML_MAGIC = b"\x1a\x45\xdf\xa3"
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_download_filename(filename: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("_", filename.strip()).strip("._")
    return cleaned or "smart_crop_output.mp4"


def validate_container_header(header_bytes: bytes, content_type: str) -> None:
    """Validate media container magic bytes against the declared MIME type."""
    if content_type not in ALLOWED_UPLOAD_MIME_TYPES:
        raise ValueError(f"Unsupported content_type: {content_type!r}")
    if content_type in _MP4_MIME_TYPES:
        if len(header_bytes) < 8 or header_bytes[4:8] not in (b"ftyp", b"moov"):
            raise ValueError("Uploaded file is not a valid MP4/MOV container (missing ftyp/moov).")
        return
    if content_type in _EBML_MIME_TYPES:
        if len(header_bytes) < 4 or header_bytes[:4] != _EBML_MAGIC:
            raise ValueError("Uploaded file is not a valid WebM/MKV container (missing EBML).")
        return


@dataclass(frozen=True)
class SignedUploadSession:
    upload_url: str
    upload_headers: dict[str, str]
    expires_at: datetime


@dataclass(frozen=True)
class SignedDownloadLink:
    url: str
    filename: str
    expires_at: datetime


class MediaStorageService(Protocol):
    def sign_resumable_upload(
        self, object_path: str, content_type: str, declared_bytes: int
    ) -> SignedUploadSession: ...

    def verify_uploaded_object(
        self, object_path: str, declared_bytes: int, content_type: str
    ) -> None: ...

    def sign_read_url(
        self,
        object_path: str,
        *,
        ttl_seconds: int = 900,
        download_filename: str | None = None,
    ) -> SignedDownloadLink: ...

    def read_json(self, object_path: str) -> dict[str, Any] | None: ...

    def write_json(self, object_path: str, payload: dict[str, Any]) -> None: ...

    def read_bytes(self, object_path: str) -> bytes | None: ...

    def write_bytes(
        self, object_path: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None: ...

    def list_prefix(self, prefix: str) -> list[str]: ...

    def delete_prefix(self, prefix: str) -> int: ...


class GcsMediaStorageService:
    """Private GCS storage & IAM signBlob V4 signer (zero static SA keys)."""

    def __init__(self, settings: Settings, client: storage.Client | None = None) -> None:
        self._settings = settings
        self._client = client or storage.Client(project=settings.gcp_project)

    def _bucket(self) -> Any:
        return self._client.bucket(self._settings.gcs_bucket)

    def _signing_kwargs(self) -> dict[str, str]:
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        credentials.refresh(GoogleAuthRequest())  # type: ignore[no-untyped-call]
        sa_email = self._settings.signing_service_account_email.strip() or getattr(
            credentials, "service_account_email", ""
        )
        token = getattr(credentials, "token", None)
        if not sa_email or not token:
            raise RuntimeError("Missing service account identity for IAM signBlob signing.")
        return {"service_account_email": str(sa_email), "access_token": str(token)}

    def sign_resumable_upload(
        self, object_path: str, content_type: str, declared_bytes: int
    ) -> SignedUploadSession:
        if declared_bytes < 1 or declared_bytes > self._settings.max_upload_bytes:
            raise ValueError("declared_bytes exceeds configured upload bounds.")
        if content_type not in ALLOWED_UPLOAD_MIME_TYPES:
            raise ValueError(f"Unsupported content_type: {content_type!r}")

        signed_headers = {
            "x-goog-resumable": "start",
            "x-goog-content-length-range": f"1,{declared_bytes}",
        }
        upload_headers = {**signed_headers, "Content-Type": content_type}
        ttl = timedelta(minutes=self._settings.upload_url_ttl_minutes)
        expires_at = datetime.now(UTC) + ttl
        blob = self._bucket().blob(object_path)
        upload_url = str(
            blob.generate_signed_url(
                version="v4",
                expiration=ttl,
                method="POST",
                content_type=content_type,
                headers=signed_headers,
                **self._signing_kwargs(),
            )
        )
        return SignedUploadSession(
            upload_url=upload_url,
            upload_headers=upload_headers,
            expires_at=expires_at,
        )

    def verify_uploaded_object(
        self, object_path: str, declared_bytes: int, content_type: str
    ) -> None:
        blob = self._bucket().blob(object_path)
        if not blob.exists():
            raise ValueError(f"Uploaded object not found: {object_path}")
        blob.reload()
        actual_size = int(blob.size or 0)
        if actual_size != declared_bytes:
            raise ValueError(
                f"Uploaded object size mismatch: expected {declared_bytes}, got {actual_size}."
            )
        header = bytes(blob.download_as_bytes(start=0, end=min(15, max(0, actual_size - 1))))
        validate_container_header(header, content_type)

    def sign_read_url(
        self,
        object_path: str,
        *,
        ttl_seconds: int = 900,
        download_filename: str | None = None,
    ) -> SignedDownloadLink:
        ttl = timedelta(seconds=max(60, ttl_seconds))
        expires_at = datetime.now(UTC) + ttl
        safe_name = (
            _sanitize_download_filename(download_filename)
            if download_filename
            else _sanitize_download_filename(object_path.rsplit("/", 1)[-1])
        )
        disposition = f'attachment; filename="{safe_name}"' if download_filename else None
        blob = self._bucket().blob(object_path)
        url = str(
            blob.generate_signed_url(
                version="v4",
                expiration=ttl,
                method="GET",
                response_disposition=disposition,
                **self._signing_kwargs(),
            )
        )
        return SignedDownloadLink(url=url, filename=safe_name, expires_at=expires_at)

    def read_json(self, object_path: str) -> dict[str, Any] | None:
        blob = self._bucket().blob(object_path)
        if not blob.exists():
            return None
        raw = blob.download_as_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object at {object_path}")
        return data

    def write_json(self, object_path: str, payload: dict[str, Any]) -> None:
        blob = self._bucket().blob(object_path)
        blob.upload_from_string(
            json.dumps(payload, separators=(",", ":")),
            content_type="application/json",
        )

    def read_bytes(self, object_path: str) -> bytes | None:
        blob = self._bucket().blob(object_path)
        if not blob.exists():
            return None
        return bytes(blob.download_as_bytes())

    def write_bytes(
        self, object_path: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        blob = self._bucket().blob(object_path)
        blob.upload_from_string(data, content_type=content_type)

    def list_prefix(self, prefix: str) -> list[str]:
        normalized = prefix.lstrip("/")
        blobs = self._client.list_blobs(
            self._settings.gcs_bucket,
            prefix=normalized,
            delimiter="/",
        )
        return sorted(
            str(blob.name) for blob in blobs if blob.name and str(blob.name) != normalized
        )

    def delete_prefix(self, prefix: str) -> int:
        deleted = 0
        for blob in self._client.list_blobs(self._settings.gcs_bucket, prefix=prefix):
            blob.delete()
            deleted += 1
        return deleted


class InMemoryStorageService:
    """In-memory MediaStorageService for unit/API tests and offline local development."""

    def __init__(
        self, *, bucket_name: str = "fsa-smart-crop", max_upload_bytes: int = 10 * 1024**3
    ) -> None:
        self.bucket_name = bucket_name
        self._max_upload_bytes = max_upload_bytes
        self.objects: dict[str, bytes] = {}

    def seed_object(self, object_path: str, data: bytes) -> None:
        self.objects[object_path] = data

    def sign_resumable_upload(
        self, object_path: str, content_type: str, declared_bytes: int
    ) -> SignedUploadSession:
        if declared_bytes < 1 or declared_bytes > self._max_upload_bytes:
            raise ValueError("declared_bytes exceeds configured upload bounds.")
        if content_type not in ALLOWED_UPLOAD_MIME_TYPES:
            raise ValueError(f"Unsupported content_type: {content_type!r}")
        expires_at = datetime.now(UTC) + timedelta(minutes=60)
        headers = {
            "x-goog-resumable": "start",
            "x-goog-content-length-range": f"1,{declared_bytes}",
            "Content-Type": content_type,
        }
        url = (
            f"https://storage.googleapis.com/upload/storage/v1/b/{self.bucket_name}/o"
            f"?uploadType=resumable&name={quote(object_path, safe='')}"
            "&X-Goog-Algorithm=GOOG4-RSA-SHA256"
        )
        return SignedUploadSession(upload_url=url, upload_headers=headers, expires_at=expires_at)

    def verify_uploaded_object(
        self, object_path: str, declared_bytes: int, content_type: str
    ) -> None:
        data = self.objects.get(object_path)
        if data is None:
            raise ValueError(f"Uploaded object not found: {object_path}")
        if len(data) != declared_bytes:
            raise ValueError(
                f"Uploaded object size mismatch: expected {declared_bytes}, got {len(data)}."
            )
        validate_container_header(data[:16], content_type)

    def sign_read_url(
        self,
        object_path: str,
        *,
        ttl_seconds: int = 900,
        download_filename: str | None = None,
    ) -> SignedDownloadLink:
        expires_at = datetime.now(UTC) + timedelta(seconds=max(60, ttl_seconds))
        safe_name = (
            _sanitize_download_filename(download_filename)
            if download_filename
            else _sanitize_download_filename(object_path.rsplit("/", 1)[-1])
        )
        query = f"?X-Goog-Expires={ttl_seconds}"
        if download_filename:
            disp = quote(f'attachment; filename="{safe_name}"', safe="")
            query += f"&response-content-disposition={disp}"
        url = f"https://storage.googleapis.com/{self.bucket_name}/{object_path}{query}"
        return SignedDownloadLink(url=url, filename=safe_name, expires_at=expires_at)

    def read_json(self, object_path: str) -> dict[str, Any] | None:
        raw = self.objects.get(object_path)
        if raw is None:
            return None
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object at {object_path}")
        return data

    def write_json(self, object_path: str, payload: dict[str, Any]) -> None:
        self.objects[object_path] = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    def read_bytes(self, object_path: str) -> bytes | None:
        return self.objects.get(object_path)

    def write_bytes(
        self, object_path: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        _ = content_type
        self.objects[object_path] = data

    def list_prefix(self, prefix: str) -> list[str]:
        normalized = prefix.lstrip("/")
        return sorted(
            k
            for k in self.objects
            if k.startswith(normalized) and k != normalized and "/" not in k[len(normalized) :]
        )

    def delete_prefix(self, prefix: str) -> int:
        keys = [k for k in self.objects if k.startswith(prefix)]
        for k in keys:
            del self.objects[k]
        return len(keys)
