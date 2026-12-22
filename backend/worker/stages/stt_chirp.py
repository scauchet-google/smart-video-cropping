"""Speech-to-Text V2 (chirp_3) audio extraction and speaker diarization."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

from google.api_core.client_options import ClientOptions
from google.cloud.speech_v2 import SpeechClient
from google.cloud.speech_v2.types import cloud_speech

from app.core.config import Settings
from app.models.contracts import SpeakerTurn

logger = logging.getLogger(__name__)

_DEFAULT_MERGE_GAP_SEC = 1.2
_MIN_TURN_DURATION_SEC = 0.05


def _duration_to_seconds(value: Any) -> float:
    """Convert protobuf Duration or datetime.timedelta to float seconds."""
    if value is None:
        return 0.0
    total_seconds = getattr(value, "total_seconds", None)
    if callable(total_seconds):
        return float(total_seconds())
    seconds = float(getattr(value, "seconds", 0) or 0)
    nanos = float(getattr(value, "nanos", 0) or 0)
    microseconds = float(getattr(value, "microseconds", 0) or 0)
    if nanos:
        return seconds + nanos / 1e9
    return seconds + microseconds / 1e6


def extract_audio_wav(input_path: Path, output_wav: Path) -> Path:
    """Extract a 16 kHz mono PCM WAV stream from a local media file via FFmpeg."""
    if not input_path.is_file():
        raise FileNotFoundError(f"Input media file does not exist: {input_path}")

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin is None:
        raise RuntimeError("ffmpeg binary not found on PATH.")

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd: list[str] = [
        ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(input_path),
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(output_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0 or not output_wav.is_file():
        stderr_msg = proc.stderr.strip()[:500]
        raise RuntimeError(f"FFmpeg audio extraction failed (rc={proc.returncode}): {stderr_msg}")
    return output_wav


def parse_batch_recognize_response(
    response: Any,
    *,
    merge_gap_sec: float = _DEFAULT_MERGE_GAP_SEC,
) -> list[SpeakerTurn]:
    """Parse a Speech-to-Text V2 BatchRecognizeResponse into contiguous SpeakerTurns."""
    raw_words: list[tuple[float, float, str, str]] = []
    results_map = getattr(response, "results", None) or {}

    file_results = (
        list(results_map.values()) if isinstance(results_map, dict) else list(results_map)
    )
    for file_result in file_results:
        error = getattr(file_result, "error", None)
        if error is not None:
            err_msg = str(getattr(error, "message", "") or "")
            if err_msg:
                raise RuntimeError(f"Speech-to-Text V2 file error: {err_msg}")

        inline_result = getattr(file_result, "inline_result", None)
        transcript = (
            getattr(inline_result, "transcript", None)
            if inline_result is not None
            else getattr(file_result, "transcript", None)
        )
        if transcript is None:
            continue

        for seg in getattr(transcript, "results", None) or []:
            alternatives = getattr(seg, "alternatives", None) or []
            if not alternatives:
                continue
            top_alt = alternatives[0]
            words = getattr(top_alt, "words", None) or []
            for word_info in words:
                start_s = max(0.0, _duration_to_seconds(getattr(word_info, "start_offset", None)))
                end_s = _duration_to_seconds(getattr(word_info, "end_offset", None))
                if end_s <= start_s:
                    end_s = start_s + _MIN_TURN_DURATION_SEC
                speaker_raw = (
                    getattr(word_info, "speaker_label", None)
                    or getattr(word_info, "speaker_tag", None)
                    or "1"
                )
                speaker_tag = str(speaker_raw).strip() or "1"
                token = str(getattr(word_info, "word", "") or "").strip()
                raw_words.append((start_s, end_s, speaker_tag, token))

    if not raw_words:
        return []

    raw_words.sort(key=lambda item: (item[0], item[1]))

    turns: list[SpeakerTurn] = []
    cur_start, cur_end, cur_speaker, first_word = raw_words[0]
    cur_tokens: list[str] = [first_word] if first_word else []

    for start_s, end_s, speaker_tag, token in raw_words[1:]:
        if speaker_tag == cur_speaker and (start_s - cur_end) <= merge_gap_sec:
            cur_end = max(cur_end, end_s)
            if token:
                cur_tokens.append(token)
        else:
            turns.append(
                SpeakerTurn(
                    start_time=round(cur_start, 3),
                    end_time=round(max(cur_end, cur_start + _MIN_TURN_DURATION_SEC), 3),
                    speaker_tag=cur_speaker,
                    text=" ".join(cur_tokens),
                )
            )
            cur_start, cur_end, cur_speaker = start_s, end_s, speaker_tag
            cur_tokens = [token] if token else []

    turns.append(
        SpeakerTurn(
            start_time=round(cur_start, 3),
            end_time=round(max(cur_end, cur_start + _MIN_TURN_DURATION_SEC), 3),
            speaker_tag=cur_speaker,
            text=" ".join(cur_tokens),
        )
    )
    return turns


def diarize_audio_gcs(
    gcs_uri: str,
    settings: Settings,
    *,
    language_codes: list[str] | None = None,
) -> list[SpeakerTurn]:
    """Run Cloud Speech-to-Text V2 (chirp_3) BatchRecognize with speaker diarization."""
    if not gcs_uri.startswith("gs://"):
        raise ValueError(f"gcs_uri must start with 'gs://': {gcs_uri!r}")

    stt_location = settings.stt_location.strip()
    if not stt_location:
        raise ValueError("settings.stt_location must not be empty.")

    client_options = (
        ClientOptions(api_endpoint=f"{stt_location}-speech.googleapis.com")
        if stt_location != "global"
        else None
    )
    client = SpeechClient(client_options=client_options)
    recognizer = f"projects/{settings.gcp_project}/locations/{stt_location}/recognizers/_"

    config = cloud_speech.RecognitionConfig(
        auto_decoding_config=cloud_speech.AutoDetectDecodingConfig(),
        language_codes=language_codes or ["auto"],
        model=settings.stt_model,
        features=cloud_speech.RecognitionFeatures(
            enable_word_time_offsets=True,
            diarization_config=cloud_speech.SpeakerDiarizationConfig(
                min_speaker_count=1,
                max_speaker_count=6,
            ),
        ),
    )
    request = cloud_speech.BatchRecognizeRequest(
        recognizer=recognizer,
        config=config,
        files=[cloud_speech.BatchRecognizeFileMetadata(uri=gcs_uri)],
        recognition_output_config=cloud_speech.RecognitionOutputConfig(
            inline_response_config=cloud_speech.InlineOutputConfig()
        ),
    )

    logger.info(
        "Dispatching Speech-to-Text V2 BatchRecognize (model=%s, location=%s) for %s",
        settings.stt_model,
        stt_location,
        gcs_uri,
    )
    operation: Any = client.batch_recognize(request=request)
    response: Any = operation.result(timeout=1800)
    return parse_batch_recognize_response(response)
