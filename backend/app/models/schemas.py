from pydantic import BaseModel, Field
from typing import List, Dict, Optional

class BoundingBox(BaseModel):
    time_offset: float
    x_min: float
    y_min: float
    x_max: float
    y_max: float

class Track(BaseModel):
    track_id: int
    confidence: float
    frames: List[BoundingBox]

class Shot(BaseModel):
    shot_id: str
    start_time: float
    end_time: float
    keyframe_url: str # GCS URL for the Set-of-Marks image
    selected_track_id: Optional[int] = None # Populated by Module B (Gemini)
    available_tracks: List[Track]

class JobMetadata(BaseModel):
    job_id: str
    video_url: str = ""
    video_width: int
    video_height: int
    shots: List[Shot]

class SegmentInstruction(BaseModel):
    segment_index: int
    start_time: float
    end_time: float
    ffmpeg_crop_expression: str # e.g., "crop=w=608:h=1080:x='if(...)'"

class RenderManifest(BaseModel):
    job_id: str
    source_video_gs_url: str
    segments: List[SegmentInstruction]

class JobCreateRequest(BaseModel):
    source_gs_url: str
    aggressiveness: float = 1.0 # default aggressiveness factor
    priority_target: str = "speaker" # or "action"

class JobStatusResponse(BaseModel):
    job_id: str
    status: str # "Pending", "Analyzing", "AwaitingAudit", "Rendering", "Completed"
    result_url: Optional[str] = None
