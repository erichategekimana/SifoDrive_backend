"""
Cookie-free, privacy-preserving analytics event model for public pages.
Stores anonymous random session IDs (from browser sessionStorage) — no cookies,
no IP addresses, and no personally identifiable information (Law No. 058/2021).
"""

from django.db import models

from apps.core.models import BaseModel


class PublicPageEvent(BaseModel):
    class EventType(models.TextChoices):
        PAGE_VIEW = "PAGE_VIEW", "Page View"
        TAB_CLICK = "TAB_CLICK", "Tab Click"
        CTA_CLICK = "CTA_CLICK", "CTA Click"

    event_type = models.CharField(
        max_length=20,
        choices=EventType.choices,
        default=EventType.PAGE_VIEW,
        db_index=True,
    )
    page_path = models.CharField(max_length=255, db_index=True)
    target_label = models.CharField(max_length=120, blank=True, default="")
    session_key = models.CharField(max_length=64, db_index=True)
    device_type = models.CharField(max_length=16, blank=True, default="desktop")
    language = models.CharField(max_length=8, blank=True, default="en")
    referrer = models.CharField(max_length=255, blank=True, default="")

    class Meta(BaseModel.Meta):
        app_label = "accounts"
        db_table = "accounts_public_page_event"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["event_type", "-created_at"], name="ppe_type_created_idx"),
            models.Index(fields=["page_path", "-created_at"], name="ppe_path_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} {self.page_path} ({self.target_label or '-'})"
