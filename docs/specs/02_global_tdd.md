# Smart-Cropping Engine V3 — Global Technical Design Document (TDD)

**Status:** Verified V3 Specification (Cross-Spec Audited — Canonical Source of Truth)
**Target Platform:** First-Party Google Cloud Platform (GCP), December 2026 Stack (`project_id = "fsa-smart-crop"`, `region = "europe-west1"`, `stt_location = "eu"`, `vertex_location = "global"`, `gcs_bucket = "fsa-smart-crop"`)
**Companion Specs:** [01_user_stories.md](./01_user_stories.md), [03_backend_spec.md](./03_backend_spec.md), [04_frontend_spec.md](./04_frontend_spec.md)
**Scope:** End-to-end architecture for automated and human-in-the-loop (HITL) reframing of arbitrary 16:9 videos into vertical and social aspect ratios (`9:16` MVP; `4:5` and `1:1` schema-ready).

---

## 1. Executive Summary & Evolution from the Oct 2024 Blueprint

Smart-Cropping Engine V3 reframes arbitrary 16:9 videos—interviews, multi-speaker panels, sports broadcasts, screen recordings, slide decks, lower-third news graphics, B-roll, and 1h+ broadcast archives—into broadcast-grade vertical video. V3 replaces the V2 local prototype completely because V2 fails on authentication, SSRF safety, durability, memory safety, FFmpeg compatibility (`-filter_script:v` removed in FFmpeg 8+/9+ and `av_expr` hard-crash at >=96 keyframes), and multi-mode framing.

V3 preserves the core architectural strengths of the Oct 2024 Swiss Engineering Blueprint (Decoupled Analysis -> Air Gap Track Registry JSON -> Rendering; Cloud Workflows event-driven orchestration; Cloud Run Services vs. Jobs with Startup CPU Boost; Set-of-Marks visual grounding; cinematography clamping with look-ahead/nose-room; Map-Reduce parallel rendering) while replacing every component invalidated by the **September 14, 2026 deprecation and September 14, 2027 shutdown of Cloud Video Intelligence API** or V2 empirical failures.

### Evolution Matrix: Oct 2024 Blueprint -> V2 Reality -> V3 Target

| Architectural Pillar | Oct 2024 Blueprint | V2 Prototype Reality | V3 Canonical Target |
|---|---|---|---|
| **Two-Phase Air Gap** | Decoupled Analysis and Rendering separated by a durable Track Registry JSON. | In-memory Python dicts (`jobs_db`, `metadata_db`) wiped on restart. | **Preserved & Hardened:** Two decoupled Cloud Workflows (`analysis-workflow`, `render-workflow`) separated by immutable GCS `track_registry.json` and versioned PostgreSQL `edl_versions` at `$0` idle HITL cost (`US-08`, `US-11`). |
| **Visual & Audio Perception (Stages 0–1)** | Cloud Video Intelligence API (`PERSON_DETECTION`, `SHOT_CHANGE_DETECTION`). | Called 3 Video Intelligence features (`$18.00/hr` before Gemini), 600s sync poll, zero face/audio/OCR awareness. | **Replaced (100% 1P Google):** Stage 0 `ffprobe` + `PySceneDetect` + `cropdetect`; Stage 1 local **MediaPipe** (`FaceLandmarker` w/ 52 blendshapes & gaze, `PoseLandmarker`, `ObjectDetector`) on CPU Cloud Run Jobs + **Cloud Speech-to-Text V2 (`chirp_3`)** `BatchRecognize` diarization. |
| **Editorial Director (Stage 2)** | Gemini with Set-of-Marks (SoM) visual grounding. | Unbounded per-shot FFmpeg re-encode to GCS + unannotated coordinate JSON dump; `None` overwrite broke scenery. | **Upgraded:** Vertex AI **`gemini-4-hydrogen`** (GA Nov 2026) on true 2×2 SoM JPEG contact strips, 60s chapter windows (implicit prompt caching `>=4,096` tokens), zero-re-encode direct `gs://` video escalation, open-vocabulary `[0..1000]` ROI/text boxes, and deterministic fallback. |
| **Cinematography Solver (Stage 3)** | Clamping, look-ahead, nose-room, and cut-respecting trajectories. | Causal `OneEuroFilter` in pixel units (80.9% jitter passthrough), cross-cut smear, 1D X-only crop, `av_expr` crash at >=96 points. | **Replaced:** Per-shot non-causal normalized `[0.0, 1.0]` `CameraPathSolver` ("Respect the Cut" hard reset, tripod-lock deadzone, zero-phase `sosfiltfilt`, face/eye headroom, nose-room, motion lead, active-picture clamping) across 6 `FramingMode`s. |
| **Rendering Engine (Stage 4)** | Map-Reduce parallel rendering on Cloud Run Jobs. | In-process FastAPI `BackgroundTasks` invoking removed `-filter_script:v`. | **Preserved & Upgraded:** Single-pass FFmpeg decode -> `O(1)` RAM OpenCV/NumPy sub-pixel Lanczos compositor -> FFmpeg `libx264` (`1080x1920`, `yuv420p`, `bt709`, `+faststart`, `aresample=async=1:first_pts=0`) on Cloud Run Jobs (`--tasks=N` shot-aligned Map-Reduce for `>10 min`). |
| **Control Plane, Storage & Telemetry** | Cloud Run API + managed storage. | Unauthenticated reverse proxy (loads full video into RAM), wildcard CORS, arbitrary `gs://`/`video_url` SSRF, local WS dict. | **Replaced:** Stateless FastAPI on Cloud Run behind IAP/OIDC, strict CORS, private GCS IAM `signBlob` V4 signed PUT/GET URLs (zero proxy), Cloud SQL PostgreSQL (SQLite WAL locally), and Postgres-backed SSE (`Last-Event-ID`). |

---

## 2. Architecture Decision Records (ADRs)

| ID | Decision | Alternatives Rejected | Rationale & Operational Constraints |
|---|---|---|---|
| **ADR-01** | **Replace Cloud Video Intelligence API with 1P Google MediaPipe + Speech-to-Text V2 (`chirp_3`) + Vertex AI `gemini-4-hydrogen`** | Keep Video Intelligence API; pure Gemini video-only without dense local tracking; third-party GPU vision stacks. | Video Intelligence API was deprecated Sep 14, 2026 and shuts down Sep 14, 2027. Pure Gemini video lacks 10–30 FPS iris/blendshape landmarks for headroom and lip-sync ASD. Bundled Apache-2.0 MediaPipe runs fast on CPU Cloud Run Jobs (zero GPU quota/cold-start overhead), `chirp_3` solves speaker turns, and `gemini-4-hydrogen` handles multi-mode direction and open-vocabulary sports/UI grounding. |
| **ADR-02** | **Orchestrate via two decoupled Cloud Workflows (`analysis-workflow`, `render-workflow`) over the Air Gap** | Single workflow waiting on human callback; FastAPI `BackgroundTasks`; custom Pub/Sub worker fleet. | Human review spans minutes to multi-day archival pauses (`US-11`). Separate workflows avoid callback timeouts, incur `$0` idle compute during audit, allow unlimited HITL EDL edits and re-renders at `$0` AI cost (`US-08`), and provide built-in retry policies and execution audit trails. |
| **ADR-03** | **Separate Stateless Cloud Run Service (Control Plane) from Cloud Run Jobs with Startup CPU Boost & `--tasks=N` Map-Reduce (Media Plane)** | In-process FastAPI media execution; self-managed GKE clusters or always-on GCE VMs. | Cloud Run Services enforce request timeouts and scale to zero. Cloud Run Jobs provide Startup CPU Boost, up to 168-hour timeout, isolated ephemeral scratch disk, zero idle billing, and native `--tasks=N` (`CLOUD_RUN_TASK_INDEX`) parallelism for shot-aligned Map-Reduce rendering (`US-09`). |
| **ADR-04** | **Render via single-pass FFmpeg decode -> OpenCV/NumPy pipe compositor -> FFmpeg encode** | FFmpeg `crop=x='...'` (`av_expr`); per-shot FFmpeg `sendcmd` + concat; Cloud Transcoder API. | `av_expr` crashes at >=96 keyframes; `sendcmd` cannot swap filter topologies across shots (`TRACK_SUBJECT` -> `SPLIT_SCREEN_2UP` -> `FIT_WIDTH_BLUR_PAD`). **Cloud Transcoder API** only supports static job-level `PreprocessingConfig.Crop` (fixed pixel margins across the entire video) and cannot perform dynamic reframing; it is reserved strictly for optional post-MVP HLS/DASH packaging. |
| **ADR-05** | **Use Private GCS IAM `signBlob` V4 signed URLs (PUT/GET) with server-owned paths** | FastAPI byte-range reverse proxy; public buckets; static SA JSON keys. | Eliminates V2's full-file-in-RAM OOM bomb and cross-bucket exfiltration (`US-12`). IAM `signBlob` requires zero static keys. Minting fresh 15-minute V4 GET URLs on every `GET /edl` and `GET /download` fixes signed-URL expiry during multi-day audits (`US-11`). |
| **ADR-06** | **Deliver progress telemetry via PostgreSQL `job_events` + Server-Sent Events (SSE) with `Last-Event-ID`** | Process-local WebSockets; managed Redis Pub/Sub cluster. | Telemetry is strictly server-to-client. Postgres-backed SSE scales horizontally across stateless Cloud Run replicas, replays missed events deterministically on reconnect (`US-03`), falls back cleanly to `GET /jobs/{id}`, and avoids operating a Redis cluster for MVP. |

---

## 3. System Architecture & End-to-End Sequence Diagrams

### 3.1 High-Level 1P GCP Architecture

```mermaid
flowchart TB
  User["Content Editor / Archivist / Operator (Browser)"]
  IAP["Cloud IAP / Identity Platform OIDC"]
  SPA["React Reframe Studio (GCS + Cloud CDN)"]
  API["Control Plane API (Cloud Run Service - Stateless FastAPI)"]
  SQL[("Cloud SQL PostgreSQL (jobs, edl_versions, render_runs, job_events)")]
  GCS[("Private GCS Buckets (raw/, artifacts/, outputs/)")]
  WF1["Cloud Workflows: analysis-workflow"]
  WF2["Cloud Workflows: render-workflow"]
  Job01["Cloud Run Job: stage0-1-probe-mediapipe (CPU + Startup Boost)"]
  STT["Cloud Speech-to-Text V2 (chirp_3 BatchRecognize)"]
  Job2["Cloud Run Job: stage2-editorial-director (SoM + Vertex AI)"]
  Gemini["Vertex AI: gemini-4-hydrogen (fallback: gemini-3.8-flash)"]
  JobMap["Cloud Run Job: stage3-4-render-map (--tasks=N)"]
  JobRed["Cloud Run Job: stage4-render-reduce (concat + audio mux)"]
  Obs["Cloud Logging / Cloud Trace / Cloud Monitoring"]

  User --> IAP
  IAP --> SPA
  IAP --> API
  User -- "V4 Signed Resumable PUT" --> GCS
  User -- "V4 Signed GET (Playback / Download)" --> GCS

  API <--> SQL
  API -- "IAM signBlob V4 URLs" --> GCS
  API -- "Start Analysis" --> WF1
  API -- "Start Render" --> WF2

  WF1 --> Job01
  WF1 --> STT
  WF1 --> Job2

  Job01 <--> GCS
  STT <--> GCS
  Job2 <--> GCS
  Job2 <--> Gemini

  WF2 --> JobMap
  WF2 --> JobRed
  JobMap <--> GCS
  JobRed <--> GCS

  Job01 --> SQL
  Job2 --> SQL
  JobMap --> SQL
  JobRed --> SQL

  API -. "Structured Logs / Traces / Metrics" .-> Obs
  WF1 -. "Workflow Telemetry" .-> Obs
  WF2 -. "Workflow Telemetry" .-> Obs
```

### 3.2 Phase 1 Sequence: Upload, Normalization, Perception & Air Gap Materialization

```mermaid
sequenceDiagram
  actor Editor
  participant API as Control Plane API (Cloud Run)
  participant DB as Cloud SQL (Postgres)
  participant GCS as Private GCS
  participant WF1 as Cloud Workflows (analysis-workflow)
  participant W01 as Cloud Run Job (Stage 0-1)
  participant STT as Speech-to-Text V2 (chirp_3)
  participant W2 as Cloud Run Job (Stage 2)
  participant AI as Vertex AI (gemini-4-hydrogen)

  Editor->>API: POST /api/v1/jobs (source_type=UPLOAD, filename, mime, size, presets)
  API->>DB: Insert job (status=PENDING_UPLOAD, server-generated raw GCS path)
  API->>GCS: IAM signBlob V4 Resumable PUT URL (content-length & type bound)
  API-->>Editor: 201 {job_id, status: PENDING_UPLOAD, upload_url, upload_headers, expires_at}

  Editor->>GCS: Resumable PUT (forwarding upload_headers verbatim) to raw/{tenant}/{job_id}/source.{ext}
  GCS-->>Editor: 200 OK

  Editor->>API: POST /api/v1/jobs/{job_id}/upload-complete
  API->>GCS: Verify object exists, verified_bytes <= 10 GiB, valid container magic bytes
  API->>DB: Transition PENDING_UPLOAD -> QUEUED_ANALYSIS, append job_event
  API->>WF1: Execute analysis-workflow (job_id)
  API-->>Editor: 202 {job_id, status: QUEUED_ANALYSIS}

  Editor->>API: GET /api/v1/jobs/{job_id}/events (SSE stream)
  WF1->>W01: Stage 0-1 (ffprobe, PySceneDetect, cropdetect, audio.flac, MediaPipe CV, SoM strips)
  W01->>GCS: Write media_manifest.json + audio.flac + cv_tracks.json + som/{shot_id}.jpg
  W01->>DB: Transition ANALYZING, emit stage_progress

  opt media_manifest.media.has_audio == true
    WF1->>STT: BatchRecognize chirp_3 (locations/stt_location, e.g. us/eu) + SpeakerDiarizationConfig
    STT->>GCS: Write diarization.json
  end

  WF1->>W2: Stage 2 (Audio-Visual ASD fusion -> track_registry.json -> Editorial Director)
  W2->>AI: gemini-4-hydrogen (60s chapters: SoM strips + optional gs:// escalation)
  AI-->>W2: ChapterEditorialPlan JSON (Structured Outputs)
  W2->>W2: Post-validate, materialize grounded_roi, compute Stage 3 preview_path
  W2->>GCS: Write immutable track_registry.json + edl_v1.json
  W2->>DB: Insert edl_versions(v=1), transition -> AWAITING_AUDIT
  API-->>Editor: SSE job_status {status: AWAITING_AUDIT, active_edl_version: 1}
```

### 3.3 Phase 2 Sequence: HITL Audit, Air Gap Re-Render & Map-Reduce Execution

```mermaid
sequenceDiagram
  actor Editor
  participant API as Control Plane API (Cloud Run)
  participant DB as Cloud SQL (Postgres)
  participant GCS as Private GCS
  participant WF2 as Cloud Workflows (render-workflow)
  participant MapJob as Cloud Run Job (render-map --tasks=N)
  participant RedJob as Cloud Run Job (render-reduce)

  Editor->>API: GET /api/v1/jobs/{job_id}/edl
  API->>DB: Load active edl_versions + media_manifest
  API->>GCS: Mint fresh 15-min V4 Signed GET URLs (source video + SoM thumbnails)
  API-->>Editor: 200 {edl, track_summaries, media_profile, signed_source_url, signed_thumbnails}

  Editor->>API: PUT /api/v1/jobs/{job_id}/edl (If-Match: v, segments[], smoothing_preset)
  API->>API: Validate framing fields (reject video_url/paths), recompute Stage 3 preview_path
  API->>GCS: Write edl_v{v+1}.json
  API->>DB: Insert edl_versions(v+1), update jobs.active_edl_version
  API-->>Editor: 200 {edl_version: v+1, segments_with_preview_path}

  Editor->>API: POST /api/v1/jobs/{job_id}/render (Idempotency-Key, edl_version)
  API->>DB: Guard (AWAITING_AUDIT|COMPLETED|FAILED -> QUEUED_RENDER); insert render_runs
  API->>WF2: Execute render-workflow (job_id, render_run_id, edl_version)
  API-->>Editor: 202 {render_run_id, status: QUEUED_RENDER}

  alt duration_sec <= 600s (Single-Task Fast Path, N=1)
    WF2->>MapJob: Execute render-map --tasks=1 (Stage 3 Solver + Stage 4 Pipe + Audio Mux)
    MapJob->>GCS: Atomic write outputs/{tenant}/{job_id}/{render_run_id}/final.mp4
  else duration_sec > 600s (Shot-Aligned Map-Reduce, N=clamp(ceil(dur/300), 2, 24))
    WF2->>MapJob: Execute render-map --tasks=N (video-only -an shot-aligned chunks)
    MapJob->>GCS: Write artifacts/{job_id}/renders/{render_run_id}/chunk_{i:04d}.mp4
    WF2->>RedJob: Execute render-reduce (lossless -c:v copy concat + single-pass AAC mux + faststart)
    RedJob->>GCS: Atomic write outputs/{tenant}/{job_id}/{render_run_id}/final.mp4
  end

  WF2->>DB: Update render_runs=COMPLETED, job=COMPLETED, append job_event
  API-->>Editor: SSE job_status {status: COMPLETED, latest_render_run_id}
  Editor->>API: GET /api/v1/jobs/{job_id}/download
  API->>GCS: Mint fresh 15-min V4 Signed GET URL (attachment + playback)
  API-->>Editor: 200 {playback_url, download_url, bytes, codec_summary, expires_at}
```

---

## 4. Pipeline Stage Specifications (Stages 0–4)

### 4.1 Stage 0 — Ingest Normalization, `cropdetect` & Shot Segmentation
Runs on CPU Cloud Run Job (`4 vCPU`, `8 GiB RAM`, Startup CPU Boost) after downloading the source video **once** into `/tmp/smartcrop/{job_id}/source` (cleaned unconditionally in `finally:`).

1. **`ffprobe` Inspection (`MediaProfile`):**
  - Selects first video stream with `disposition.attached_pic == 0`; rejects missing/zero-duration streams (`INVALID_MEDIA_NO_VIDEO`).
  - Applies Display Matrix `rotation` (`±90`, `±180`, `±270`) and non-square SAR (`scale=iw*sar:ih,setsar=1:1`) to establish normalized square-pixel display dimensions (`display_width`, `display_height`).
  - Normalizes VFR (`>1%` divergence between `r_frame_rate` and `avg_frame_rate`) and non-zero `start_pts` to a single rational CFR timebase (`target_fps_num/target_fps_den`, snapped to standard broadcast rates `24000/1001..60/1`) and zero-based integer frame indices `k = 0..total_frames-1`.
  - Flags `is_hdr = true` on `smpte2084` (PQ), `arib-std-b67` (HLG), or `bt2020` primaries for BT.709 SDR tonemapping.
  - Detects `has_audio` cleanly (silent inputs skip `chirp_3` and mux video-only) and flags non-AAC-LC streams for AAC-LC transcode.
  - Flags `narrow_source = true` if `source_ar <= target_ar` (auto-routes to `FIT_WIDTH_BLUR_PAD` rather than crashing crop) and caps `9:16` output to `720x1280` with `LOW_RESOLUTION_SOURCE` warning when active source height `< 720 px`.
2. **Frame-Exact Shot Segmentation (`PySceneDetect`):**
  - Combines `AdaptiveDetector(adaptive_threshold=3.0, min_scene_len=int(0.25*target_fps))` and `ThresholdDetector(threshold=12)` into contiguous, gap-free intervals `[start_frame, end_frame)`.
  - Merges `<0.25s` flash glitches while preserving legitimate `0.25s–1.0s` fast action cuts.
3. **Per-Shot Active-Picture Detection (`cropdetect`):**
  - Samples 3 interior frames (`20%`, `50%`, `80%`) per shot via `cropdetect=limit=24:round=2:reset=1`, takes their union rect, and strips symmetric/edge-anchored black bars `>= 4%` of frame width/height into canonical normalized `NormalizedBox` `active_rect` (`{x_min, y_min, x_max, y_max}` in `[0.0, 1.0]`).

### 4.2 Stage 1 — Dense Perception (`MediaPipe`) & Diarization (`chirp_3`)
Executes sequentially in MVP `analysis-workflow`: `stage0-1-probe-mediapipe` downloads the source once, produces `media_manifest.json`, `audio.flac`, MediaPipe `cv_tracks.json`, and SoM strips; then, if `media_manifest.media.has_audio == true`, Cloud Workflows invokes Cloud Speech-to-Text V2 `chirp_3` `BatchRecognize` against a dedicated `stt_location` multi-region endpoint (default `eu`, independent of Cloud Run's regional `europe-west1` endpoint). Silent inputs (`has_audio == false`) skip `chirp_3` cleanly.

1. **Adaptive Sampling Rate:** `2 FPS` on `SCREEN_DEMO` / static frames (`<1.5%` pixel diff), `10 FPS` on `SPEAKER_INTERVIEW` / `AUTO_DIRECTOR`, and `15–30 FPS` (capped at source FPS) on `SPORTS_ACTION` / high motion (`>=6.0%` pixel diff).
2. **Bundled 1P Google MediaPipe Models (zero runtime weight downloads):**
  - `FaceLandmarker` (`output_face_blendshapes=True`, `output_facial_transformation_matrixes=True`, `num_faces=6`): extracts `head_bbox` (1.35× upward headroom expansion), `eye_anchor` (iris landmarks `#468`/`#473`), horizontal head yaw `gaze_dir_x in [-1, +1]`, and lip-motion score `lip_activity = 0.6*jawOpen + 0.25*mouthFunnel + 0.15*(1 - mouthClose)`.
  - `PoseLandmarker` (`num_poses=6`): body tracking during profile turns, wide sports shots, or occlusions.
  - `ObjectDetector` (`efficientdet_lite2.tflite`, `score_threshold=0.35`, `max_results=8`): non-person subjects; deduplicates `person` boxes overlapping `PoseLandmarker` (`IoU >= 0.50`).
3. **Within-Shot Association & OpenCV Content Signals:**
  - Hungarian matching (`0.7*IoU + 0.3*center_dist`) + constant-velocity Kalman filter (`max_age=15` frames); hard-resets at shot cuts. Links `FACE` tracks to enclosing `PERSON` tracks (`linked_person_track_id`).
  - Computes per-shot `content_signals`: `static_frame_ratio`, `sharp_edge_density`, and `active_diff_bbox` (90th-percentile UI/cursor change box).
4. **Audio-Visual Active Speaker Fusion:**
  - `chirp_3` emits word-level timestamps and `speaker_tag` (`SpeakerDiarizationConfig(min=1, max=6)`).
  - Stage 2 fuses `chirp_3` speaker turns with rolling 0.4s `lip_activity` z-scores to emit per-frame `speaking_score` (`0.0–1.0`) and `diarized_speaker_tag` on every `FACE` track, writing the immutable Air Gap artifact `track_registry.json`.

### 4.3 Stage 2 — True Set-of-Marks (SoM) Grounding & `gemini-4-hydrogen` Director
1. **SoM Keyframe Strips:** Samples 1 midpoint frame (`<1.5s` shots), 4 frames (`1.5s–12.0s` shots, nudged up to ±0.3s to capture speaker turns), or 15s virtual sub-windows (`>12s` shots). Composites a 2×2 `1280x720` JPEG (`640x360` for 1-frame shots) stamped with `shot_id @ MM:SS.s`, color-coded track boxes (`#ID`), and yellow `SPK` badges when `speaking_score >= 0.55`. Stores strips at `artifacts/{job_id}/som/{shot_id}.jpg` for reuse by the Reframe Studio UI.
2. **Chapter Batching & Direct `gs://` Video Escalation:**
  - Groups shots into 60s chapters (`<=16` SoM strips/call) with a 2-shot `previous_chapter_tail` for narrative continuity. Injects compact per-shot track/transcript digests (~60–100 tokens/shot), never raw per-frame coordinate arrays.
  - Standard path attaches SoM JPEGs at `media_resolution="medium"` (`"high"` when `SCREEN_DEMO` or `sharp_edge_density >= 0.35`).
  - Motion-critical escalation (`SPORTS_ACTION`, untracked dynamic shots with `static_frame_ratio < 0.40`, or rapid `>20s` shots) passes the original `source_gcs_uri` directly via `VideoMetadata(start_offset, end_offset, fps=2.0..4.0)` and `media_resolution="medium"`—zero per-shot FFmpeg re-encode and zero temp GCS upload.
3. **Vertex AI `gemini-4-hydrogen` API Guardrails (Dec 2026 Verified):**
  - Primary model: `gemini-4-hydrogen` (GA Nov 2026); fallback on prolonged 429/503: `gemini-3.8-flash` (GA Sep 2026). `gemini-3.5-flash-lite` is never used for framing decisions.
  - **Mandatory `thinking_level`:** Use `LOW` for standard SoM chapters and `MEDIUM` for `SPORTS_ACTION`, panels, or video escalation. Never send `thinking_budget` or `MINIMAL` (both return HTTP 400).
  - **Ignored sampling params:** Never rely on `temperature`, `top_p`, or `top_k` (ignored by `gemini-4-hydrogen`). Enforce determinism via strict Pydantic Structured Outputs, explicit prompt tie-break rules (higher `SPK` -> chapter continuity -> larger face -> lower `track_id`), and post-validation.
  - **Implicit Caching:** Prefix every chapter call with a byte-identical `>=4,096`-token `system_instruction` rubric so implicit caching activates automatically.
  - **Execution Tier:** Interactive jobs (`billing_tier=INTERACTIVE`, default for `<=15 min`) use synchronous `aio.models.generate_content` (`asyncio.Semaphore(4)`). Archive jobs (`billing_tier=ARCHIVE`) use Vertex AI Batch/Flex (`$0.75/$3.75` per 1M tokens).
4. **Open-Vocabulary Spatial Grounding, Post-Validation & Fallback:**
  - Converts Gemini's native `[0..1000]` `[y_min, x_min, y_max, x_max]` `grounded_roi` and `protected_text_boxes` into canonical `[0.0, 1.0]` `NormalizedBox` (`{x_min, y_min, x_max, y_max}`). For untracked moving subjects (`SPORTS_ACTION`), seeds a local OpenCV CSRT/optical-flow tracker from `grounded_roi` and appends a `GROUNDED_ROI` track to `track_registry.json`.
  - Rejects model-emitted `MANUAL_CROP`, verifies `primary_track_id`/`secondary_track_id` exist in `shot.track_ids`, requires `|cx_1 - cx_2| >= 0.25` for `SPLIT_SCREEN_2UP`, and **never** overwrites valid `null` (`STATIC_CENTER` / `FIT_WIDTH_BLUR_PAD`) with a prior shot's track.
  - Deterministic fallback ladder on persistent API/validation failure (`confidence=0.0`, `needs_review=true`, `review_reasons=["DETERMINISTIC_FALLBACK"]`): (1) high static/edge density + no face -> `FIT_WIDTH_BLUR_PAD`; (2) `>=2` alternating active speakers (`>=2.0s` turns) -> `SPEAKER_CUT`; (3) face present -> `TRACK_SUBJECT` on `argmax(2*spk + 0.5*area + 0.3*(1-|cx-0.5|))`; (4) person/object present -> `TRACK_SUBJECT`; (5) else `wide_fallback`.

### 4.4 Stage 3 — Per-Shot Non-Causal Virtual Camera Solver (`CameraPathSolver`)
Operates strictly per shot (**Respect the Cut**—fresh state at `k=0`, exact 1-frame hard cuts across shot boundaries) in normalized `[0.0, 1.0]` display space on integer frame indices `k = 0..N_s-1`:

1. **Composition Rules:**
  - **Vertical Headroom:** Anchors `eye_anchor` at `33%` from crop top (`ty = y_eye + 0.17*h_c`), enforcing `>=8%` top-of-head clearance and chin clearance; falls back to upper-third (`y_min + 0.28*h`) for torso-only tracks and geometric center for objects.
  - **Nose-Room & Motion Look-Ahead:** Applies gaze offset `dx_nose = 0.06 * w_c * gaze_dir_x` for interviews and non-causal velocity lead `dx_lead = clamp(0.18 * vx_subj, ±0.10 * w_c)` for sports.
  - **Dynamic Punch-In Zoom:** Bounded `z in [1.0, 1.25]` when vertical person span `< 0.45 * active.h`, floored at `h_c * display_height >= 0.65 * output_height`.
  - **Text Safe-Zone Nudging:** Shifts `tx_k` minimally within face-safe slack to preserve `<65%`-width lower-thirds; `>=65%`-width text/slides use `FIT_WIDTH_BLUR_PAD`.
  - **Active-Picture Clamping:** Clamps every frame strictly inside `shot.active_rect`.
2. **Non-Causal Optimization:** Linearly fills `<=0.5s` occlusions -> injects 1-frame virtual hard cuts on `SPEAKER_CUT` shifts (`|Δtx| > 0.35 * active.w`, min hold `>=1.5s`) -> applies tripod-lock deadzone hysteresis -> smooths with zero-phase 2nd-order Butterworth (`scipy.signal.sosfiltfilt`, zero lag) -> enforces forward/backward velocity and acceleration slew limits.
3. **Locked `SmoothingPreset` Parameter Table:**

| `SmoothingPreset` | Default `ContentPreset` | Deadzone (`%` of `w_c`) | Hold Frames (@30fps) | Cutoff `f_c` | Max Vel (`w_c/s`) | Max Accel (`w_c/s²`) | Gaze / Lead |
|---|---|---|---|---|---|---|---|
| `LOCKED` | `SPEAKER_INTERVIEW`, `SCREEN_DEMO` | `14%` | `8` (`0.27s`) | `0.45 Hz` | `0.30` | `0.80` | Nose-room (`6%`), no lead |
| `CINEMATIC` | `AUTO_DIRECTOR` | `10%` | `5` (`0.17s`) | `0.85 Hz` | `0.65` | `1.80` | Nose-room (`5%`) + mild lead (`0.12s`) |
| `RESPONSIVE` | `SPORTS_ACTION` | `4%` | `2` (`0.07s`) | `2.20 Hz` | `1.80` | `6.00` | Strong motion lead (`0.20s`) |

### 4.5 Stage 4 — Single-Pass Pipe Compositor & Cloud Run Jobs Map-Reduce
1. **Canvas Dimensions (always even):** `9:16` -> `1080x1920` (`720x1280` low-res cap); `4:5` -> `1080x1350` (`720x900`); `1:1` -> `1080x1080` (`720x720`).
2. **Unified 2-Process Pipe (`O(1)` RAM ~25 MB, FFmpeg 7/8/9+ compatible):**
  - **Decoder:** `ffmpeg -protocol_whitelist file,pipe` normalizes rotation, SAR `1:1`, CFR (`setpts=PTS-STARTPTS`, `-fps_mode cfr`), and HDR PQ/HLG -> BT.709 SDR (`zscale` + `tonemap=hable`), emitting `rawvideo bgr24` on `stdout`.
  - **OpenCV/NumPy Compositor:** Executes all 6 `FramingMode`s per frame: `TRACK_SUBJECT` / `SPEAKER_CUT` / `STATIC_CENTER` / `MANUAL_CROP` via sub-pixel `cv2.warpAffine` (`INTER_LANCZOS4`); `SPLIT_SCREEN_2UP` as two `1080x958` stacked ROIs separated by a `4 px` `#141414` divider; `FIT_WIDTH_BLUR_PAD` as 1/8-scale Gaussian-blurred darkened background (`<1.5 ms/frame`) behind Lanczos fit-width active foreground.
  - **Encoder:** `libx264 -preset fast -crf 20 -profile:v high -level 4.1 -vf "setsar=1:1,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv" -g 2*fps -video_track_timescale 90000 -movflags +faststart`, mapping continuous audio via `-map 1:a:0? -c:a aac -b:a 192k -ar 48000 -ac 2 -af aresample=async=1:first_pts=0`.
3. **Cloud Run Jobs Map-Reduce (`4 vCPU`, `8 GiB RAM`, Startup CPU Boost, `--max-retries=2`):**
  - **`<= 600 s` (`<= 10 min`):** Single-task fast path (`--tasks=1`), muxing audio in one pass.
  - **`> 600 s` (`10 min – 4 hr+`):** `render-workflow` partitions whole shots greedily into `N = clamp(ceil(duration_sec / 300), 2, 24)` shot-aligned ~5-minute chunks (`chunks.json`). `render-map` (`--tasks=N`) renders **video-only (`-an`)** chunks with identical SPS/PPS and timescale (`chunk_{i:04d}.mp4`). `render-reduce` (`--tasks=1`) validates `sum(nb_frames) == MediaProfile.total_frames` and runs a single `-f concat -c:v copy` with continuous single-pass audio mux (`-map 1:a:0?`, `aresample=async=1:first_pts=0`, `+faststart`)—eliminating per-chunk AAC priming clicks and A/V drift (`~4–5 min` wall clock for 60 min 1080p).

---

## 5. Canonical Data Contracts

### 5.1 Locked Enumerations
- **`JobStatus`**: `PENDING_UPLOAD`, `QUEUED_ANALYSIS`, `ANALYZING`, `AWAITING_AUDIT`, `QUEUED_RENDER`, `RENDERING`, `COMPLETED`, `FAILED`, `CANCELLED`
- **`FramingMode`**: `TRACK_SUBJECT`, `SPEAKER_CUT`, `SPLIT_SCREEN_2UP`, `FIT_WIDTH_BLUR_PAD`, `STATIC_CENTER`, `MANUAL_CROP`
- **`ContentPreset`**: `AUTO_DIRECTOR`, `SPEAKER_INTERVIEW`, `SPORTS_ACTION`, `SCREEN_DEMO`
- **`SmoothingPreset`**: `LOCKED`, `CINEMATIC`, `RESPONSIVE`
- **`TargetAspect`**: `9:16` (MVP required), `4:5`, `1:1` (schema-ready)
- **`BillingTier`**: `INTERACTIVE` (default; synchronous Standard), `ARCHIVE` (Vertex AI Batch/Flex + Dynamic Batch STT)

### 5.2 Job State Machine

```mermaid
stateDiagram-v2
  [*] --> PENDING_UPLOAD: POST /jobs (UPLOAD)
  [*] --> QUEUED_ANALYSIS: POST /jobs (DEMO)
  PENDING_UPLOAD --> QUEUED_ANALYSIS: POST /upload-complete (GCS verified)
  PENDING_UPLOAD --> CANCELLED: User cancel or 24h upload TTL
  QUEUED_ANALYSIS --> ANALYZING: analysis-workflow starts Stage 0
  ANALYZING --> AWAITING_AUDIT: Stage 2 writes track_registry + EDL v1
  ANALYZING --> FAILED: Unrecoverable Stage 0-2 failure
  ANALYZING --> CANCELLED: POST /cancel
  AWAITING_AUDIT --> QUEUED_RENDER: POST /render
  AWAITING_AUDIT --> CANCELLED: POST /cancel
  QUEUED_RENDER --> RENDERING: render-workflow starts Map/Fast-Path
  RENDERING --> COMPLETED: Final MP4 verified in GCS
  RENDERING --> FAILED: Stage 3-4 failure (EDL & prior render preserved)
  RENDERING --> CANCELLED: POST /cancel
  COMPLETED --> QUEUED_RENDER: Air Gap HITL edit & re-render
  FAILED --> QUEUED_ANALYSIS: POST /retry (if no track_registry)
  FAILED --> QUEUED_RENDER: POST /retry (if track_registry exists)
```

*Concurrency invariant:* Every status transition executes inside a PostgreSQL transaction checking `WHERE id = :job_id AND status = :expected AND row_version = :expected_version`. Concurrent `POST /render` calls during `QUEUED_RENDER` or `RENDERING` return `409 Conflict`.

### 5.3 PostgreSQL Schema (Cloud SQL; SQLite WAL Locally)

```sql
CREATE TABLE jobs (
  id          UUID PRIMARY KEY,
  tenant_id       TEXT NOT NULL,
  created_by      TEXT NOT NULL,
  title         TEXT NOT NULL,
  source_type      TEXT NOT NULL CHECK (source_type IN ('UPLOAD', 'DEMO')),
  demo_id        TEXT,
  source_gcs_uri    TEXT NOT NULL,     -- Server-resolved immutable gs:// URI
  declared_mime     TEXT NOT NULL,
  declared_bytes    BIGINT NOT NULL,
  verified_bytes    BIGINT,
  status        TEXT NOT NULL CHECK (status IN (
               'PENDING_UPLOAD','QUEUED_ANALYSIS','ANALYZING',
               'AWAITING_AUDIT','QUEUED_RENDER','RENDERING',
               'COMPLETED','FAILED','CANCELLED'
             )),
  content_preset    TEXT NOT NULL CHECK (content_preset IN (
               'AUTO_DIRECTOR','SPEAKER_INTERVIEW','SPORTS_ACTION','SCREEN_DEMO'
             )),
  smoothing_preset   TEXT NOT NULL CHECK (smoothing_preset IN (
               'LOCKED','CINEMATIC','RESPONSIVE'
             )),
  wide_fallback     TEXT NOT NULL DEFAULT 'FIT_WIDTH_BLUR_PAD' CHECK (wide_fallback IN (
               'FIT_WIDTH_BLUR_PAD','STATIC_CENTER'
             )),
  target_aspect     TEXT NOT NULL DEFAULT '9:16' CHECK (target_aspect IN ('9:16','4:5','1:1')),
  billing_tier     TEXT NOT NULL DEFAULT 'INTERACTIVE' CHECK (billing_tier IN ('INTERACTIVE','ARCHIVE')),
  media_manifest_gcs  TEXT,          -- artifacts/{job_id}/media_manifest.json
  track_registry_gcs  TEXT,          -- artifacts/{job_id}/track_registry.json
  active_edl_version  INT NOT NULL DEFAULT 0,
  latest_render_run_id UUID,
  last_good_render_id  UUID,          -- Preserved if a subsequent re-render fails (US-08)
  active_workflow_exec TEXT,          -- Cloud Workflows execution resource name
  checkpoint_stage   TEXT,          -- STAGE_0_PROBE | STAGE_1_PERCEPTION | STAGE_2_DIRECTOR | STAGE_3_4_RENDER
  progress_pct     SMALLINT NOT NULL DEFAULT 0 CHECK (progress_pct BETWEEN 0 AND 100),
  cost_metrics_json   JSONB NOT NULL DEFAULT '{}'::jsonb, -- Tokens, audio min, vCPU-s, est USD (US-14)
  error_code      TEXT,
  error_message     TEXT,
  row_version      INT NOT NULL DEFAULT 1,
  deleted_at      TIMESTAMPTZ,      -- Soft delete (US-11)
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_jobs_tenant_created ON jobs (tenant_id, created_at DESC) WHERE deleted_at IS NULL;

CREATE TABLE edl_versions (
  job_id     UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  version     INT NOT NULL,
  author_type   TEXT NOT NULL CHECK (author_type IN ('SYSTEM', 'USER')),
  author_id    TEXT NOT NULL,
  edl_gcs_uri   TEXT NOT NULL,        -- artifacts/{job_id}/edl_v{version}.json
  edl_summary   JSONB NOT NULL,        -- Shot counts, flagged counts, preset metadata
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (job_id, version)
);

CREATE TABLE render_runs (
  id        UUID PRIMARY KEY,
  job_id      UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  edl_version    INT NOT NULL,
  idempotency_key  TEXT NOT NULL,
  target_aspect   TEXT NOT NULL CHECK (target_aspect IN ('9:16','4:5','1:1')),
  smoothing_preset TEXT NOT NULL CHECK (smoothing_preset IN ('LOCKED','CINEMATIC','RESPONSIVE')),
  status      TEXT NOT NULL CHECK (status IN ('QUEUED_RENDER','RENDERING','COMPLETED','FAILED','CANCELLED')),
  task_count    INT NOT NULL DEFAULT 1,
  output_gcs_uri  TEXT,            -- outputs/{tenant_id}/{job_id}/{render_run_id}/final.mp4
  output_bytes   BIGINT,
  codec_summary   JSONB NOT NULL DEFAULT '{}'::jsonb,
  duration_ms    INT,
  workflow_exec   TEXT,
  error_code    TEXT,
  error_message   TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at   TIMESTAMPTZ,
  UNIQUE (job_id, idempotency_key)
);

CREATE TABLE job_events (
  seq       BIGSERIAL PRIMARY KEY,
  job_id     UUID NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  event_type   TEXT NOT NULL CHECK (event_type IN ('job_status', 'stage_progress', 'job_error')),
  status     TEXT NOT NULL,
  stage      TEXT NOT NULL,
  progress_pct  SMALLINT NOT NULL,
  message     TEXT NOT NULL,
  payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_job_events_job_seq ON job_events (job_id, seq ASC);
```

### 5.4 Canonical GCS Bucket & Prefix Layout

All buckets enforce Uniform Bucket-Level Access (UBLA), Public Access Prevention (`enforced`), and server-side encryption (Google-managed or tenant CMEK). For the MVP deployment on `fsa-smart-crop`, `{RAW_BUCKET}`, `{ARTIFACTS_BUCKET}`, and `{OUTPUTS_BUCKET}` default to the single prefix-isolated bucket `fsa-smart-crop` (`gcs_bucket = "fsa-smart-crop"`), while remaining independently configurable via environment variables for multi-bucket production rollouts.

| GCS Path | Contents | Lifecycle TTL |
|---|---|---|
| `gs://{RAW_BUCKET}/raw/{tenant_id}/{job_id}/source.{ext}` | User-uploaded source media (V4 signed PUT). | Delete unverified `PENDING_UPLOAD` after 24h; default 30d retention (configurable). |
| `gs://{RAW_BUCKET}/demos/{demo_id}.mp4` | Server-allowlisted sample clips (`US-02`). | Permanent / operator-managed. |
| `gs://{ARTIFACTS_BUCKET}/artifacts/{job_id}/media_manifest.json` | Stage 0 `MediaProfile` + canonical shot intervals. | 30 days. |
| `gs://{ARTIFACTS_BUCKET}/artifacts/{job_id}/audio.flac` | Extracted 16 kHz mono FLAC for `chirp_3`. | 7 days. |
| `gs://{ARTIFACTS_BUCKET}/artifacts/{job_id}/som/{shot_id}.jpg` | Set-of-Marks strips + UI shot thumbnails. | 30 days. |
| `gs://{ARTIFACTS_BUCKET}/artifacts/{job_id}/track_registry.json` | **Immutable Air Gap artifact** (`TrackRegistry`). | 30 days. |
| `gs://{ARTIFACTS_BUCKET}/artifacts/{job_id}/edl_v{version}.json` | Immutable versioned `FramingPlan / EDL`. | 30 days. |
| `gs://{ARTIFACTS_BUCKET}/artifacts/{job_id}/renders/{render_run_id}/chunk_{i:04d}.mp4` | Temporary video-only Map chunks + `chunks.json`. | Deleted by Reduce; 24h safety TTL. |
| `gs://{OUTPUTS_BUCKET}/outputs/{tenant_id}/{job_id}/{render_run_id}/final.mp4` | Mastered `+faststart` BT.709 MP4 deliverable. | 30 days (configurable). |

### 5.5 Canonical JSON Contracts (`NormalizedBox`, `MediaProfile`, `TrackRegistry`, `FramingPlan / EDL`)

**Unified Coordinate Convention:** Every spatial box across `MediaProfile`, `TrackRegistry`, `FramingPlan / EDL`, and the frontend uses `NormalizedBox = {"x_min": float, "y_min": float, "x_max": float, "y_max": float}` in `[0.0, 1.0]` post-rotation square-pixel display space. Stage 2 translates Gemini's `[0..1000]` `[y_min, x_min, y_max, x_max]` boxes into `NormalizedBox` immediately upon receipt.

```json
// 1. media_manifest.json top-level wrapper (artifacts/{job_id}/media_manifest.json)
//  Note: audio_codec, audio_sample_rate, and audio_channels are null when has_audio is false.
{
 "schema_version": "3.0",
 "job_id": "uuid",
 "media": {
  "schema_version": "3.0",
  "source_codec": "h264",
  "coded_width": 1920,
  "coded_height": 1080,
  "rotation_deg": 0,
  "sar": "1:1",
  "display_width": 1920,
  "display_height": 1080,
  "source_fps_avg": "29.970030",
  "is_vfr": false,
  "target_fps_num": 30000,
  "target_fps_den": 1001,
  "video_start_time_sec": 0.0,
  "duration_sec": 300.3,
  "total_frames": 9000,
  "pix_fmt": "yuv420p",
  "color_primaries": "bt709",
  "color_transfer": "bt709",
  "color_space": "bt709",
  "is_hdr": false,
  "has_audio": true,
  "audio_codec": "aac",
  "audio_sample_rate": 48000,
  "audio_channels": 2,
  "narrow_source": false,
  "global_active_rect": {"x_min": 0.0, "y_min": 0.0, "x_max": 1.0, "y_max": 1.0},
  "warnings": []
 },
 "shots": [
  {
   "shot_id": "shot_0001",
   "start_frame": 0,
   "end_frame": 372,
   "start_time": 0.0,
   "end_time": 12.412,
   "active_rect": {"x_min": 0.0, "y_min": 0.0, "x_max": 1.0, "y_max": 1.0}
  }
 ]
}
```

```json
// 2. TrackRegistry (artifacts/{job_id}/track_registry.json — Immutable Air Gap)
{
 "schema_version": "3.0",
 "job_id": "uuid",
 "media": { "...MediaProfile..." },
 "shots": [
  {
   "shot_id": "shot_0001",
   "start_frame": 0,
   "end_frame": 372,
   "start_time": 0.0,
   "end_time": 12.412,
   "sample_fps": 10.0,
   "active_rect": {"x_min": 0.0, "y_min": 0.0, "x_max": 1.0, "y_max": 1.0},
   "som_keyframe_gcs_uri": "gs://.../artifacts/{job_id}/som/shot_0001.jpg",
   "content_signals": {
    "static_frame_ratio": 0.12,
    "sharp_edge_density": 0.18,
    "active_diff_bbox": null
   },
   "track_ids": [1, 2]
  }
 ],
 "tracks": [
  {
   "track_id": 1,
   "shot_id": "shot_0001",
   "kind": "FACE",
   "label": "Speaker A",
   "confidence": 0.96,
   "linked_person_track_id": 2,
   "diarized_speaker_tag": "1",
   "mean_speaking_score": 0.84,
   "frames": [
    {
     "frame_idx": 0,
     "time_sec": 0.0,
     "bbox": {"x_min": 0.21, "y_min": 0.14, "x_max": 0.34, "y_max": 0.42},
     "head_bbox": {"x_min": 0.19, "y_min": 0.08, "x_max": 0.36, "y_max": 0.44},
     "eye_anchor": {"x": 0.275, "y": 0.24},
     "gaze_dir_x": 0.35,
     "lip_activity": 0.62,
     "speaking_score": 0.89
    }
   ]
  }
 ],
 "transcript_segments": [
  {"start_time": 0.4, "end_time": 6.1, "speaker_tag": "1", "text": "Welcome back."}
 ]
}
```

```json
// 3. FramingPlan / EDL (artifacts/{job_id}/edl_v{version}.json)
{
 "schema_version": "3.0",
 "job_id": "uuid",
 "edl_version": 1,
 "target_aspect": "9:16",
 "content_preset": "AUTO_DIRECTOR",
 "smoothing_preset": "CINEMATIC",
 "wide_fallback": "FIT_WIDTH_BLUR_PAD",
 "source_model": "gemini-4-hydrogen",
 "segments": [
  {
   "segment_id": "seg_0001",
   "shot_id": "shot_0001",
   "start_frame": 0,
   "end_frame": 372,
   "start_time": 0.0,
   "end_time": 12.412,
   "framing_mode": "TRACK_SUBJECT",
   "smoothing_preset": "CINEMATIC",
   "primary_track_id": 1,
   "secondary_track_id": null,
   "grounded_roi": null,
   "manual_keyframes": [
    {"frame_idx": 0, "time_sec": 0.0, "cx": 0.35, "cy": 0.50, "zoom": 1.0}
   ],
   "blur_intensity": 0.7,
   "protected_text_boxes": [
    {"x_min": 0.08, "y_min": 0.80, "x_max": 0.60, "y_max": 0.92}
   ],
   "confidence": 0.92,
   "needs_review": false,
   "review_reasons": [],
   "reviewed": false,
   "rationale": "Single active speaker on left third; track face with nose-room.",
   "preview_path": [
    {
     "frame_idx": 0,
     "time_sec": 0.0,
     "cx": 0.31,
     "cy": 0.50,
     "w_norm": 0.3164,
     "h_norm": 1.0,
     "top_roi": null,
     "bottom_roi": null
    }
   ]
  }
 ]
}
```

*Model & HITL invariants:* `ManualCropKeyframe` is required (length >= 1) only when `framing_mode == MANUAL_CROP`; `SPLIT_SCREEN_2UP` requires distinct `primary_track_id` and `secondary_track_id` and populates `preview_path[].top_roi` and `preview_path[].bottom_roi` using canonical `NormalizedBox` (`{"x_min": float, "y_min": float, "x_max": float, "y_max": float}` in `[0.0, 1.0]`); `blur_intensity` (`0.0` = solid dark matte, `1.0` = max blur) applies to `FIT_WIDTH_BLUR_PAD`.

### 5.6 REST & SSE API Surface (`/api/v1`)

All `/api/v1/*` routes require IAP/OIDC authentication and enforce `tenant_id` ownership (`404` on cross-tenant access).

| Method & Path | Purpose | Key Request / Response | Status / Guards |
|---|---|---|---|
| `GET /healthz`, `GET /readyz` | Liveness & readiness probes (`US-13`) | `readyz` checks Cloud SQL + GCS reachability. | `200` / `503` (unauthenticated health endpoints only). |
| `GET /api/v1/demos` | List allowlisted sample clips (`US-02`) | Res: `{demos: [{demo_id, title, archetype, duration_sec, est_seconds, thumbnail_url}]}` | `200`; zero client `gs://` URLs. |
| `POST /api/v1/jobs` | Create job (`UPLOAD` -> `PENDING_UPLOAD` + signed PUT; `DEMO` -> `QUEUED_ANALYSIS`) (`US-01`, `US-02`) | Req: `{source_type, title, filename?, content_type?, size_bytes?, demo_id?, content_preset, smoothing_preset, wide_fallback, target_aspect, billing_tier}` -> Res: `{job_id, status, upload_url?, upload_headers?, expires_at?}` where `upload_headers` contains `{"x-goog-resumable": "start", "x-goog-content-length-range": "1,<declared_bytes>", "Content-Type": "<content_type>"}` | `201` (`UPLOAD`) / `202` (`DEMO`); enforces MIME (`mp4/mov/webm/mkv`), `MAX_UPLOAD_BYTES` (`10 GiB` = `10,737,418,240` bytes), tenant quota (`413`/`429`). Clients forward `upload_headers` verbatim to GCS. |
| `POST /api/v1/jobs/{job_id}/upload-complete` | Finalize upload & launch `analysis-workflow` (`US-01`) | Res: `{job_id, status: "QUEUED_ANALYSIS"}` | `202` / `409`; verifies GCS object existence, `verified_bytes == declared_bytes` (`<= 10 GiB`), and container magic bytes (`ftyp` at byte offset `4..8` for MP4/MOV, `0x1A45DFA3` at offset `0..4` for WebM/MKV). |
| `GET /api/v1/jobs` | Paginated tenant job dashboard (`US-11`) | Query: `cursor, limit, status, content_preset, q` -> Res: `{items[], next_cursor}` | `200`; excludes soft-deleted rows. |
| `GET /api/v1/jobs/{job_id}` | Job status, progress, cost & latest render (`US-03`, `US-14`) | Res: `{job_id, status, progress_pct, checkpoint_stage, active_edl_version, latest_render_run, last_good_render_run, cost_metrics, error}` | `200` / `404`. |
| `GET /api/v1/jobs/{job_id}/events` | SSE live telemetry stream (`US-03`) | Header: `Last-Event-ID`; SSE `event:` header (`job_status`, `stage_progress`, `job_error`) AND JSON `data:` body containing `{seq, job_id, event_type, status, stage, progress_pct, message, payload, created_at}`, plus `:keepalive` every 15s. | `200` `text/event-stream`; replays `seq > Last-Event-ID` across stateless replicas. |
| `GET /api/v1/jobs/{job_id}/edl` | Studio payload + fresh signed URLs (`US-04`, `US-05`, `US-08`) | Query: `version?` -> Res: `{edl, track_summaries, media_profile, signed_source_url, signed_thumbnails, expires_at}` | `200`; mints fresh 15-min V4 GET URLs dynamically. |
| `PUT /api/v1/jobs/{job_id}/edl` | Save HITL edits / split / merge as version `N+1` (`US-06`, `US-08`) | Header: `If-Match: {edl_version}`; Req: `{smoothing_preset, wide_fallback, target_aspect, segments[]}` -> Res: `{edl_version, segments}` | `200` / `409` (stale `If-Match`) / `422`. Strict Pydantic `extra="forbid"`; **never accepts `video_url`, GCS URIs, or `media_profile`**. |
| `POST /api/v1/jobs/{job_id}/render` | Trigger `render-workflow` over Air Gap (`US-07`, `US-08`) | Header: `Idempotency-Key`; Req: `{edl_version, target_aspect, smoothing_preset}` -> Res: `{render_run_id, status: "QUEUED_RENDER"}` | `202` / `409` if already rendering or no `track_registry`. |
| `GET /api/v1/jobs/{job_id}/download` | Fresh signed playback & attachment download URLs (`US-07`) | Query: `render_run_id?` -> Res: `{playback_url, download_url, filename, bytes, codec_summary, expires_at}` | `200` / `404` if no completed render. |
| `POST /api/v1/jobs/{job_id}/retry` | Retry from last failed checkpoint (`US-03`, `US-13`) | Res: `{job_id, status, resumed_from_stage}` | `202` / `409`; only valid when `status == FAILED`. |
| `POST /api/v1/jobs/{job_id}/cancel` | Cancel active workflow or pending upload (`US-01`, `US-03`) | Res: `{job_id, status: "CANCELLED"}` | `200`; invokes Cloud Workflows `executions.cancel`. |
| `DELETE /api/v1/jobs/{job_id}` | Soft-delete job & schedule artifact purge (`US-11`) | Res: `204 No Content` | `204` / `409` if actively running. |

---

## 6. Security & Threat Model

| V2 Vulnerability | V3 Security Control (`US-12`) |
|---|---|
| **Unauthenticated routes & billing DoS** | Cloud IAP or Identity Platform OIDC JWT validation on every `/api/v1/*` route; per-tenant concurrency caps, upload-mint rate limits, and max file size (`10 GiB` = `10,737,418,240` bytes) / duration (`4 hr`) limits (`413`/`429`). |
| **Wildcard CORS + credentials** | Strict `ALLOWED_ORIGINS` allowlist in `Settings`; wildcard origins rejected at startup. |
| **Arbitrary GCS read & FFmpeg SSRF (`source_gs_url`, `PUT /metadata`)** | Clients never submit `gs://`, `http://`, or file paths. Server resolves object paths solely from `upload` ownership in PostgreSQL or allowlisted `demo_id`. `PUT /edl` enforces `extra="forbid"` on framing fields only. |
| **FFmpeg container / protocol exploits** | Workers download objects exclusively via the GCS Python SDK into `/tmp/smartcrop/{job_id}/`, invoke `ffmpeg -protocol_whitelist file,pipe` on local scratch files only, run non-root on a read-only root filesystem, and purge scratch in `finally:`. |
| **Bearer tokens in `ps aux` / INFO logs** | Zero CLI token injection. Workers use Cloud Run Workload Identity (ADC) via Google SDKs; structured log filters redact `X-Goog-Signature` query parameters. |
| **RAM OOM via FastAPI video proxy** | Proxy deleted completely. Browser transfers bytes directly to/from Private GCS via IAM `signBlob` V4 signed PUT (`x-goog-content-length-range` bound) and 15-min GET URLs. |
| **Over-privileged IAM** | Dedicated least-privilege SAs: `sa-control-plane` (`signBlob` on self, objectViewer, `workflows.invoker`, `cloudsql.client`); `sa-analysis-worker` (`raw` reader, `artifacts` writer, `aiplatform.user`, `speech.client`, `cloudsql.client`); `sa-render-worker` (`raw`/`artifacts` reader, `outputs` writer, `cloudsql.client`). Optional CMEK on GCS and Cloud SQL. |

---

## 7. Observability, Failure Recovery, Idempotency & Reconciled TCO

### 7.1 Observability & Checkpoint Recovery (`US-13`)
- **Distributed Correlation:** Every structured JSON log and Cloud Trace span includes `trace_id`, `job_id`, `tenant_id`, `workflow_execution_id`, `stage`, and `task_index`.
- **Stage Checkpointing:** Cloud Workflows checks GCS artifact existence (`media_manifest.json`, `cv_tracks.json`, `diarization.json`, `track_registry.json`) before launching each stage. Retrying a `FAILED` job resumes from the failed stage without re-running completed perception or diarization.
- **Map-Reduce Fault Isolation:** Failed Map tasks retry independently (`--max-retries=2`); tasks skip already-verified `chunk_{i:04d}.mp4` objects (matching `expected_frame_count`).
- **Idempotency:** `render_runs` enforces `UNIQUE(job_id, idempotency_key)` so duplicate clicks or network retries return the existing `render_run_id`.
- **Golden Operational Alerts:** Failure rate `>5%` over 15m, Cloud Run Job OOM (`exit_code=137`), Vertex AI 429/503 spike, HITL override rate `>25%` (editorial quality regression signal), and stuck `ANALYZING`/`RENDERING` SLA breaches.

### 7.2 Reconciled TCO Model (Per 1 Hour of 1080p 16:9 Video)

*Legacy Baseline:* Oct 2024 Swiss Blueprint = **`$9.30 / hr`** (Video Intelligence API `PERSON_DETECTION` + `SHOT_CHANGE_DETECTION`; V2 prototype code called all 3 Video Intelligence features at **`$18.00+ / hr`** before Gemini). Video Intelligence shuts down Sep 14, 2027.

**Verified Dec 2026 Unit Rates:**
- **Cloud Run Jobs CPU (Startup CPU Boost):** `$0.000024 / vCPU-s` + `$0.0000025 / GiB-s` (`4 vCPU / 8 GiB` = `$0.000116 / task-s`).
 - Stage 0+1 MediaPipe + SoM (`1,200 s` wall clock at ~3× realtime): `$0.14` -> budgeted **`$0.20 / hr`** (`$0.25 / hr` for 20–30 FPS heavy sports).
 - Stage 3–4 Map-Reduce Render (`N=12` × 5-min tasks, `~225 s` avg/task = `2,700 task-s` + `20 s` reduce): `2,720 × $0.000116` = **`$0.32 / hr`**.
- **Cloud Speech-to-Text V2 (`chirp_3` `BatchRecognize`):**
 - Dynamic Batch tier: `$0.006 / min` = **`$0.36 / hr`** (lowest volume tier `$0.003/min` = `$0.18/hr`).
 - Standard V2 Batch rate: `$0.016 / min` = **`$0.96 / hr`**.
 - Silent / non-speech footage (`has_audio=false`): **`$0.00 / hr`**.
- **Vertex AI `gemini-4-hydrogen`:** Standard **`$1.50` in / `$7.50` out** per 1M tokens; Batch/Flex **`$0.75` in / `$3.75` out** per 1M tokens. Implicit caching applies automatically to the static `>=4,096`-token system prompt across chapters.
- **Cloud Workflows + GCS + Variable DB:** ~30 workflow steps (`<$0.001`), ~2.5 GB short-lived GCS (`$0.05`), variable DB overhead (`$0.01`) = **`$0.06 / hr`** *(plus fixed Cloud SQL Postgres baseline of ~$80/mo for `db-custom-2-4096`, ~$0.08/hr amortized at 1,000 hrs/mo)*.

#### Fully Itemized Per-Hour Variable TCO Across Real-World Footage Densities

| Workload Profile (60 min 1080p) | `gemini-4-hydrogen` Token Budget | MediaPipe CPU | `chirp_3` STT *(Dyn Batch – Std)* | `gemini-4-hydrogen` | Map-Reduce Render | Workflows + GCS | **Total Variable / Hr** | **Delta vs. `$9.30/hr`** |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| **A1. Typical Mixed Broadcast — Interactive (Standard)** *(240 shots/hr, 85% SoM + 15% 2fps video, cached prefix)* | `0.55M` in / `0.09M` out | `$0.20` | `$0.36` – `$0.96` | `$1.50` | `$0.32` | `$0.06` | **`$2.44 – $3.04`** | **-67% to -74%** |
| **A2. Typical Mixed Broadcast — Archive (Batch/Flex)** *(240 shots/hr)* | `0.55M` in / `0.09M` out | `$0.20` | `$0.36` – `$0.96` | `$0.75` | `$0.32` | `$0.06` | **`$1.69 – $2.29`** | **-75% to -82%** |
| **B1. Dense Fast-Cut Broadcast — Interactive (Standard)** *(600 shots/hr, 6s avg, 02a uncached upper bound)* | `1.00M` in / `0.20M` out | `$0.20` | `$0.36` – `$0.96` | `$3.00` | `$0.32` | `$0.06` | **`$3.94 – $4.54`** | **-51% to -58%** |
| **B2. Dense Fast-Cut Broadcast — Archive (Batch/Flex)** *(600 shots/hr)* | `1.00M` in / `0.20M` out | `$0.20` | `$0.36` – `$0.96` | `$1.50` | `$0.32` | `$0.06` | **`$2.44 – $3.04`** | **-67% to -74%** |
| **C1. Heavy Sports (100% 2fps Video) — Interactive** *(600 shots/hr, `MEDIUM` thinking)* | `2.40M` in / `0.25M` out | `$0.25` | `$0.00` – `$0.96` | `$5.48` | `$0.32` | `$0.06` | **`$6.11 – $7.07`** | **-24% to -34%** |
| **C2. Heavy Sports (100% 2fps Video) — Archive (Batch/Flex)** | `2.40M` in / `0.25M` out | `$0.25` | `$0.00` – `$0.96` | `$2.74` | `$0.32` | `$0.06` | **`$3.37 – $4.33`** | **-53% to -64%** |
| **D. Air Gap HITL Re-Render (Any Footage)** | `0` tokens | `$0.00` | `$0.00` | `$0.00` | `$0.32` | `$0.01` | **`$0.33`** | **-96% (100% AI reuse)** |

*Reconciliation note:* The initial draft's `$1.85/hr` modeled sparse ~150-shot/hr clips with small token budgets, whereas `02a_ai_spec.md`'s `$3.38–$4.16/hr` modeled high-cut 600-shot/hr clips uncached and excluded Stage 3–4 render compute (`$0.32/hr`). The table above unifies both regimes transparently: for typical mixed broadcast (`240 shots/hr`), interactive variable TCO stays **`< $3.00/hr` (`$2.44/hr`) with Dynamic Batch STT** and **`<= $3.04/hr` upper bound with Standard STT**, while archive Batch/Flex achieves **`$1.69/hr` (`< $2.00/hr`) with Dynamic Batch STT** (`$2.29/hr` with Standard STT). Dense 600-shot/hr and 100% video-escalated sports stay `51%–74%` below `$9.30/hr` in Batch/Flex and `24%–58%` below in Standard.

---

## 8. User Story Traceability, Verification, Milestones & Open Questions

### 8.1 User Story Traceability Matrix (`US-01` – `US-14`)

| Story | Primary Endpoints / Workflows | Architecture Components | Verification Gate |
|---|---|---|---|
| `US-01` | `POST /jobs` (`UPLOAD`), `POST /upload-complete`, `POST /cancel` | V4 `signBlob` PUT (`x-goog-content-length-range`), `PENDING_UPLOAD` state | API security + resumable upload E2E |
| `US-02` | `GET /demos`, `POST /jobs` | `ContentPreset`, `SmoothingPreset`, `wide_fallback`, `TargetAspect`, `BillingTier` | Contract test verifying persistence into Stage 2/3 |
| `US-03` | `GET /jobs/{id}/events`, `GET /jobs/{id}`, `POST /cancel`, `POST /retry` | Postgres `job_events` + SSE (`Last-Event-ID`), Cloud Workflows cancel/checkpoint | SSE reconnect + chaos kill test |
| `US-04` | `GET /jobs/{id}/edl` | Fresh 15-min V4 signed source/thumb URLs, `preview_path` from Stage 3 | `<=1 frame` sync + `<=2 px` parity test |
| `US-05` | `analysis-workflow` (Stages 0–2) | MediaPipe + `chirp_3` + `gemini-4-hydrogen` SoM + `needs_review`/`review_reasons` | 20-clip 7-archetype benchmark (`>=80%` zero-override) |
| `US-06` | `PUT /jobs/{id}/edl` (`If-Match`) | All 6 `FramingMode`s, `ManualCropKeyframe`, split/merge validation, solver preview | Unit + optimistic concurrency `409` test |
| `US-07` | `POST /jobs/{id}/render`, `GET /jobs/{id}/download` | `render-workflow`, Stage 4 mastering (`+faststart`, BT.709), `Content-Disposition` | `ffprobe` mastering + download E2E |
| `US-08` | `PUT /edl`, `POST /render` (from `COMPLETED`) | Air Gap (`track_registry.json`), `last_good_render_id` retention | Integration test asserting `0` `analysis-workflow` runs |
| `US-09` | `analysis-workflow`, `render-workflow` (`>600s`) | Cloud Run Jobs `--tasks=N` shot-aligned Map-Reduce + lossless concat | 60-min archive stress test (`<=40 ms` A/V drift) |
| `US-10` | Stage 0 & Stage 4 | Rotation, SAR, VFR->CFR, HDR->BT.709, silent audio, `cropdetect`, narrow-source | 9-case synthetic FFmpeg `pytest` suite |
| `US-11` | `GET /jobs`, `DELETE /jobs/{id}`, `GET /edl` | Cloud SQL persistence, `$0` idle Air Gap, dynamic fresh V4 GET signing | Multi-day simulated restart + expired-URL test |
| `US-12` | All `/api/v1/*` | IAP/OIDC, strict CORS, tenant scoping, `extra="forbid"`, `-protocol_whitelist` | Automated SSRF / cross-tenant / auth regression suite |
| `US-13` | `GET /healthz`, `GET /readyz`, `POST /retry` | Correlated Cloud Logging/Trace, stage checkpoints, `render_runs` idempotency | Chaos preemption + duplicate `POST /render` test |
| `US-14` | `GET /jobs/{id}` (`cost_metrics`) | GCS lifecycle TTLs, tenant quotas (`413`/`429`), token/vCPU cost metering | Cost audit + zero Video Intelligence import check |

### 8.2 Global Verification Gates
1. **Unit Suite (`pytest`, zero cloud credentials):** State-machine transition matrix, `If-Match` / `Idempotency-Key` guards, SSRF/tenant security tests, `CameraPathSolver` math (tripod-lock deadzone, cut reset, headroom, active-picture clamping), and `gemini-4-hydrogen` validator/fallback tests.
2. **9-Case Synthetic Media Suite (`pytest` + live FFmpeg):** Rotation + anamorphic SAR, VFR + 834ms `start_pts` offset, 10-bit PQ/HLG HDR -> BT.709, pillarboxed 4:3-in-16:9 `cropdetect`, Opus/PCM/silent audio, narrow `9:20` source, 3,000-keyframe trajectory (`rc=0`, `O(1)` RAM), all 6 `FramingMode`s + `+faststart`, and `N=3` Map-Reduce concat parity (`<20 ms` A/V drift).
3. **Staging GCP E2E & Load Gate:** Full resumable upload -> `analysis-workflow` -> HITL `PUT /edl` -> `render-workflow` -> Air Gap re-render -> download; plus 60-minute broadcast archive verifying `<10 min` total render latency and variable TCO within Section 7.2 bounds.

### 8.3 Implementation Milestones
- **Milestone 1 (Week 1) — Secure Control Plane & Storage:** `config.py` (`pydantic-settings`), Cloud SQL schema + Alembic migrations, IAP/OIDC + strict CORS, `POST /jobs` + `POST /upload-complete` (`signBlob`), SSE `job_events`, `/healthz`/`/readyz`, local Docker Compose dev parity.
- **Milestone 2 (Weeks 2–3) — `analysis-workflow` (Stages 0–2):** `stage0-1-probe-mediapipe` (`ffprobe`, `PySceneDetect`, `cropdetect`, MediaPipe, SoM strips), `chirp_3` `BatchRecognize`, `stage2-editorial-director` (`gemini-4-hydrogen` Structured Outputs, video escalation, validator, fallback).
- **Milestone 3 (Weeks 3–4) — `render-workflow` (Stages 3–4):** `CameraPathSolver`, single-pass OpenCV/NumPy -> FFmpeg pipe compositor (all 6 `FramingMode`s), Cloud Run Jobs `--tasks=N` shot-aligned Map-Reduce + lossless concat Reduce, 9-case synthetic media CI gate.
- **Milestone 4 (Weeks 5–6) — Reframe Studio Integration & Launch Readiness:** Connect Studio UI (`04_frontend_spec.md`) to `/api/v1` + SSE + `preview_path`, execute 20-clip 7-archetype quality benchmark, 60-min archive load/TCO validation, and finalize Terraform/runbooks.

### 8.4 Assumptions & Open Questions
**Assumptions:**
- Single-region GCP deployment (co-locating GCS, Cloud Run, Cloud SQL, Cloud Workflows, and Vertex AI) eliminates cross-region egress fees.
- Local development uses SQLite WAL and local Python subprocess execution of worker stages with zero Cloud Workflows dependency.
- `gemini-4-hydrogen` RPM/TPM quotas and Cloud Run Jobs vCPU quotas are provisioned in the target project before staging load tests.

**Open Questions for Sign-Off:**
1. **Auth Provider for MVP:** Internal Cloud IAP only, or external multi-tenant Identity Platform OIDC JWTs from Day 1? *(Recommended default: OIDC JWT abstraction compatible with both IAP headers and Identity Platform tokens.)*
2. **Stage 1 Sharding for 2–4 Hour Archives:** Should `stage0-1-probe-mediapipe` run single-task for MVP (`<=2 hr`) or shard `--tasks=4` above 60 minutes? *(Recommended default: single-task for `<=60 min`, `--tasks=4` shot-aligned sharding for `>60 min`.)*
3. **SRT/VTT Transcript Export:** Expose free SRT export from `chirp_3` output in MVP `GET /download`, or defer to V3.1? *(Recommended default: expose optional `transcript_srt_url` if `has_audio=true`; defer burned-in styled captions to V3.1.)*
4. **CMEK & VPC-SC Scope:** Confirm whether MVP pilot requires customer-managed encryption keys (CMEK) and VPC Service Controls or Google-managed encryption with private buckets.
