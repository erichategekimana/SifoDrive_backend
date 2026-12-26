import hashlib
import secrets
from typing import Optional, Tuple

from django.conf import settings
from django.db import models
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.core.models import BaseModel


class SMSApiClient(BaseModel):
    """
    External / sister-app API client authorized to dispatch SMS through
    Sifo Drive's centralized SMS gateway.

    Security:
    - Raw API keys (`sifo_sms_live_<token>`) are NEVER stored in plaintext.
    - Only `key_prefix` (for identification) and SHA-256 `key_hash` are persisted.
    - Every key has independent daily quota, per-minute rate limit, optional IP whitelist,
      optional per-app Sender ID override, and strict log isolation.
    """

    KEY_PREFIX_TAG = "sifo_sms_live_"

    name = models.CharField(
        _("App Name"),
        max_length=100,
        help_text=_("Human-readable name of the connected app, e.g. 'Sifo Logistics'"),
    )
    app_slug = models.SlugField(
        _("App Slug"),
        max_length=100,
        unique=True,
        db_index=True,
        help_text=_("URL-safe identifier auto-generated from app name"),
    )
    description = models.CharField(
        _("Description"),
        max_length=255,
        blank=True,
    )
    key_prefix = models.CharField(
        _("Key Prefix"),
        max_length=28,
        db_index=True,
        help_text=_("Non-secret prefix displayed in UI for key identification"),
    )
    key_hash = models.CharField(
        _("Key SHA-256 Hash"),
        max_length=64,
        unique=True,
        db_index=True,
    )
    sender_id_override = models.CharField(
        _("Sender ID Override"),
        max_length=30,
        blank=True,
        help_text=_("Optional Pindo-approved Sender ID specific to this app (defaults to system SMS_SENDER_ID)"),
    )
    daily_limit = models.PositiveIntegerField(
        _("Daily SMS Limit"),
        default=500,
        help_text=_("Maximum SMS dispatches allowed per 24-hour UTC day"),
    )
    rate_limit_per_minute = models.PositiveIntegerField(
        _("Rate Limit (per minute)"),
        default=30,
        help_text=_("Maximum SMS requests allowed per minute"),
    )
    allow_single_sms = models.BooleanField(
        _("Allow Single SMS"),
        default=True,
    )
    allow_template_sms = models.BooleanField(
        _("Allow Template SMS"),
        default=True,
    )
    allowed_ips = models.TextField(
        _("Allowed IPs"),
        blank=True,
        help_text=_("Optional comma-separated list of allowed client IP addresses"),
    )
    is_active = models.BooleanField(
        _("Is Active"),
        default=True,
        db_index=True,
    )
    last_used_at = models.DateTimeField(
        _("Last Used At"),
        null=True,
        blank=True,
    )
    total_sent_count = models.PositiveIntegerField(
        _("Total Dispatched"),
        default=0,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_sms_api_clients",
    )

    class Meta(BaseModel.Meta):
        app_label = "notifications"
        verbose_name = _("SMS API Client")
        verbose_name_plural = _("SMS API Clients")
        ordering = ["-created_at"]

    def __str__(self) -> str:
        status = "ACTIVE" if self.is_active else "PAUSED"
        return f"{self.name} ({self.key_prefix}…) [{status}]"

    @classmethod
    def hash_key(cls, raw_key: str) -> str:
        return hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()

    @classmethod
    def generate_key_pair(cls) -> Tuple[str, str, str]:
        """Return (raw_key, key_prefix, key_hash). Show raw_key ONCE to admin."""
        token = secrets.token_urlsafe(32)
        raw_key = f"{cls.KEY_PREFIX_TAG}{token}"
        key_prefix = raw_key[:22]
        key_hash = cls.hash_key(raw_key)
        return raw_key, key_prefix, key_hash

    @classmethod
    def generate_unique_slug(cls, name: str) -> str:
        base = slugify(name or "sifo-app")[:80] or "sifo-app"
        candidate = base
        counter = 2
        while cls.all_objects.filter(app_slug=candidate).exists():
            candidate = f"{base}-{counter}"
            counter += 1
        return candidate

    def is_ip_allowed(self, client_ip: Optional[str]) -> bool:
        raw = (self.allowed_ips or "").strip()
        if not raw:
            return True
        allowed = {ip.strip() for ip in raw.split(",") if ip.strip()}
        if not allowed:
            return True
        return bool(client_ip and client_ip.strip() in allowed)
