# =============================================================================
# Sifo Drive — Dockerfile
# Multi-stage build: development + production targets
# =============================================================================

# ---------------------------------------------------------------------------
# Base Stage: Shared Python base
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS base

# Prevent Python from writing .pyc files and buffering stdout
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    libffi-dev \
    libssl-dev \
    pango1.0-tools \
    # WeasyPrint PDF dependencies
    libcairo2 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf2.0-0 \
    shared-mime-info \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ---------------------------------------------------------------------------
# Development Stage
# ---------------------------------------------------------------------------
FROM base AS development

COPY requirements/ requirements/
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements/development.txt

COPY . .

EXPOSE 8000

CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

# ---------------------------------------------------------------------------
# Production Stage
# ---------------------------------------------------------------------------
FROM base AS production

# Create non-root user for security
RUN groupadd --gid 1001 sifo && \
    useradd --uid 1001 --gid sifo --shell /bin/bash --create-home sifo

COPY requirements/ requirements/
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements/production.txt

COPY --chown=sifo:sifo . .

USER sifo

# Collect static files as non-root user
RUN mkdir -p /app/staticfiles && python manage.py collectstatic --noinput --settings=config.settings.base || true

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; req = urllib.request.Request('http://127.0.0.1:8000/api/v1/traffic-law/categories/', headers={'X-Forwarded-Proto': 'https'}); urllib.request.urlopen(req, timeout=3)" || exit 1

CMD ["gunicorn", "config.wsgi:application", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "4", \
     "--worker-class", "gthread", \
     "--threads", "2", \
     "--worker-tmp-dir", "/dev/shm", \
     "--timeout", "60", \
     "--max-requests", "1000", \
     "--max-requests-jitter", "100", \
     "--log-level", "info", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]
