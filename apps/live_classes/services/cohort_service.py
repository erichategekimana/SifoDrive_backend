from datetime import date
import logging
from typing import List, Optional, Tuple, Union

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.accounts.constants import UserRole
from apps.accounts.models import User
from apps.live_classes.models import Cohort
from apps.live_classes.models.cohort import CohortStatus

logger = logging.getLogger("apps.live_classes.services")


class CohortService:
    """
    Business service managing student batches / cohorts, tutor assignments,
    status transitions (queue -> open -> closed / ended), and capacity constraints.
    """

    @classmethod
    @transaction.atomic
    def create_cohort(
        cls,
        name: str,
        start_date: date,
        code: Optional[str] = None,
        end_date: Optional[date] = None,
        max_capacity: int = 60,
        schedule_description: str = "",
        description: str = "",
        assigned_tutors: Optional[List[User]] = None,
        students: Optional[List[User]] = None,
        status: str = CohortStatus.QUEUE,
        created_by: Optional[User] = None,
    ) -> Cohort:
        """
        Create a new cohort defaulting to 'queue' status and 60 student capacity.
        If status is specified as 'open', ensures only this cohort is open.
        """
        if not code:
            import uuid
            year = start_date.year if hasattr(start_date, "year") else timezone.now().year
            code = f"COH-{year}-{uuid.uuid4().hex[:6].upper()}"
        else:
            code = code.strip().upper()

        if Cohort.objects.filter(code=code).exists():
            raise ValidationError(f"Cohort with code '{code}' already exists.")

        if end_date and end_date < start_date:
            raise ValidationError("End date cannot precede start date.")

        initial_status = CohortStatus.QUEUE if status not in CohortStatus.values else status

        cohort = Cohort.objects.create(
            name=name.strip(),
            code=code,
            start_date=start_date,
            end_date=end_date,
            max_capacity=max_capacity,
            schedule_description=schedule_description.strip(),
            description=description.strip(),
            status=CohortStatus.QUEUE,
            created_by=created_by,
        )

        if assigned_tutors:
            cls.assign_tutors(cohort, [t.id for t in assigned_tutors])
        if students:
            cls.enroll_students(cohort, [s.id for s in students])

        if initial_status == CohortStatus.OPEN:
            cls.set_cohort_open(cohort)
        elif initial_status != CohortStatus.QUEUE:
            cohort.status = initial_status
            cohort.save(update_fields=["status", "updated_at"])

        cohort.evaluate_status(save=True)
        logger.info("Cohort created: %s (code=%s, status=%s)", cohort.name, cohort.code, cohort.status)
        return cohort

    @classmethod
    def evaluate_all_cohorts_status(cls) -> int:
        """
        Scan and evaluate all active cohorts, auto-updating statuses:
        - end_date < today -> 'ended'
        - status == 'open' and student capacity reached -> 'closed'
        Returns the number of cohorts whose status was updated.
        """
        today = timezone.now().date()
        updated_count = 0

        # Auto-end cohorts whose end_date has passed
        ended = Cohort.objects.filter(
            end_date__isnull=False,
            end_date__lt=today,
        ).exclude(status=CohortStatus.ENDED).update(status=CohortStatus.ENDED)
        updated_count += ended

        # Check all currently open cohorts for capacity or expiration
        open_cohorts = Cohort.objects.filter(status=CohortStatus.OPEN)
        for cohort in open_cohorts:
            prev_status = cohort.status
            cohort.evaluate_status(save=True)
            if cohort.status != prev_status:
                updated_count += 1

        return updated_count

    @classmethod
    def get_default_open_cohort(cls) -> Optional[Cohort]:
        """
        Retrieve the single 'open' cohort designated as default for newly registering students.
        Evaluates status dynamically to ensure it is not expired or full.
        """
        cls.evaluate_all_cohorts_status()
        cohort = Cohort.objects.filter(status=CohortStatus.OPEN, is_active=True).first()
        if not cohort:
            return None

        # Confirm evaluation
        if cohort.evaluate_status(save=True) != CohortStatus.OPEN:
            return None

        return cohort

    @classmethod
    @transaction.atomic
    def set_cohort_open(cls, cohort: Cohort) -> Cohort:
        """
        Mark this cohort as 'open' (the default cohort for new registering students).
        Enforces that only ONE cohort can be 'open' at any time.
        Any previously 'open' cohort automatically transitions to 'closed'.
        """
        today = timezone.now().date()
        if cohort.end_date and cohort.end_date < today:
            raise ValidationError("Cannot open a cohort whose scheduled end date has already passed.")

        if cohort.students.count() >= cohort.max_capacity:
            raise ValidationError(
                f"Cannot open cohort '{cohort.name}' because it has reached its maximum capacity of {cohort.max_capacity} students."
            )

        # Transition any other currently open cohorts to 'closed'
        Cohort.objects.filter(status=CohortStatus.OPEN).exclude(pk=cohort.pk).update(status=CohortStatus.CLOSED)

        cohort.status = CohortStatus.OPEN
        cohort.is_active = True
        cohort.save(update_fields=["status", "is_active", "updated_at"])
        logger.info("Cohort %s (%s) is now OPEN as default cohort.", cohort.code, cohort.name)
        return cohort

    @classmethod
    @transaction.atomic
    def set_cohort_status(cls, cohort: Cohort, new_status: str) -> Cohort:
        """
        Set cohort status to 'queue', 'open', 'closed', or 'ended'.
        """
        if new_status not in CohortStatus.values:
            raise ValidationError(f"Invalid status '{new_status}'. Allowed choices: {CohortStatus.values}.")

        if new_status == CohortStatus.OPEN:
            return cls.set_cohort_open(cohort)

        today = timezone.now().date()
        if new_status == CohortStatus.QUEUE:
            if cohort.end_date and cohort.end_date < today:
                raise ValidationError("Cannot place an ended cohort into queue.")
            if cohort.students.count() >= cohort.max_capacity:
                raise ValidationError("Cannot place a full cohort into queue.")

        cohort.status = new_status
        cohort.save(update_fields=["status", "updated_at"])
        logger.info("Cohort %s status updated to %s.", cohort.code, new_status)
        return cohort

    @classmethod
    @transaction.atomic
    def assign_student_id(cls, student: User, cohort: Cohort, year: Optional[int] = None) -> str:
        """
        Generate and assign a unique Student ID (starts with SDS + 11 characters:
        3-digit cohort identifier + 4-digit year + 4-digit student sequence).
        Example: SDS00120260001.
        """
        if student.student_id:
            return student.student_id

        from apps.core.utils import generate_student_id_for_cohort
        student_id = generate_student_id_for_cohort(cohort, year)
        student.student_id = student_id
        student.save(update_fields=["student_id", "updated_at"])

        from apps.accounts.models import StudentProfile
        StudentProfile.objects.update_or_create(
            user=student,
            defaults={"enrollment_date": timezone.now().date()},
        )
        logger.info(
            "Assigned Student ID %s to student %s in cohort %s (%s)",
            student_id,
            student.phone_number,
            cohort.identifier,
            cohort.name,
        )
        return student_id

    @classmethod
    @transaction.atomic
    def enroll_students(cls, cohort: Cohort, student_ids: List[Union[str, int]]) -> Tuple[int, List[str]]:
        """
        Enroll a list of students into the cohort, respecting tuition payment and max capacity.
        STRICT RULE: Unpaid students can NEVER be enrolled directly into a cohort regardless of
        caller role or path. Only students with PAID, CONDITIONAL, or tuition_exempt standing
        are added to cohort.students.
        """
        from apps.payments.services.payment_service import PaymentService

        normalized_ids = [getattr(s, "id", s) for s in student_ids]
        students = list(User.objects.filter(id__in=normalized_ids, role=UserRole.STUDENT))
        eligible_students = []
        warnings = []

        for student in students:
            if PaymentService.has_active_tuition(student):
                eligible_students.append(student)
            else:
                warnings.append(
                    f"Cannot enroll {student.full_name or student.phone_number}: tuition is UNPAID. "
                    "Approve or complete tuition payment first."
                )

        if not eligible_students:
            return 0, warnings

        current_count = cohort.students.count()
        incoming_count = len(eligible_students)

        if current_count + incoming_count > cohort.max_capacity:
            warnings.append(
                f"Enrolling {incoming_count} students will exceed maximum capacity ({cohort.max_capacity})."
            )

        cohort.students.add(*eligible_students)

        # Autogenerate student ID for any enrolled student who doesn't have one yet
        for student in eligible_students:
            if not student.student_id:
                cls.assign_student_id(student, cohort)

        # Re-evaluate status: if capacity reached, open cohort transitions to closed
        cohort.evaluate_status(save=True)

        logger.info(
            "Enrolled %d students into cohort %s (total: %d, status: %s)",
            incoming_count,
            cohort.code,
            cohort.students.count(),
            cohort.status,
        )
        return incoming_count, warnings

    @classmethod
    @transaction.atomic
    def enroll_student_in_default_open_cohort(cls, user: User) -> Optional[Cohort]:
        """
        Automatically enroll a PAID / CONDITIONAL / exempt student into the current
        default 'open' cohort. Unpaid students are NEVER enrolled directly — they
        only receive a temporary seat reservation until tuition payment confirms.
        """
        if user.role != UserRole.STUDENT:
            return None

        from apps.payments.services.payment_service import PaymentService
        from apps.payments.models import TuitionConfig

        if not PaymentService.has_active_tuition(user):
            hold_hours = TuitionConfig.get_active().seat_hold_hours
            cls.reserve_seat_in_default_open_cohort(user, hold_hours=hold_hours)
            logger.info(
                "Blocked direct cohort enrollment for unpaid student %s; reserved %dh seat instead.",
                str(user.id)[:8],
                hold_hours,
            )
            return None

        candidate = cls.get_default_open_cohort()
        if not candidate:
            logger.warning(
                "No open cohort found to auto-enroll student %s (phone=%s). Student will wait for cohort assignment.",
                str(user.id)[:8],
                user.phone_number,
            )
            return None

        # Lock the cohort row inside the atomic transaction to prevent capacity race conditions
        open_cohort = (
            Cohort.objects.select_for_update()
            .filter(pk=candidate.pk, is_active=True)
            .first()
        )
        if not open_cohort or open_cohort.status != CohortStatus.OPEN:
            return None

        if open_cohort.students.filter(pk=user.pk).exists():
            if not user.student_id:
                cls.assign_student_id(user, open_cohort)
            return open_cohort

        if open_cohort.max_capacity and open_cohort.effective_occupied_seats >= open_cohort.max_capacity:
            open_cohort.evaluate_status(save=True)
            return None

        open_cohort.students.add(user)
        if not user.student_id:
            cls.assign_student_id(user, open_cohort)
        open_cohort.evaluate_status(save=True)

        logger.info(
            "Auto-enrolled student %s into default open cohort %s (total: %d, status: %s, student_id: %s).",
            str(user.id)[:8],
            open_cohort.code,
            open_cohort.students.count(),
            open_cohort.status,
            user.student_id,
        )
        return open_cohort

    @classmethod
    @transaction.atomic
    def reserve_seat_in_default_open_cohort(cls, user: User, hold_hours: int = 72) -> Optional[Cohort]:
        """
        Reserve a seat for `hold_hours` (default 72h) in the current default OPEN cohort
        for a newly verified unpaid STUDENT. Does NOT grant course access or assign student_id
        until tuition payment confirms.
        """
        from datetime import timedelta
        from apps.accounts.models import StudentProfile

        if user.role != UserRole.STUDENT:
            return None

        if user.enrolled_cohorts.exists():
            return user.enrolled_cohorts.first()

        profile, _ = StudentProfile.objects.select_for_update().get_or_create(user=user)
        now = timezone.now()

        # Idempotent if student already has an active unexpired reservation
        if (
            profile.reserved_cohort_id
            and profile.reservation_expires_at
            and profile.reservation_expires_at > now
        ):
            return profile.reserved_cohort

        candidate = cls.get_default_open_cohort()
        if not candidate:
            logger.warning(
                "No open cohort found to reserve seat for student %s (phone=%s).",
                str(user.id)[:8],
                user.phone_number,
            )
            return None

        open_cohort = (
            Cohort.objects.select_for_update()
            .filter(pk=candidate.pk, is_active=True)
            .first()
        )
        if not open_cohort or open_cohort.status != CohortStatus.OPEN:
            return None

        if open_cohort.max_capacity and open_cohort.effective_occupied_seats >= open_cohort.max_capacity:
            open_cohort.evaluate_status(save=True)
            return None

        profile.reserved_cohort = open_cohort
        profile.reservation_expires_at = now + timedelta(hours=hold_hours)
        profile.save(update_fields=["reserved_cohort", "reservation_expires_at", "updated_at"])
        open_cohort.evaluate_status(save=True)

        logger.info(
            "Reserved 72h seat for student %s in cohort %s (expires=%s, occupied=%d/%d).",
            str(user.id)[:8],
            open_cohort.code,
            profile.reservation_expires_at.isoformat(),
            open_cohort.effective_occupied_seats,
            open_cohort.max_capacity,
        )
        return open_cohort

    @classmethod
    @transaction.atomic
    def confirm_reserved_or_enroll_student(cls, user: User) -> Optional[Cohort]:
        """
        Convert a paid student's reserved seat into full cohort enrollment (or enroll into
        the current OPEN cohort if no valid reservation exists).
        Even if the reserved cohort closed or started during the 72h hold, the student's
        reserved spot is honored as long as the cohort has not ENDED.
        """
        from apps.accounts.models import StudentProfile
        from apps.payments.services.payment_service import PaymentService

        if user.role != UserRole.STUDENT:
            return None

        if not PaymentService.has_active_tuition(user):
            logger.warning(
                "Refused confirm_reserved_or_enroll_student for unpaid student %s.",
                str(user.id)[:8],
            )
            return None

        if user.enrolled_cohorts.exists():
            cohort = user.enrolled_cohorts.filter(is_active=True).first() or user.enrolled_cohorts.first()
            if cohort and not user.student_id:
                cls.assign_student_id(user, cohort)
            StudentProfile.objects.filter(user=user).update(
                reserved_cohort=None,
                reservation_expires_at=None,
            )
            return cohort

        profile, _ = StudentProfile.objects.select_for_update().get_or_create(user=user)
        now = timezone.now()
        target_cohort = None

        if profile.reserved_cohort_id:
            locked_reserved = (
                Cohort.objects.select_for_update()
                .filter(pk=profile.reserved_cohort_id, is_active=True)
                .first()
            )
            if locked_reserved and locked_reserved.status != CohortStatus.ENDED:
                has_valid_hold = bool(profile.reservation_expires_at and profile.reservation_expires_at > now)
                has_spare_seat = (
                    not locked_reserved.max_capacity
                    or locked_reserved.students.count() < locked_reserved.max_capacity
                )
                if has_valid_hold or (locked_reserved.status == CohortStatus.OPEN and has_spare_seat):
                    target_cohort = locked_reserved

        if target_cohort:
            target_cohort.students.add(user)
            profile.reserved_cohort = None
            profile.reservation_expires_at = None
            if not profile.enrollment_date:
                profile.enrollment_date = now.date()
            profile.save(update_fields=["reserved_cohort", "reservation_expires_at", "enrollment_date", "updated_at"])
            if not user.student_id:
                cls.assign_student_id(user, target_cohort)
            target_cohort.evaluate_status(save=True)
            logger.info(
                "Confirmed reserved cohort %s for paid student %s (student_id=%s).",
                target_cohort.code,
                str(user.id)[:8],
                user.student_id,
            )
            return target_cohort

        # Clear stale reservation and fall back to current OPEN cohort
        if profile.reserved_cohort_id or profile.reservation_expires_at:
            profile.reserved_cohort = None
            profile.reservation_expires_at = None
            profile.save(update_fields=["reserved_cohort", "reservation_expires_at", "updated_at"])

        return cls.enroll_student_in_default_open_cohort(user)

    @classmethod
    @transaction.atomic
    def release_expired_reservations(cls) -> int:
        """
        Releases expired 72h seat holds without deleting user accounts,
        and re-evaluates affected cohorts so freed seats become available again.
        """
        from apps.accounts.models import StudentProfile

        now = timezone.now()
        expired_qs = StudentProfile.objects.select_for_update().filter(
            reserved_cohort__isnull=False,
            reservation_expires_at__lte=now,
        )
        cohort_ids = set(expired_qs.values_list("reserved_cohort_id", flat=True))
        released_count = expired_qs.update(reserved_cohort=None, reservation_expires_at=None)

        if cohort_ids:
            for cohort in Cohort.objects.select_for_update().filter(pk__in=cohort_ids):
                cohort.evaluate_status(save=True)

        if released_count:
            logger.info("Released %d expired cohort seat reservation(s).", released_count)
        return released_count

    @classmethod
    @transaction.atomic
    def unenroll_students(cls, cohort: Cohort, student_ids: List[Union[str, int]]) -> int:
        """Remove students from a cohort."""
        students = User.objects.filter(id__in=student_ids)
        cohort.students.remove(*students)
        count = len(student_ids)
        logger.info("Removed %d students from cohort %s", count, cohort.code)
        return count

    @classmethod
    @transaction.atomic
    def assign_tutors(cls, cohort: Cohort, tutor_ids: List[Union[str, int]]) -> int:
        """Assign tutors to manage and teach this cohort."""
        tutors = User.objects.filter(
            id__in=tutor_ids,
            role__in=[UserRole.TUTOR, UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN],
            is_active=True,
        )
        cohort.assigned_tutors.add(*tutors)
        count = tutors.count()
        logger.info("Assigned %d tutors to cohort %s", count, cohort.code)
        return count

    @classmethod
    @transaction.atomic
    def unassign_tutors(cls, cohort: Cohort, tutor_ids: List[Union[str, int]]) -> int:
        """Remove tutor assignment from this cohort."""
        tutors = User.objects.filter(id__in=tutor_ids)
        cohort.assigned_tutors.remove(*tutors)
        count = len(tutor_ids)
        logger.info("Unassigned %d tutors from cohort %s", count, cohort.code)
        return count

    @classmethod
    def get_student_cohorts(cls, user: User) -> QuerySet:
        """Return all active cohorts a student is currently enrolled in."""
        return user.enrolled_cohorts.filter(is_active=True)

    @classmethod
    def get_tutor_cohorts(cls, user: User) -> QuerySet:
        """Return all active cohorts assigned to this tutor."""
        return user.assigned_cohorts.filter(is_active=True)

    @classmethod
    def get_ongoing_students_counts(cls, cohorts) -> dict:
        """
        Batch-compute ongoing student counts for one or more cohorts in ~5–6 SQL queries
        instead of O(cohorts * students) per-student queries.

        Matches exact semantics of get_ongoing_students_count():
        - Excludes withdrawn/inactive students (not is_active or status in DEACTIVATED/SUSPENDED/BLACKLISTED).
        - Excludes students whose overall completion >= 1.0 or foundational completion >= 1.0.
        """
        from collections import defaultdict
        from django.db.models import Q
        from django.utils import timezone
        from apps.accounts.constants import AccountStatus, UserRole
        from apps.accounts.models import StudentProfile
        from apps.lms.models import Course, Lesson, StudentProgress
        from apps.payments.models import Transaction

        cohort_ids = [c.id if hasattr(c, "id") else c for c in cohorts]
        if not cohort_ids:
            return {}

        counts = {cid: 0 for cid in cohort_ids}
        excluded_statuses = [
            AccountStatus.DEACTIVATED,
            AccountStatus.SUSPENDED,
            AccountStatus.BLACKLISTED,
        ]

        # 1. Fetch active non-withdrawn (cohort_id, student_id) pairs
        pairs = list(
            Cohort.students.through.objects.filter(
                cohort_id__in=cohort_ids,
                user__role=UserRole.STUDENT,
                user__is_active=True,
            )
            .exclude(user__status__in=excluded_statuses)
            .values_list("cohort_id", "user_id")
        )
        if not pairs:
            return counts

        cohort_to_students = defaultdict(set)
        all_student_ids = set()
        for cid, sid in pairs:
            cohort_to_students[cid].add(sid)
            all_student_ids.add(sid)

        # 2. Batch tuition check (matches PaymentService.has_active_tuition)
        paid_student_ids = set(
            StudentProfile.objects.filter(user_id__in=all_student_ids)
            .filter(Q(tuition_exempt=True) | Q(tuition_payment_status="PAID"))
            .values_list("user_id", flat=True)
        )
        unchecked_ids = all_student_ids - paid_student_ids
        if unchecked_ids:
            paid_student_ids.update(
                Transaction.objects.filter(
                    payer_id__in=unchecked_ids,
                    fee_type="STUDENT_TUITION",
                    status="SUCCESSFUL",
                ).values_list("payer_id", flat=True)
            )

        if not paid_student_ids:
            # Unpaid students have 0 visible courses -> foundational_completion == 1.0 -> 0 ongoing
            return counts

        # 3. Active started cohorts for paid students
        today = timezone.now().date()
        student_started_cohorts = defaultdict(set)
        all_started_cohort_ids = set()
        for sid, cid in (
            Cohort.students.through.objects.filter(
                user_id__in=paid_student_ids,
                cohort__is_active=True,
            )
            .filter(Q(cohort__start_date__isnull=True) | Q(cohort__start_date__lte=today))
            .values_list("user_id", "cohort_id")
        ):
            student_started_cohorts[sid].add(cid)
            all_started_cohort_ids.add(cid)

        if not all_started_cohort_ids:
            return counts

        # 4. Visible published courses per started cohort via active cohort tutors
        cohort_to_courses = defaultdict(set)
        all_course_ids = set()
        for cid, course_id in (
            Course.objects.filter(
                is_deleted=False,
                is_published=True,
                curriculum__is_published=True,
                curriculum__is_deleted=False,
                tutor_assignments__is_active=True,
                tutor_assignments__tutor__is_active=True,
                tutor_assignments__tutor__assigned_cohorts__id__in=all_started_cohort_ids,
            )
            .values_list("tutor_assignments__tutor__assigned_cohorts__id", "id")
            .distinct()
        ):
            cohort_to_courses[cid].add(course_id)
            all_course_ids.add(course_id)

        if not all_course_ids:
            return counts

        # 5. Published lessons per course (overall + foundational)
        course_all_lessons = defaultdict(set)
        course_found_lessons = defaultdict(set)
        all_lesson_ids = set()
        for lid, course_id, is_foundational in Lesson.objects.filter(
            is_deleted=False,
            module__is_deleted=False,
            module__is_published=True,
            module__course__is_published=True,
            module__course_id__in=all_course_ids,
        ).values_list("id", "module__course_id", "module__is_foundational"):
            course_all_lessons[course_id].add(lid)
            if is_foundational:
                course_found_lessons[course_id].add(lid)
            all_lesson_ids.add(lid)

        if not all_lesson_ids:
            return counts

        # 6. Completed lessons per student
        student_completed = defaultdict(set)
        for sid, lid in StudentProgress.objects.filter(
            student_id__in=paid_student_ids,
            lesson_id__in=all_lesson_ids,
            is_completed=True,
        ).values_list("student_id", "lesson_id"):
            student_completed[sid].add(lid)

        # Compute completion status per student once
        student_is_ongoing = {}
        for sid in all_student_ids:
            if sid not in paid_student_ids:
                student_is_ongoing[sid] = False
                continue
            visible_courses = set()
            for scid in student_started_cohorts.get(sid, ()):
                visible_courses.update(cohort_to_courses.get(scid, ()))
            if not visible_courses:
                student_is_ongoing[sid] = False
                continue

            total_set = set()
            found_set = set()
            for course_id in visible_courses:
                total_set.update(course_all_lessons.get(course_id, ()))
                found_set.update(course_found_lessons.get(course_id, ()))

            if not found_set:
                found_set = total_set

            completed_set = student_completed.get(sid, set())
            overall = round(len(completed_set & total_set) / len(total_set), 4) if total_set else 0.0
            foundational = round(len(completed_set & found_set) / len(found_set), 4) if found_set else 1.0
            student_is_ongoing[sid] = not (overall >= 1.0 or foundational >= 1.0)

        for cid, sids in cohort_to_students.items():
            counts[cid] = sum(1 for sid in sids if student_is_ongoing.get(sid, False))

        return counts

    @classmethod
    def get_ongoing_students_count(cls, cohort: Cohort) -> int:
        """
        Count students in the cohort who have NOT yet completed or withdrawn from the course.
        """
        return cls.get_ongoing_students_counts([cohort]).get(cohort.id, 0)

    @classmethod
    def can_deactivate_cohort(cls, cohort: Cohort) -> Tuple[bool, int]:
        """
        Return (can_deactivate, ongoing_count).
        A cohort can be deactivated ONLY when all students in it have completed
        or withdrawn from the course.
        """
        ongoing = cls.get_ongoing_students_count(cohort)
        return (ongoing == 0, ongoing)
