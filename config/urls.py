"""
Sifo Drive — Master URL Configuration
=======================================
All API routes are versioned under /api/v1/.
Schema documentation is served at /api/schema/
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)
from rest_framework import permissions

# ---------------------------------------------------------------------------
# Admin Site Customization
# ---------------------------------------------------------------------------
admin.site.site_header = "Sifo Drive Administration"
admin.site.site_title = "Sifo Drive Admin Portal"
admin.site.index_title = "Welcome to Sifo Drive Admin"


from config.health import health_check_view

# ---------------------------------------------------------------------------
# API v1 URL Patterns
# ---------------------------------------------------------------------------
api_v1_patterns = [
    # Readiness / Health Check (DB + Cache)
    path("health/", health_check_view, name="health-check"),

    # Auth & Accounts
    path("auth/", include("apps.accounts.urls", namespace="accounts")),

    # Learning Management System
    path("lms/", include("apps.lms.urls", namespace="lms")),

    # Examination Engine
    path("exams/", include("apps.examinations.urls", namespace="examinations")),
    path("examinations/", include("apps.examinations.urls", namespace="examinations_alias")),

    # Live Classes (Google Meet scheduling)
    path("live-classes/", include("apps.live_classes.urls", namespace="live_classes")),

    # Driving Test Booking Concierge (Irembo Registration)
    path("booking/", include("apps.booking.urls", namespace="booking")),
    path("irembo/", include("apps.booking.urls", namespace="irembo_legacy")),

    # Mobile Money Payments
    path("payments/", include("apps.payments.urls", namespace="payments")),

    # SMS Notifications
    path("notifications/", include("apps.notifications.urls", namespace="notifications")),

    # Audit Logs (read-only — SYSTEM_ADMIN and BOARD_REVIEWER only)
    path("audit/", include("apps.audit.urls", namespace="audit")),

    # Official Rwanda Traffic Law & Highway Code Corpus
    path("traffic-law/", include("apps.traffic_law.urls", namespace="traffic_law")),
]


# ---------------------------------------------------------------------------
# Root URL Patterns
# ---------------------------------------------------------------------------
urlpatterns = [
    # Django Admin
    path("admin/", admin.site.urls),

    # API v1 — All application endpoints
    path("api/v1/", include((api_v1_patterns, "api_v1"))),

    # API Schema & Docs — Public in DEBUG dev, restricted to admins in production
    path(
        "api/schema/",
        SpectacularAPIView.as_view(
            permission_classes=[permissions.AllowAny if settings.DEBUG else permissions.IsAdminUser]
        ),
        name="schema",
    ),
    path(
        "api/docs/swagger/",
        SpectacularSwaggerView.as_view(
            url_name="schema",
            permission_classes=[permissions.AllowAny if settings.DEBUG else permissions.IsAdminUser],
        ),
        name="swagger-ui",
    ),
    path(
        "api/docs/redoc/",
        SpectacularRedocView.as_view(
            url_name="schema",
            permission_classes=[permissions.AllowAny if settings.DEBUG else permissions.IsAdminUser],
        ),
        name="redoc",
    ),
]


import re
from django.urls import re_path
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.static import serve

# ---------------------------------------------------------------------------
# Development Extras (Debug Toolbar + Static Media serving)
# ---------------------------------------------------------------------------
if settings.DEBUG:
    media_prefix = settings.MEDIA_URL.lstrip("/")
    static_prefix = settings.STATIC_URL.lstrip("/")
    urlpatterns += [
        re_path(
            r"^%s(?P<path>.*)$" % re.escape(media_prefix),
            xframe_options_exempt(serve),
            {"document_root": settings.MEDIA_ROOT},
        ),
        re_path(
            r"^%s(?P<path>.*)$" % re.escape(static_prefix),
            xframe_options_exempt(serve),
            {"document_root": settings.STATIC_ROOT},
        ),
    ]

    try:
        import debug_toolbar
        urlpatterns = [
            path("__debug__/", include(debug_toolbar.urls)),
        ] + urlpatterns
    except ImportError:
        pass

