from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Response, status

from app.api.v1.deps import (
    AuthDep,
    RepoDep,
    SettingsDep,
    StorageDep,
    gcs_uri_to_object_path,
)
from app.db.repository import ConflictError, JobNotFoundError
from app.models.contracts import (
    ContentPreset,
    EdlResponse,
    EdlShotPatch,
    EdlUpdateRequest,
    FramingPlan,
    MediaManifest,
    MediaProfile,
    ShotDecision,
    Track,
    TrackRegistry,
)
from app.services.gcs_signer import MediaStorageService
from worker.stages.stage3_camera import solve_framing_plan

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
    """Fetch Studio EDL payload with freshly minted 15-minute V4 signed GET URLs."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    target_version = version if version is not None else job.active_edl_version
    if target_version < 1:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="EDL is not yet available for this job.",
        )

    edl_row = await repo.get_edl_version(job.id, target_version)
    if edl_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"EDL version {target_version} not found.",
        )

    edl_obj_path = gcs_uri_to_object_path(edl_row.edl_gcs_uri)
    edl_raw = await asyncio.to_thread(storage.read_json, edl_obj_path)
    if edl_raw is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stored EDL artifact missing.",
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
    signed_thumbs = await asyncio.to_thread(
        _sign_shot_thumbnails, storage, manifest, registry, ttl_sec
    )
    tracks: list[Track] = registry.tracks if registry is not None else []

    response.headers["ETag"] = f'"v{edl_row.version}"'
    return EdlResponse(
        edl=edl_plan,
        track_summaries=tracks,
        media_profile=media_profile,
        signed_source_url=source_link.url,
        signed_thumbnails=signed_thumbs,
        expires_at=source_link.expires_at,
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
    """Save HITL EDL edits as immutable version N+1 with If-Match concurrency guard."""
    try:
        job = await repo.require_job(job_id, principal.tenant_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    if job.active_edl_version < 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot edit EDL before initial analysis completes.",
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
        prior = prev_by_seg.get(patch.segment_id)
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
                needs_review=False if patch.reviewed else (prior.needs_review if prior else False),
                review_reasons=prior.review_reasons if prior is not None else [],
                reviewed=patch.reviewed,
                rationale=prior.rationale if prior is not None else "Human editorial override.",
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
    signed_thumbs = await asyncio.to_thread(
        _sign_shot_thumbnails, storage, manifest, registry, ttl_sec
    )
    tracks: list[Track] = registry.tracks if registry is not None else []

    response.headers["ETag"] = f'"v{edl_row.version}"'
    return EdlResponse(
        edl=solved_plan,
        track_summaries=tracks,
        media_profile=media_profile,
        signed_source_url=source_link.url,
        signed_thumbnails=signed_thumbs,
        expires_at=source_link.expires_at,
    )
