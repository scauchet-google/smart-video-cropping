import asyncio
import logging
import os
import uuid

from dotenv import load_dotenv
from fastapi import (
    BackgroundTasks,
    FastAPI,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()

log_level_str = os.getenv("LOG_LEVEL", "INFO").upper()
log_level = getattr(logging, log_level_str, logging.INFO)

logging.basicConfig(
    level=log_level,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    force=True,
)

from google.cloud import storage

from app.models.schemas import (
    BoundingBox,
    JobCreateRequest,
    JobMetadata,
    JobStatusResponse,
    Shot,
    Track,
)
from app.services.module_a_eyes import ModuleA_Eyes
from app.services.module_b_brain import ModuleB_Brain
from app.services.module_c_touch import generate_ffmpeg_expression
from app.services.module_d_hands import ModuleD_Hands

app = FastAPI(title="Smart-Cropping Engine V2 - Control Plane")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mock Database & WebSocket Manager
jobs_db: dict[str, dict] = {}
metadata_db: dict[str, JobMetadata] = {}


class ConnectionManager:
    def __init__(self):
        self.active_connections: dict[str, list[WebSocket]] = {}

    async def connect(self, websocket: WebSocket, job_id: str):
        await websocket.accept()
        if job_id not in self.active_connections:
            self.active_connections[job_id] = []
        self.active_connections[job_id].append(websocket)

        if job_id in jobs_db:
            for msg in jobs_db[job_id].get("messages", []):
                try:
                    await websocket.send_json(msg)
                except Exception:
                    pass

    def disconnect(self, websocket: WebSocket, job_id: str):
        if job_id in self.active_connections:
            self.active_connections[job_id].remove(websocket)

    async def send_message(self, message: dict, job_id: str):
        if job_id in jobs_db:
            if "messages" not in jobs_db[job_id]:
                jobs_db[job_id]["messages"] = []
            jobs_db[job_id]["messages"].append(message)

        if job_id in self.active_connections:
            for connection in self.active_connections[job_id]:
                try:
                    await connection.send_json(message)
                except Exception:
                    pass


manager = ConnectionManager()


async def get_video_dimensions(source_url: str):
    token = None
    if source_url.startswith("gs://"):
        source_url = source_url.replace("gs://", "https://storage.googleapis.com/")
        try:
            import google.auth
            from google.auth.transport.requests import Request

            credentials, _ = google.auth.default()
            credentials.refresh(Request())
            token = credentials.token
        except Exception as e:
            logging.warning(f"Failed to fetch GCP token for ffprobe: {e}")

    cmd = [
        "ffprobe",
        "-v",
        "error",
    ]
    if token:
        cmd.extend(["-headers", f"Authorization: Bearer {token}"])

    cmd.extend(
        [
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=s=x:p=0",
            source_url,
        ]
    )
    process = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await process.communicate()

    if process.returncode != 0:
        raise Exception(f"Failed to probe video dimensions: {stderr.decode()}")

    dimensions = stdout.decode().strip().split("x")
    return int(dimensions[0]), int(dimensions[1])


# --- BACKGROUND TASKS ---
async def run_phase_1(job_id: str, gcs_uri: str, target_type: str):
    await manager.send_message(
        {
            "job_id": job_id,
            "status": "Analyzing",
            "module": "Module A (The Eyes)",
            "log": "Running Temporal Segmentation & Geometric Indexing...",
        },
        job_id,
    )

    # Run Module A (Video Intelligence)
    try:
        eyes = ModuleA_Eyes(target_type=target_type)
        tracking_data, shots_data = await eyes.analyze_video(gcs_uri)
        await manager.send_message(
            {
                "job_id": job_id,
                "status": "Analyzing",
                "module": "Module A (The Eyes)",
                "log": f"Found {len(tracking_data)} distinct tracks and {len(shots_data)} shots.",
            },
            job_id,
        )
    except Exception as e:
        await manager.send_message(
            {"job_id": job_id, "status": "Error", "log": f"Module A Failed: {str(e)}"},
            job_id,
        )
        jobs_db[job_id]["status"] = "Error"
        return

    await manager.send_message(
        {
            "job_id": job_id,
            "status": "Analyzing",
            "module": "Module B (The Brain)",
            "log": "Gemini 3.0 analyzing Set-of-Marks keyframes for each shot...",
        },
        job_id,
    )

    # Run Module B (Gemini / AI Selection)
    try:
        # Yield to the event loop so the WebSocket message has time to transmit
        # before the synchronous Vertex API call blocks the entire async thread.
        await asyncio.sleep(0.1)

        brain = ModuleB_Brain(target_type=target_type)
        selected_tracks_mapping = await brain.analyze_scene(gcs_uri, tracking_data, shots_data)
        await manager.send_message(
            {
                "job_id": job_id,
                "status": "Analyzing",
                "module": "Module B (The Brain)",
                "log": f"Gemini mapped {len(selected_tracks_mapping)} shots to tracks.",
            },
            job_id,
        )
    except Exception as e:
        await manager.send_message(
            {"job_id": job_id, "status": "Error", "log": f"Module B Failed: {str(e)}"},
            job_id,
        )
        jobs_db[job_id]["status"] = "Error"
        return

    await manager.send_message(
        {
            "job_id": job_id,
            "status": "Analyzing",
            "module": "Module C (The Touch)",
            "log": "Applying One Euro Filter & Cinematic Clamping...",
        },
        job_id,
    )
    await asyncio.sleep(1)  # Module C Math stub wrapper

    # Generate Metadata
    tracks_models = []
    for t_data in tracking_data:
        boxes = [BoundingBox(**b) for b in t_data["frames"]]
        tracks_models.append(
            Track(
                track_id=t_data["track_id"],
                confidence=t_data["confidence"],
                frames=boxes,
            )
        )

    source_url = jobs_db.get(job_id, {}).get("source_url", "")
    public_video_url = source_url
    if source_url.startswith("gs://"):
        try:
            client = storage.Client()
            parts = source_url.replace("gs://", "").split("/", 1)
            if len(parts) == 2:
                bucket = client.bucket(parts[0])
                blob = bucket.blob(parts[1])
                from datetime import timedelta

                public_video_url = blob.generate_signed_url(version="v4", expiration=timedelta(hours=4), method="GET")
            else:
                public_video_url = f"http://localhost:8000/api/v1/jobs/{job_id}/source_video"
        except Exception:
            public_video_url = f"http://localhost:8000/api/v1/jobs/{job_id}/source_video"

    # Fetch real video dimensions dynamically via ffprobe
    try:
        video_width, video_height = await get_video_dimensions(source_url)
    except Exception as e:
        await manager.send_message(
            {
                "job_id": job_id,
                "status": "Error",
                "log": f"Failed to get dimensions: {str(e)}",
            },
            job_id,
        )
        jobs_db[job_id]["status"] = "Error"
        return

    # Build Shots models
    shots_models = []
    for shot_data in shots_data:
        shot_id = shot_data["shot_id"]
        # Allow fallback if Gemini missed a shot or returned null
        selected_track_id = selected_tracks_mapping.get(shot_id)
        if selected_track_id is None:
            selected_track_id = 1

        # Filter available tracks to only include boxes within this shot's time range
        shot_start = shot_data["start_time"]
        shot_end = shot_data["end_time"]
        available_tracks_for_shot = []
        for track in tracks_models:
            frames_in_shot = [f for f in track.frames if shot_start <= f.time_offset <= shot_end]
            if frames_in_shot:
                available_tracks_for_shot.append(
                    Track(
                        track_id=track.track_id,
                        confidence=track.confidence,
                        frames=frames_in_shot,
                    )
                )

        shots_models.append(
            Shot(
                shot_id=shot_id,
                start_time=shot_start,
                end_time=shot_end,
                keyframe_url="https://storage.googleapis.com/fsa-smart-crop-mock/kf1.jpg",  # Placeholder
                selected_track_id=selected_track_id,
                available_tracks=available_tracks_for_shot,
            )
        )

    metadata_db[job_id] = JobMetadata(
        job_id=job_id,
        video_url=public_video_url,
        video_width=video_width,
        video_height=video_height,
        shots=shots_models,
    )

    jobs_db[job_id]["status"] = "AwaitingAudit"
    await manager.send_message(
        {
            "job_id": job_id,
            "status": "AwaitingAudit",
            "log": "Pipeline Paused. Awaiting Human-in-the-Loop Audit.",
        },
        job_id,
    )


async def run_phase_2(job_id: str):
    await manager.send_message(
        {
            "job_id": job_id,
            "status": "Rendering",
            "module": "Module D (The Hands)",
            "log": "Preparing FFmpeg local map-reduce parameters...",
        },
        job_id,
    )

    try:
        if job_id not in metadata_db:
            raise Exception("Metadata not found. Cannot render without valid metadata.")

        metadata = metadata_db[job_id]

        # We need to construct a complex ffmpeg expression for multiple shots.
        # However Module C generate_ffmpeg_expression currently expects a single list of trajectories.
        # For a full implementation with multiple shots, we should either run ffmpeg per shot and concat,
        # or build a massive chained crop filter using 'between(t, start, end)'.

        # For now, let's assemble all trajectories from all selected shots,
        # relying on the timestamps to guide the filter. The OneEuro filter inside generate_ffmpeg_expression
        # might have jumps at shot boundaries if not handled carefully, but we will pass the combined
        # trajectories into it as a first pass.

        all_trajectories = []
        for shot in metadata.shots:
            selected_track_id = shot.selected_track_id

            # Find the selected track data
            target_track = next(
                (t for t in shot.available_tracks if t.track_id == selected_track_id),
                None,
            )
            if not target_track:
                logging.warning(f"Selected track {selected_track_id} not found in shot {shot.shot_id}.")
                continue

            for frame in target_track.frames:
                # Essential: Only include bounding boxes that strictly belong to this shot's time duration.
                # Since tracks span the whole video, we must slice it per shot to prevent the crop
                # window from trying to be in two places at once when we combine them.
                if shot.start_time <= frame.time_offset <= shot.end_time:
                    center_x = (frame.x_min + frame.x_max) / 2.0
                    all_trajectories.append({"t": frame.time_offset, "v_x": center_x * metadata.video_width})

        # Sort trajectories by time just in case
        all_trajectories.sort(key=lambda x: x["t"])

        # Apply smoothing / Touch mathematics to get crop expression string
        await manager.send_message(
            {
                "job_id": job_id,
                "status": "Rendering",
                "module": "Module C (The Touch)",
                "log": "Generating cinematic constraint expression for all shots...",
            },
            job_id,
        )
        crop_width = int(metadata.video_height * (9 / 16))  # 9:16 target width dynamically
        crop_expr = generate_ffmpeg_expression(all_trajectories, crop_width, metadata.video_width)

        await manager.send_message(
            {
                "job_id": job_id,
                "status": "Rendering",
                "module": "Module D (The Hands)",
                "log": "Executing local ffmpeg pipeline...",
            },
            job_id,
        )

        # Instantiate Rendering Hand
        hands = ModuleD_Hands()
        source_url = jobs_db[job_id]["source_url"]

        token = None
        if source_url.startswith("gs://"):
            source_url = source_url.replace("gs://", "https://storage.googleapis.com/")
            try:
                import google.auth
                from google.auth.transport.requests import Request

                credentials, _ = google.auth.default()
                credentials.refresh(Request())
                token = credentials.token
            except Exception as e:
                logging.warning(f"Failed to fetch GCP token for ffmpeg: {e}")

        output_prefix = f"./output_{job_id}.mp4"

        # Render the video locally
        local_result_path = await hands.render_video(source_url, crop_expr, output_prefix, token=token)

        # Upload the rendered output to GCS
        await manager.send_message(
            {
                "job_id": job_id,
                "status": "Rendering",
                "module": "Module D (The Hands)",
                "log": "Uploading final output to Cloud Storage...",
            },
            job_id,
        )

        output_bucket_name = os.getenv("GCS_OUTPUT_BUCKET", "fsa-smart-crop-outputs")

        try:
            storage_client = storage.Client()
            bucket = storage_client.bucket(output_bucket_name)
            blob_name = f"outputs/{job_id}.mp4"
            blob = bucket.blob(blob_name)

            # Upload the local file
            blob.upload_from_filename(local_result_path, content_type="video/mp4")

            # Ensure the file is completely uploaded before returning public URL
            # In production we might use a signed URL if the bucket isn't strictly public
            try:
                # Try to generate signed URL. This will work in production with a Service Account key.
                from datetime import timedelta

                result_url = blob.generate_signed_url(version="v4", expiration=timedelta(hours=4), method="GET")
            except Exception:
                # Fallback for local development using Application Default Credentials
                # Instead of returning a 403 public URL, we return a local FastAPI proxy URL
                result_url = f"http://localhost:8000/api/v1/jobs/{job_id}/video"

            # Clean up the local file
            if os.path.exists(local_result_path):
                os.remove(local_result_path)

        except Exception as upload_err:
            raise Exception(f"Failed to upload output to GCS: {str(upload_err)}")

        jobs_db[job_id]["status"] = "Completed"
        jobs_db[job_id]["result_url"] = result_url
        await manager.send_message(
            {
                "job_id": job_id,
                "status": "Completed",
                "log": "Rendering and Upload finished successfully.",
                "result_url": result_url,
            },
            job_id,
        )

    except Exception as e:
        await manager.send_message(
            {"job_id": job_id, "status": "Error", "log": f"Rendering Failed: {str(e)}"},
            job_id,
        )
        jobs_db[job_id]["status"] = "Error"
        return


# --- API ENDPOINTS ---
from fastapi import Request
from fastapi.responses import StreamingResponse


@app.get("/api/v1/jobs/{job_id}/source_video")
async def stream_source_video(job_id: str, request: Request):
    """
    Reverse proxies the source video from GCS directly to the client.
    """
    if job_id not in jobs_db:
        raise HTTPException(status_code=404, detail="Job not found")

    source_url = jobs_db[job_id]["source_url"]
    if not source_url.startswith("gs://"):
        raise HTTPException(status_code=400, detail="Source is not a GCS URI")

    parts = source_url.replace("gs://", "").split("/", 1)
    if len(parts) != 2:
        raise HTTPException(status_code=400, detail="Invalid GCS URI")

    bucket_name = parts[0]
    blob_name = parts[1]

    storage_client = storage.Client()
    bucket = storage_client.bucket(bucket_name)
    blob = bucket.blob(blob_name)

    if not blob.exists():
        raise HTTPException(status_code=404, detail="Source Video not found")

    blob.reload()
    file_size = blob.size

    range_header = request.headers.get("Range", 0)

    if range_header:
        start, end = str(range_header).replace("bytes=", "").split("-")
        start = int(start)
        end = int(end) if end else file_size - 1
        length = end - start + 1

        def iterfile():
            chunk = blob.download_as_bytes(start=start, end=end)
            yield chunk

        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Type": "video/mp4",
        }
        return StreamingResponse(iterfile(), status_code=206, headers=headers)
    else:

        def iterfile():
            chunk_size = 1024 * 1024  # 1MB chunks
            with blob.open("rb") as f:
                while chunk := f.read(chunk_size):
                    yield chunk

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Content-Type": "video/mp4",
        }
        return StreamingResponse(iterfile(), status_code=200, headers=headers)


@app.get("/api/v1/jobs/{job_id}/video")
async def stream_result_video(job_id: str, request: Request):
    """
    Reverse proxies the video from GCS directly to the client.
    This bypasses the need for Signed URLs or Public Buckets during local development.
    Supports HTTP Range requests essential for HTML5 <video> seeking.
    """
    output_bucket_name = os.getenv("GCS_OUTPUT_BUCKET", "fsa-smart-crop-outputs")
    blob_name = f"outputs/{job_id}.mp4"

    storage_client = storage.Client()
    bucket = storage_client.bucket(output_bucket_name)
    blob = bucket.blob(blob_name)

    if not blob.exists():
        raise HTTPException(status_code=404, detail="Video not found")

    blob.reload()
    file_size = blob.size

    range_header = request.headers.get("Range", 0)

    if range_header:
        start, end = range_header.replace("bytes=", "").split("-")
        start = int(start)
        end = int(end) if end else file_size - 1
        length = end - start + 1

        def iterfile():
            # Download as chunk
            chunk = blob.download_as_bytes(start=start, end=end)
            yield chunk

        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Type": "video/mp4",
        }
        return StreamingResponse(iterfile(), status_code=206, headers=headers)
    else:

        def iterfile():
            chunk_size = 1024 * 1024  # 1MB chunks
            with blob.open("rb") as f:
                while chunk := f.read(chunk_size):
                    yield chunk

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Content-Type": "video/mp4",
        }
        return StreamingResponse(iterfile(), status_code=200, headers=headers)


@app.post("/api/v1/jobs/upload-url")
async def generate_upload_url():
    # Mocking signed URL generation
    return {
        "upload_url": "mock_signed_url_direct_to_gcs",
        "gs_uri": f"gs://fsa-smart-crop-raw-input/mock_video_{uuid.uuid4().hex}.mp4",
    }


@app.post("/api/v1/jobs", response_model=JobStatusResponse)
async def create_job(request: JobCreateRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())
    jobs_db[job_id] = {
        "job_id": job_id,
        "status": "Pending",
        "source_url": request.source_gs_url,
    }
    background_tasks.add_task(run_phase_1, job_id, request.source_gs_url, request.priority_target)
    return JobStatusResponse(job_id=job_id, status="Pending")


@app.get("/api/v1/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(job_id: str):
    if job_id not in jobs_db:
        raise HTTPException(status_code=404, detail="Job not found")
    job_data = jobs_db[job_id]
    return JobStatusResponse(job_id=job_id, status=job_data["status"], result_url=job_data.get("result_url"))


@app.get("/api/v1/jobs/{job_id}/metadata", response_model=JobMetadata)
async def get_job_metadata(job_id: str):
    if job_id not in metadata_db:
        raise HTTPException(status_code=404, detail="Metadata not found or job not ready")
    return metadata_db[job_id]


@app.put("/api/v1/jobs/{job_id}/metadata")
async def update_job_metadata(job_id: str, metadata: JobMetadata):
    if job_id not in jobs_db:
        raise HTTPException(status_code=404, detail="Job not found")
    metadata_db[job_id] = metadata
    return {"status": "success"}


@app.post("/api/v1/jobs/{job_id}/render")
async def trigger_render(job_id: str, background_tasks: BackgroundTasks):
    if job_id not in jobs_db:
        raise HTTPException(status_code=404, detail="Job not found")
    jobs_db[job_id]["status"] = "Rendering"
    background_tasks.add_task(run_phase_2, job_id)
    return {"status": "Rendering started"}


@app.websocket("/ws/jobs/{job_id}")
async def websocket_endpoint(websocket: WebSocket, job_id: str):
    await manager.connect(websocket, job_id)
    try:
        while True:
            await websocket.receive_text()
            # Can handle incoming WS messages if needed
    except WebSocketDisconnect:
        manager.disconnect(websocket, job_id)
