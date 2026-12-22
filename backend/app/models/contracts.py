from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    """Base contract model enforcing strict schema validation."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Locked Shared Enumerations (02_global_tdd.md §5.1)
# ---------------------------------------------------------------------------


class JobStatus(StrEnum):
    PENDING_UPLOAD = "PENDING_UPLOAD"
    QUEUED_ANALYSIS = "QUEUED_ANALYSIS"
    ANALYZING = "ANALYZING"
    AWAITING_AUDIT = "AWAITING_AUDIT"
    QUEUED_RENDER = "QUEUED_RENDER"
    RENDERING = "RENDERING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class FramingMode(StrEnum):
    TRACK_SUBJECT = "TRACK_SUBJECT"
    SPEAKER_CUT = "SPEAKER_CUT"
    SPLIT_SCREEN_2UP = "SPLIT_SCREEN_2UP"
    FIT_WIDTH_BLUR_PAD = "FIT_WIDTH_BLUR_PAD"
    STATIC_CENTER = "STATIC_CENTER"
    MANUAL_CROP = "MANUAL_CROP"


class ContentPreset(StrEnum):
    AUTO_DIRECTOR = "AUTO_DIRECTOR"
    SPEAKER_INTERVIEW = "SPEAKER_INTERVIEW"
    SPORTS_ACTION = "SPORTS_ACTION"
    SCREEN_DEMO = "SCREEN_DEMO"


class SmoothingPreset(StrEnum):
    LOCKED = "LOCKED"
    CINEMATIC = "CINEMATIC"
    RESPONSIVE = "RESPONSIVE"


class TargetAspect(StrEnum):
    PORTRAIT_9_16 = "9:16"
    PORTRAIT_4_5 = "4:5"
    SQUARE_1_1 = "1:1"

    @property
    def ratio(self) -> float:
        mapping = {
            TargetAspect.PORTRAIT_9_16: 9.0 / 16.0,
            TargetAspect.PORTRAIT_4_5: 4.0 / 5.0,
            TargetAspect.SQUARE_1_1: 1.0,
        }
        return mapping[self]

    def canvas_size(self, *, low_res: bool = False) -> tuple[int, int]:
        if low_res:
            low_map = {
                TargetAspect.PORTRAIT_9_16: (720, 1280),
                TargetAspect.PORTRAIT_4_5: (720, 900),
                TargetAspect.SQUARE_1_1: (720, 720),
            }
            return low_map[self]
        std_map = {
            TargetAspect.PORTRAIT_9_16: (1080, 1920),
            TargetAspect.PORTRAIT_4_5: (1080, 1350),
            TargetAspect.SQUARE_1_1: (1080, 1080),
        }
        return std_map[self]


class BillingTier(StrEnum):
    INTERACTIVE = "INTERACTIVE"
    ARCHIVE = "ARCHIVE"


class WideFallback(StrEnum):
    FIT_WIDTH_BLUR_PAD = "FIT_WIDTH_BLUR_PAD"
    STATIC_CENTER = "STATIC_CENTER"


class TrackKind(StrEnum):
    FACE = "FACE"
    PERSON = "PERSON"
    OBJECT = "OBJECT"
    GROUNDED_ROI = "GROUNDED_ROI"


# ---------------------------------------------------------------------------
# Canonical Geometry Contracts (02_global_tdd.md §5.5)
# ---------------------------------------------------------------------------


class NormalizedPoint(StrictModel):
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)


class NormalizedBox(StrictModel):
    """Normalized [0.0, 1.0] post-rotation square-pixel display bounding box."""

    x_min: float = Field(ge=0.0, le=1.0)
    y_min: float = Field(ge=0.0, le=1.0)
    x_max: float = Field(ge=0.0, le=1.0)
    y_max: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_ordering(self) -> NormalizedBox:
        if self.x_max <= self.x_min:
            raise ValueError("x_max must be strictly greater than x_min.")
        if self.y_max <= self.y_min:
            raise ValueError("y_max must be strictly greater than y_min.")
        return self

    @property
    def width(self) -> float:
        return self.x_max - self.x_min

    @property
    def height(self) -> float:
        return self.y_max - self.y_min

    @property
    def center_x(self) -> float:
        return 0.5 * (self.x_min + self.x_max)

    @property
    def center_y(self) -> float:
        return 0.5 * (self.y_min + self.y_max)

    @property
    def area(self) -> float:
        return self.width * self.height

    def to_cx_cy_w_h(self) -> tuple[float, float, float, float]:
        return (self.center_x, self.center_y, self.width, self.height)


class GeminiBox1000(StrictModel):
    """Gemini native [0..1000] [y_min, x_min, y_max, x_max] box."""

    y_min: int = Field(ge=0, le=1000)
    x_min: int = Field(ge=0, le=1000)
    y_max: int = Field(ge=0, le=1000)
    x_max: int = Field(ge=0, le=1000)

    @model_validator(mode="after")
    def validate_ordering(self) -> GeminiBox1000:
        if self.x_max <= self.x_min:
            raise ValueError("x_max must be strictly greater than x_min.")
        if self.y_max <= self.y_min:
            raise ValueError("y_max must be strictly greater than y_min.")
        return self

    def to_normalized_box(self) -> NormalizedBox:
        return NormalizedBox(
            x_min=self.x_min / 1000.0,
            y_min=self.y_min / 1000.0,
            x_max=self.x_max / 1000.0,
            y_max=self.y_max / 1000.0,
        )


# ---------------------------------------------------------------------------
# Stage 0 — MediaProfile, ShotSegment, MediaManifest
# ---------------------------------------------------------------------------


def _full_frame_box() -> NormalizedBox:
    return NormalizedBox(x_min=0.0, y_min=0.0, x_max=1.0, y_max=1.0)


class MediaProfile(StrictModel):
    schema_version: str = "3.0"
    source_codec: str
    coded_width: int = Field(gt=0)
    coded_height: int = Field(gt=0)
    rotation_deg: int = 0
    sar: str = "1:1"
    display_width: int = Field(gt=0)
    display_height: int = Field(gt=0)
    source_fps_avg: str
    is_vfr: bool = False
    target_fps_num: int = Field(gt=0)
    target_fps_den: int = Field(default=1, gt=0)
    video_start_time_sec: float = 0.0
    duration_sec: float = Field(gt=0.0)
    total_frames: int = Field(gt=0)
    pix_fmt: str
    color_primaries: str = "unknown"
    color_transfer: str = "unknown"
    color_space: str = "unknown"
    is_hdr: bool = False
    has_audio: bool = False
    audio_codec: str | None = None
    audio_sample_rate: int | None = None
    audio_channels: int | None = None
    narrow_source: bool = False
    global_active_rect: NormalizedBox = Field(default_factory=_full_frame_box)
    warnings: list[str] = Field(default_factory=list)

    @property
    def target_fps(self) -> float:
        return self.target_fps_num / self.target_fps_den

    @property
    def target_fps_str(self) -> str:
        return f"{self.target_fps_num}/{self.target_fps_den}"


class ScreenMetrics(StrictModel):
    static_frame_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    sharp_edge_density: float = Field(default=0.0, ge=0.0, le=1.0)
    active_diff_bbox: NormalizedBox | None = None


class ShotSegment(StrictModel):
    shot_id: str = Field(min_length=1)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    start_time: float = Field(ge=0.0)
    end_time: float = Field(gt=0.0)
    active_rect: NormalizedBox = Field(default_factory=_full_frame_box)
    sample_fps: float | None = Field(default=None, gt=0.0)
    som_keyframe_gcs_uri: str | None = None
    content_signals: ScreenMetrics | None = None
    track_ids: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_interval(self) -> ShotSegment:
        if self.end_frame <= self.start_frame:
            raise ValueError("end_frame must be strictly greater than start_frame.")
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly greater than start_time.")
        return self

    @property
    def duration_sec(self) -> float:
        return self.end_time - self.start_time

    @property
    def frame_count(self) -> int:
        return self.end_frame - self.start_frame


class MediaManifest(StrictModel):
    """Top-level wrapper for artifacts/{job_id}/media_manifest.json."""

    schema_version: str = "3.0"
    job_id: str = Field(min_length=1)
    media: MediaProfile
    shots: list[ShotSegment] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Stage 1 — TrackRegistry (Immutable Air Gap)
# ---------------------------------------------------------------------------


class FaceLandmarks(StrictModel):
    head_bbox: NormalizedBox | None = None
    eye_anchor: NormalizedPoint | None = None
    gaze_dir_x: float = Field(default=0.0, ge=-1.0, le=1.0)
    lip_activity: float = Field(default=0.0, ge=0.0, le=1.0)
    speaking_score: float = Field(default=0.0, ge=0.0, le=1.0)


class TrackFrame(StrictModel):
    frame_idx: int = Field(ge=0)
    time_sec: float = Field(ge=0.0)
    bbox: NormalizedBox
    head_bbox: NormalizedBox | None = None
    eye_anchor: NormalizedPoint | None = None
    gaze_dir_x: float = Field(default=0.0, ge=-1.0, le=1.0)
    lip_activity: float = Field(default=0.0, ge=0.0, le=1.0)
    speaking_score: float = Field(default=0.0, ge=0.0, le=1.0)
    face_landmarks: FaceLandmarks | None = None


class Track(StrictModel):
    track_id: int = Field(ge=1)
    shot_id: str = Field(min_length=1)
    kind: TrackKind
    label: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    linked_person_track_id: int | None = None
    diarized_speaker_tag: str | None = None
    mean_speaking_score: float = Field(default=0.0, ge=0.0, le=1.0)
    frames: list[TrackFrame] = Field(default_factory=list)


class SpeakerTurn(StrictModel):
    start_time: float = Field(ge=0.0)
    end_time: float = Field(gt=0.0)
    speaker_tag: str = Field(min_length=1)
    text: str = ""

    @model_validator(mode="after")
    def validate_times(self) -> SpeakerTurn:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly greater than start_time.")
        return self


class TrackRegistry(StrictModel):
    """Canonical Air Gap artifact (artifacts/{job_id}/track_registry.json)."""

    schema_version: str = "3.0"
    job_id: str = Field(min_length=1)
    media: MediaProfile
    shots: list[ShotSegment] = Field(min_length=1)
    tracks: list[Track] = Field(default_factory=list)
    transcript_segments: list[SpeakerTurn] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Stage 2 & Stage 3 — FramingPlan / EDL & Director Structured Output
# ---------------------------------------------------------------------------


class ManualCropKeyframe(StrictModel):
    frame_idx: int = Field(ge=0)
    time_sec: float = Field(ge=0.0)
    cx: float = Field(ge=0.0, le=1.0)
    cy: float = Field(ge=0.0, le=1.0)
    zoom: float = Field(default=1.0, ge=1.0, le=3.0)


class PreviewPathPoint(StrictModel):
    frame_idx: int = Field(ge=0)
    time_sec: float = Field(ge=0.0)
    cx: float = Field(ge=0.0, le=1.0)
    cy: float = Field(ge=0.0, le=1.0)
    w_norm: float = Field(gt=0.0, le=1.0)
    h_norm: float = Field(gt=0.0, le=1.0)
    top_roi: NormalizedBox | None = None
    bottom_roi: NormalizedBox | None = None


class ShotDecision(StrictModel):
    segment_id: str = Field(min_length=1)
    shot_id: str = Field(min_length=1)
    start_frame: int = Field(ge=0)
    end_frame: int = Field(gt=0)
    start_time: float = Field(ge=0.0)
    end_time: float = Field(gt=0.0)
    framing_mode: FramingMode
    smoothing_preset: SmoothingPreset = SmoothingPreset.CINEMATIC
    primary_track_id: int | None = None
    secondary_track_id: int | None = None
    grounded_roi: NormalizedBox | None = None
    manual_keyframes: list[ManualCropKeyframe] = Field(default_factory=list)
    blur_intensity: float = Field(default=0.7, ge=0.0, le=1.0)
    protected_text_boxes: list[NormalizedBox] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)
    reviewed: bool = False
    rationale: str = Field(default="", max_length=240)
    preview_path: list[PreviewPathPoint] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_decision(self) -> ShotDecision:
        if self.end_frame <= self.start_frame:
            raise ValueError("end_frame must be strictly greater than start_frame.")
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly greater than start_time.")
        if self.framing_mode == FramingMode.MANUAL_CROP and not self.manual_keyframes:
            raise ValueError("MANUAL_CROP requires at least one ManualCropKeyframe.")
        if self.framing_mode == FramingMode.SPLIT_SCREEN_2UP:
            if self.primary_track_id is None or self.secondary_track_id is None:
                raise ValueError(
                    "SPLIT_SCREEN_2UP requires both primary_track_id and secondary_track_id."
                )
            if self.primary_track_id == self.secondary_track_id:
                raise ValueError(
                    "SPLIT_SCREEN_2UP requires distinct primary_track_id and secondary_track_id."
                )
        return self


class FramingPlan(StrictModel):
    """Canonical versioned EDL artifact (artifacts/{job_id}/edl_v{version}.json)."""

    schema_version: str = "3.0"
    job_id: str = Field(min_length=1)
    edl_version: int = Field(default=1, ge=1)
    target_aspect: TargetAspect = TargetAspect.PORTRAIT_9_16
    content_preset: ContentPreset = ContentPreset.AUTO_DIRECTOR
    smoothing_preset: SmoothingPreset = SmoothingPreset.CINEMATIC
    wide_fallback: WideFallback = WideFallback.FIT_WIDTH_BLUR_PAD
    source_model: str = "gemini-4-hydrogen"
    segments: list[ShotDecision] = Field(min_length=1)


class DirectorSegmentOutput(StrictModel):
    """Per-segment Structured Output schema emitted by Vertex AI gemini-4-hydrogen."""

    shot_id: str = Field(min_length=1)
    start_time: float = Field(ge=0.0)
    end_time: float = Field(gt=0.0)
    framing_mode: FramingMode
    smoothing_preset: SmoothingPreset
    primary_track_id: int | None = None
    secondary_track_id: int | None = None
    grounded_roi: GeminiBox1000 | None = None
    protected_text_boxes: list[GeminiBox1000] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str = Field(max_length=240)

    @model_validator(mode="after")
    def validate_times(self) -> DirectorSegmentOutput:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be strictly greater than start_time.")
        return self


class DirectorChapterOutput(StrictModel):
    """Chapter-level Structured Output schema emitted by Vertex AI gemini-4-hydrogen."""

    chapter_index: int = Field(ge=0)
    segments: list[DirectorSegmentOutput] = Field(min_length=1)
