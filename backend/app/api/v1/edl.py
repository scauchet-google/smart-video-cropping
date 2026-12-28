from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from typing import Annotated

import cv2
from fastapi import APIRouter, Header, HTTPException, Query, Response, status

from app.api.v1.deps import (
    AuthDep,
    RepoDep,
    SettingsDep,
    StorageDep,
    ensure_utc,
    gcs_uri_to_object_path,
)
from app.core.config import Settings
from app.db.models import JobRow
from app.db.repository import ConflictError, JobNotFoundError
from app.models.contracts import (
    ContactSheetSpec,
    ContentPreset,
    EdlResponse,
    EdlShotPatch,
    EdlSolveRequest,
    EdlSolveResponse,
    EdlUpdateRequest,
    FramingPlan,
    MediaManifest,
    MediaProfile,
    ShotDecision,
    ShotSegment,
    ShotThumbnailTile,
    SignedContactSheet,
    Track,
    TrackRegistry,
)
from app.services.gcs_signer import MediaStorageService
from app.services.local_runtime import LocalDiskStorageService
from worker.stages.stage0_probe import build_contact_sheets_from_midpoints_zip
from worker.stages.stage3_camera import (
    apply_subject_clipping_flags,
    solve_framing_plan,
    solve_shot_camera,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["edl"])


def _parse_if_match_version(if_match: str | None) -> int | None:
    """Parse ETag / If-Match values like '\"v1\"', 'v1', 'W/\"v1\"', or '1'."""
    if not if_match:
        return None
    cleaned = if_match.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:].strip()
    cleaned = cleaned.strip('"').strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    if not cleaned.isdigit():
        return None
    return int(cleaned)


def _validate_contiguous_segments(segments: list[EdlShotPatch]) -> None:
    prev_end_frame = -1
    for seg in segments:
        if prev_end_frame >= 0 and seg.start_frame < prev_end_frame:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Overlapping segment interval at {seg.segment_id}.",
            )
        prev_end_frame = seg.end_frame


def _find_prior_segment(
    patch: EdlShotPatch,
    prev_plan: FramingPlan | None,
    prev_by_seg: dict[str, ShotDecision],
) -> ShotDecision | None:
    """Resolve prior segment metadata, inheriting from parent shot on split segments."""
    exact = prev_by_seg.get(patch.segment_id)
    if exact is not None:
        return exact
    if prev_plan is None or not prev_plan.segments:
        return None

    def _overlap(seg: ShotDecision) -> int:
        return max(0, min(seg.end_frame, patch.end_frame) - max(seg.start_frame, patch.start_frame))

    same_shot = [s for s in prev_plan.segments if s.shot_id == patch.shot_id]
    if same_shot:
        return max(same_shot, key=_overlap)

    best_overlap = max(prev_plan.segments, key=_overlap)
    return best_overlap if _overlap(best_overlap) > 0 else None


def _sign_shot_thumbnails(
    storage: MediaStorageService,
    manifest: MediaManifest | None,
    registry: TrackRegistry | None,
    ttl_seconds: int,
) -> dict[str, str]:
    signed: dict[str, str] = {}
    shots = registry.shots if registry is not None else (manifest.shots if manifest else [])
    for shot in shots:
        if shot.som_keyframe_gcs_uri and shot.som_keyframe_gcs_uri.startswith("gs://"):
            obj_path = gcs_uri_to_object_path(shot.som_keyframe_gcs_uri)
            link = storage.sign_read_url(obj_path, ttl_seconds=ttl_seconds)
            signed[shot.shot_id] = link.url
    return signed


def _extract_local_midpoints_zip(
    storage: LocalDiskStorageService,
    source_gcs_uri: str,
    shots: list[ShotSegment],
) -> bytes | None:
    """Build an in-memory midpoints.zip from a local source video for legacy projects."""
    if not shots or not source_gcs_uri.startswith("gs://"):
        return None
    try:
        local_video = storage.resolve_local_path(gcs_uri_to_object_path(source_gcs_uri))
    except Exception:
        return None
    if not local_video.is_file():
        return None

    cap = cv2.VideoCapture(str(local_video))
    if not cap.isOpened():
        cap.release()
        return None

    buf = io.BytesIO()
    written = 0
    try:
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            for shot in shots:
                mid_frame = max(0, (shot.start_frame + shot.end_frame) // 2)
                cap.set(cv2.CAP_PROP_POS_FRAMES, float(mid_frame))
                ok, frame = cap.read()
                if not ok or frame is None or frame.size == 0:
                    continue
                thumb = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_AREA)
                enc_ok, encoded = cv2.imencode(
                    ".jpg",
                    thumb,
                    [int(cv2.IMWRITE_JPEG_QUALITY), 82],
                )
                if enc_ok:
                    zf.writestr(f"{shot.shot_id}.jpg", encoded.tobytes())
                    written += 1
    finally:
        cap.release()

    return buf.getvalue() if written > 0 else None


def _resolve_edl_thumbnails(
    storage: MediaStorageService,
    settings: Settings,
    job: JobRow,
    manifest: MediaManifest | None,
    registry: TrackRegistry | None,
    ttl_seconds: int,
) -> tuple[list[SignedContactSheet], dict[str, ShotThumbnailTile], dict[str, str]]:
    """Sign contact sheets (building them lazily if missing), falling back to legacy thumbs."""
    if manifest is None:
        return [], {}, _sign_shot_thumbnails(storage, None, registry, ttl_seconds)

    active_manifest = manifest
    if not active_manifest.contact_sheets:
        midpoints_bytes: bytes | None = None
        if (
            active_manifest.midpoints_archive_gcs_uri
            and active_manifest.midpoints_archive_gcs_uri.startswith("gs://")
        ):
            midpoints_bytes = storage.read_bytes(
                gcs_uri_to_object_path(active_manifest.midpoints_archive_gcs_uri)
            )
        if midpoints_bytes is None:
            midpoints_bytes = storage.read_bytes(f"artifacts/{job.id}/midpoints.zip")
        if midpoints_bytes is None and isinstance(storage, LocalDiskStorageService):
            midpoints_bytes = _extract_local_midpoints_zip(
                storage, job.source_gcs_uri, active_manifest.shots
            )

        if midpoints_bytes:
            try:
                shot_ids = [s.shot_id for s in active_manifest.shots]
                sheet_blobs, tiles_by_shot = build_contact_sheets_from_midpoints_zip(
                    midpoints_bytes, shot_ids
                )
                if sheet_blobs:
                    new_specs: list[ContactSheetSpec] = []
                    for sheet_idx, jpg_bytes in sheet_blobs:
                        sheet_obj_path = f"artifacts/{job.id}/contact_sheet_{sheet_idx}.jpg"
                        storage.write_bytes(sheet_obj_path, jpg_bytes, content_type="image/jpeg")
                        new_specs.append(
                            ContactSheetSpec(
                                sheet_index=sheet_idx,
                                gcs_uri=f"gs://{settings.artifacts_bucket}/{sheet_obj_path}",
                            )
                        )
                    updated_shots = [
                        s.model_copy(
                            update={
                                "thumbnail_tile": tiles_by_shot.get(s.shot_id, s.thumbnail_tile)
                            }
                        )
                        for s in active_manifest.shots
                    ]
                    active_manifest = active_manifest.model_copy(
                        update={"contact_sheets": new_specs, "shots": updated_shots}
                    )
                    if job.media_manifest_gcs:
                        storage.write_json(
                            gcs_uri_to_object_path(job.media_manifest_gcs),
                            active_manifest.model_dump(mode="json"),
                        )
            except Exception as exc:
                logger.warning(
                    "Lazy contact sheet build failed for job %s (%s): %s",
                    job.id,
                    type(exc).__name__,
                    exc,
                )

    if active_manifest.contact_sheets:
        signed_sheets: list[SignedContactSheet] = []
        for spec in sorted(active_manifest.contact_sheets, key=lambda s: s.sheet_index):
            if not spec.gcs_uri.startswith("gs://"):
                continue
            link = storage.sign_read_url(
                gcs_uri_to_object_path(spec.gcs_uri),
                ttl_seconds=ttl_seconds,
            )
            signed_sheets.append(
                SignedContactSheet(
                    sheet_index=spec.sheet_index,
                    url=link.url,
                    columns=spec.columns,
                    rows=spec.rows,
                    tile_width=spec.tile_width,
                    tile_height=spec.tile_height,
                )
            )
        if signed_sheets:
            shot_tiles = {
                shot.shot_id: shot.thumbnail_tile
                for shot in active_manifest.shots
                if shot.thumbnail_tile is not None
            }
            return signed_sheets, shot_tiles, {}

    return [], {}, _sign_shot_thumbnails(storage, active_manifest, registry, ttl_seconds)


@router.post("/jobs/{job_id}/edl/solve", response_model=EdlSolveResponse)
async def solve_job_edl_shot(
    job_id: str,
    payload: EdlSolveRequest,
    principal: AuthDep,
    repo: RepoDep,
    storage: StorageDep,
) -> EdlSolveResponse:
    """Solve one shot camera path for live preview without saving or bumping version."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    if not job.media_manifest_gcs or not job.track_registry_gcs:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Analysis artifacts are not yet available for this job.",
        )

    man_raw = await asyncio.to_thread(
        storage.read_json, gcs_uri_to_object_path(job.media_manifest_gcs)
    )
    reg_raw = await asyncio.to_thread(
        storage.read_json, gcs_uri_to_object_path(job.track_registry_gcs)
    )
    if man_raw is None or reg_raw is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stored analysis artifacts missing.",
        )

    manifest = MediaManifest.model_validate(man_raw)
    registry = TrackRegistry.model_validate(reg_raw)
    patch = payload.segment

    shot = next((s for s in manifest.shots if s.shot_id == patch.shot_id), None)
    if shot is None:
        shot = ShotSegment(
            shot_id=patch.shot_id,
            start_frame=patch.start_frame,
            end_frame=patch.end_frame,
            start_time=patch.start_time,
            end_time=patch.end_time,
            active_rect=manifest.media.global_active_rect,
        )

    shot_tracks = [t for t in registry.tracks if t.shot_id == patch.shot_id]
    if not shot_tracks:
        shot_tracks = registry.tracks

    decision = ShotDecision(
        segment_id=patch.segment_id,
        shot_id=patch.shot_id,
        start_frame=patch.start_frame,
        end_frame=patch.end_frame,
        start_time=patch.start_time,
        end_time=patch.end_time,
        framing_mode=patch.framing_mode,
        smoothing_preset=patch.smoothing_preset,
        primary_track_id=patch.primary_track_id,
        secondary_track_id=patch.secondary_track_id,
        grounded_roi=patch.grounded_roi,
        manual_keyframes=patch.manual_keyframes,
        blur_intensity=patch.blur_intensity,
        protected_text_boxes=patch.protected_text_boxes,
        reviewed=patch.reviewed,
    )

    preview_path = await asyncio.to_thread(
        solve_shot_camera,
        shot,
        decision,
        shot_tracks,
        manifest.media,
        patch.smoothing_preset,
        target_aspect=payload.target_aspect,
    )
    return EdlSolveResponse(segment_id=patch.segment_id, preview_path=preview_path)


@router.get("/jobs/{job_id}/edl", response_model=EdlResponse)
async def get_job_edl(
    job_id: str,
    response: Response,
    principal: AuthDep,
    settings: SettingsDep,
    repo: RepoDep,
    storage: StorageDep,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> EdlResponse:
    """Fetch Studio framing plan with freshly minted short-lived signed GET URLs."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    target_version = version if version is not None else job.active_edl_version
    if target_version < 1:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Framing plan is not yet available for this job.",
        )

    edl_row = await repo.get_edl_version(job.id, target_version)
    if edl_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Version {target_version} not found.",
        )

    edl_obj_path = gcs_uri_to_object_path(edl_row.edl_gcs_uri)
    edl_raw = await asyncio.to_thread(storage.read_json, edl_obj_path)
    if edl_raw is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved framing plan is missing.",
        )
    edl_plan = FramingPlan.model_validate(edl_raw)

    registry: TrackRegistry | None = None
    if job.track_registry_gcs:
        reg_raw = await asyncio.to_thread(
            storage.read_json, gcs_uri_to_object_path(job.track_registry_gcs)
        )
        if reg_raw is not None:
            registry = TrackRegistry.model_validate(reg_raw)

    manifest: MediaManifest | None = None
    if job.media_manifest_gcs:
        man_raw = await asyncio.to_thread(
            storage.read_json, gcs_uri_to_object_path(job.media_manifest_gcs)
        )
        if man_raw is not None:
            manifest = MediaManifest.model_validate(man_raw)

    media_profile: MediaProfile | None = (
        registry.media
        if registry is not None
        else (manifest.media if manifest is not None else None)
    )
    if media_profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media profile artifact missing.",
        )

    ttl_sec = settings.signed_url_ttl_minutes * 60
    source_link = await asyncio.to_thread(
        storage.sign_read_url,
        gcs_uri_to_object_path(job.source_gcs_uri),
        ttl_seconds=ttl_sec,
    )
    thumbnail_sheets, shot_thumbnail_tiles, signed_thumbs = await asyncio.to_thread(
        _resolve_edl_thumbnails, storage, settings, job, manifest, registry, ttl_sec
    )
    tracks: list[Track] = registry.tracks if registry is not None else []

    response.headers["ETag"] = f'"v{edl_row.version}"'
    return EdlResponse(
        edl=edl_plan,
        track_summaries=tracks,
        media_profile=media_profile,
        signed_source_url=source_link.url,
        signed_thumbnails=signed_thumbs,
        thumbnail_sheets=thumbnail_sheets,
        shot_thumbnail_tiles=shot_thumbnail_tiles,
        expires_at=ensure_utc(source_link.expires_at),
    )


@router.put("/jobs/{job_id}/edl", response_model=EdlResponse)
async def update_job_edl(
    job_id: str,
    payload: EdlUpdateRequest,
    response: Response,
    principal: AuthDep,
    settings: SettingsDep,
    repo: RepoDep,
    storage: StorageDep,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> EdlResponse:
    """Save framing edits as immutable version N+1 with If-Match concurrency guard."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    if job.active_edl_version < 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot save edits before analysis completes.",
        )

    expected_version = _parse_if_match_version(if_match)
    if expected_version is None or expected_version != job.active_edl_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'If-Match must match current version "v{job.active_edl_version}".',
        )

    _validate_contiguous_segments(payload.segments)

    prev_edl_row = await repo.get_edl_version(job.id, job.active_edl_version)
    prev_plan: FramingPlan | None = None
    if prev_edl_row is not None:
        prev_raw = await asyncio.to_thread(
            storage.read_json, gcs_uri_to_object_path(prev_edl_row.edl_gcs_uri)
        )
        if prev_raw is not None:
            prev_plan = FramingPlan.model_validate(prev_raw)

    prev_by_seg = {s.segment_id: s for s in prev_plan.segments} if prev_plan is not None else {}

    next_version = job.active_edl_version + 1
    decisions: list[ShotDecision] = []
    for patch in payload.segments:
        prior = _find_prior_segment(patch, prev_plan, prev_by_seg)
        decisions.append(
            ShotDecision(
                segment_id=patch.segment_id,
                shot_id=patch.shot_id,
                start_frame=patch.start_frame,
                end_frame=patch.end_frame,
                start_time=patch.start_time,
                end_time=patch.end_time,
                framing_mode=patch.framing_mode,
                smoothing_preset=patch.smoothing_preset,
                primary_track_id=patch.primary_track_id,
                secondary_track_id=patch.secondary_track_id,
                grounded_roi=patch.grounded_roi,
                manual_keyframes=patch.manual_keyframes,
                blur_intensity=patch.blur_intensity,
                protected_text_boxes=patch.protected_text_boxes,
                confidence=prior.confidence if prior is not None else 1.0,
                needs_review=prior.needs_review if prior is not None else False,
                review_reasons=list(prior.review_reasons) if prior is not None else [],
                reviewed=patch.reviewed,
                rationale=prior.rationale if prior is not None else "Manual edit.",
                preview_path=[],
            )
        )

    candidate_plan = FramingPlan(
        schema_version="3.0",
        job_id=job.id,
        edl_version=next_version,
        target_aspect=payload.target_aspect,
        content_preset=ContentPreset(job.content_preset),
        smoothing_preset=payload.smoothing_preset,
        wide_fallback=payload.wide_fallback,
        source_model=prev_plan.source_model if prev_plan is not None else settings.gemini_model,
        segments=decisions,
    )

    manifest: MediaManifest | None = None
    if job.media_manifest_gcs:
        man_raw = await asyncio.to_thread(
            storage.read_json, gcs_uri_to_object_path(job.media_manifest_gcs)
        )
        if man_raw is not None:
            manifest = MediaManifest.model_validate(man_raw)

    registry: TrackRegistry | None = None
    if job.track_registry_gcs:
        reg_raw = await asyncio.to_thread(
            storage.read_json, gcs_uri_to_object_path(job.track_registry_gcs)
        )
        if reg_raw is not None:
            registry = TrackRegistry.model_validate(reg_raw)

    if manifest is not None and registry is not None:
        solved_plan = await asyncio.to_thread(
            solve_framing_plan, manifest, registry, candidate_plan
        )
        solved_plan = await asyncio.to_thread(
            apply_subject_clipping_flags,
            solved_plan,
            registry,
            manifest,
            threshold=settings.subject_clipped_threshold,
            clear_if_resolved=True,
        )
    else:
        solved_plan = candidate_plan

    edl_obj_path = f"artifacts/{job.id}/edl_v{next_version}.json"
    edl_gcs_uri = f"gs://{settings.artifacts_bucket}/{edl_obj_path}"
    await asyncio.to_thread(storage.write_json, edl_obj_path, solved_plan.model_dump(mode="json"))

    try:
        edl_row = await repo.save_edl_version(
            job.id,
            principal.tenant_id,
            expected_edl_version=expected_version,
            author_type="USER",
            author_id=principal.subject,
            edl_gcs_uri=edl_gcs_uri,
            edl_summary={
                "segment_count": len(solved_plan.segments),
                "reviewed_count": sum(1 for seg in solved_plan.segments if seg.reviewed),
            },
            smoothing_preset=payload.smoothing_preset,
            wide_fallback=payload.wide_fallback,
            target_aspect=payload.target_aspect,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    media_profile: MediaProfile | None = (
        registry.media
        if registry is not None
        else (manifest.media if manifest is not None else None)
    )
    if media_profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Media profile artifact missing.",
        )

    ttl_sec = settings.signed_url_ttl_minutes * 60
    source_link = await asyncio.to_thread(
        storage.sign_read_url,
        gcs_uri_to_object_path(job.source_gcs_uri),
        ttl_seconds=ttl_sec,
    )
    thumbnail_sheets, shot_thumbnail_tiles, signed_thumbs = await asyncio.to_thread(
        _resolve_edl_thumbnails, storage, settings, job, manifest, registry, ttl_sec
    )
    tracks: list[Track] = registry.tracks if registry is not None else []

    response.headers["ETag"] = f'"v{edl_row.version}"'
    return EdlResponse(
        edl=solved_plan,
        track_summaries=tracks,
        media_profile=media_profile,
        signed_source_url=source_link.url,
        signed_thumbnails=signed_thumbs,
        thumbnail_sheets=thumbnail_sheets,
        shot_thumbnail_tiles=shot_thumbnail_tiles,
        expires_at=ensure_utc(source_link.expires_at),
    )
