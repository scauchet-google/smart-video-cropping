# Smart-Cropping Frontend

The frontend for the Smart-Cropping Engine V2 offers a dedicated web dashboard to create video cropping jobs, monitor real-time WebSocket progress, audit Gemini's shot mapping, and view final rendered outputs.

## Tech Stack

- **Framework:** React 19 + TypeScript + Vite
- **Styling:** Tailwind CSS 4 + Framer Motion
- **Components:** Radix UI primitives
- **State Management:** Zustand
- **Routing:** React Router DOM

## Prerequisites

- **Node.js:** Ensure Node.js 20+ is installed.

## Running Locally

1. Install dependencies using npm:

   ```bash
   npm install
   ```

2. Start the Vite development server:

   ```bash
   npm run dev
   ```

3. Access the dashboard at `http://localhost:5173` (or the port Vite outputs in your terminal).

## Key Features

- **New Job (`/new`):** Submit a new video cropping task by uploading a GS URI.
- **Job Status (`/job/:jobId`):** Real-time monitoring of job phases powered by WebSockets.
- **Audit Dashboard (`/job/:jobId/audit`):** Human-in-the-loop interface to review and modify automatically selected tracking boundaries before finalizing.
- **Result Comparison (`/job/:jobId/result`):** Compare the original video alongside the newly generated 9:16 vertical crop.

## Linting and Formatting

The project includes an aggressive ESLint configuration for code quality:

```bash
npm run lint
```
