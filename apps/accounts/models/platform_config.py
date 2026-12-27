"""
apps/accounts/models/platform_config.py
=======================================
Section-scoped persistent platform configuration replacing Vite's dev-only
`/platform-settings-sync` file writes.
"""

from django.conf import settings
from django.core.cache import cache
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import BaseModel

PUBLIC_CONFIG_CACHE_PREFIX = "platform_config:public:v1"
ALL_SECTIONS_CACHE_KEY = f"{PUBLIC_CONFIG_CACHE_PREFIX}:all"


def invalidate_platform_config_cache(section_key: str = "") -> None:
    try:
        cache.delete(ALL_SECTIONS_CACHE_KEY)
        if section_key:
            cache.delete(f"{PUBLIC_CONFIG_CACHE_PREFIX}:{section_key}")
    except Exception:
        pass


class PlatformConfigSection(BaseModel):
    """One named section of public/platform configuration stored in PostgreSQL."""

    section_key = models.CharField(_("Section Key"), max_length=80, unique=True, db_index=True)
    data = models.JSONField(_("Section Data"), default=dict, blank=True)
    version = models.PositiveIntegerField(_("Version"), default=1)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_platform_config_sections",
    )

    class Meta(BaseModel.Meta):
        app_label = "accounts"
        verbose_name = _("Platform Config Section")
        verbose_name_plural = _("Platform Config Sections")
        ordering = ["section_key"]

    def __str__(self) -> str:
        return f"{self.section_key} (v{self.version})"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        invalidate_platform_config_cache(self.section_key)

    def delete(self, *args, **kwargs):
        key = self.section_key
        super().delete(*args, **kwargs)
        invalidate_platform_config_cache(key)
