"""Stage 1 dense local perception (MediaPipe + OpenCV offline fallback) and ASD fusion."""

from __future__ import annotations

import logging
import math
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray
from scipy.optimize import linear_sum_assignment

from app.models.contracts import (
    FaceLandmarks,
    MediaManifest,
    NormalizedBox,
    NormalizedPoint,
    ScreenMetrics,
    ShotSegment,
    SpeakerTurn,
    Track,
    TrackFrame,
    TrackKind,
    TrackRegistry,
)

logger = logging.getLogger(__name__)

_FACE_MODEL_NAMES = ("face_landmarker.task",)
_POSE_MODEL_NAMES = (
    "pose_landmarker_lite.task",
    "pose_landmarker_full.task",
    "pose_landmarker.task",
)
_OBJECT_MODEL_NAMES = ("efficientdet_lite2.tflite", "efficientdet_lite0.tflite")

_MIN_BOX_SPAN = 1e-3
_DEFAULT_SAMPLE_FPS = 10.0


@dataclass(slots=True)
class _Detection:
    kind: TrackKind
    label: str
    confidence: float
    bbox: NormalizedBox
    head_bbox: NormalizedBox | None = None
    eye_anchor: NormalizedPoint | None = None
    gaze_dir_x: float = 0.0
    lip_activity: float = 0.0


@dataclass(slots=True)
class _ActiveTrack:
    track_id: int
    shot_id: str
    kind: TrackKind
    label: str
    confidences: list[float] = field(default_factory=list)
    frames: list[TrackFrame] = field(default_factory=list)
    last_seen_step: int = 0
    vx: float = 0.0
    vy: float = 0.0


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _make_box(x_min: float, y_min: float, x_max: float, y_max: float) -> NormalizedBox | None:
    x0 = _clamp01(x_min)
    y0 = _clamp01(y_min)
    x1 = _clamp01(x_max)
    y1 = _clamp01(y_max)
    if (x1 - x0) < _MIN_BOX_SPAN or (y1 - y0) < _MIN_BOX_SPAN:
        return None
    return NormalizedBox(x_min=x0, y_min=y0, x_max=x1, y_max=y1)


def _box_iou(a: NormalizedBox, b: NormalizedBox) -> float:
    ix0 = max(a.x_min, b.x_min)
    iy0 = max(a.y_min, b.y_min)
    ix1 = min(a.x_max, b.x_max)
    iy1 = min(a.y_max, b.y_max)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = a.area + b.area - inter
    return inter / union if union > 0.0 else 0.0


def _expand_head_box(face_box: NormalizedBox) -> NormalizedBox:
    h = face_box.height
    w = face_box.width
    return NormalizedBox(
        x_min=_clamp01(face_box.x_min - 0.12 * w),
        y_min=_clamp01(face_box.y_min - 0.35 * h),
        x_max=_clamp01(face_box.x_max + 0.12 * w),
        y_max=_clamp01(face_box.y_max + 0.08 * h),
    )


def _find_model_file(search_dirs: list[Path], names: tuple[str, ...]) -> Path | None:
    for directory in search_dirs:
        if not directory.is_dir():
            continue
        for name in names:
            candidate = directory / name
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
    return None


def _candidate_model_dirs(model_cache_dir: Path | None) -> list[Path]:
    dirs: list[Path] = []
    if model_cache_dir is not None:
        dirs.append(model_cache_dir)
    env_dir = os.getenv("MEDIAPIPE_MODEL_DIR")
    if env_dir:
        dirs.append(Path(env_dir))
    dirs.append(Path(__file__).resolve().parents[1] / "models")
    dirs.append(Path.home() / ".cache" / "smart-crop" / "mediapipe")
    return dirs


class _PerceptionBackend:
    """Unified detector running MediaPipe when bundles exist, with OpenCV offline fallback."""

    def __init__(
        self,
        *,
        model_cache_dir: Path | None = None,
        enable_mediapipe: bool = True,
    ) -> None:
        self._face_landmarker: Any = None
        self._pose_landmarker: Any = None
        self._object_detector: Any = None
        self._mp_module: Any = None
        self._prev_gray_small: NDArray[np.uint8] | None = None

        if enable_mediapipe:
            self._try_init_mediapipe(model_cache_dir)

        cv2_data = getattr(cv2, "data", None)
        haarcascades = getattr(cv2_data, "haarcascades", None)
        self._haar_face: Any = None
        if isinstance(haarcascades, str):
            cascade_dir = Path(haarcascades)
            face_xml = cascade_dir / "haarcascade_frontalface_alt.xml"
            if not face_xml.is_file():
                face_xml = cascade_dir / "haarcascade_frontalface_default.xml"
            if face_xml.is_file():
                self._haar_face = cv2.CascadeClassifier(str(face_xml))
        self._hog: Any = cv2.HOGDescriptor()
        get_people_detector = getattr(cv2, "HOGDescriptor_getDefaultPeopleDetector", None)
        if callable(get_people_detector):
            self._hog.setSVMDetector(get_people_detector())
        else:
            self._hog = None

    def _try_init_mediapipe(self, model_cache_dir: Path | None) -> None:
        search_dirs = _candidate_model_dirs(model_cache_dir)
        face_path = _find_model_file(search_dirs, _FACE_MODEL_NAMES)
        pose_path = _find_model_file(search_dirs, _POSE_MODEL_NAMES)
        obj_path = _find_model_file(search_dirs, _OBJECT_MODEL_NAMES)
        if face_path is None and pose_path is None and obj_path is None:
            logger.info(
                "No local MediaPipe bundles found in %s; using OpenCV offline detectors.",
                [str(d) for d in search_dirs],
            )
            return

        try:
            import mediapipe as mp
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision as mp_vision

            self._mp_module = mp
            if face_path is not None:
                self._face_landmarker = mp_vision.FaceLandmarker.create_from_options(
                    mp_vision.FaceLandmarkerOptions(
                        base_options=mp_python.BaseOptions(model_asset_path=str(face_path)),
                        running_mode=mp_vision.RunningMode.IMAGE,
                        num_faces=6,
                        output_face_blendshapes=True,
                        output_facial_transformation_matrixes=True,
                    )
                )
            if pose_path is not None:
                self._pose_landmarker = mp_vision.PoseLandmarker.create_from_options(
                    mp_vision.PoseLandmarkerOptions(
                        base_options=mp_python.BaseOptions(model_asset_path=str(pose_path)),
                        running_mode=mp_vision.RunningMode.IMAGE,
                        num_poses=6,
                    )
                )
            if obj_path is not None:
                self._object_detector = mp_vision.ObjectDetector.create_from_options(
                    mp_vision.ObjectDetectorOptions(
                        base_options=mp_python.BaseOptions(model_asset_path=str(obj_path)),
                        running_mode=mp_vision.RunningMode.IMAGE,
                        score_threshold=0.35,
                        max_results=8,
                    )
                )
        except Exception as exc:
            logger.warning("MediaPipe initialization failed (%s); falling back to OpenCV.", exc)
            self.close()

    def reset_shot(self) -> None:
        self._prev_gray_small = None

    def close(self) -> None:
        for attr in ("_face_landmarker", "_pose_landmarker", "_object_detector"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    logger.debug("Ignoring close error on %s", attr)
                setattr(self, attr, None)

    def detect(
        self,
        frame_bgr: NDArray[np.uint8],
        active_rect: NormalizedBox,
        prev_frame_bgr: NDArray[np.uint8] | None,
    ) -> list[_Detection]:
        h, w = frame_bgr.shape[:2]
        ax0 = int(round(active_rect.x_min * w))
        ay0 = int(round(active_rect.y_min * h))
        ax1 = max(ax0 + 2, int(round(active_rect.x_max * w)))
        ay1 = max(ay0 + 2, int(round(active_rect.y_max * h)))
        crop_bgr = frame_bgr[ay0:ay1, ax0:ax1]
        ch, cw = crop_bgr.shape[:2]
        if ch < 2 or cw < 2:
            return []

        detections: list[_Detection] = []
        used_mp_face = False
        used_mp_pose = False

        if self._mp_module is not None and (
            self._face_landmarker is not None
            or self._pose_landmarker is not None
            or self._object_detector is not None
        ):
            rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
            mp_img = self._mp_module.Image(image_format=self._mp_module.ImageFormat.SRGB, data=rgb)

            if self._face_landmarker is not None:
                used_mp_face = True
                detections.extend(self._detect_mediapipe_faces(mp_img, active_rect))
            if self._pose_landmarker is not None:
                used_mp_pose = True
                detections.extend(self._detect_mediapipe_poses(mp_img, active_rect))
            if self._object_detector is not None:
                detections.extend(
                    self._detect_mediapipe_objects(mp_img, cw, ch, active_rect, detections)
                )

        if not used_mp_face:
            detections.extend(
                self._detect_opencv_faces(crop_bgr, prev_frame_bgr, ax0, ay0, cw, ch, w, h)
            )
        if not used_mp_pose and not any(d.kind == TrackKind.FACE for d in detections):
            detections.extend(self._detect_opencv_people(crop_bgr, ax0, ay0, cw, ch, w, h))

        if not detections:
            detections.extend(self._detect_motion_or_salient(crop_bgr, active_rect))

        return detections

    def _detect_mediapipe_faces(self, mp_img: Any, active_rect: NormalizedBox) -> list[_Detection]:
        out: list[_Detection] = []
        result = self._face_landmarker.detect(mp_img)
        face_landmarks_list = getattr(result, "face_landmarks", None) or []
        blendshapes_list = getattr(result, "face_blendshapes", None) or []
        matrices_list = getattr(result, "facial_transformation_matrixes", None) or []

        aw = active_rect.width
        ah = active_rect.height

        for idx, landmarks in enumerate(face_landmarks_list):
            if not landmarks:
                continue
            xs = [active_rect.x_min + float(lm.x) * aw for lm in landmarks]
            ys = [active_rect.y_min + float(lm.y) * ah for lm in landmarks]
            box = _make_box(min(xs), min(ys), max(xs), max(ys))
            if box is None:
                continue

            # Eye anchor from iris landmarks (468, 473) or eye corners (33, 263).
            if len(landmarks) > 473:
                ex = 0.5 * (float(landmarks[468].x) + float(landmarks[473].x))
                ey = 0.5 * (float(landmarks[468].y) + float(landmarks[473].y))
            elif len(landmarks) > 263:
                ex = 0.5 * (float(landmarks[33].x) + float(landmarks[263].x))
                ey = 0.5 * (float(landmarks[33].y) + float(landmarks[263].y))
            else:
                ex = (box.center_x - active_rect.x_min) / max(aw, 1e-6)
                ey = (box.y_min + 0.38 * box.height - active_rect.y_min) / max(ah, 1e-6)
            eye_anchor = NormalizedPoint(
                x=_clamp01(active_rect.x_min + ex * aw),
                y=_clamp01(active_rect.y_min + ey * ah),
            )

            lip_activity = 0.0
            if idx < len(blendshapes_list):
                scores = {str(cat.category_name): float(cat.score) for cat in blendshapes_list[idx]}
                jaw_open = scores.get("jawOpen", 0.0)
                mouth_funnel = scores.get("mouthFunnel", 0.0)
                mouth_close = scores.get("mouthClose", 1.0)
                lip_activity = _clamp01(
                    0.6 * jaw_open + 0.25 * mouth_funnel + 0.15 * (1.0 - mouth_close)
                )

            gaze_dir_x = 0.0
            if idx < len(matrices_list):
                mat = np.asarray(matrices_list[idx], dtype=np.float64)
                if mat.shape[0] >= 3 and mat.shape[1] >= 3:
                    # Forward axis X component encodes horizontal yaw direction.
                    gaze_dir_x = max(-1.0, min(1.0, float(-mat[0, 2])))

            out.append(
                _Detection(
                    kind=TrackKind.FACE,
                    label="face",
                    confidence=0.92,
                    bbox=box,
                    head_bbox=_expand_head_box(box),
                    eye_anchor=eye_anchor,
                    gaze_dir_x=gaze_dir_x,
                    lip_activity=lip_activity,
                )
            )
        return out

    def _detect_mediapipe_poses(self, mp_img: Any, active_rect: NormalizedBox) -> list[_Detection]:
        out: list[_Detection] = []
        result = self._pose_landmarker.detect(mp_img)
        poses = getattr(result, "pose_landmarks", None) or []
        aw = active_rect.width
        ah = active_rect.height

        for landmarks in poses:
            visible = [lm for lm in landmarks if float(getattr(lm, "visibility", 1.0)) >= 0.35]
            if len(visible) < 4:
                continue
            xs = [active_rect.x_min + float(lm.x) * aw for lm in visible]
            ys = [active_rect.y_min + float(lm.y) * ah for lm in visible]
            box = _make_box(min(xs), min(ys), max(xs), max(ys))
            if box is None:
                continue
            conf = float(np.mean([float(getattr(lm, "visibility", 0.8)) for lm in visible]))
            out.append(
                _Detection(
                    kind=TrackKind.PERSON,
                    label="person",
                    confidence=_clamp01(conf),
                    bbox=box,
                )
            )
        return out

    def _detect_mediapipe_objects(
        self,
        mp_img: Any,
        cw: int,
        ch: int,
        active_rect: NormalizedBox,
        existing: list[_Detection],
    ) -> list[_Detection]:
        out: list[_Detection] = []
        result = self._object_detector.detect(mp_img)
        person_boxes = [d.bbox for d in existing if d.kind == TrackKind.PERSON]
        aw = active_rect.width
        ah = active_rect.height

        for det in getattr(result, "detections", None) or []:
            bb = det.bounding_box
            cats = det.categories or []
            if not cats:
                continue
            top_cat = cats[0]
            label = str(top_cat.category_name or "object").lower()
            score = _clamp01(float(top_cat.score))
            x0 = active_rect.x_min + (float(bb.origin_x) / cw) * aw
            y0 = active_rect.y_min + (float(bb.origin_y) / ch) * ah
            x1 = active_rect.x_min + (float(bb.origin_x + bb.width) / cw) * aw
            y1 = active_rect.y_min + (float(bb.origin_y + bb.height) / ch) * ah
            box = _make_box(x0, y0, x1, y1)
            if box is None:
                continue
            if label == "person" and any(_box_iou(box, pb) >= 0.50 for pb in person_boxes):
                continue
            kind = TrackKind.PERSON if label == "person" else TrackKind.OBJECT
            out.append(_Detection(kind=kind, label=label, confidence=score, bbox=box))
        return out

    def _detect_opencv_faces(
        self,
        crop_bgr: NDArray[np.uint8],
        prev_frame_bgr: NDArray[np.uint8] | None,
        ax0: int,
        ay0: int,
        cw: int,
        ch: int,
        full_w: int,
        full_h: int,
    ) -> list[_Detection]:
        if self._haar_face is None:
            return []
        scale = min(1.0, 640.0 / max(cw, 1))
        small = (
            cv2.resize(crop_bgr, (max(16, int(cw * scale)), max(16, int(ch * scale))))
            if scale < 1.0
            else crop_bgr
        )
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        min_dim = max(20, int(min(gray.shape[:2]) * 0.06))
        rects = self._haar_face.detectMultiScale(
            gray, scaleFactor=1.1, minNeighbors=5, minSize=(min_dim, min_dim)
        )
        out: list[_Detection] = []
        inv_scale = 1.0 / scale
        for rx, ry, rw, rh in rects:
            fx0 = (ax0 + rx * inv_scale) / full_w
            fy0 = (ay0 + ry * inv_scale) / full_h
            fx1 = (ax0 + (rx + rw) * inv_scale) / full_w
            fy1 = (ay0 + (ry + rh) * inv_scale) / full_h
            box = _make_box(fx0, fy0, fx1, fy1)
            if box is None:
                continue

            lip_activity = 0.0
            if prev_frame_bgr is not None and prev_frame_bgr.shape[:2] == (full_h, full_w):
                mx0 = max(0, int((box.x_min + 0.2 * box.width) * full_w))
                mx1 = min(full_w, int((box.x_max - 0.2 * box.width) * full_w))
                my0 = max(0, int((box.y_min + 0.60 * box.height) * full_h))
                my1 = min(full_h, int(box.y_max * full_h))
                if mx1 > mx0 + 2 and my1 > my0 + 2:
                    cur_roi = crop_bgr[
                        max(0, my0 - ay0) : max(1, my1 - ay0),
                        max(0, mx0 - ax0) : max(1, mx1 - ax0),
                    ]
                    prev_roi = prev_frame_bgr[my0:my1, mx0:mx1]
                    if cur_roi.shape == prev_roi.shape and cur_roi.size > 0:
                        diff = np.abs(cur_roi.astype(np.float32) - prev_roi.astype(np.float32))
                        lip_activity = _clamp01(float(np.mean(diff)) / 25.0)

            out.append(
                _Detection(
                    kind=TrackKind.FACE,
                    label="face",
                    confidence=0.80,
                    bbox=box,
                    head_bbox=_expand_head_box(box),
                    eye_anchor=NormalizedPoint(
                        x=_clamp01(box.center_x),
                        y=_clamp01(box.y_min + 0.38 * box.height),
                    ),
                    gaze_dir_x=0.0,
                    lip_activity=lip_activity,
                )
            )
        return out

    def _detect_opencv_people(
        self,
        crop_bgr: NDArray[np.uint8],
        ax0: int,
        ay0: int,
        cw: int,
        ch: int,
        full_w: int,
        full_h: int,
    ) -> list[_Detection]:
        if self._hog is None or cw < 64 or ch < 128:
            return []
        scale = min(1.0, 480.0 / max(cw, 1))
        rw_img = max(64, int(cw * scale))
        rh_img = max(128, int(ch * scale))
        resized = cv2.resize(crop_bgr, (rw_img, rh_img))
        rects, weights = self._hog.detectMultiScale(
            resized, winStride=(8, 8), padding=(4, 4), scale=1.08
        )
        out: list[_Detection] = []
        sx = cw / float(rw_img)
        sy = ch / float(rh_img)
        for (rx, ry, rw, rh), weight in zip(rects, weights, strict=False):
            score = float(weight)
            if score < 0.45:
                continue
            box = _make_box(
                (ax0 + rx * sx) / full_w,
                (ay0 + ry * sy) / full_h,
                (ax0 + (rx + rw) * sx) / full_w,
                (ay0 + (ry + rh) * sy) / full_h,
            )
            if box is None:
                continue
            out.append(
                _Detection(
                    kind=TrackKind.PERSON,
                    label="person",
                    confidence=_clamp01(0.5 + 0.25 * score),
                    bbox=box,
                )
            )
        return out

    def _detect_motion_or_salient(
        self,
        crop_bgr: NDArray[np.uint8],
        active_rect: NormalizedBox,
    ) -> list[_Detection]:
        """Fallback salient-motion detector for non-human subjects and synthetic test footage."""
        small = cv2.resize(crop_bgr, (160, 90), interpolation=cv2.INTER_AREA)
        gray: NDArray[np.uint8] = np.asarray(
            cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), dtype=np.uint8
        )
        prev = self._prev_gray_small
        self._prev_gray_small = gray
        if prev is None or prev.shape != gray.shape:
            return []

        diff = cv2.absdiff(gray, prev)
        _, mask = cv2.threshold(diff, 18, 255, cv2.THRESH_BINARY)
        kernel = np.ones((3, 3), dtype=np.uint8)
        mask = cv2.dilate(mask, kernel, iterations=2)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        aw = active_rect.width
        ah = active_rect.height
        candidates: list[tuple[float, NormalizedBox]] = []
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            if area < 24.0 or area > 0.70 * 160 * 90:
                continue
            rx, ry, rw, rh = cv2.boundingRect(cnt)
            box = _make_box(
                active_rect.x_min + (rx / 160.0) * aw,
                active_rect.y_min + (ry / 90.0) * ah,
                active_rect.x_min + ((rx + rw) / 160.0) * aw,
                active_rect.y_min + ((ry + rh) / 90.0) * ah,
            )
            if box is not None:
                candidates.append((area, box))

        candidates.sort(key=lambda item: item[0], reverse=True)
        return [
            _Detection(
                kind=TrackKind.OBJECT,
                label="salient_object",
                confidence=0.65,
                bbox=box,
            )
            for _, box in candidates[:3]
        ]


def _update_shot_tracks(
    active_tracks: list[_ActiveTrack],
    detections: list[_Detection],
    shot_id: str,
    frame_idx: int,
    time_sec: float,
    step_idx: int,
    next_track_id: int,
) -> int:
    """Associate current-frame detections with within-shot tracks via Hungarian matching."""
    max_coast_steps = 10
    eligible = [t for t in active_tracks if (step_idx - t.last_seen_step) <= max_coast_steps]

    matched_track_indices: set[int] = set()
    matched_det_indices: set[int] = set()

    if eligible and detections:
        cost = np.full((len(eligible), len(detections)), 10.0, dtype=np.float64)
        for ti, trk in enumerate(eligible):
            last_box = trk.frames[-1].bbox
            pred_cx = _clamp01(last_box.center_x + trk.vx)
            pred_cy = _clamp01(last_box.center_y + trk.vy)
            for di, det in enumerate(detections):
                if trk.kind != det.kind:
                    continue
                iou = _box_iou(last_box, det.bbox)
                dist = math.hypot(det.bbox.center_x - pred_cx, det.bbox.center_y - pred_cy)
                sim = 0.7 * iou + 0.3 * max(0.0, 1.0 - dist / 0.35)
                cost[ti, di] = 1.0 - sim

        row_ind, col_ind = linear_sum_assignment(cost)
        for ti, di in zip(row_ind, col_ind, strict=True):
            if cost[ti, di] <= 0.75:
                trk = eligible[ti]
                det = detections[di]
                prev_box = trk.frames[-1].bbox
                trk.vx = 0.5 * trk.vx + 0.5 * (det.bbox.center_x - prev_box.center_x)
                trk.vy = 0.5 * trk.vy + 0.5 * (det.bbox.center_y - prev_box.center_y)
                trk.confidences.append(det.confidence)
                trk.last_seen_step = step_idx
                trk.frames.append(_detection_to_track_frame(det, frame_idx, time_sec))
                matched_track_indices.add(ti)
                matched_det_indices.add(di)

    for di, det in enumerate(detections):
        if di in matched_det_indices:
            continue
        new_trk = _ActiveTrack(
            track_id=next_track_id,
            shot_id=shot_id,
            kind=det.kind,
            label=det.label,
            confidences=[det.confidence],
            frames=[_detection_to_track_frame(det, frame_idx, time_sec)],
            last_seen_step=step_idx,
        )
        active_tracks.append(new_trk)
        next_track_id += 1

    return next_track_id


def _detection_to_track_frame(det: _Detection, frame_idx: int, time_sec: float) -> TrackFrame:
    landmarks = (
        FaceLandmarks(
            head_bbox=det.head_bbox,
            eye_anchor=det.eye_anchor,
            gaze_dir_x=det.gaze_dir_x,
            lip_activity=det.lip_activity,
            speaking_score=0.0,
        )
        if det.kind == TrackKind.FACE
        else None
    )
    return TrackFrame(
        frame_idx=frame_idx,
        time_sec=round(time_sec, 4),
        bbox=det.bbox,
        head_bbox=det.head_bbox,
        eye_anchor=det.eye_anchor,
        gaze_dir_x=det.gaze_dir_x,
        lip_activity=det.lip_activity,
        speaking_score=0.0,
        face_landmarks=landmarks,
    )


def _link_faces_to_people(shot_tracks: list[Track]) -> list[Track]:
    """Link each FACE track to its enclosing PERSON track when present."""
    person_tracks = [t for t in shot_tracks if t.kind == TrackKind.PERSON and t.frames]
    if not person_tracks:
        return shot_tracks

    updated: list[Track] = []
    for trk in shot_tracks:
        if trk.kind != TrackKind.FACE or not trk.frames:
            updated.append(trk)
            continue
        face_cx = float(np.median([f.bbox.center_x for f in trk.frames]))
        face_cy = float(np.median([f.bbox.center_y for f in trk.frames]))
        best_person_id: int | None = None
        best_dist = 1e9
        for ptrk in person_tracks:
            px0 = float(np.median([f.bbox.x_min for f in ptrk.frames]))
            py0 = float(np.median([f.bbox.y_min for f in ptrk.frames]))
            px1 = float(np.median([f.bbox.x_max for f in ptrk.frames]))
            py1 = float(np.median([f.bbox.y_max for f in ptrk.frames]))
            upper_y = py0 + 0.48 * (py1 - py0)
            if px0 <= face_cx <= px1 and py0 <= face_cy <= upper_y:
                dist = abs(face_cx - 0.5 * (px0 + px1))
                if dist < best_dist:
                    best_dist = dist
                    best_person_id = ptrk.track_id
        updated.append(trk.model_copy(update={"linked_person_track_id": best_person_id}))
    return updated


def _fuse_speaker_turns(shot_tracks: list[Track], speaker_turns: list[SpeakerTurn]) -> list[Track]:
    """Correlate diarized SpeakerTurns with per-face lip_activity to assign speaking_score."""
    face_tracks = [t for t in shot_tracks if t.kind == TrackKind.FACE and t.frames]
    if not face_tracks or not speaker_turns:
        return shot_tracks

    speaker_votes: dict[int, dict[str, float]] = {t.track_id: {} for t in face_tracks}
    frame_scores: dict[tuple[int, int], float] = {}

    for turn in speaker_turns:
        overlapping_faces: list[tuple[Track, list[TrackFrame]]] = []
        for trk in face_tracks:
            in_turn = [fr for fr in trk.frames if turn.start_time <= fr.time_sec <= turn.end_time]
            if in_turn:
                overlapping_faces.append((trk, in_turn))
        if not overlapping_faces:
            continue

        if len(overlapping_faces) == 1:
            only_trk, in_turn = overlapping_faces[0]
            for fr in in_turn:
                score = max(0.85, _clamp01(0.85 + 0.15 * fr.lip_activity))
                key = (only_trk.track_id, fr.frame_idx)
                frame_scores[key] = max(frame_scores.get(key, 0.0), score)
            speaker_votes[only_trk.track_id][turn.speaker_tag] = speaker_votes[
                only_trk.track_id
            ].get(turn.speaker_tag, 0.0) + (turn.end_time - turn.start_time)
            continue

        energies: list[tuple[Track, list[TrackFrame], float]] = []
        for trk, in_turn in overlapping_faces:
            vals = np.asarray([fr.lip_activity for fr in in_turn], dtype=np.float64)
            energy = float(np.percentile(vals, 90) + np.std(vals))
            energies.append((trk, in_turn, energy))

        max_energy = max(item[2] for item in energies)
        for trk, in_turn, energy in energies:
            rel = (energy / max_energy) if max_energy > 1e-4 else (1.0 / len(energies))
            for fr in in_turn:
                score = _clamp01(0.35 * rel + 0.65 * max(rel, fr.lip_activity))
                key = (trk.track_id, fr.frame_idx)
                frame_scores[key] = max(frame_scores.get(key, 0.0), score)
            speaker_votes[trk.track_id][turn.speaker_tag] = speaker_votes[trk.track_id].get(
                turn.speaker_tag, 0.0
            ) + rel * (turn.end_time - turn.start_time)

    fused: list[Track] = []
    for trk in shot_tracks:
        if trk.kind != TrackKind.FACE or not trk.frames:
            fused.append(trk)
            continue
        new_frames: list[TrackFrame] = []
        for fr in trk.frames:
            score = frame_scores.get((trk.track_id, fr.frame_idx), 0.0)
            new_lm = (
                fr.face_landmarks.model_copy(update={"speaking_score": score})
                if fr.face_landmarks is not None
                else None
            )
            new_frames.append(
                fr.model_copy(update={"speaking_score": score, "face_landmarks": new_lm})
            )
        mean_score = float(np.mean([fr.speaking_score for fr in new_frames]))
        votes = speaker_votes.get(trk.track_id, {})
        best_tag = max(votes, key=lambda k: votes[k]) if votes else None
        fused.append(
            trk.model_copy(
                update={
                    "frames": new_frames,
                    "mean_speaking_score": _clamp01(mean_score),
                    "diarized_speaker_tag": best_tag,
                }
            )
        )
    return fused


def _compute_screen_metrics(
    sampled_grays: list[NDArray[np.uint8]],
    active_rect: NormalizedBox,
) -> ScreenMetrics:
    """Compute static-frame ratio, sharp-edge UI density, and active diff bbox."""
    if not sampled_grays:
        return ScreenMetrics()

    edge_scores: list[float] = []
    for gray in sampled_grays:
        edges = cv2.Canny(gray, 80, 180)
        edge_scores.append(float(np.mean(edges > 0)))
    sharp_edge_density = _clamp01(float(np.mean(edge_scores)) * 4.0)

    if len(sampled_grays) < 2:
        return ScreenMetrics(
            static_frame_ratio=1.0,
            sharp_edge_density=sharp_edge_density,
            active_diff_bbox=None,
        )

    static_pairs = 0
    accum = np.zeros_like(sampled_grays[0], dtype=np.float32)
    for prev_g, cur_g in zip(sampled_grays[:-1], sampled_grays[1:], strict=True):
        diff = cv2.absdiff(cur_g, prev_g)
        changed_ratio = float(np.mean(diff > 10))
        if changed_ratio < 0.005:
            static_pairs += 1
        accum += (diff > 15).astype(np.float32)

    static_ratio = _clamp01(static_pairs / float(len(sampled_grays) - 1))
    active_diff_bbox: NormalizedBox | None = None
    max_hits = float(np.max(accum))
    if max_hits > 0.0:
        ys, xs = np.where(accum >= max(1.0, 0.25 * max_hits))
        if ys.size >= 16:
            gh, gw = accum.shape[:2]
            x0 = active_rect.x_min + (float(np.percentile(xs, 5)) / gw) * active_rect.width
            y0 = active_rect.y_min + (float(np.percentile(ys, 5)) / gh) * active_rect.height
            x1 = active_rect.x_min + (float(np.percentile(xs, 95)) / gw) * active_rect.width
            y1 = active_rect.y_min + (float(np.percentile(ys, 95)) / gh) * active_rect.height
            active_diff_bbox = _make_box(x0, y0, x1, y1)

    return ScreenMetrics(
        static_frame_ratio=round(static_ratio, 4),
        sharp_edge_density=round(sharp_edge_density, 4),
        active_diff_bbox=active_diff_bbox,
    )


def _open_ffmpeg_frame_stream(
    input_path: Path,
    manifest: MediaManifest,
) -> subprocess.Popen[bytes]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin is None:
        raise RuntimeError("ffmpeg binary not found on PATH.")
    profile = manifest.media
    vf = (
        "setpts=PTS-STARTPTS,"
        f"scale={profile.display_width}:{profile.display_height}:flags=bilinear,"
        "setsar=1:1,format=bgr24"
    )
    cmd: list[str] = [
        ffmpeg_bin,
        "-v",
        "error",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(input_path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        vf,
        "-fps_mode",
        "cfr",
        "-r",
        profile.target_fps_str,
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "pipe:1",
    ]
    return subprocess.Popen(  # noqa: S603
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _read_exact(pipe: Any, n_bytes: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = n_bytes
    while remaining > 0:
        chunk = pipe.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def extract_track_registry(
    input_path: Path,
    manifest: MediaManifest,
    speaker_turns: list[SpeakerTurn] | None = None,
    *,
    model_cache_dir: Path | None = None,
    enable_mediapipe: bool = True,
) -> TrackRegistry:
    """Run Stage 1 dense perception and build the immutable Air Gap TrackRegistry."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Input media file does not exist: {input_path}")

    profile = manifest.media
    fps = profile.target_fps
    sample_step = max(1, round(fps / min(fps, _DEFAULT_SAMPLE_FPS)))
    effective_sample_fps = round(fps / sample_step, 3)

    shots_sorted = sorted(manifest.shots, key=lambda s: s.start_frame)
    frame_bytes = profile.display_width * profile.display_height * 3

    backend = _PerceptionBackend(
        model_cache_dir=model_cache_dir,
        enable_mediapipe=enable_mediapipe,
    )
    turns = list(speaker_turns or [])

    updated_shots: list[ShotSegment] = []
    all_tracks: list[Track] = []
    next_track_id = 1

    proc = _open_ffmpeg_frame_stream(input_path, manifest)
    try:
        assert proc.stdout is not None
        shot_idx = 0
        cur_shot = shots_sorted[shot_idx]
        active_tracks: list[_ActiveTrack] = []
        sampled_grays: list[NDArray[np.uint8]] = []
        prev_sampled_bgr: NDArray[np.uint8] | None = None
        step_idx = 0

        def _finalize_shot(shot: ShotSegment) -> None:
            nonlocal updated_shots, all_tracks
            raw_tracks = [
                Track(
                    track_id=t.track_id,
                    shot_id=shot.shot_id,
                    kind=t.kind,
                    label=t.label,
                    confidence=_clamp01(float(np.mean(t.confidences))),
                    frames=t.frames,
                )
                for t in active_tracks
                if t.frames
            ]
            linked = _link_faces_to_people(raw_tracks)
            fused = _fuse_speaker_turns(linked, turns)
            metrics = _compute_screen_metrics(sampled_grays, shot.active_rect)
            all_tracks.extend(fused)
            updated_shots.append(
                shot.model_copy(
                    update={
                        "sample_fps": effective_sample_fps,
                        "content_signals": metrics,
                        "track_ids": [t.track_id for t in fused],
                    }
                )
            )

        max_end_frame = shots_sorted[-1].end_frame
        for frame_idx in range(max_end_frame):
            raw = _read_exact(proc.stdout, frame_bytes)
            if raw is None:
                break

            while shot_idx < len(shots_sorted) and frame_idx >= shots_sorted[shot_idx].end_frame:
                _finalize_shot(shots_sorted[shot_idx])
                shot_idx += 1
                active_tracks = []
                sampled_grays = []
                prev_sampled_bgr = None
                step_idx = 0
                backend.reset_shot()

            if shot_idx >= len(shots_sorted):
                break
            cur_shot = shots_sorted[shot_idx]
            if frame_idx < cur_shot.start_frame:
                continue

            local_offset = frame_idx - cur_shot.start_frame
            is_last_shot_frame = frame_idx == cur_shot.end_frame - 1
            if local_offset % sample_step != 0 and not is_last_shot_frame:
                continue

            frame_bgr = np.frombuffer(raw, dtype=np.uint8).reshape(
                (profile.display_height, profile.display_width, 3)
            )
            time_sec = frame_idx / fps

            detections = backend.detect(frame_bgr, cur_shot.active_rect, prev_sampled_bgr)
            next_track_id = _update_shot_tracks(
                active_tracks=active_tracks,
                detections=detections,
                shot_id=cur_shot.shot_id,
                frame_idx=frame_idx,
                time_sec=time_sec,
                step_idx=step_idx,
                next_track_id=next_track_id,
            )

            h, w = frame_bgr.shape[:2]
            ax0 = int(round(cur_shot.active_rect.x_min * w))
            ay0 = int(round(cur_shot.active_rect.y_min * h))
            ax1 = max(ax0 + 2, int(round(cur_shot.active_rect.x_max * w)))
            ay1 = max(ay0 + 2, int(round(cur_shot.active_rect.y_max * h)))
            small_gray: NDArray[np.uint8] = np.asarray(
                cv2.cvtColor(
                    cv2.resize(
                        frame_bgr[ay0:ay1, ax0:ax1], (160, 90), interpolation=cv2.INTER_AREA
                    ),
                    cv2.COLOR_BGR2GRAY,
                ),
                dtype=np.uint8,
            )
            sampled_grays.append(small_gray)
            prev_sampled_bgr = frame_bgr.copy()
            step_idx += 1

        while shot_idx < len(shots_sorted):
            _finalize_shot(shots_sorted[shot_idx])
            shot_idx += 1
            active_tracks = []
            sampled_grays = []
    finally:
        backend.close()
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    return TrackRegistry(
        job_id=manifest.job_id,
        media=profile,
        shots=updated_shots,
        tracks=all_tracks,
        transcript_segments=turns,
    )
