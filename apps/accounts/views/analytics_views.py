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

from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.accounts.analytics import (
    get_executive_analytics,
    get_registered_sections,
    resolve_time_window,
    run_provider,
)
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

        response = self.success_response(
            data=payload,
            message=f"Analytics for {window.label} retrieved.",
        )
        response["Cache-Control"] = "no-store"
        return response
