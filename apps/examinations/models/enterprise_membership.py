from datetime import timedelta
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel, UUIDModel


class EnterprisePlanDuration(models.TextChoices):
    WEEKLY = "WEEKLY", _("Weekly")
    MONTHLY = "MONTHLY", _("Monthly")
    ANNUAL = "ANNUAL", _("Annual")


DURATION_DAYS = {
    EnterprisePlanDuration.WEEKLY: 7,
    EnterprisePlanDuration.MONTHLY: 30,
    EnterprisePlanDuration.ANNUAL: 365,
}


class EnterpriseExamMembership(UUIDModel, TimeStampedModel):
    """
    Time-based unlimited exam membership for registered Enterprises/Schools,
    sold exclusively by approved Sifo Drive Agents.
    """

    enterprise = models.ForeignKey(
        "accounts.EnterpriseRegistration",
        on_delete=models.CASCADE,
        related_name="exam_memberships",
    )
    plan_duration = models.CharField(
        _("Plan Duration"),
        max_length=20,
        choices=EnterprisePlanDuration.choices,
        default=EnterprisePlanDuration.MONTHLY,
    )
    starts_at = models.DateTimeField(_("Starts At"), default=timezone.now)
    expires_at = models.DateTimeField(_("Expires At"), db_index=True)
    is_active = models.BooleanField(_("Is Active"), default=True)
    purchased_by_agent = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enterprise_memberships_sold",
    )
    last_reference_id = models.CharField(max_length=100, blank=True, default="")

    class Meta:
        app_label = "examinations"
        verbose_name = _("Enterprise Exam Membership")
        verbose_name_plural = _("Enterprise Exam Memberships")
        ordering = ["-expires_at"]
        indexes = [
            models.Index(fields=["enterprise", "is_active", "-expires_at"], name="ex_ent_mem_act_exp_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.enterprise.institution_name} ({self.plan_duration}, expires {self.expires_at.date()})"

    @classmethod
    def get_active_for_identifier(cls, identifier: str):
        """Return active, non-expired membership for an enterprise phone or email."""
        from apps.accounts.models.enterprise import EnterpriseRegistration

        enterprise = EnterpriseRegistration.find_by_identifier(identifier)
        if not enterprise:
            return None
        now = timezone.now()
        return (
            cls.objects.filter(enterprise=enterprise, is_active=True, expires_at__gt=now)
            .select_related("enterprise")
            .order_by("-expires_at")
            .first()
        )

    @classmethod
    def grant_or_extend(
        cls,
        enterprise,
        duration: str,
        agent_user=None,
        reference_id: str = "",
    ) -> "EnterpriseExamMembership":
        """Create or extend an EnterpriseExamMembership by WEEKLY/MONTHLY/ANNUAL days."""
        dur = (duration or EnterprisePlanDuration.MONTHLY).strip().upper()
        days = DURATION_DAYS.get(dur, 30)
        now = timezone.now()
        existing = (
            cls.objects.filter(enterprise=enterprise, is_active=True, expires_at__gt=now)
            .order_by("-expires_at")
            .first()
        )
        if existing:
            existing.expires_at = existing.expires_at + timedelta(days=days)
            existing.plan_duration = dur
            if agent_user:
                existing.purchased_by_agent = agent_user
            if reference_id:
                existing.last_reference_id = reference_id
            existing.save(update_fields=["expires_at", "plan_duration", "purchased_by_agent", "last_reference_id", "updated_at"])
            return existing

        return cls.objects.create(
            enterprise=enterprise,
            plan_duration=dur,
            starts_at=now,
            expires_at=now + timedelta(days=days),
            is_active=True,
            purchased_by_agent=agent_user,
            last_reference_id=reference_id,
        )
