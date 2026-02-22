# Smart-Cropping Backend

This is the backend (Control Plane) for the Smart-Cropping Engine V2, built with FastAPI. It orchestrates video processing tasks: segmenting scenes, tracking objects, leveraging Gemini to follow the correct target, and rendering a dynamically cropped 9:16 vertical video using FFmpeg.

## Tech Stack

- **Framework:** FastAPI
- **Languages:** Python 3.13+
- **Key Dependencies:** Google Cloud Storage, Google Cloud Video Intelligence API, Google GenAI SDK (Gemini 3.0), SQLAlchemy, FFmpeg.

## Prerequisites

1. **Python:** Ensure you have Python 3.13+ installed. We recommend using `uv` for lightning-fast package management.
2. **FFmpeg:** `ffmpeg` and `ffprobe` must be installed on your system.
3. **Google Cloud Credentials:** Access to GCP with the following services enabled:
   - Video Intelligence API
   - Cloud Storage
   - Vertex AI (for Gemini 3.0)

## Environment Variables

Create a `.env` file in this directory with at least the following configuration (and any GCP-specific vars required by default ADC):

```env
LOG_LEVEL=INFO
GCS_OUTPUT_BUCKET=fsa-smart-crop-outputs
```

## Running Locally

1. Install dependencies using `uv` or your standard package manager:

   ```bash
   uv venv
   source .venv/bin/activate
   uv sync
   ```

2. Start the development server using uvicorn:

   ```bash
   uv run uvicorn app.main:app --reload
   ```

3. View the API documentation at `http://127.0.0.1:8000/docs`.

## Key Modules

- `app.services.module_a_eyes`: Connects to Video Intelligence for tracking.
- `app.services.module_b_brain`: Uses Gemini to select the right track to follow per shot.
- `app.services.module_c_touch`: Calculates smooth cinematic trajectories for cropping.
- `app.services.module_d_hands`: Combines tracks and orchestrates FFmpeg execution.
