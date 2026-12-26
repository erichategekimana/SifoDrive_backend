"""
apps/payments/models/tuition_config.py
======================================
Singleton database configuration for Student Tuition pricing, 72h seat hold duration,
enabled payment methods (MTN MoMo, Bank Transfer, Sponsored), and bank account details.
Managed exclusively by System Admins via Settings > Finance.
"""
from django.conf import settings
from django.core.cache import cache
from django.db import models
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel, UUIDModel


_TUITION_CONFIG_CACHE_KEY = "tuition_config:active:v1"
_TUITION_CONFIG_CACHE_TTL = 300  # 5 minutes


class TuitionConfig(UUIDModel, TimeStampedModel):
    """Singleton configuration row controlling student tuition payments (RWF)."""

    tuition_fee_rwf = models.PositiveIntegerField(
        _("Student Tuition Fee (RWF)"),
        default=15000,
    )
    seat_hold_hours = models.PositiveIntegerField(
        _("Seat Reservation Hold (Hours)"),
        default=72,
    )
    momo_enabled = models.BooleanField(
        _("MTN Mobile Money Enabled"),
        default=True,
    )
    bank_transfer_enabled = models.BooleanField(
        _("Bank Transfer Enabled"),
        default=True,
    )
    sponsored_enabled = models.BooleanField(
        _("School / Enterprise Sponsored Enabled"),
        default=True,
    )
    bank_name = models.CharField(
        _("Bank Name"),
        max_length=120,
        blank=True,
        default="",
    )
    bank_account_name = models.CharField(
        _("Bank Account Name"),
        max_length=120,
        blank=True,
        default="Sifo Group Ltd",
    )
    bank_account_number = models.CharField(
        _("Bank Account Number"),
        max_length=80,
        blank=True,
        default="",
    )
    bank_instructions = models.TextField(
        _("Bank Transfer Instructions"),
        blank=True,
        default="",
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tuition_config_updates",
    )

    class Meta:
        app_label = "payments"
        verbose_name = _("Tuition Configuration")
        verbose_name_plural = _("Tuition Configuration")

    def __str__(self) -> str:
        return f"Student Tuition: {self.tuition_fee_rwf:,} RWF ({self.seat_hold_hours}h hold)"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        try:
            cache.delete(_TUITION_CONFIG_CACHE_KEY)
        except Exception:
            pass

    @classmethod
    def _default_instance(cls) -> "TuitionConfig":
        return cls(
            tuition_fee_rwf=int(getattr(settings, "STUDENT_TUITION_FEE_RWF", 15000)),
            seat_hold_hours=72,
        )

    @classmethod
    def get_active(cls) -> "TuitionConfig":
        """
        Return the active singleton TuitionConfig (cached, read-only, zero GET writes).
        """
        try:
            cached = cache.get(_TUITION_CONFIG_CACHE_KEY)
            if isinstance(cached, dict):
                updated_raw = cached.get("updated_at")
                obj = cls(
                    tuition_fee_rwf=cached["tuition_fee_rwf"],
                    seat_hold_hours=cached["seat_hold_hours"],
                    momo_enabled=cached["momo_enabled"],
                    bank_transfer_enabled=cached["bank_transfer_enabled"],
                    sponsored_enabled=cached["sponsored_enabled"],
                    bank_name=cached["bank_name"],
                    bank_account_name=cached["bank_account_name"],
                    bank_account_number=cached["bank_account_number"],
                    bank_instructions=cached["bank_instructions"],
                )
                if updated_raw:
                    obj.updated_at = parse_datetime(updated_raw)
                return obj
        except Exception:
            pass

        try:
            obj = cls.objects.order_by("created_at").first()
            if obj is None:
                obj = cls._default_instance()
            try:
                cache.set(_TUITION_CONFIG_CACHE_KEY, obj.to_dict(), _TUITION_CONFIG_CACHE_TTL)
            except Exception:
                pass
            return obj
        except Exception:
            return cls._default_instance()

    @classmethod
    def get_or_create_active(cls) -> "TuitionConfig":
        """
        Fetch or create the persistent singleton row for write operations (PATCH).
        """
        obj = cls.objects.order_by("created_at").first()
        if obj:
            return obj
        return cls.objects.create(
            tuition_fee_rwf=int(getattr(settings, "STUDENT_TUITION_FEE_RWF", 15000)),
            seat_hold_hours=72,
        )

    def to_dict(self) -> dict:
        return {
            "tuition_fee_rwf": self.tuition_fee_rwf,
            "seat_hold_hours": self.seat_hold_hours,
            "momo_enabled": self.momo_enabled,
            "bank_transfer_enabled": self.bank_transfer_enabled,
            "sponsored_enabled": self.sponsored_enabled,
            "bank_name": self.bank_name,
            "bank_account_name": self.bank_account_name,
            "bank_account_number": self.bank_account_number,
            "bank_instructions": self.bank_instructions,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
