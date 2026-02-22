# Smart-Cropping Engine V2

Smart-Cropping Engine V2 is an intelligent, automated video cropping pipeline designed to dynamically reframe horizontal video content (e.g., 16:9) into vertical formats (e.g., 9:16) while keeping the primary subject in frame.

This project is divided into two main components:
- **Backend (Control Plane):** A FastAPI-based orchestration system that utilizes Google Cloud Video Intelligence API, Gemini 3.0, and FFmpeg to analyze, track, and render the newly framed videos.
- **Frontend (User Interface):** A modern React application built with Vite, Tailwind CSS, and Radix UI that provides a dashboard for job submission, real-time status monitoring, human-in-the-loop auditing, and result comparison.

## Architecture & Modules

The cropping pipeline is executed in several distinct modules orchestrated by the backend:

1. **Module A (The Eyes) - Video Intelligence:** Analyzes the source video, performing temporal segmentation to detect camera shots and extracting bounding boxes for moving subjects across frames.
2. **Module B (The Brain) - Gemini AI:** Evaluates Set-of-Marks (SoM) keyframes for each detected shot and intelligently maps the most contextually relevant subject track to follow.
3. **Module C (The Touch) - Cinematic Math:** Applies smoothing algorithms (e.g., One Euro Filter) and cinematic constraints to generate fluid, natural camera movements for the crop window, avoiding jerky transitions.
4. **Module D (The Hands) - FFmpeg:** Renders the final cropped video using the generated cinematic trajectory, applying local processing before uploading the result to Google Cloud Storage.

## Repository Structure

```text
smart-cropping/
├── backend/       # FastAPI application, background workers, and AI integrations
├── frontend/      # React + Vite application for human-in-the-loop auditing
└── README.md      # This file
```

## Getting Started

To get started with development or deployment, please refer to the specific documentation for each component:

- [Backend Documentation](./backend/README.md)
- [Frontend Documentation](./frontend/README.md)

## Prerequisites

- **Google Cloud Platform:** The backend relies heavily on Google Cloud services (Cloud Storage, Video Intelligence API, Vertex AI/Gemini). You will need a Google Cloud Project with the appropriate APIs enabled and Service Account credentials.
- **FFmpeg:** Required for video probing (ffprobe) and rendering (ffmpeg). Must be installed and available in the system path.
- **Python 3.13+:** Required for the backend.
- **Node.js 20+ / npm:** Required for the frontend.

## License

This project is proprietary.
