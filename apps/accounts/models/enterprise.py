from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel, UUIDModel
from apps.accounts.constants import UserRole
from apps.accounts.models.user import User


class EnterpriseProfile(UUIDModel, TimeStampedModel):
    """
    Profile data for Driving Schools (B2B Enterprise accounts).
    Tracks institutional accreditation, computer lab hardware station quotas,
    and batch student test seat allowances.
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="enterprise_profile",
        limit_choices_to={"role": UserRole.ENTERPRISE_ADMIN},
    )
    school_name = models.CharField(
        _("Driving School Name"),
        max_length=200,
        help_text=_("Official registered driving school name."),
    )
    registration_number = models.CharField(
        _("RDB / MININFRA Registration Number"),
        max_length=50,
        unique=True,
        db_index=True,
        help_text=_("Official business and accreditation license number."),
    )
    district = models.CharField(
        _("District"),
        max_length=50,
        default="Kigali",
        help_text=_("District where driving school campus is located."),
    )
    sector = models.CharField(
        _("Sector"),
        max_length=50,
        blank=True,
        default="",
    )
    address_line = models.CharField(
        _("Campus Address"),
        max_length=255,
        blank=True,
        default="",
    )
    contact_email = models.EmailField(
        _("Official Contact Email"),
        blank=True,
        default="",
    )
    contact_phone = models.CharField(
        _("Contact Phone Number"),
        max_length=20,
        blank=True,
        default="",
    )
    concurrent_station_quota = models.PositiveSmallIntegerField(
        _("Licensed Concurrent Lab Stations"),
        default=20,
        help_text=_("Maximum concurrent hardware exam workstations allowed for this school."),
    )
    is_verified_school = models.BooleanField(
        _("Verified Driving School"),
        default=True,
    )

    class Meta:
        app_label = "accounts"
        verbose_name = _("Enterprise Profile")
        verbose_name_plural = _("Enterprise Profiles")
        ordering = ["school_name"]

    def __str__(self) -> str:
        return f"{self.school_name} (Quota: {self.concurrent_station_quota})"


class EnterpriseRegistrationStatus(models.TextChoices):
    PENDING = "PENDING", _("Pending")
    APPROVED = "APPROVED", _("Approved")
    REJECTED = "REJECTED", _("Rejected")


class EnterpriseRegistration(UUIDModel, TimeStampedModel):
    """
    Publicly submitted institution / driving school registration from
    'Register Your Institution or School'. Used for admin onboarding and
    as the prerequisite record for Enterprise exam memberships.
    """

    institution_name = models.CharField(_("Institution / School Name"), max_length=200)
    institution_type = models.CharField(_("Institution Type"), max_length=60, default="auto_school")
    contact_person = models.CharField(_("Contact Person"), max_length=150)
    phone_number = models.CharField(_("Phone Number"), max_length=20, db_index=True)
    email = models.EmailField(_("Email Address"), blank=True, default="", db_index=True)
    student_volume = models.CharField(_("Estimated Student Volume"), max_length=40, blank=True, default="")
    notes = models.TextField(_("Notes"), blank=True, default="")
    status = models.CharField(
        _("Status"),
        max_length=20,
        choices=EnterpriseRegistrationStatus.choices,
        default=EnterpriseRegistrationStatus.PENDING,
        db_index=True,
    )
    registered_by_agent = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="registered_enterprises",
        limit_choices_to={"role": UserRole.AGENT},
    )

    class Meta:
        app_label = "accounts"
        verbose_name = _("Enterprise Registration")
        verbose_name_plural = _("Enterprise Registrations")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "-created_at"], name="acc_entreg_stat_created_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.institution_name} ({self.phone_number})"

    @classmethod
    def normalize_phone(cls, raw_phone: str) -> str:
        digits = "".join(ch for ch in (raw_phone or "") if ch.isdigit())
        if len(digits) == 10 and digits.startswith("07"):
            return f"+250{digits[1:]}"
        if len(digits) == 9 and digits.startswith("7"):
            return f"+250{digits}"
        if len(digits) == 12 and digits.startswith("250"):
            return f"+{digits}"
        return (raw_phone or "").strip()

    @classmethod
    def find_by_identifier(cls, identifier: str):
        """Find an APPROVED EnterpriseRegistration by phone number or email."""
        raw = (identifier or "").strip()
        if not raw:
            return None
        qs = cls.objects.filter(status=EnterpriseRegistrationStatus.APPROVED)
        if "@" in raw:
            return qs.filter(email__iexact=raw).order_by("-created_at").first()
        norm_phone = cls.normalize_phone(raw)
        digits = "".join(ch for ch in norm_phone if ch.isdigit())
        last9 = digits[-9:] if len(digits) >= 9 else digits
        match = qs.filter(phone_number=norm_phone).order_by("-created_at").first()
        if not match and last9:
            match = qs.filter(phone_number__endswith=last9).order_by("-created_at").first()
        return match
