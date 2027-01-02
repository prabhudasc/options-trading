FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Chicago \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    UV_HTTP_TIMEOUT=180 \
    UV_CONCURRENT_DOWNLOADS=2 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Install tzdata & curl (for Docker HEALTHCHECK)
RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy uv binary for reproducible locked dependency installation
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Install locked Python dependencies first so Docker caches this layer across app code edits
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Create non-root runtime user and ensure mount points have safe ownership
RUN groupadd --system appuser && useradd --system --gid appuser --home /app appuser \
    && mkdir -p /app/data /app/config \
    && chown -R appuser:appuser /app

# Copy application source
COPY --chown=appuser:appuser app ./app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=15s --start-period=90s --retries=5 \
    CMD curl -fsS --max-time 12 http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
