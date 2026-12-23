# syntax=docker/dockerfile:1.7
# Smart-Cropping Engine V3 — Multi-stage non-root image
# Supports both:
#   - Control Plane (Cloud Run Service): default CMD runs `uvicorn app.main:app`
#   - Media/AI Worker (Cloud Run Jobs): override command/args to `python -m worker.cli <subcommand> ...`

FROM python:3.13-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /uvx /usr/local/bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Install locked production dependencies first for optimal build-layer caching.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy application, worker, and workflow definitions.
COPY app ./app
COPY worker ./worker
COPY workflows ./workflows


FROM python:3.13-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    PORT=8080

# Install FFmpeg (decoding, probing, encoding, concat) and minimal OpenCV headless runtime libs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        ffmpeg \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Create unprivileged runtime user (UID/GID 10001) and dedicated worker scratch root.
RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app /tmp/smartcrop \
    && chown -R 10001:10001 /app /tmp/smartcrop

WORKDIR /app

COPY --from=builder --chown=10001:10001 /app/.venv /app/.venv
COPY --from=builder --chown=10001:10001 /app/app /app/app
COPY --from=builder --chown=10001:10001 /app/worker /app/worker
COPY --from=builder --chown=10001:10001 /app/workflows /app/workflows

USER 10001:10001

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/healthz', timeout=3)"]

# Control Plane default entrypoint; Cloud Run Jobs override with `python -m worker.cli ...`.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
