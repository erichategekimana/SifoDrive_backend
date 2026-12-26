import logging
from django.contrib.auth import get_user_model
from apps.accounts.constants import UserRole
from apps.accounts.models import TutorProfile

User = get_user_model()
logger = logging.getLogger(__name__)


class TutorService:
    """Service layer for Tutor and Theoretical Facilitator operations."""

    @classmethod
    def get_or_create_profile(cls, user: User) -> TutorProfile:
        """Retrieve or initialize a TutorProfile for a user with role=TUTOR."""
        if user.role != UserRole.TUTOR:
            raise ValueError("Only users with role TUTOR can have a TutorProfile.")
        
        tutor_code = f"SIFO-TUT-{str(user.id)[:6].upper()}"
        profile, created = TutorProfile.objects.get_or_create(
            user=user,
            defaults={
                "tutor_code": tutor_code,
                "title": "Theory & Practical Driving Instructor",
            },
        )
        return profile

    @classmethod
    def get_tutor_dashboard_stats(cls, user: User) -> dict:
        """
        Aggregate instructor overview metrics:
          - Assigned learners count
          - Cohorts supervised
          - Active Google Meet session status
          - Average student progress rate
        """
        profile = cls.get_or_create_profile(user)
        cohort_students = User.objects.filter(
            enrolled_cohorts__in=user.assigned_cohorts.filter(is_active=True)
        )
        assigned_students_qs = (
            user.tutoring_students.all() | cohort_students
        ).distinct()
        total_students = assigned_students_qs.count()
        active_students = assigned_students_qs.filter(is_active=True).count()

        return {
            "tutor_code": profile.tutor_code,
            "title": profile.title,
            "bio": profile.bio,
            "specialization_categories": profile.specialization_categories,
            "default_meeting_url": profile.default_meeting_url,
            "is_available": profile.is_available_for_tutoring,
            "max_capacity": profile.max_student_capacity,
            "total_students": total_students,
            "active_students": active_students,
            "rating": float(profile.rating),
            "teaching_hours": profile.total_teaching_hours,
        }

    @classmethod
    def get_assigned_students(cls, user: User) -> list[dict]:
        """
        Fetch list of students supervised by this tutor with learning progress details.
        Batch-computes tuition, attendance rate, and foundational completion in ~6 SQL
        queries total instead of O(N) per-student eligibility checks.
        """
        from collections import defaultdict
        from django.db.models import Count, Q
        from django.utils import timezone
        from apps.accounts.models.student import TuitionPaymentStatus
        from apps.live_classes.models import ClassAttendance, Cohort
        from apps.live_classes.models.choices import AttendanceStatus
        from apps.live_classes.services import AttendanceService
        from apps.lms.models import Course, Lesson, StudentProgress
        from apps.payments.models import Transaction

        cohort_students = User.objects.filter(enrolled_cohorts__in=user.assigned_cohorts.filter(is_active=True))
        students = list(
            (user.tutoring_students.all() | cohort_students)
            .distinct()
            .select_related("student_profile")
            .prefetch_related("enrolled_cohorts")
            .order_by("-created_at")
        )
        if not students:
            return []

        student_ids = [s.id for s in students]

        # 1. Batch tuition status
        paid_ids = set()
        need_tx_check = []
        for s in students:
            profile = getattr(s, "student_profile", None)
            if profile and (
                profile.tuition_exempt
                or profile.tuition_payment_status in (TuitionPaymentStatus.PAID, TuitionPaymentStatus.CONDITIONAL)
            ):
                paid_ids.add(s.id)
            else:
                need_tx_check.append(s.id)
        if need_tx_check:
            paid_ids.update(
                Transaction.objects.filter(
                    payer_id__in=need_tx_check,
                    fee_type="STUDENT_TUITION",
                    status="SUCCESSFUL",
                ).values_list("payer_id", flat=True)
            )

        # 2. Batch attendance rates (1 grouped query)
        att_rows = (
            ClassAttendance.objects.filter(student_id__in=student_ids)
            .values("student_id")
            .annotate(
                present=Count("id", filter=Q(status=AttendanceStatus.PRESENT)),
                excused=Count("id", filter=Q(status=AttendanceStatus.EXCUSED)),
                late=Count("id", filter=Q(status=AttendanceStatus.LATE)),
                absent=Count("id", filter=Q(status=AttendanceStatus.ABSENT)),
            )
        )
        attendance_rate_by_student = {
            row["student_id"]: AttendanceService._compute_rate_from_counts(
                row["present"] or 0,
                row["excused"] or 0,
                row["late"] or 0,
                row["absent"] or 0,
            )
            for row in att_rows
        }

        # 3. Batch foundational completion for paid students
        today = timezone.now().date()
        student_started_cohorts = defaultdict(set)
        all_started_cohort_ids = set()
        for s in students:
            if s.id not in paid_ids:
                continue
            for c in s.enrolled_cohorts.all():
                if c.is_active and (c.start_date is None or c.start_date <= today):
                    student_started_cohorts[s.id].add(c.id)
                    all_started_cohort_ids.add(c.id)

        cohort_to_courses = defaultdict(set)
        all_course_ids = set()
        if all_started_cohort_ids:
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

        course_all_lessons = defaultdict(set)
        course_found_lessons = defaultdict(set)
        all_lesson_ids = set()
        if all_course_ids:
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

        student_completed = defaultdict(set)
        if paid_ids and all_lesson_ids:
            for sid, lid in StudentProgress.objects.filter(
                student_id__in=paid_ids,
                lesson_id__in=all_lesson_ids,
                is_completed=True,
            ).values_list("student_id", "lesson_id"):
                student_completed[sid].add(lid)

        results = []
        for s in students:
            profile = getattr(s, "student_profile", None)
            tuition_paid = s.id in paid_ids
            attendance_rate = round(attendance_rate_by_student.get(s.id, 1.0), 4)

            if s.role != UserRole.STUDENT:
                module_completion = 0.0
            elif not tuition_paid:
                module_completion = 1.0  # Matches ProgressService.get_foundational_completion when 0 visible lessons
            else:
                visible_courses = set()
                for cid in student_started_cohorts.get(s.id, ()):
                    visible_courses.update(cohort_to_courses.get(cid, ()))
                total_set = set()
                found_set = set()
                for course_id in visible_courses:
                    total_set.update(course_all_lessons.get(course_id, ()))
                    found_set.update(course_found_lessons.get(course_id, ()))
                target_set = found_set if found_set else total_set
                if not target_set:
                    module_completion = 1.0
                else:
                    done_count = len(student_completed.get(s.id, set()) & target_set)
                    module_completion = round(done_count / len(target_set), 4)

            eligible = tuition_paid and attendance_rate >= 0.75 and module_completion >= 1.0
            active_cohort = next((c for c in s.enrolled_cohorts.all() if c.is_active), None)
            cohort_name = active_cohort.name if active_cohort else "Unassigned"
            cohort_identifier = getattr(active_cohort, "identifier", "") if active_cohort else ""

            results.append({
                "id": str(s.id),
                "full_name": s.full_name,
                "phone_number": s.phone_number,
                "student_id": s.student_id,
                "status": s.status,
                "cohort_name": cohort_name,
                "cohort_identifier": cohort_identifier,
                "license_category": profile.license_category if profile else "B",
                "current_streak_days": profile.current_streak_days if profile else 0,
                "exam_eligible": eligible,
                "attendance_rate": attendance_rate,
                "module_completion": module_completion,
                "profile_photo": s.profile_photo.url if s.profile_photo else None,
            })
        return results

    @classmethod
    def update_tutor_profile(cls, user: User, validated_data: dict) -> TutorProfile:
        """Update instructor details."""
        profile = cls.get_or_create_profile(user)
        for key, val in validated_data.items():
            if hasattr(profile, key):
                setattr(profile, key, val)
        profile.save()
        return profile
