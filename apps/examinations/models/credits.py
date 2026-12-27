"""
apps/examinations/models/credits.py
===================================
PostgreSQL models replacing flat JSON files for public/guest practice exam packages,
credit account balances, and immutable credit ledger transactions.
"""

from django.conf import settings
from django.core.cache import cache
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import BaseModel

EXAM_PACKAGES_CACHE_KEY = "exams:packages:v1"


class ExamPackage(BaseModel):
    """Configurable public practice exam tier/package definition."""

    key = models.CharField(_("Package Key"), max_length=40, unique=True, db_index=True)
    name = models.CharField(_("Name"), max_length=120, default="Exam")
    name_kinyarwanda = models.CharField(_("Name (RW)"), max_length=120, blank=True, default="Exam")
    name_french = models.CharField(_("Name (FR)"), max_length=120, blank=True, default="Exam")
    badge = models.CharField(_("Badge / Tier Label"), max_length=60, default="Basic")
    description = models.TextField(_("Description"), blank=True, default="")
    credits = models.PositiveIntegerField(_("Default Credits"), default=1)
    min_exams = models.PositiveIntegerField(_("Min Exams"), default=1)
    max_exams = models.PositiveIntegerField(_("Max Exams"), default=5)
    default_exams = models.PositiveIntegerField(_("Default Exams"), default=1)
    price_per_exam_rwf = models.PositiveIntegerField(_("Price per Exam (RWF)"), default=1000)
    price_rwf = models.PositiveIntegerField(_("Default Total Price (RWF)"), default=1000)
    weekly_price_rwf = models.PositiveIntegerField(_("Weekly Price (RWF)"), null=True, blank=True)
    monthly_price_rwf = models.PositiveIntegerField(_("Monthly Price (RWF)"), null=True, blank=True)
    annual_price_rwf = models.PositiveIntegerField(_("Annual Price (RWF)"), null=True, blank=True)
    is_active = models.BooleanField(_("Active"), default=True, db_index=True)
    sort_order = models.PositiveIntegerField(_("Sort Order"), default=0)
    extra_config = models.JSONField(_("Extra Config"), default=dict, blank=True)

    class Meta(BaseModel.Meta):
        app_label = "examinations"
        verbose_name = _("Exam Package")
        verbose_name_plural = _("Exam Packages")
        ordering = ["sort_order", "price_per_exam_rwf", "key"]

    def __str__(self) -> str:
        return f"{self.key} ({self.badge} — {self.price_per_exam_rwf} RWF)"

    def save(self, *args, **kwargs):
        self.key = (self.key or "").strip().upper()
        super().save(*args, **kwargs)
        try:
            cache.delete(EXAM_PACKAGES_CACHE_KEY)
        except Exception:
            pass

    def delete(self, *args, **kwargs):
        super().delete(*args, **kwargs)
        try:
            cache.delete(EXAM_PACKAGES_CACHE_KEY)
        except Exception:
            pass

    def to_dict(self) -> dict:
        data = dict(self.extra_config or {})
        data.update(
            {
                "key": self.key,
                "name": self.name,
                "name_kinyarwanda": self.name_kinyarwanda or self.name,
                "name_french": self.name_french or self.name,
                "credits": self.credits,
                "min_exams": self.min_exams,
                "max_exams": self.max_exams,
                "default_exams": self.default_exams,
                "price_per_exam_rwf": self.price_per_exam_rwf,
                "price_rwf": self.price_rwf,
                "badge": self.badge,
                "is_active": self.is_active,
                "isActive": self.is_active,
                "description": self.description,
            }
        )
        if self.weekly_price_rwf is not None:
            data["weekly_price_rwf"] = self.weekly_price_rwf
        if self.monthly_price_rwf is not None:
            data["monthly_price_rwf"] = self.monthly_price_rwf
        if self.annual_price_rwf is not None:
            data["annual_price_rwf"] = self.annual_price_rwf
        return data


class ExamCreditAccount(BaseModel):
    """Stores a guest/public candidate's exam credit balance with row-level locking."""

    identifier = models.CharField(_("Normalized Phone or Email"), max_length=120, unique=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="exam_credit_accounts",
    )
    full_name = models.CharField(_("Candidate Full Name"), max_length=200, blank=True, default="")
    credits_balance = models.PositiveIntegerField(_("Current Credit Balance"), default=0)
    total_purchased = models.PositiveIntegerField(_("Total Credits Purchased"), default=0)
    total_consumed = models.PositiveIntegerField(_("Total Credits Consumed"), default=0)
    last_purchased_at = models.DateTimeField(_("Last Purchased At"), null=True, blank=True)

    class Meta(BaseModel.Meta):
        app_label = "examinations"
        verbose_name = _("Exam Credit Account")
        verbose_name_plural = _("Exam Credit Accounts")
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["user", "-updated_at"], name="exam_cred_user_upd_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.identifier} ({self.credits_balance} credits)"


class ExamCreditEntryType(models.TextChoices):
    PURCHASE = "PURCHASE", _("Purchase")
    CONSUME = "CONSUME", _("Consume")
    REFUND = "REFUND", _("Refund")
    ADMIN_ADJUST = "ADMIN_ADJUST", _("Admin Adjust")


class ExamCreditLedgerEntry(BaseModel):
    """Immutable append-only credit transaction entry with idempotency protection."""

    account = models.ForeignKey(
        ExamCreditAccount,
        on_delete=models.CASCADE,
        related_name="ledger_entries",
    )
    entry_type = models.CharField(
        _("Entry Type"),
        max_length=20,
        choices=ExamCreditEntryType.choices,
        default=ExamCreditEntryType.PURCHASE,
        db_index=True,
    )
    delta = models.IntegerField(_("Credit Delta"))
    balance_after = models.PositiveIntegerField(_("Balance After"))
    tx_id = models.CharField(_("Transaction ID"), max_length=80, blank=True, default="", db_index=True)
    reference_id = models.CharField(
        _("Payment Reference ID"),
        max_length=120,
        null=True,
        blank=True,
        unique=True,
    )
    financial_transaction_id = models.CharField(_("Provider Financial TX ID"), max_length=120, blank=True, default="")
    package_key = models.CharField(_("Package Key"), max_length=40, blank=True, default="")
    package_name = models.CharField(_("Package Name"), max_length=120, blank=True, default="")
    amount_rwf = models.PositiveIntegerField(_("Amount (RWF)"), default=0)
    paying_number = models.CharField(_("Paying Number"), max_length=60, blank=True, default="")
    status = models.CharField(_("Status"), max_length=20, default="COMPLETED", db_index=True)
    metadata = models.JSONField(_("Metadata"), default=dict, blank=True)

    class Meta(BaseModel.Meta):
        app_label = "examinations"
        verbose_name = _("Exam Credit Ledger Entry")
        verbose_name_plural = _("Exam Credit Ledger Entries")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["account", "-created_at"], name="exam_ledg_acc_cr_idx"),
            models.Index(fields=["entry_type", "-created_at"], name="exam_ledg_type_cr_idx"),
        ]

    def __str__(self) -> str:
        return f"[{self.entry_type}] {self.account.identifier} ({self.delta:+d} → {self.balance_after})"
