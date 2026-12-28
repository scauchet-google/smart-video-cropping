from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

import cv2

from app.models.contracts import DemoItem
from app.services.gcs_signer import GcsMediaStorageService, MediaStorageService
from app.services.local_runtime import LocalDiskStorageService

logger = logging.getLogger(__name__)

SAMPLE_PREFIX = "sample/"
POSTER_PREFIX = "sample/.posters/"
_POSTER_WIDTH = 480
_POSTER_HEIGHT = 270
_POSTER_JPEG_QUALITY = 85
_NON_BLACK_LUMA_THRESHOLD = 24.0

_ALLOWED_SAMPLE_EXTS: dict[str, str] = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
}

_SAFE_SAMPLE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
_SLUG_INVALID_RE = re.compile(r"[^a-z0-9]+")
_CAMEL_SPLIT_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_SPLIT_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")


def demo_thumbnail_url(demo_id: str) -> str:
    """Return canonical authenticated thumbnail URL for a sample clip."""
    return f"/api/v1/demos/{demo_id}/thumbnail"


_CURATED_DEMOS: tuple[tuple[DemoItem, str], ...] = (
    (
        DemoItem(
            demo_id="for_bigger_fun",
            title="For Bigger Fun",
            archetype="Mixed Broadcast / Comedy",
            duration_sec=60.0,
            est_seconds=120.0,
            thumbnail_url=demo_thumbnail_url("for_bigger_fun"),
        ),
        "sample/ForBiggerFun.mp4",
    ),
    (
        DemoItem(
            demo_id="for_bigger_escapes",
            title="For Bigger Escapes",
            archetype="Action / Commercial",
            duration_sec=15.0,
            est_seconds=35.0,
            thumbnail_url=demo_thumbnail_url("for_bigger_escapes"),
        ),
        "sample/ForBiggerEscapes.mp4",
    ),
    (
        DemoItem(
            demo_id="google_work_short",
            title="Google Work Short",
            archetype="Speaker / Interview",
            duration_sec=14.0,
            est_seconds=30.0,
            thumbnail_url=demo_thumbnail_url("google_work_short"),
        ),
        "sample/googlework_short.mp4",
    ),
)

_CURATED_BY_ID: dict[str, tuple[DemoItem, str]] = {
    item.demo_id: (item, gcs_path) for item, gcs_path in _CURATED_DEMOS
}
_CURATED_BY_PATH: dict[str, tuple[DemoItem, str]] = {
    gcs_path: (item, gcs_path) for item, gcs_path in _CURATED_DEMOS
}


def sample_mime_type(object_path: str) -> str:
    """Return canonical MIME type for an allowlisted sample object path."""
    ext = PurePosixPath(object_path).suffix.lower()
    return _ALLOWED_SAMPLE_EXTS.get(ext, "video/mp4")


def _slug_for_filename(filename: str) -> str:
    stem = PurePosixPath(filename).stem
    slug = _SLUG_INVALID_RE.sub("_", stem.lower()).strip("_") or "sample_clip"
    if len(slug) <= 64:
        return slug
    digest = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:8]
    return f"{slug[:55].rstrip('_')}_{digest}"


def _title_for_filename(filename: str) -> str:
    stem = PurePosixPath(filename).stem
    spaced = stem.replace("_", " ").replace("-", " ")
    spaced = _CAMEL_SPLIT_2.sub(r"\1 \2", spaced)
    spaced = _CAMEL_SPLIT_1.sub(r"\1 \2", spaced)
    words = [w for w in spaced.split() if w]
    if not words:
        return filename
    formatted = [w if w.isupper() and len(w) <= 4 else w[0].upper() + w[1:] for w in words]
    return " ".join(formatted)


def _validate_sample_object_path(object_path: str) -> str | None:
    """Return normalized `sample/<filename>` if strictly valid, else None."""
    if not object_path.startswith(SAMPLE_PREFIX):
        return None
    filename = object_path[len(SAMPLE_PREFIX) :]
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    if not _SAFE_SAMPLE_FILENAME_RE.match(filename):
        return None
    ext = PurePosixPath(filename).suffix.lower()
    if ext not in _ALLOWED_SAMPLE_EXTS:
        return None
    return f"{SAMPLE_PREFIX}{filename}"


def _discover_sample_catalog(storage: MediaStorageService | None) -> list[tuple[DemoItem, str]]:
    """List direct media files under `sample/` and overlay curated metadata."""
    if storage is None:
        return list(_CURATED_DEMOS)

    try:
        raw_paths = storage.list_prefix(SAMPLE_PREFIX)
    except Exception as exc:
        logger.warning(
            "Failed to list %s prefix from storage (%s): %s", SAMPLE_PREFIX, type(exc).__name__, exc
        )
        return list(_CURATED_DEMOS)

    curated_entries: list[tuple[DemoItem, str]] = []
    discovered_entries: list[tuple[DemoItem, str]] = []
    seen_ids: set[str] = set()

    for raw_path in raw_paths:
        safe_path = _validate_sample_object_path(raw_path)
        if safe_path is None:
            continue
        curated = _CURATED_BY_PATH.get(safe_path)
        if curated is not None:
            item, path = curated
            if item.demo_id not in seen_ids:
                seen_ids.add(item.demo_id)
                curated_entries.append((item, path))
            continue

        filename = safe_path[len(SAMPLE_PREFIX) :]
        demo_id = _slug_for_filename(filename)
        if demo_id in seen_ids:
            digest = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:6]
            demo_id = f"{demo_id[:57].rstrip('_')}_{digest}"
        seen_ids.add(demo_id)
        discovered_entries.append(
            (
                DemoItem(
                    demo_id=demo_id,
                    title=_title_for_filename(filename),
                    archetype="Sample Clip",
                    duration_sec=0.0,
                    est_seconds=0.0,
                    thumbnail_url=demo_thumbnail_url(demo_id),
                ),
                safe_path,
            )
        )

    if not curated_entries and not discovered_entries:
        return list(_CURATED_DEMOS)

    curated_order = {path: idx for idx, (_, path) in enumerate(_CURATED_DEMOS)}
    curated_entries.sort(key=lambda pair: curated_order.get(pair[1], 999))
    discovered_entries.sort(key=lambda pair: pair[0].title.lower())
    return curated_entries + discovered_entries


def list_demos(storage: MediaStorageService | None = None) -> list[DemoItem]:
    """Return server-allowlisted demo clips discovered under `sample/` (zero raw gs:// URIs)."""
    return [item for item, _ in _discover_sample_catalog(storage)]


def resolve_demo(
    demo_id: str,
    storage: MediaStorageService | None = None,
) -> tuple[DemoItem, str] | None:
    """Resolve a demo_id strictly against curated or verified `sample/` objects."""
    curated = _CURATED_BY_ID.get(demo_id)
    if curated is not None:
        return curated
    if storage is None:
        return None
    for item, path in _discover_sample_catalog(storage):
        if item.demo_id == demo_id:
            return item, path
    return None


def _extract_poster_with_ffmpeg(input_source: str) -> bytes | None:
    """Extract a single JPEG poster frame via ffmpeg from a local file or signed HTTPS URL."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None

    for seek_sec in ("1.5", "0.5", "0"):
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-ss",
            seek_sec,
            "-i",
            input_source,
            "-frames:v",
            "1",
            "-vf",
            f"scale={_POSTER_WIDTH}:{_POSTER_HEIGHT}:force_original_aspect_ratio=decrease",
            "-q:v",
            "4",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "-",
        ]
        try:
            res = subprocess.run(  # noqa: S603
                cmd,
                check=False,
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode == 0 and res.stdout and res.stdout.startswith(b"\xff\xd8"):
            return res.stdout
    return None


def extract_poster_from_video_path(video_path: Path) -> bytes | None:
    """Extract a non-black 480x270 JPEG poster frame from a local video file."""
    cap = cv2.VideoCapture(str(video_path))
    best_frame = None
    best_luma = -1.0
    try:
        if cap.isOpened():
            frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if frame_count > 1:
                candidates = sorted(
                    {
                        min(frame_count - 1, max(0, int(frame_count * frac)))
                        for frac in (0.15, 0.30, 0.50, 0.05, 0.0)
                    },
                    key=lambda idx: abs(idx - int(frame_count * 0.20)),
                )
            else:
                candidates = [0]

            for target_idx in candidates:
                if target_idx > 0:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, float(target_idx))
                ok, frame = cap.read()
                if not ok or frame is None or frame.size == 0:
                    continue
                luma = float(frame.mean())
                if luma >= _NON_BLACK_LUMA_THRESHOLD:
                    best_frame = frame
                    break
                if luma > best_luma:
                    best_luma = luma
                    best_frame = frame
    finally:
        cap.release()

    if best_frame is not None:
        resized = cv2.resize(
            best_frame,
            (_POSTER_WIDTH, _POSTER_HEIGHT),
            interpolation=cv2.INTER_AREA,
        )
        ok, encoded = cv2.imencode(
            ".jpg",
            resized,
            [int(cv2.IMWRITE_JPEG_QUALITY), _POSTER_JPEG_QUALITY],
        )
        if ok:
            return bytes(encoded.tobytes())

    return _extract_poster_with_ffmpeg(str(video_path))


def load_or_extract_demo_poster(
    demo_id: str,
    object_path: str,
    storage: MediaStorageService,
) -> bytes | None:
    """Return cached JPEG poster for a sample clip, generating and caching it on first use."""
    poster_path = f"{POSTER_PREFIX}{demo_id}.jpg"
    existing = storage.read_bytes(poster_path)
    if existing:
        return existing

    extracted: bytes | None = None
    if isinstance(storage, LocalDiskStorageService):
        with contextlib.suppress(ValueError):
            local_video = storage.resolve_local_path(object_path)
            if local_video.is_file():
                extracted = extract_poster_from_video_path(local_video)
    elif isinstance(storage, GcsMediaStorageService):
        with contextlib.suppress(Exception):
            signed = storage.sign_read_url(object_path, ttl_seconds=120)
            extracted = _extract_poster_with_ffmpeg(signed.url)
    else:
        raw_video = storage.read_bytes(object_path)
        if raw_video:
            suffix = PurePosixPath(object_path).suffix.lower() or ".mp4"
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                    tf.write(raw_video)
                    tmp_path = Path(tf.name)
                extracted = extract_poster_from_video_path(tmp_path)
            finally:
                if tmp_path is not None:
                    with contextlib.suppress(OSError):
                        tmp_path.unlink(missing_ok=True)

    if extracted:
        with contextlib.suppress(Exception):
            storage.write_bytes(poster_path, extracted, content_type="image/jpeg")
    return extracted
