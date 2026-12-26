from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import BaseModel


class CohortStatus(models.TextChoices):
    QUEUE = "queue", _("Queue")
    OPEN = "open", _("Open")
    CLOSED = "closed", _("Closed")
    ENDED = "ended", _("Ended")


class Cohort(BaseModel):
    """
    Learning group / batch of students assigned to specific tutors and timetables.
    Managed by System Admin and Training Admin.
    """

    name = models.CharField(_("Cohort Name"), max_length=150)
    code = models.CharField(
        _("Cohort Code"),
        max_length=50,
        unique=True,
        db_index=True,
        help_text=_("Unique identifier, e.g. COHORT-2026-SEP-AM"),
    )
    description = models.CharField(
        _("Description"),
        max_length=165,
        blank=True,
        help_text=_("Cohort summary (max 165 characters)"),
    )
    assigned_tutors = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="assigned_cohorts",
        blank=True,
        verbose_name=_("Assigned Tutors / Teachers"),
    )
    students = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="enrolled_cohorts",
        blank=True,
        verbose_name=_("Enrolled Students"),
    )
    start_date = models.DateField(_("Start Date"))
    end_date = models.DateField(_("End Date"), null=True, blank=True)
    max_capacity = models.PositiveIntegerField(_("Max Capacity"), default=60)
    sequence_number = models.PositiveIntegerField(
        _("Sequence Number"),
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text=_("Auto-incrementing integer sequence starting from 1"),
    )
    identifier = models.CharField(
        _("3-digit Identifier"),
        max_length=10,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text=_("3-digit auto-generated identifier, e.g. 001, 002"),
    )
    status = models.CharField(
        _("Cohort Status"),
        max_length=20,
        choices=CohortStatus.choices,
        default=CohortStatus.QUEUE,
        db_index=True,
        help_text=_(
            "queue: waiting in queue, open: default cohort for new registered students, "
            "closed: capacity reached or closed by admin, ended: scheduled time reached"
        ),
    )
    is_active = models.BooleanField(_("Is Active"), default=True, db_index=True)
    schedule_description = models.CharField(
        _("Schedule Description"),
        max_length=255,
        blank=True,
        help_text=_("e.g. Mon, Wed, Fri 09:00 - 11:00 CAT"),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_cohorts",
        verbose_name=_("Created By Admin"),
    )

    class Meta(BaseModel.Meta):
        app_label = 'live_classes'
        verbose_name = _("Cohort")
        verbose_name_plural = _("Cohorts")
        ordering = ["-start_date", "name"]

    def __str__(self):
        return f"{self.name} [{self.identifier or '---'}] ({self.code})"

    def save(self, *args, **kwargs):
        from django.db import transaction

        with transaction.atomic():
            if not self.sequence_number:
                latest = (
                    Cohort.objects.select_for_update()
                    .order_by("-sequence_number")
                    .only("sequence_number")
                    .first()
                )
                self.sequence_number = (latest.sequence_number if latest and latest.sequence_number else 0) + 1
            if not self.identifier:
                self.identifier = f"{self.sequence_number:03d}"
            super().save(*args, **kwargs)

    @property
    def student_count(self) -> int:
        if "_student_count" in self.__dict__:
            return int(self.__dict__["_student_count"])
        if "students" in getattr(self, "_prefetched_objects_cache", {}):
            return len(self._prefetched_objects_cache["students"])
        return self.students.count()

    @property
    def active_reservation_count(self) -> int:
        from django.utils import timezone
        return (
            self.seat_reservations.filter(reservation_expires_at__gt=timezone.now())
            .exclude(user__in=self.students.all())
            .count()
        )

    @property
    def effective_occupied_seats(self) -> int:
        return self.student_count + self.active_reservation_count

    @property
    def tutor_count(self) -> int:
        if "_tutor_count" in self.__dict__:
            return int(self.__dict__["_tutor_count"])
        if "assigned_tutors" in getattr(self, "_prefetched_objects_cache", {}):
            return len(self._prefetched_objects_cache["assigned_tutors"])
        return self.assigned_tutors.count()

    def evaluate_status(self, save: bool = True) -> str:
        """
        Evaluate and auto-transition cohort status based on:
        1. End date passed -> 'ended'
        2. Effective occupied seats (enrolled + unexpired 72h holds) >= max_capacity when 'open' -> 'closed'
        3. Closed before start_date with freed seats -> 'open'
        """
        from django.utils import timezone
        today = timezone.now().date()
        changed = False
        occupied = self.effective_occupied_seats

        if self.end_date and self.end_date < today:
            if self.status != CohortStatus.ENDED or self.is_active:
                self.status = CohortStatus.ENDED
                self.is_active = False
                changed = True
        elif self.status == CohortStatus.OPEN and occupied >= self.max_capacity:
            self.status = CohortStatus.CLOSED
            changed = True
        elif (
            self.status == CohortStatus.CLOSED
            and occupied < self.max_capacity
            and (not self.start_date or self.start_date >= today)
        ):
            self.status = CohortStatus.OPEN
            changed = True

        if changed and save:
            self.save(update_fields=["status", "is_active", "updated_at"])
            if self.status == CohortStatus.ENDED:
                self.close_active_schedules()

        return self.status

    def close_active_schedules(self) -> tuple[int, int]:
        """
        Deactivate master schedules and cancel unstarted future sessions
        belonging to this ended cohort, while preserving past/completed
        sessions and attendance history.
        """
        from django.utils import timezone
        from apps.live_classes.models import LiveClass, LiveClassSchedule, LiveClassStatus

        cutoff_date = self.end_date or timezone.now().date()
        closed_schedules = LiveClassSchedule.objects.filter(
            cohort=self,
            is_active=True,
        ).update(is_active=False)

        cancelled_sessions = LiveClass.objects.filter(
            cohort=self,
            status=LiveClassStatus.SCHEDULED,
            scheduled_date__gt=cutoff_date,
        ).update(status=LiveClassStatus.CANCELLED)

        return closed_schedules, cancelled_sessions
