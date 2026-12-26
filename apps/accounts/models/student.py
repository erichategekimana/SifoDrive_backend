from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel, UUIDModel
from apps.accounts.constants import LicenseCategory, UserRole
from apps.accounts.models.user import User


class TuitionPaymentStatus(models.TextChoices):
    UNPAID = "UNPAID", _("Unpaid")
    CONDITIONAL = "CONDITIONAL", _("Conditional")
    PAID = "PAID", _("Paid")


class TuitionPaymentMethod(models.TextChoices):
    MOMO = "MOMO", _("MTN Mobile Money")
    BANK_TRANSFER = "BANK_TRANSFER", _("Bank Transfer")
    SPONSORED = "SPONSORED", _("School / Enterprise Sponsored")


class StudentProfile(UUIDModel, TimeStampedModel):
    """
    Extended profile data for enrolled students.
    Separate from User to keep the core User model lean.
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="student_profile",
        limit_choices_to={"role": UserRole.STUDENT},
    )
    preferred_language = models.CharField(
        _("Preferred Language"),
        max_length=10,
        choices=[("en", "English"), ("rw", "Kinyarwanda")],
        default="en",
    )
    license_category = models.CharField(
        _("License Category"),
        max_length=5,
        choices=LicenseCategory.choices,
        default=LicenseCategory.B,
    )
    enrollment_date = models.DateField(
        _("Enrollment Date"),
        null=True,
        blank=True,
    )

    # --- 72-Hour Seat Reservation & Tuition Gate ---
    reserved_cohort = models.ForeignKey(
        "live_classes.Cohort",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="seat_reservations",
        verbose_name=_("Reserved Cohort"),
    )
    reservation_expires_at = models.DateTimeField(
        _("Seat Reservation Expires At"),
        null=True,
        blank=True,
        db_index=True,
    )
    tuition_exempt = models.BooleanField(
        _("Tuition Exempt (Admin / School / Enterprise Sponsored)"),
        default=False,
    )
    tuition_payment_status = models.CharField(
        _("Tuition Payment Status"),
        max_length=20,
        choices=TuitionPaymentStatus.choices,
        default=TuitionPaymentStatus.UNPAID,
        db_index=True,
    )
    tuition_payment_method = models.CharField(
        _("Tuition Payment Method"),
        max_length=20,
        choices=TuitionPaymentMethod.choices,
        null=True,
        blank=True,
    )
    tuition_payment_reference = models.CharField(
        _("Tuition Payment Reference"),
        max_length=120,
        blank=True,
        default="",
        help_text=_("MTN MoMo transaction ID (auto-assigned), bank transfer receipt, or sponsor reference."),
    )
    tuition_updated_at = models.DateTimeField(
        _("Tuition Status Updated At"),
        null=True,
        blank=True,
    )
    tuition_updated_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tuition_updates_performed",
        verbose_name=_("Tuition Updated By"),
    )

    # --- Gamification ---
    current_streak_days = models.PositiveIntegerField(
        _("Current Streak (Days)"),
        default=0,
    )
    longest_streak_days = models.PositiveIntegerField(
        _("Longest Streak (Days)"),
        default=0,
    )
    last_activity_date = models.DateField(
        _("Last Activity Date"),
        null=True,
        blank=True,
    )

    class Meta:
        app_label = 'accounts'
        verbose_name = _("Student Profile")
        verbose_name_plural = _("Student Profiles")
        indexes = [
            models.Index(fields=["reserved_cohort", "reservation_expires_at"], name="acc_sp_res_coh_exp_idx"),
            models.Index(fields=["tuition_payment_status", "reservation_expires_at"], name="acc_sp_tuit_exp_idx"),
        ]

    def __str__(self) -> str:
        return f"Profile — {self.user.student_id or self.user.phone_number}"
