FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Chicago

WORKDIR /app

# Install tzdata & curl (for Docker HEALTHCHECK)
RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies first so Docker caches this layer across app code edits
COPY pyproject.toml ./
RUN python -c "import tomllib, subprocess, sys; deps = tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']; subprocess.check_call([sys.executable, '-m', 'pip', 'install', '--no-cache-dir', '--default-timeout=120', *deps])"

# Copy application source
COPY app ./app

# Ensure runtime mount points exist
RUN mkdir -p /app/data /app/config

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=15s --start-period=90s --retries=5 \
    CMD curl -fsS --max-time 12 http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
