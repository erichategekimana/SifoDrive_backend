from datetime import datetime
import logging
from typing import Any, Dict, List, Optional

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from apps.accounts.models import User
from apps.live_classes.models import (
    AttendanceStatus,
    ClassAttendance,
    LiveClass,
    LiveClassStatus,
)

logger = logging.getLogger("apps.live_classes.services")


class AttendanceService:
    """
    Business service for recording and calculating student live class attendance.
    Directly feeds the 75% attendance threshold requirement for provisional driving mock exam eligibility.
    """

    ELIGIBILITY_THRESHOLD = 0.75  # 75% required attendance

    @classmethod
    @transaction.atomic
    def record_attendance(
        cls,
        live_class: LiveClass,
        student: User,
        status: str = AttendanceStatus.PRESENT,
        joined_at: Optional[datetime] = None,
        minutes_attended: int = 0,
        marked_by: Optional[User] = None,
        notes: str = "",
    ) -> ClassAttendance:
        """Record or update a student's attendance record for a specific class."""
        if status not in AttendanceStatus.values:
            raise ValidationError(f"Invalid attendance status: {status}")

        attendance, created = ClassAttendance.objects.update_or_create(
            live_class=live_class,
            student=student,
            defaults={
                "status": status,
                "joined_at": joined_at,
                "minutes_attended": minutes_attended,
                "marked_by": marked_by,
                "notes": notes.strip(),
            },
        )
        logger.info(
            "Attendance %s: student=%s, class=%s, status=%s",
            "created" if created else "updated",
            student.phone_number,
            live_class.id,
            status,
        )
        return attendance

    @classmethod
    @transaction.atomic
    def batch_record_attendance(
        cls,
        live_class: LiveClass,
        records: List[Dict[str, Any]],
        marked_by: Optional[User] = None,
    ) -> int:
        """
        Batch update/create attendance records for an entire cohort session.
        records: list of dicts with keys:
          - student_id (UUID or User object)
          - status (PRESENT, LATE, ABSENT, EXCUSED, WATCHED_RECORDING)
          - minutes_attended (optional int)
          - notes (optional str)
          - joined_at (optional datetime)
        """
        from apps.accounts.constants import UserRole

        cohort_student_ids = (
            set(live_class.cohort.students.values_list("id", flat=True))
            if live_class.cohort_id
            else None
        )
        updated_count = 0
        for item in records:
            student_id = item.get("student_id")
            if not student_id:
                continue

            try:
                student = User.objects.get(id=student_id, role=UserRole.STUDENT)
            except User.DoesNotExist:
                logger.warning("Student %s not found for attendance batch", student_id)
                continue

            if cohort_student_ids is not None and student.id not in cohort_student_ids:
                logger.warning(
                    "Skipping student %s not enrolled in cohort %s for class %s",
                    student.id,
                    live_class.cohort_id,
                    live_class.id,
                )
                continue

            cls.record_attendance(
                live_class=live_class,
                student=student,
                status=item.get("status", AttendanceStatus.PRESENT),
                joined_at=item.get("joined_at"),
                minutes_attended=item.get("minutes_attended", 0),
                marked_by=marked_by,
                notes=item.get("notes", ""),
            )
            updated_count += 1

        logger.info("Batch recorded %d attendance records for class %s", updated_count, live_class.id)
        return updated_count

    @classmethod
    def _compute_rate_from_counts(cls, present_count: int, excused_count: int, late_count: int, absent_count: int) -> float:
        """Compute attendance rate from pre-aggregated counts."""
        if absent_count == 0 and late_count == 0:
            return 1.0
        total_marked = present_count + excused_count + late_count + absent_count
        if total_marked > 0:
            attended_weight = (present_count + excused_count) + (late_count * 0.8)
            rate = round(attended_weight / total_marked, 4)
            return min(max(rate, 0.0), 1.0)
        return 1.0

    @classmethod
    def get_attendance_rate(cls, student: User) -> float:
        """
        Return live class attendance rate as a float between 0.0 and 1.0 in 1 SQL aggregate query.
        Used by the Examination Eligibility Engine to enforce the 75% requirement.
        """
        from django.db.models import Count

        stats = ClassAttendance.objects.filter(student=student).aggregate(
            present=Count("id", filter=Q(status=AttendanceStatus.PRESENT)),
            excused=Count("id", filter=Q(status=AttendanceStatus.EXCUSED)),
            late=Count("id", filter=Q(status=AttendanceStatus.LATE)),
            absent=Count("id", filter=Q(status=AttendanceStatus.ABSENT)),
        )
        return cls._compute_rate_from_counts(
            stats["present"] or 0,
            stats["excused"] or 0,
            stats["late"] or 0,
            stats["absent"] or 0,
        )

    @classmethod
    def get_student_attendance_summary(cls, student: User, for_student_view: bool = False) -> Dict[str, Any]:
        """
        Return comprehensive attendance report for student dashboard & exam gate verification
        using a single aggregate query instead of 7 separate COUNT queries.
        """
        from django.db.models import Count

        stats = ClassAttendance.objects.filter(student=student).aggregate(
            present=Count("id", filter=Q(status=AttendanceStatus.PRESENT)),
            excused=Count("id", filter=Q(status=AttendanceStatus.EXCUSED)),
            late=Count("id", filter=Q(status=AttendanceStatus.LATE)),
            absent=Count("id", filter=Q(status=AttendanceStatus.ABSENT)),
        )
        raw_present_count = stats["present"] or 0
        excused_count = stats["excused"] or 0
        late_count = stats["late"] or 0
        absent_count = stats["absent"] or 0

        total_attended = raw_present_count + excused_count + late_count

        rate = cls._compute_rate_from_counts(raw_present_count, excused_count, late_count, absent_count)
        if absent_count == 0 and late_count == 0:
            rate = 1.0
            percentage = 100.0
        else:
            percentage = round(rate * 100, 1)

        if for_student_view:
            return {
                "rate": rate,
                "percentage": percentage,
                "attendance_rate": rate,
                "is_eligible_for_exam": rate >= cls.ELIGIBILITY_THRESHOLD,
                "threshold_required_percentage": cls.ELIGIBILITY_THRESHOLD * 100,
                "present_count": raw_present_count + excused_count,  # Excused weighs the same as Present for students
                "late_count": late_count,
                "absent_count": absent_count,
                "total_attended": total_attended,
            }

        return {
            "rate": rate,
            "percentage": percentage,
            "attendance_rate": rate,
            "is_eligible_for_exam": rate >= cls.ELIGIBILITY_THRESHOLD,
            "threshold_required_percentage": cls.ELIGIBILITY_THRESHOLD * 100,
            "present_count": raw_present_count,
            "late_count": late_count,
            "absent_count": absent_count,
            "excused_count": excused_count,
            "total_attended": total_attended,
        }
