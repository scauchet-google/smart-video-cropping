# Smart-Cropping Engine V3 — MVP User Stories

**Status:** Verified V3 Specification (Cross-Spec Audited)
**Scope:** End-to-end 16:9-to-9:16 reframing product for arbitrary broadcast and digital footage on 1P Google Cloud Platform (GCP).
**Companion Specs:** [02_global_tdd.md](./02_global_tdd.md), [03_backend_spec.md](./03_backend_spec.md), [04_frontend_spec.md](./04_frontend_spec.md).

---

## 1. Personas & Shared Domain Contracts

### 1.1 Personas
| Persona | Role | Primary Goal |
|---|---|---|
| **Content Editor** | Social video producer or post-production editor | Convert arbitrary 16:9 clips (interviews, panels, sports, screen demos, B-roll) into vertical `9:16` deliverables quickly, verify crops with audio, fix edge cases manually, and re-render without waiting for re-analysis. |
| **Broadcast Archivist** | Media asset manager handling long-form libraries | Reframe 1h+ broadcast recordings and heterogeneous legacy inputs (HDR, VFR, letterboxed, audio-less) reliably at predictable cost, pausing across days for editorial sign-off at `$0` idle compute cost. |
| **Platform Operator** | Cloud/SRE engineer operating the platform | Enforce authenticated tenant isolation, eliminate SSRF/storage abuse, trace failures across decoupled workflows, enforce storage TTLs, and control per-hour processing cost after the Cloud Video Intelligence API deprecation. |

### 1.2 Locked Shared Enums
All acceptance criteria bind to these canonical contract values:

- **`JobStatus`**: `PENDING_UPLOAD`, `QUEUED_ANALYSIS`, `ANALYZING`, `AWAITING_AUDIT`, `QUEUED_RENDER`, `RENDERING`, `COMPLETED`, `FAILED`, `CANCELLED`
- **`FramingMode`**: `TRACK_SUBJECT`, `SPEAKER_CUT`, `SPLIT_SCREEN_2UP`, `FIT_WIDTH_BLUR_PAD`, `STATIC_CENTER`, `MANUAL_CROP`
- **`ContentPreset`**: `AUTO_DIRECTOR`, `SPEAKER_INTERVIEW`, `SPORTS_ACTION`, `SCREEN_DEMO`
- **`SmoothingPreset`**: `LOCKED`, `CINEMATIC`, `RESPONSIVE`
- **`TargetAspect`**: `9:16` (MVP required), `4:5` (schema-ready), `1:1` (schema-ready)
- **`BillingTier`**: `INTERACTIVE` (default; Vertex AI Standard), `ARCHIVE` (**Not implemented** — hidden in UI; API/DB fields retained for future implementation)

---

## 2. Content Editor User Stories (`US-01` – `US-08`)

### US-01: Resumable Video Upload & Pre-Flight Validation
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want to upload a local 16:9 video directly to private Cloud Storage with live progress, cancel control, and pre-flight validation, so that large files transfer reliably and invalid inputs fail before incurring cloud compute charges.

**Problem / Why:**
V2 drops arbitrary non-video files without validation, hides upload progress behind an indeterminate spinner, and fails silently or navigates to `/job/undefined` on HTTP errors. Large broadcast files (500 MiB–10 GiB) fail on unstable networks without chunked resumption.

**Acceptance Criteria:**
- **Given** I open the New Reframe flow and drop or click to select a local file (`MP4`, `MOV`, `WebM`, or `MKV`), **When** the browser reads the file header, **Then** the UI displays filename, file size, resolution, aspect ratio, duration, audio presence, and a local video thumbnail before upload starts.
- **Given** I select a non-video file, a corrupted file that fails local `<video>` metadata decode, or a file exceeding the configured size/duration limit, **When** pre-flight validation runs, **Then** the UI blocks submission, shows an inline actionable error message (never `window.alert`), and leaves the job uncreated.
- **Given** I select an already-vertical video (e.g., `9:16` or aspect ratio `< 1.0`), **When** pre-flight validation runs, **Then** the UI displays a warning that the input is already vertical and asks me to confirm or choose another file before upload.
- **Given** I submit a valid video, **When** the backend handles `POST /api/v1/jobs` (`source_type: "UPLOAD"`), creates the job in `PENDING_UPLOAD`, and returns a V4 resumable signed PUT `upload_url` with signed `upload_headers` (`x-goog-resumable`, `x-goog-content-length-range` bound to `1,{declared_bytes}`, `Content-Type`) for private GCS `raw/{tenant_id}/{job_id}/source.{ext}`, **Then** the client initiates the resumable session forwarding `upload_headers` verbatim, uploads in chunks directly to GCS, renders a determinate progress bar (`%`, MiB uploaded, transfer rate, ETA), supports **Cancel** (aborting the request, calling `POST /api/v1/jobs/{job_id}/cancel`, and transitioning the job to `CANCELLED`), and retries transient chunk errors automatically.
- **Given** the final chunk succeeds and the client calls `POST /api/v1/jobs/{job_id}/upload-complete`, **When** the backend verifies the GCS object exists, satisfies size limits, and matches ownership, **Then** the job transitions from `PENDING_UPLOAD` to `QUEUED_ANALYSIS`.

**Edge Cases Covered:** Corrupted containers, unsupported codecs/MIME types dropped via drag-and-drop, already-vertical inputs, multi-GB uploads on flaky networks, browser tab reload mid-upload.

---

### US-02: Framing Intent & Content Preset Selection
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want to choose a content preset, camera smoothing style, target aspect ratio, and wide-shot fallback policy before analysis starts, so that the automated framing matches the editorial grammar of my footage.

**Problem / Why:**
V2 exposes a dead `Speaker`/`Action` toggle and an `aggressiveness` slider that the backend ignores. Arbitrary 16:9 footage cannot share one framing policy: sports requires fast pans, interviews require headroom and speaker cuts, and screen recordings break if cropped to a narrow slice.

**Acceptance Criteria:**
- **Given** I configure a new job, **When** I view the framing controls, **Then** I can select:
  - `ContentPreset`: `AUTO_DIRECTOR` (default), `SPEAKER_INTERVIEW`, `SPORTS_ACTION`, or `SCREEN_DEMO`.
  - `SmoothingPreset`: `LOCKED`, `CINEMATIC` (default), or `RESPONSIVE` (available under collapsed Advanced settings; defaults automatically from `ContentPreset` unless manually overridden).
  - Wide/untracked fallback (`STATIC_CENTER` fallback): **Not implemented (hidden in UI; API/DB fields retained for future implementation)** — UI always sends `FIT_WIDTH_BLUR_PAD`.
  - Processing Priority (`ARCHIVE` billing tier): **Not implemented (hidden in UI; API/DB fields retained for future implementation)** — UI always sends `INTERACTIVE`.
  - `TargetAspect`: `9:16` (active in MVP; `4:5` and `1:1` remain schema-ready and hidden in UI until implemented).
- **Given** I select `SCREEN_DEMO`, **When** the job runs `analysis-workflow`, **Then** the AI director prioritizes `FIT_WIDTH_BLUR_PAD` on slides, UI walkthroughs, and dense text frames instead of cropping through readable text.
- **Given** I select `SPORTS_ACTION` and `RESPONSIVE`, **When** the job runs analysis and trajectory solving, **Then** both `ContentPreset` and `SmoothingPreset` are persisted on the job record and actively parameterize the AI director prompt and `CameraPathSolver`.
- **Given** I want to evaluate the system without uploading a file, **When** I open the collapsible sample-clip drawer (`GET /api/v1/demos`), **Then** I can pick from server-allowlisted demo clips by `demo_id` labeled by footage archetype (Interview, 2-Speaker Panel, Sports, Screen Demo, B-Roll) with duration and estimated processing time shown, launching `POST /api/v1/jobs` (`source_type: "DEMO"`, `demo_id`) directly into `QUEUED_ANALYSIS`.

**Edge Cases Covered:** Interviews, multi-speaker panels, sports/action, screen demos/slides, wide B-roll, zero-upload onboarding via allowlisted `demo_id`s (never raw client `gs://` URLs).

---

### US-03: Live Pipeline Progress, Cancellation & Failure Recovery
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want honest milestone progress, real shot counts, cancellation, and stage-aware error recovery while analysis or rendering runs, so that I know how long to wait and can recover cleanly if a step fails.

**Problem / Why:**
V2 displays a developer console with mutating render-time timestamps, `Math.random()` progress bars, a permanently green WebSocket badge, a stepper that spins FFmpeg while paused for audit, and zero UI for `FAILED` jobs.

**Acceptance Criteria:**
- **Given** a job enters `QUEUED_ANALYSIS` or `ANALYZING`, **When** I open `/job/:jobId`, **Then** the UI subscribes to the job SSE stream (`GET /api/v1/jobs/{job_id}/events`) and displays user-readable milestones (*1. Inspecting video & scenes → 2. Understanding scenes, subjects & audio → 3. Solving camera paths → 4. Ready to review*) with real progress percentage, completed/total shot count (e.g., `14 / 32 shots`), and elapsed time.
- **Given** I refresh the browser or lose network connectivity during `ANALYZING` or `RENDERING`, **When** the client reconnects, **Then** it hydrates state from `GET /api/v1/jobs/{job_id}` and resumes SSE with `Last-Event-ID` without duplicating progress items or falling back to an infinite `Pending` state.
- **Given** a job transitions to `AWAITING_AUDIT`, **When** the SSE event arrives, **Then** the studio automatically reveals the Reframe Studio canvas (never spinning a render indicator while paused).
- **Given** a job is in `QUEUED_ANALYSIS`, `ANALYZING`, `QUEUED_RENDER`, or `RENDERING`, **When** I click **Cancel Job** (`POST /api/v1/jobs/{job_id}/cancel`), **Then** the backend cancels the active Cloud Workflows execution and marks the job `CANCELLED`.
- **Given** a job transitions to `FAILED`, **When** the UI updates, **Then** an explicit error banner displays the failed stage, a plain-language reason, a **Retry from Failed Stage** action (`POST /api/v1/jobs/{job_id}/retry`), and an optional collapsed technical details drawer.

**Edge Cases Covered:** Browser reload mid-job, transient network drops, Cloud Run Job preemption/timeout, audio-less or malformed stream errors, explicit user cancellation.

---

### US-04: Dual-Canvas Reframe Studio with Synchronized Audio & Timeline
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want a dual-canvas editor showing the 16:9 source with the exact solved 9:16 crop overlay beside a synchronized live 9:16 preview—with audio, timeline scrubbing, and keyboard controls—so that I can accurately verify framing before rendering.

**Problem / Why:**
V2 Audit Mode has no 9:16 crop overlay, no live vertical preview, no timeline scrubber, no pause/play toggle, and hardcodes `<video muted>`, making it impossible to identify active speakers or verify cutoffs.

**Acceptance Criteria:**
- **Given** a job is in `AWAITING_AUDIT` (or reopened from `COMPLETED`), **When** the Reframe Studio loads, **Then** the left canvas displays the 16:9 source (`object-contain`, pixel-aligned coordinate space) with a dimmed outside-crop mask and the exact solved crop rectangle from the Track Registry / EDL, and the right canvas renders a frame-synchronized live `9:16` preview of the active `FramingMode`.
- **Given** I play, pause, scrub the timeline, change speed (`0.5x`, `1x`, `2x`), or step frame-by-frame (`←` / `→`), **When** playback updates, **Then** both canvases and the timeline playhead stay synchronized within one video frame (`≤ 33 ms` at 30 fps) via a single shared media transport.
- **Given** the source video has an audio track, **When** I click the audio button (or press `M`), **Then** playback unmutes with a working volume slider so I can hear who is speaking in interviews and multi-speaker panels.
- **Given** I toggle **Social Safe Zones**, **When** inspecting the 9:16 preview, **Then** translucent safe-zone guides appear for top/bottom/right platform UI overlays (captions, handles, action buttons) to verify lower-thirds and faces are unobstructed.
- **Given** I use only a keyboard, **When** I press `Space` (play/pause), `J/K/L` (shuttle), `←/→` (frame step), `↑/↓` (prev/next shot), `S` (split shot), `1–9` (select subject track), or `0` (`FIT_WIDTH_BLUR_PAD` / `STATIC_CENTER`), **Then** every core review and override action executes without requiring a mouse.

**Edge Cases Covered:** Non-16:9 cinema (`2.39:1`) or `16:10` screen captures (must not misalign overlays via `object-cover`), audio-less B-roll (audio toggle shows "No audio track" disabled state), narrow laptop viewports (`1280×720`) with responsive scroll containment.

---

### US-05: Automated Multi-Footage Framing & Low-Confidence Triage
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want the AI pipeline to pick appropriate per-shot framing modes across all 16:9 footage types and flag uncertain shots in a triage queue, so that I only inspect exceptions instead of scrubbing every shot manually.

**Problem / Why:**
V2 forces a single tracked bounding box on every shot (inheriting `last_track` on scenery) and lists raw unformatted floats (`0s - 4.234567s`) with zero thumbnails, labels, or confidence indicators. A 15-minute video with 150 shots takes longer to audit than to re-edit manually.

**Acceptance Criteria:**
- **Given** `analysis-workflow` completes using Stage 0 (`ffprobe`, `PySceneDetect`, `cropdetect`) and Stage 2 Vertex AI `gemini-4-hydrogen` native Video Understanding (direct video+audio chapters anchored by 4×3 midpoint shot-index reference grids), **When** the Track Registry JSON and initial EDL load in the studio, **Then** each shot displays a real keyframe thumbnail, formatted timecode (`MM:SS.d`), assigned `FramingMode` pill, human-readable target label (e.g., `Speaker A`, `Basketball`, `Slide Deck`), and confidence status.
- **Given** an interview or 2-speaker panel video, **When** two subjects appear simultaneously and alternate speaking, **Then** the AI assigns `SPEAKER_CUT` (switching cleanly on native audio-visual speaker turns) or `SPLIT_SCREEN_2UP` (stacking both speakers vertically when rapid cross-talk or side-by-side reaction occurs).
- **Given** a sports or action clip where the key subject is a non-person object (ball, vehicle, skier), **When** `gemini-4-hydrogen` native video analysis and open-vocabulary spatial grounding run, **Then** the AI assigns `TRACK_SUBJECT` targeting the active athlete or object rather than defaulting to spectators.
- **Given** a screen recording, slide presentation, title card, end-card, or shot with wide lower-third text overlays, **When** `gemini-4-hydrogen` evaluates text density and layout, **Then** the AI assigns `FIT_WIDTH_BLUR_PAD` so text and UI remain legible inside `9:16`.
- **Given** pure scenery or wide B-roll with no dominant subject, **When** the AI detects no focal subject, **Then** it assigns `STATIC_CENTER` or `FIT_WIDTH_BLUR_PAD` (never inheriting an unrelated track from the previous shot).
- **Given** a job has shots with low model confidence, overlapping active speakers, missing tracks, or text-cutoff risk, **When** I enable the **Needs Review** filter in the shot list/timeline, **Then** the UI filters to flagged shots with explicit reason tags (e.g., `Low Confidence`, `Multi-Speaker`, `Text Detected`, `No Track`) and tracks per-shot `Reviewed` state.

**Edge Cases Covered:** Interviews, 2-speaker panels, sports/fast action, screen recordings/slides, lower-thirds/end-cards, wide B-roll/scenery, 150+ shot videos.

---

### US-06: Per-Shot Override, Manual Crop Keyframing & Shot Split/Merge
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want to override any shot's framing mode, drag a manual crop window with optional pan keyframes, and split or merge shots on the timeline, so that I can fix every AI mistake on any footage type.

**Problem / Why:**
V2 only lets editors click pre-detected bounding boxes while the video plays. Editors cannot switch to Center/Blur-Pad, cannot frame untracked screen regions or fast sports balls, and cannot switch subjects mid-shot during a long continuous take.

**Acceptance Criteria:**
- **Given** I select a shot in the Reframe Studio, **When** I open the per-shot inspector, **Then** I can switch `FramingMode` among all 6 modes:
  1. `TRACK_SUBJECT`: Pick any detected person/object track by clicking its canvas box or list item.
  2. `SPEAKER_CUT`: Enable automatic cut between two selected speaker tracks driven by audio-visual speaker turns.
  3. `SPLIT_SCREEN_2UP`: Assign a **Top Track** and **Bottom Track** (or manual Top/Bottom regions) with live 2-up stacked preview.
  4. `FIT_WIDTH_BLUR_PAD`: Fit full 16:9 width inside 9:16 with configurable background blur intensity (or solid dark matte).
  5. `STATIC_CENTER`: Lock crop horizontally centered with zero camera motion.
  6. `MANUAL_CROP`: Drag the crop box directly on the 16:9 canvas (X, Y, and zoom scale within bounds) and optionally set a **Start** and **End** keyframe for a smooth linear/eased pan across the shot.
- **Given** a long continuous shot (e.g., 45s unedited interview or sports play) where the focal subject shifts at `00:18.5`, **When** I position the playhead at `00:18.5` and click **Split Shot** (or press `S`), **Then** the shot divides cleanly into two independent segments at that exact timestamp, each editable with its own `FramingMode`, target, and `SmoothingPreset`.
- **Given** shot detection over-segmented a fast camera pan into micro-shots, **When** I select adjacent shots and click **Merge**, **Then** they combine into one continuous shot without losing underlying track data.
- **Given** I make edits in the studio, **When** I press `Cmd/Ctrl+Z` (Undo) or `Cmd/Ctrl+Shift+Z` (Redo), **Then** the EDL state reverts or reapplies cleanly; drafts auto-save via `PUT /api/v1/jobs/{job_id}/edl` (with `If-Match` version concurrency) without triggering a render, and navigating away with unsaved changes prompts confirmation.

**Edge Cases Covered:** Mid-shot focus shifts, untracked screen-recording regions, fast sports balls missed by CV, over-segmented rapid cuts, accidental edits requiring undo/reset-to-AI-default.

---

### US-07: Final Render Comparison & Verified MP4 Export
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want to trigger the final render from the studio, inspect the rendered 9:16 MP4 side-by-side against the 16:9 source on a locked transport, and download the finished file, so that I can verify output quality and publish immediately.

**Problem / Why:**
V2 has a non-functional Download button, one-way broken playback synchronization between source and result videos, an unsmoothed fake preview box, and Unsplash placeholder images on load/error.

**Acceptance Criteria:**
- **Given** I click **Approve & Render** in the Reframe Studio, **When** the backend persists the validated EDL revision and handles `POST /api/v1/jobs/{job_id}/render` (with `Idempotency-Key`) to trigger `render-workflow`, **Then** the job transitions `AWAITING_AUDIT → QUEUED_RENDER → RENDERING → COMPLETED` with real render progress `%` shown inline in the studio.
- **Given** the job reaches `COMPLETED`, **When** I open the Compare & Export view, **Then** the left player shows the full-color 16:9 source overlaid with the **exact rendered camera path** from the solved trajectory, and the right player shows the rendered `9:16` MP4 (`1080×1920`, `libx264`, `yuv420p`, BT.709 SDR, `+faststart`, AAC audio).
- **Given** I play, pause, seek, or unmute using the shared comparison controls, **When** the transport moves, **Then** both 16:9 source and 9:16 rendered videos stay synchronized in both directions (no independent desynced native video controls).
- **Given** the render is `COMPLETED`, **When** I click **Download 9:16 MP4**, **Then** the client calls `GET /api/v1/jobs/{job_id}/download` and downloads the immutable GCS object (`outputs/{tenant_id}/{job_id}/{render_run_id}/final.mp4`) directly via a fresh short-lived V4 signed GET URL whose `Content-Disposition: attachment` header maps the descriptive filename template (`{original_name}_9x16_v{edl_version}.mp4`), alongside file size, resolution, codec, and duration metadata.
- **Given** the signed URL has not loaded or fails, **When** the Compare view renders, **Then** it displays a skeleton loader or actionable retry error (never third-party stock placeholder images).

**Edge Cases Covered:** Large output file downloads, HTML5 streaming seekability (`+faststart`), audio/video sync verification, signed URL expiration on stale tabs (auto-refresh on download click).

---

### US-08: Air Gap Edit & Re-Render Without Re-Analysis
**Priority:** P0 (MVP Blocker)
**Story:** As a Content Editor, I want to reopen any audited or completed job, adjust shot framing or smoothing, and re-render immediately without re-running AI analysis, so that iterating on visual polish is fast and incurs zero duplicate AI cost.

**Problem / Why:**
V2 `ResultComparison` only offers "Start New Job", forcing full re-upload and re-execution of expensive cloud analysis when a single shot crop needs a tweak. The Oct 2024 Swiss Blueprint explicitly mandates an Air Gap backed by the persisted Track Registry JSON so HITL iteration is decoupled from perception.

**Acceptance Criteria:**
- **Given** a job is in `COMPLETED` (or `AWAITING_AUDIT`), **When** I click **Back to Edit** from the Compare & Export view (or reopen the job from the Dashboard), **Then** the Reframe Studio loads the persisted Track Registry JSON and latest versioned EDL without calling `analysis-workflow`.
- **Given** I modify one or more shots (change `FramingMode`, pick a different track, tweak `MANUAL_CROP`, split a shot, or change `SmoothingPreset`) and click **Re-Render**, **When** the backend saves EDL version `N+1` and triggers `render-workflow`, **Then** only `render-workflow` executes (`COMPLETED → QUEUED_RENDER → RENDERING → COMPLETED`), producing a new output artifact while `analysis-workflow` execution count remains `1` and Vertex AI `gemini-4-hydrogen` APIs are not called.
- **Given** a previous render exists while a new re-render is running or fails, **When** the new render fails (`FAILED`) or is cancelled (`CANCELLED`), **Then** the last known good render URL and previous EDL version remain accessible and recoverable.

**Edge Cases Covered:** Rapid iterative tweaking (5+ re-renders on one 30-minute video), stale GCS signed URLs after hours/days (fresh V4 GET URL minted on reopen), rollback to prior EDL version.

---

## 3. Broadcast Archivist User Stories (`US-09` – `US-11`)

### US-09: Long-Form Broadcast Archive Processing & Map-Reduce Rendering (1h+)
**Priority:** P0 (MVP Blocker)
**Story:** As a Broadcast Archivist, I want to submit 1–3 hour broadcast recordings and receive accurately reframed 9:16 outputs in bounded wall-clock time, so that long archives do not time out, OOM, or hit FFmpeg filter limits.

**Problem / Why:**
V2 blocks in-process FastAPI threads for up to 600s, spawns unbounded concurrent FFmpeg subprocesses per shot, loads full files into RAM on reverse-proxy range requests, and crashes FFmpeg at `≥ 96` keyframes in a single expression.

**Acceptance Criteria:**
- **Given** I upload a 60–180 minute `1080p` 16:9 broadcast archive (e.g., 10 GiB MP4, 400+ shots), **When** `analysis-workflow` runs on Cloud Run Jobs (with Startup CPU Boost and up to 168h timeout), **Then** the job downloads the source once to job-scoped scratch, completes Stage 0 scene detection and active-picture probing, and executes batched `gemini-4-hydrogen` native video direction with 4×3 reference grids without hitting memory, `/tmp`, or API concurrency limits.
- **Given** I approve the EDL for a long-form archive (duration above the Map-Reduce threshold, `> 600 s` / `> 10 min`), **When** `render-workflow` executes, **Then** it partitions the EDL strictly on shot boundaries into ~5-minute segments, dispatches parallel Cloud Run Job tasks (`--tasks=N`), renders each segment cleanly via the single-pass compositor, and concatenates segments losslessly with frame-exact audio continuity into a single immutable `outputs/{tenant_id}/{job_id}/{render_run_id}/final.mp4`.
- **Given** a short clip (`≤ 10 min`), **When** `render-workflow` executes, **Then** it uses the single-task fast path to avoid Map-Reduce orchestration overhead.
- **Given** the long video has 400+ shots and thousands of camera keyframes, **When** rendering runs, **Then** rendering completes with zero FFmpeg `av_expr` node-limit failures and delivers a playable `+faststart` MP4.

**Edge Cases Covered:** 1h–3h news/sports/conference recordings, 400+ shots, thousands of trajectory keyframes, segment boundary audio/video drift, partial Map task retry on Cloud Run preemption.

---

### US-10: Challenging Broadcast Signal Normalization (HDR, VFR, Audio-less, Rotation, Letterboxing)
**Priority:** P1 (MVP Core)
**Story:** As a Broadcast Archivist, I want heterogeneous source videos—including HDR, variable frame rate, rotated mobile clips, audio-less B-roll, non-square pixels, and baked-in letterbox/pillarbox bars—to normalize automatically, so that outputs never suffer washed-out colors, audio drift, stretched geometry, or black-bar framing bugs.

**Problem / Why:**
V2 probes only raw `width,height`, ignores rotation/SAR/DAR/color transfer/VFR/audio presence, and crops raw pixels blindly—resulting in clipped odd widths, sideways frames, HDR color blowouts, and black letterbox bars included inside vertical crops.

**Acceptance Criteria:**
- **Given** an input with HDR transfer characteristics (PQ / HLG, 10-bit), **When** Stage 0 probe and Stage 4 render execute, **Then** the pipeline tone-maps to BT.709 SDR (`yuv420p`) so browsers and social platforms display accurate color.
- **Given** an input with variable frame rate (VFR, e.g., screen recordings or phone captures) or audio timestamp offset, **When** Stage 4 renders, **Then** video converts cleanly to constant frame rate (CFR) and audio resamples (`aresample=async=1:first_pts=0`) maintaining A/V sync (`≤ 40 ms` drift) across the full duration.
- **Given** an input with no audio stream (silent B-roll or screen capture), **When** `analysis-workflow` and `render-workflow` execute, **Then** Stage 2 native video direction runs cleanly with `has_audio: false`, the Reframe Studio disables the mute toggle with an informative label, and Stage 4 renders a valid silent MP4 without FFmpeg stream-mapping errors.
- **Given** an input with rotation metadata (`90°`/`180°`/`270°`) or non-square SAR/DAR (e.g., anamorphic broadcast `1440×1080` SAR `4:3`), **When** Stage 0 probes and normalizes coordinates, **Then** display geometry is applied consistently across preview overlays, perception tracks, and final render with guaranteed even output dimensions (`1080×1920`).
- **Given** an input containing baked-in horizontal letterbox or vertical pillarbox black bars (e.g., `2.39:1` cinema inside `16:9` or `4:3` archive inside `16:9`), **When** Stage 0 runs `cropdetect`, **Then** the solver clamps all crop trajectories inside the detected active-picture rectangle so black bars do not bleed into the `9:16` output.

**Edge Cases Covered:** HDR PQ/HLG, VFR screen captures, silent/audio-less clips, rotated containers, anamorphic SAR/DAR, baked-in letterbox/pillarbox bars, odd intermediate crop widths.

---

### US-11: Projects Dashboard, Job History & Multi-Day Air Gap Persistence
**Priority:** P1 (MVP Core)
**Story:** As a Broadcast Archivist, I want a persistent Projects Dashboard showing all my jobs, statuses, and presets—and the ability to pause in `AWAITING_AUDIT` for days at zero idle compute cost—so that editorial review fits asynchronous broadcast workflows.

**Problem / Why:**
V2 renders `"Welcome to the machine."` on `/`, keeps jobs in volatile Python dicts that vanish on restart, and expires hard-baked 4-hour GCS signed URLs stored in `metadata_db`.

**Acceptance Criteria:**
- **Given** I navigate to `/`, **When** the dashboard loads, **Then** I see a paginated, filterable list of my tenant's jobs (filter by `JobStatus` and `ContentPreset`, search by filename/title) displaying thumbnail, title, duration, `ContentPreset`, `JobStatus` badge, EDL version count, and last-updated timestamp, plus a primary **New Reframe** button.
- **Given** I have zero jobs, **When** `/` loads, **Then** an intentional empty state explains the workflow and offers both **Upload Video** and **Try Sample Clip** actions.
- **Given** a job finishes `analysis-workflow` and enters `AWAITING_AUDIT`, **When** it remains paused for 72 hours (or across backend deployments/restarts), **Then** all job state, Track Registry JSON, and EDL versions persist in Cloud SQL + GCS with `$0` running Cloud Run compute during idle wait, and reopening the job mints fresh short-lived V4 signed GET URLs for source video and thumbnails.
- **Given** I want to process a similar asset or remove an old job, **When** I select **Duplicate Settings** or **Delete Job**, **Then** settings prefill a new upload or soft-delete the job and schedule artifact cleanup.

**Edge Cases Covered:** Multi-day HITL pause, backend restarts/deployments during active or paused jobs, expired signed URLs, empty state on first login, mobile/tablet dashboard navigation.

---

## 4. Platform Operator User Stories (`US-12` – `US-14`)

### US-12: Authenticated Tenant Isolation & Zero-SSRF Media Boundary
**Priority:** P0 (MVP Blocker)
**Story:** As a Platform Operator, I want every API and SSE endpoint authenticated via IAP/OIDC with strict per-tenant ownership and server-controlled GCS paths, so that unauthorized callers cannot read cross-bucket data, trigger SSRF, or abuse storage and AI billing.

**Problem / Why:**
V2 has zero authentication, wildcard CORS with credentials, arbitrary `source_gs_url` ingestion, client-overwritable `video_url` fed straight into `ffmpeg -i` (SSRF + local file read), unauthenticated signed upload minting, and an API reverse proxy that loads entire videos into RAM.

**Acceptance Criteria:**
- **Given** an unauthenticated HTTP or SSE request arrives at any `/api/v1/*` endpoint, **When** the Control Plane validates IAP/OIDC identity, **Then** the request is rejected with `401 Unauthorized`.
- **Given** authenticated User A requests a job, EDL, upload, or download belonging to User B (or another tenant), **When** authorization runs, **Then** the API returns `404 Not Found` (or `403 Forbidden`) without leaking existence or minting signed URLs.
- **Given** a client calls `POST /api/v1/jobs`, **When** validating input, **Then** the API accepts only `source_type: "UPLOAD"` (generating a server-owned `raw/{tenant_id}/{job_id}/source.{ext}` path verified via `POST /api/v1/jobs/{job_id}/upload-complete`) or `source_type: "DEMO"` with a server-allowlisted `demo_id` (`GET /api/v1/demos`)—never an arbitrary `gs://`, `http://`, or filesystem path.
- **Given** a client submits `PUT /api/v1/jobs/{job_id}/edl`, **When** updating framing edits, **Then** the schema strictly accepts shot-level framing fields (`FramingMode`, track IDs, normalized crop coordinates, keyframes, split/merge timestamps, `SmoothingPreset`) and never accepts or overwrites `video_url`, GCS paths, or media dimensions.
- **Given** the browser streams source video, thumbnails, or final MP4 downloads, **When** media transfers occur, **Then** bytes flow directly between the browser and Private GCS via IAM `signBlob` V4 signed URLs (zero FastAPI video proxy, explicit CORS origin allowlist, no bearer tokens logged or passed on FFmpeg CLI args).

**Edge Cases Covered:** Cross-tenant ID enumeration, SSRF via metadata service (`169.254.169.254`), local file inclusion via FFmpeg, storage billing DoS via unauthenticated upload URLs, credential leaks in INFO logs.

---

### US-13: End-to-End Observability, Stage Checkpointing & Resilient Recovery
**Priority:** P1 (MVP Core)
**Story:** As a Platform Operator, I want correlated structured logs, distributed traces, real health probes, and stage-level checkpoints across Cloud Workflows and Cloud Run Jobs, so that I can diagnose failures quickly and recover jobs without re-running completed stages.

**Problem / Why:**
V2 shows a fake hardcoded `"GCP Render Engine Online"` badge, swallows exceptions inside in-process `BackgroundTasks`, and loses all progress if a process crashes mid-pipeline.

**Acceptance Criteria:**
- **Given** any job executes across Cloud Run Service, Cloud Workflows (`analysis-workflow`, `render-workflow`), and Cloud Run Jobs, **When** logs and spans emit to Cloud Logging and Cloud Trace, **Then** every log entry carries structured `job_id`, `tenant_id`, `workflow_execution_id`, `stage`, and `task_index` fields with zero leaked tokens or PII.
- **Given** `analysis-workflow` completes Stage 0 (`media_manifest.json`) and persists outputs to GCS + Cloud SQL, **When** Stage 2 (`gemini-4-hydrogen`) fails transiently after retries, **Then** triggering a retry resumes from Stage 2 using the persisted Stage 0 manifest instead of re-running Stage 0 probing and shot detection.
- **Given** the UI displays system status or an operator probes readiness, **When** `GET /healthz` and `GET /readyz` run, **Then** readiness verifies Cloud SQL connectivity and GCS bucket access, and the frontend reflects actual API reachability rather than a hardcoded green badge.
- **Given** a duplicate `POST /api/v1/jobs/{job_id}/render` (matching `Idempotency-Key`) or Cloud Workflows retry delivers the same transition twice, **When** the Control Plane or worker processes it, **Then** idempotent DB state guards (`AWAITING_AUDIT → QUEUED_RENDER → RENDERING`) prevent duplicate concurrent renders.

**Edge Cases Covered:** Cloud Run Job preemption, duplicate webhook/button clicks, Vertex AI transient 429/503 spikes, partial Cloud SQL outages.

---

### US-14: Storage Lifecycle Hygiene, Quota Guardrails & Cost Governance
**Priority:** P1 (MVP Core)
**Story:** As a Platform Operator, I want automated GCS lifecycle policies, upload/concurrency quotas, and per-job cost telemetry using the 1P Dec 2026 stack, so that operating costs stay predictable and substantially lower than the legacy `$9.30/hr` baseline.

**Problem / Why:**
V2 leaves rendered MP4s in the working directory, ignores GCS temp cleanup on crashes, imposes zero upload/job quotas, and relies on Cloud Video Intelligence API (deprecated Sep 14, 2026; shutdown Sep 14, 2027).

**Acceptance Criteria:**
- **Given** Private GCS buckets store `raw/`, `artifacts/`, and `outputs/`, **When** lifecycle rules are deployed, **Then** ephemeral intermediate artifacts expire automatically (e.g., 7 days), `raw/` and `outputs/` follow configurable retention TTLs (e.g., 30 days) with an explicit opt-in archive flag, and worker local `/tmp/smartcrop/{job_id}` scratch cleans up unconditionally in `finally` blocks.
- **Given** a tenant submits uploads or jobs, **When** limits are checked, **Then** the Control Plane enforces configurable max upload size, max video duration, per-tenant active job concurrency, and signed-URL mint rate limits, returning structured `429` or `413` responses surfaced clearly in the UI.
- **Given** a job finishes `analysis-workflow` and `render-workflow`, **When** metrics are recorded in Cloud SQL and Cloud Monitoring, **Then** the platform logs exact Vertex AI `gemini-4-hydrogen` input, implicit-cached, and output tokens, Cloud Run Job vCPU/GiB-seconds, and estimated USD cost per hour of source video, supporting `BillingTier.INTERACTIVE` Standard (`$1.50/$7.50` per 1M tokens) for interactive jobs. Processing Priority (`BillingTier.ARCHIVE` Batch/Flex) is **Not implemented (hidden in UI; API/DB fields retained for future implementation)**.
- **Given** the platform runs strictly on 1P GCP Dec 2026 services, **When** dependencies and code are audited, **Then** zero calls exist to deprecated Cloud Video Intelligence API or deprecated `gemini-2.5-flash`.

**Edge Cases Covered:** Orphaned uploads never finalized (`PENDING_UPLOAD` TTL cleanup), worker crash before `/tmp/smartcrop/{job_id}` cleanup, runaway concurrent submissions, budget alerting.

---

## 5. Footage Coverage Matrix

| Footage Archetype | Primary `ContentPreset` | Default `FramingMode`(s) | Key User Stories |
|---|---|---|---|
| Talking-head interview | `SPEAKER_INTERVIEW` | `TRACK_SUBJECT` (face/eye headroom, nose-room) | `US-02`, `US-04`, `US-05`, `US-06` |
| 2-speaker / multi-speaker panel | `SPEAKER_INTERVIEW` / `AUTO_DIRECTOR` | `SPEAKER_CUT`, `SPLIT_SCREEN_2UP` (via native audio-visual speaker listening) | `US-04`, `US-05`, `US-06` |
| Sports & fast action | `SPORTS_ACTION` | `TRACK_SUBJECT` (`RESPONSIVE`, open-vocab ball/athlete) | `US-02`, `US-05`, `US-06` |
| Screen recordings, slides & demos | `SCREEN_DEMO` | `FIT_WIDTH_BLUR_PAD`, `MANUAL_CROP` | `US-02`, `US-05`, `US-06`, `US-10` |
| Lower-thirds, chyrons & end-cards | `AUTO_DIRECTOR` | `FIT_WIDTH_BLUR_PAD` + Safe-Zone guide verification | `US-04`, `US-05`, `US-06` |
| Wide B-roll & scenery | `AUTO_DIRECTOR` | `STATIC_CENTER` or `FIT_WIDTH_BLUR_PAD` | `US-02`, `US-05`, `US-06` |
| 1h+ broadcast archives | Any | Shot-aligned Map-Reduce (`--tasks=N`) + Triage filter | `US-05`, `US-09`, `US-11`, `US-14` |
| HDR / VFR / audio-less / rotated / letterboxed | Any | Stage 0 normalization + `cropdetect` clamping | `US-01`, `US-10` |

---

## 6. Testable MVP Success Criteria

| Category | Metric | Target (Pass Bar) | Verification Method |
|---|---|---|---|
| **Framing Quality (Automated)** | Shots requiring zero human correction across a 20-clip benchmark covering all 7 footage archetypes | `≥ 80%` of shots accepted without override; `0%` clipped chyrons/slides in `SCREEN_DEMO` | Blind editorial scoring on standardized benchmark corpus |
| **Human-in-the-Loop Efficiency** | Time to audit and approve a 10-minute mixed-footage video using the **Needs Review** triage filter | `≤ 3 minutes` (vs. full real-time watch) | Timed usability test with keyboard shortcuts + triage filter |
| **Preview Fidelity** | Sync offset between 16:9 crop overlay and 9:16 live preview; match between preview crop and final rendered MP4 | `≤ 1 frame` (`33 ms`) sync delta; `≤ 2 px` spatial error vs. rendered MP4 | Automated frame-diff test on rendered outputs vs. studio overlay |
| **Air Gap Re-Render** | Re-render latency and AI API call count after editing 1 shot on a `COMPLETED` 10-min clip | `0` calls to `analysis-workflow` / `gemini-4-hydrogen`; render completes in `< 0.5×` real-time | Integration test inspecting workflow execution + billing logs |
| **Long-Form Reliability** | Success rate on 60-minute `1080p` test archive via Map-Reduce | `100%` completion with `≤ 40 ms` A/V drift and valid `+faststart` moov atom | E2E stress test + `ffprobe` / `moov` atom check |
| **Signal Compatibility** | Pass rate on edge-case suite (HDR PQ/HLG, VFR, silent, 90°-rotated, anamorphic SAR, letterboxed, corrupted) | `100%` graceful normalization on valid edge cases; `100%` clean pre-flight rejection on corrupted files | Automated media test harness (`ffprobe` + frame inspection) |
| **Unit Economics (TCO)** | Total variable 1P GCP processing cost per hour of `1080p` 16:9 video (analysis + 1 render) on **typical mixed broadcast (240 shots/hr)** | `≤ $2.26/hr` Standard (`$1.95/hr` with observed `41%` implicit cache hit) and `≤ $1.36/hr` Batch/Flex (`$1.21/hr` cached) — `76%–87%` below the Oct 2024 `$9.30/hr` baseline (dense 600-shot/hr and heavy 3 fps sports stay well below `$9.30/hr` per `02_global_tdd.md` §7.2; Air Gap re-render `$0.33/hr`) | Live token + Cloud Run + GCS cost instrumentation (`US-14`) |
| **Security** | Unauthenticated access, cross-tenant read, or SSRF via `POST /jobs` or `PUT /edl` | `0` bypasses; `100%` of media bytes served directly from GCS signed URLs | Automated API security regression suite |
| **Accessibility** | WCAG 2.1 AA compliance & keyboard-only workflow completion | `0` critical axe-core violations; full upload → audit → override → export achievable via keyboard | Automated axe-core CI + manual keyboard audit |

---

## 7. Open Questions & Product Decisions Needed

1. **`4:5` and `1:1` Export in MVP UI vs. Post-MVP**: Schema supports `TargetAspect` (`9:16`, `4:5`, `1:1`), and MVP requires `9:16`. Should `4:5` and `1:1` be hidden in the UI until validated, or exposed behind an opt-in badge? *Recommendation: Persist `TargetAspect` in schema from Day 1; lock UI selector to `9:16` with disabled "Coming soon" pills for `4:5`/`1:1` until post-MVP QA.*
2. **Batch/Flex Pricing Mode Exposure**: Processing Priority (`ARCHIVE` billing tier) is **Not implemented (hidden in UI; API/DB fields retained for future implementation)** until a batch execution path in Stage 2 is built and verified. Keep `BillingTier` in the API/DB schema defaulting to `INTERACTIVE`.
3. **Retention TTL Defaults**: What default retention period should apply to `raw/` uploads and `outputs/` MP4s before GCS lifecycle deletion (e.g., 7 days for `artifacts/`, 30 days for `raw/` and `outputs/`)? *Recommendation: 7 days `artifacts/`, 30 days `raw/` & `outputs/`, configurable per deployment via Terraform/env.*
4. **Captions / Burned-in Subtitles**: Because V3 uses Option B native `gemini-4-hydrogen` audio-visual understanding (retiring separate Cloud Speech-to-Text V2 `chirp_3` calls from the default MVP pipeline), should optional SRT/VTT transcript generation and styled burned-in captions be deferred to V3.1 as an opt-in add-on? *Recommendation: Defer optional SRT export and styled burned-in captions to V3.1 to keep MVP latency and TCO minimal.*
5. **Multi-User Concurrent Editing**: Can two editors within the same tenant open the same job in `AWAITING_AUDIT` simultaneously? *Recommendation: Use optimistic concurrency (`edl_version` ETag / `If-Match`) on `PUT /edl` in MVP and warn on version conflict rather than building real-time collaborative cursors.*
