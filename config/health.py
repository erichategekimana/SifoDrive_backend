"""
config/health.py
================
Lightweight readiness/liveness endpoint verifying PostgreSQL and Cache connectivity.
Mounted at GET /api/v1/health/.
"""

import time

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse


def health_check_view(request):
    started = time.perf_counter()
    db_ok = False
    cache_ok = False

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        db_ok = True
    except Exception:
        db_ok = False

    try:
        cache.set("healthcheck:ping", "1", timeout=10)
        cache_ok = cache.get("healthcheck:ping") == "1"
    except Exception:
        cache_ok = False

    healthy = db_ok and cache_ok
    payload = {
        "status": "ok" if healthy else "degraded",
        "database": "ok" if db_ok else "error",
        "cache": "ok" if cache_ok else "error",
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    return JsonResponse(payload, status=200 if healthy else 503)
