from __future__ import annotations

from django.db.models import Avg, Count, Q, Sum

from apps.accounts.models import StudentProfile, User
from apps.examinations.models import Certificate, ExamSession
from apps.live_classes.models import ClassAttendance, Cohort
from apps.lms.models import StudentActivitySubmission

from ..timeframe import TimeWindow


def _apply_window(qs, field: str, window: TimeWindow):
    if window.start:
        return qs.filter(**{f"{field}__gte": window.start, f"{field}__lte": window.end})
    return qs.filter(**{f"{field}__lte": window.end})


def get_students_analytics(window: TimeWindow) -> dict:
    total_students = User.objects.filter(role="STUDENT").count()
    new_students = _apply_window(User.objects.filter(role="STUDENT"), "created_at", window).count()

    # Student Exam Sessions
    sess_qs = _apply_window(ExamSession.objects.filter(track="STUDENT"), "created_at", window)
    exam_agg = sess_qs.aggregate(
        total_attempts=Count("id"),
        submitted=Count("id", filter=Q(score__isnull=False)),
        passed_count=Count("id", filter=Q(score__isnull=False, passed=True)),
        failed_count=Count("id", filter=Q(score__isnull=False, passed=False)),
        avg_score=Avg("score", filter=Q(score__isnull=False)),
        avg_integrity=Avg("integrity_score", filter=Q(integrity_score__isnull=False)),
        total_violations=Sum("violation_count"),
        board_review=Count("id", filter=Q(status__in=["SUBMITTED", "BOARD_REVIEW", "FLAGGED"])),
        training_review=Count("id", filter=Q(status="TRAINING_REVIEW")),
        system_review=Count("id", filter=Q(status="SYSTEM_REVIEW")),
        approved=Count("id", filter=Q(status="APPROVED")),
        published=Count("id", filter=Q(status="PUBLISHED")),
        rejected=Count("id", filter=Q(status="REJECTED")),
    )
    submitted = int(exam_agg["submitted"] or 0)
    passed = int(exam_agg["passed_count"] or 0)
    pass_rate = round((passed / submitted) * 100, 1) if submitted > 0 else 0.0

    # Certificates issued in period
    cert_qs = _apply_window(Certificate.objects.all(), "created_at", window)
    certificates_issued = cert_qs.count()

    # LMS Activity Submissions
    sub_qs = _apply_window(StudentActivitySubmission.objects.all(), "created_at", window)
    sub_agg = sub_qs.aggregate(
        total=Count("id"),
        graded=Count("id", filter=Q(score__isnull=False)),
        avg_score=Avg("score", filter=Q(score__isnull=False)),
    )

    # Live Class Attendance
    att_qs = _apply_window(ClassAttendance.objects.all(), "created_at", window)
    att_agg = att_qs.aggregate(
        total=Count("id"),
        present=Count("id", filter=Q(status__iexact="PRESENT")),
        late=Count("id", filter=Q(status__iexact="LATE")),
        absent=Count("id", filter=Q(status__iexact="ABSENT")),
        avg_minutes=Avg("minutes_attended", filter=Q(minutes_attended__isnull=False)),
    )
    att_total = int(att_agg["total"] or 0)
    att_attended = int((att_agg["present"] or 0) + (att_agg["late"] or 0))
    attendance_rate = round((att_attended / att_total) * 100, 1) if att_total > 0 else 0.0

    # Tuition snapshot
    sp_agg = StudentProfile.objects.aggregate(
        paid=Count("id", filter=Q(tuition_payment_status="PAID")),
        conditional=Count("id", filter=Q(tuition_payment_status="CONDITIONAL")),
        unpaid=Count("id", filter=Q(tuition_payment_status="UNPAID") | Q(tuition_payment_status__isnull=True)),
        sponsored=Count("id", filter=Q(tuition_payment_method="SPONSORED")),
    )

    # Top cohorts by exam activity
    cohort_rows = (
        Cohort.objects.annotate(
            exam_count=Count("exam_sessions", filter=Q(exam_sessions__track="STUDENT")),
            submitted_count=Count(
                "exam_sessions",
                filter=Q(exam_sessions__track="STUDENT", exam_sessions__score__isnull=False),
            ),
            passed_count=Count(
                "exam_sessions",
                filter=Q(exam_sessions__track="STUDENT", exam_sessions__passed=True),
            ),
        )
        .order_by("-is_active", "-created_at")[:10]
    )
    cohorts = [
        {
            "id": str(c.id),
            "name": c.name,
            "code": c.code,
            "status": c.status,
            "is_active": c.is_active,
            "exam_count": int(c.exam_count or 0),
            "pass_rate": round(((c.passed_count or 0) / c.submitted_count) * 100, 1)
            if (c.submitted_count or 0) > 0
            else 0.0,
        }
        for c in cohort_rows
    ]

    return {
        "total_students": total_students,
        "new_students": new_students,
        "tuition": {
            "paid": int(sp_agg["paid"] or 0),
            "conditional": int(sp_agg["conditional"] or 0),
            "unpaid": int(sp_agg["unpaid"] or 0),
            "sponsored": int(sp_agg["sponsored"] or 0),
        },
        "exams": {
            "total_attempts": int(exam_agg["total_attempts"] or 0),
            "submitted": submitted,
            "passed": passed,
            "failed": int(exam_agg["failed_count"] or 0),
            "pass_rate": pass_rate,
            "avg_score": round(float(exam_agg["avg_score"] or 0), 1),
            "avg_integrity": round(float(exam_agg["avg_integrity"] or 0), 1),
            "total_violations": int(exam_agg["total_violations"] or 0),
            "certificates_issued": certificates_issued,
            "pipeline": {
                "board_review": int(exam_agg["board_review"] or 0),
                "training_review": int(exam_agg["training_review"] or 0),
                "system_review": int(exam_agg["system_review"] or 0),
                "approved": int(exam_agg["approved"] or 0),
                "published": int(exam_agg["published"] or 0),
                "rejected": int(exam_agg["rejected"] or 0),
            },
        },
        "lms": {
            "submissions_total": int(sub_agg["total"] or 0),
            "submissions_graded": int(sub_agg["graded"] or 0),
            "avg_submission_score": round(float(sub_agg["avg_score"] or 0), 1),
        },
        "attendance": {
            "total_records": att_total,
            "present": int(att_agg["present"] or 0),
            "late": int(att_agg["late"] or 0),
            "absent": int(att_agg["absent"] or 0),
            "attendance_rate": attendance_rate,
            "avg_minutes": round(float(att_agg["avg_minutes"] or 0), 1),
        },
        "cohorts": cohorts,
    }
