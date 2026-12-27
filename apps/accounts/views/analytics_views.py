"""
apps/accounts/views/analytics_views.py
======================================
Modular, zero-mock platform analytics endpoint powered by the provider registry
in `apps/accounts/analytics/`.

GET /api/v1/auth/admin/analytics/
  Query params:
    - timeframe: 7d | 30d | 90d | 1y | all | q1 | q2 | q3 | q4 | custom
    - year:      YYYY (used with q1..q4)
    - start:     YYYY-MM-DD (used with timeframe=custom)
    - end:       YYYY-MM-DD (used with timeframe=custom)
    - sections:  comma-separated subset (e.g. finance,students) for fast/debug queries
"""

import logging
import time

from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView

from apps.accounts.analytics import (
    get_executive_analytics,
    get_registered_sections,
    resolve_time_window,
    run_provider,
)
from apps.accounts.models import PublicPageEvent
from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import IsAdminLevel

logger = logging.getLogger("apps.accounts.views.analytics_views")

SYSTEM_ADMIN_ONLY_SECTIONS = {"finance", "operations"}


class AdminPlatformAnalyticsView(SuccessResponseMixin, APIView):
    """
    Aggregates real-time, domain-scoped analytics from registered providers.
    Zero mock data. Strictly read-only (no side effects on GET).
    """

    permission_classes = [IsAuthenticated, IsAdminLevel]

    def get(self, request, *args, **kwargs):
        t0 = time.perf_counter()

        timeframe = request.query_params.get("timeframe", "30d")
        year_param = request.query_params.get("year")
        start_param = request.query_params.get("start")
        end_param = request.query_params.get("end")
        sections_param = request.query_params.get("sections", "").strip()

        window = resolve_time_window(
            timeframe=timeframe,
            year_param=year_param,
            start_param=start_param,
            end_param=end_param,
        )

        is_sys_admin = bool(
            request.user.is_superuser
            or getattr(request.user, "role", None) == "SYSTEM_ADMIN"
        )

        all_sections = get_registered_sections()
        allowed_sections = [
            s for s in all_sections
            if is_sys_admin or s not in SYSTEM_ADMIN_ONLY_SECTIONS
        ]

        if sections_param:
            requested = [s.strip().lower() for s in sections_param.split(",") if s.strip()]
            selected_sections = [s for s in requested if s in allowed_sections]
        else:
            selected_sections = allowed_sections

        cache_key = (
            f"analytics:{int(is_sys_admin)}:{window.timeframe}:{window.year}:"
            f"{start_param or ''}:{end_param or ''}:{','.join(selected_sections)}"
        )
        force_fresh = str(request.query_params.get("fresh", "")).lower() in ("1", "true")
        if not force_fresh:
            cached = cache.get(cache_key)
            if cached is not None:
                response = self.success_response(
                    data=cached,
                    message=f"Analytics for {window.label} retrieved.",
                )
                response["Cache-Control"] = "no-store"
                return response

        payload: dict = {}
        errors: dict = {}

        for section in selected_sections:
            try:
                payload[section] = run_provider(section, window)
            except Exception as exc:
                logger.exception("Analytics provider '%s' failed", section)
                errors[section] = str(exc)[:200]
                payload[section] = None

        payload["executive"] = get_executive_analytics(window, payload)
        payload["meta"] = {
            **window.to_meta(),
            "sections_loaded": [s for s in selected_sections if s not in errors],
            "sections_allowed": allowed_sections,
            "section_errors": errors,
            "generated_at": timezone.now().isoformat(),
            "query_time_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

        if not errors:
            cache.set(cache_key, payload, timeout=60)

        response = self.success_response(
            data=payload,
            message=f"Analytics for {window.label} retrieved.",
        )
        response["Cache-Control"] = "no-store"
        return response


class PublicAnalyticsTrackView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/analytics/track/
    Cookie-free, anonymous public-page telemetry (no IP or PII stored).
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_scope = "analytics_track"

    ALLOWED_EVENT_TYPES = {"PAGE_VIEW", "TAB_CLICK", "CTA_CLICK"}
    ALLOWED_DEVICES = {"mobile", "tablet", "desktop"}
    ALLOWED_LANGS = {"en", "rw"}

    def post(self, request, *args, **kwargs):
        data = request.data or {}
        event_type = str(data.get("event_type", "PAGE_VIEW")).upper()
        if event_type not in self.ALLOWED_EVENT_TYPES:
            event_type = "PAGE_VIEW"

        page_path = str(data.get("page_path", "")).strip()[:255]
        if not page_path.startswith("/"):
            return self.error_response(
                code="INVALID_PATH",
                message="page_path must start with '/'.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        session_key = str(data.get("session_key", "")).strip()[:64]
        if not session_key:
            return self.error_response(
                code="MISSING_SESSION",
                message="session_key is required.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        device_type = str(data.get("device_type", "desktop")).lower()
        if device_type not in self.ALLOWED_DEVICES:
            device_type = "desktop"

        language = str(data.get("language", "en")).lower()[:8]
        if language not in self.ALLOWED_LANGS:
            language = "en"

        target_label = str(data.get("target_label", "")).strip()[:120]
        referrer = str(data.get("referrer", "")).strip()[:255]

        PublicPageEvent.objects.create(
            event_type=event_type,
            page_path=page_path,
            target_label=target_label,
            session_key=session_key,
            device_type=device_type,
            language=language,
            referrer=referrer,
        )
        return self.success_response(
            data={"recorded": True},
            message="Event recorded.",
            status_code=status.HTTP_202_ACCEPTED,
        )
