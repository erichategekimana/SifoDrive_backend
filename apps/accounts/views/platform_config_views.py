"""
apps/accounts/views/platform_config_views.py
============================================
REST API for section-scoped platform configuration & admin media uploads.
Replaces dev-only `/platform-settings-sync` so edits persist in production.
"""

import base64
import logging
import os
import re
import uuid
from io import BytesIO

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction as db_tx
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView

from apps.accounts.models.platform_config import (
    ALL_SECTIONS_CACHE_KEY,
    PUBLIC_CONFIG_CACHE_PREFIX,
    PlatformConfigSection,
    invalidate_platform_config_cache,
)
from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import IsAdminLevel
from apps.core.image_compression import compress_uploaded_image

logger = logging.getLogger(__name__)

# Keys that must NEVER be exposed via the unauthenticated public endpoint
PRIVATE_SECTIONS = frozenset({"smsApiKeys", "secrets", "internal", "paymentsSecrets"})
ALLOWED_SECTION_RE = re.compile(r"^[a-zA-Z0-9_]{2,80}$")
ALLOWED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif"})
ALLOWED_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov"})


def _get_all_public_sections() -> dict:
    cached = cache.get(ALL_SECTIONS_CACHE_KEY)
    if isinstance(cached, dict):
        return cached
    rows = PlatformConfigSection.objects.exclude(section_key__in=PRIVATE_SECTIONS).values("section_key", "data")
    payload = {r["section_key"]: r["data"] for r in rows}
    try:
        cache.set(ALL_SECTIONS_CACHE_KEY, payload, timeout=300)
    except Exception:
        pass
    return payload


class PublicPlatformConfigView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/auth/config/public/
    Optional query param: ?sections=publicNavTabs,publicAboutUs,publicStats
    Returns public configuration sections with Redis + HTTP Cache-Control headers.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, *args, **kwargs):
        sections_param = (request.query_params.get("sections") or "").strip()
        all_data = _get_all_public_sections()

        if sections_param:
            requested = [s.strip() for s in sections_param.split(",") if s.strip() and s.strip() not in PRIVATE_SECTIONS]
            data = {k: all_data[k] for k in requested if k in all_data}
        else:
            data = all_data

        resp = self.success_response(
            data=data,
            message="Platform configuration retrieved.",
        )
        resp["Cache-Control"] = "public, max-age=300, stale-while-revalidate=600"
        return resp


class AdminPlatformConfigListView(SuccessResponseMixin, APIView):
    """GET /api/v1/auth/config/admin/ — Full config + metadata for admins."""

    permission_classes = [IsAuthenticated, IsAdminLevel]

    def get(self, request, *args, **kwargs):
        rows = PlatformConfigSection.objects.all().order_by("section_key")
        sections = {}
        meta = {}
        for row in rows:
            sections[row.section_key] = row.data
            meta[row.section_key] = {
                "version": row.version,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
        return self.success_response(
            data={"sections": sections, "meta": meta},
            message="Admin platform configuration retrieved.",
        )


class AdminPlatformConfigSectionView(SuccessResponseMixin, APIView):
    """PATCH/PUT /api/v1/auth/config/admin/<section_key>/ — Save one config section atomically."""

    permission_classes = [IsAuthenticated, IsAdminLevel]

    def patch(self, request, section_key: str, *args, **kwargs):
        return self._save_section(request, section_key)

    def put(self, request, section_key: str, *args, **kwargs):
        return self._save_section(request, section_key)

    def _save_section(self, request, section_key: str):
        key = (section_key or "").strip()
        if not ALLOWED_SECTION_RE.match(key):
            return self.error_response(
                message="Invalid section key format.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        body = request.data
        section_data = body.get("data") if isinstance(body, dict) and "data" in body and len(body) <= 2 else body

        with db_tx.atomic():
            obj, created = PlatformConfigSection.objects.select_for_update().get_or_create(
                section_key=key,
                defaults={"data": section_data, "version": 1, "updated_by": request.user},
            )
            if not created:
                obj.data = section_data
                obj.version += 1
                obj.updated_by = request.user
                obj.save(update_fields=["data", "version", "updated_by", "updated_at"])

        invalidate_platform_config_cache(key)

        try:
            from apps.audit.services.audit_service import AuditService
            AuditService.log(
                action="SYSTEM_CONFIG",
                performed_by=request.user,
                object_type="PlatformConfigSection",
                object_id=key,
                context={"section_key": key, "version": obj.version},
                request=request,
            )
        except Exception:
            pass

        return self.success_response(
            data={"section_key": key, "data": obj.data, "version": obj.version},
            message=f"Section '{key}' saved.",
        )


class AdminPlatformMediaUploadView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/config/media/upload/
    Accepts multipart `file` OR JSON `{filename, dataUrl}`.
    Automatically compresses raster images (WebP) before saving to default storage.
    """

    permission_classes = [IsAuthenticated, IsAdminLevel]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, *args, **kwargs):
        uploaded = request.FILES.get("file")
        if uploaded is not None:
            raw_name = os.path.basename(uploaded.name or "upload.jpg")
            ext = os.path.splitext(raw_name)[1].lower()
            if ext in ALLOWED_IMAGE_EXTS:
                is_logo = "logo" in raw_name.lower()
                content = compress_uploaded_image(
                    uploaded,
                    max_width=480 if is_logo else 1440,
                    max_height=480 if is_logo else 1440,
                    quality=84 if is_logo else 80,
                    prefer_webp=True,
                    preserve_alpha=is_logo,
                    filename=raw_name,
                )
            elif ext in ALLOWED_VIDEO_EXTS:
                if uploaded.size > 35 * 1024 * 1024:
                    return self.error_response(message="Video file exceeds 35 MB limit.", status_code=status.HTTP_400_BAD_REQUEST)
                content = ContentFile(uploaded.read(), name=raw_name)
            else:
                return self.error_response(message=f"Unsupported file type '{ext}'.", status_code=status.HTTP_400_BAD_REQUEST)
        else:
            data_url = str(request.data.get("dataUrl") or "")
            raw_name = os.path.basename(str(request.data.get("filename") or "upload.webp"))
            if not data_url.startswith("data:") or "," not in data_url:
                return self.error_response(message="Provide either a multipart 'file' or valid 'dataUrl'.", status_code=status.HTTP_400_BAD_REQUEST)
            header, b64 = data_url.split(",", 1)
            if len(b64) > 20 * 1024 * 1024:
                return self.error_response(message="Payload too large.", status_code=status.HTTP_400_BAD_REQUEST)
            raw_bytes = base64.b64decode(b64)
            if header.startswith("data:image/"):
                is_logo = "logo" in raw_name.lower()
                content = compress_uploaded_image(
                    BytesIO(raw_bytes),
                    max_width=480 if is_logo else 1440,
                    max_height=480 if is_logo else 1440,
                    quality=84 if is_logo else 80,
                    prefer_webp=True,
                    preserve_alpha=is_logo,
                    filename=raw_name,
                )
            elif header.startswith("data:video/"):
                content = ContentFile(raw_bytes, name=raw_name)
            else:
                return self.error_response(message="Unsupported data URL MIME type.", status_code=status.HTTP_400_BAD_REQUEST)

        safe_stem = re.sub(r"[^a-zA-Z0-9_-]", "_", os.path.splitext(content.name)[0])[:48]
        safe_ext = os.path.splitext(content.name)[1].lower() or ".webp"
        storage_path = f"platform_media/{uuid.uuid4().hex[:10]}_{safe_stem}{safe_ext}"
        saved_path = default_storage.save(storage_path, content)
        url = default_storage.url(saved_path)

        return self.success_response(
            data={"url": url, "filename": os.path.basename(saved_path), "size": content.size},
            message="Media uploaded and optimized.",
            status_code=status.HTTP_201_CREATED,
        )
