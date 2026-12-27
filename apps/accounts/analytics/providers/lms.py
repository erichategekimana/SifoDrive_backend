from __future__ import annotations

from django.db.models import Avg, Count, Q

from apps.examinations.models import Certificate, ExamSession
from apps.live_classes.models import ClassAttendance, Cohort, LiveClass
from apps.lms.models import (
    Announcement,
    CohortActivity,
    Course,
    CourseGroup,
    DiscussionReply,
    DiscussionTopic,
    Lesson,
    Module,
    StudentActivitySubmission,
)

from ..timeframe import TimeWindow


def _apply_window(qs, field: str, window: TimeWindow):
    if window.start:
        return qs.filter(**{f"{field}__gte": window.start, f"{field}__lte": window.end})
    return qs.filter(**{f"{field}__lte": window.end})


def get_lms_analytics(window: TimeWindow) -> dict:
    # 1. Curriculum Totals
    courses_total = Course.objects.count()
    modules_total = Module.objects.count()
    lessons_total = Lesson.objects.count()
    activities_total = _apply_window(CohortActivity.objects.all(), "created_at", window).count()
    groups_total = CourseGroup.objects.count()
    announcements_count = _apply_window(Announcement.objects.all(), "created_at", window).count()
    discussions_count = _apply_window(DiscussionTopic.objects.all(), "created_at", window).count()
    replies_count = _apply_window(DiscussionReply.objects.all(), "created_at", window).count()

    # 2. Submissions
    sub_qs = _apply_window(StudentActivitySubmission.objects.all(), "created_at", window)
    sub_agg = sub_qs.aggregate(
        total=Count("id"),
        graded=Count("id", filter=Q(score__isnull=False)),
        pending=Count("id", filter=Q(score__isnull=True)),
        avg_score=Avg("score", filter=Q(score__isnull=False)),
    )

    # 3. Live Classes & Attendance
    classes_qs = _apply_window(LiveClass.objects.all(), "scheduled_date", window)
    classes_agg = classes_qs.aggregate(
        total=Count("id"),
        scheduled=Count("id", filter=Q(status__iexact="SCHEDULED")),
        live=Count("id", filter=Q(status__iexact="LIVE") | Q(status__iexact="IN_PROGRESS")),
        completed=Count("id", filter=Q(status__iexact="COMPLETED")),
        cancelled=Count("id", filter=Q(status__iexact="CANCELLED")),
    )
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

    # 4. Exams (Student track) & Certificates
    sess_qs = _apply_window(ExamSession.objects.filter(track="STUDENT"), "created_at", window)
    exam_agg = sess_qs.aggregate(
        total_attempts=Count("id"),
        submitted=Count("id", filter=Q(score__isnull=False)),
        passed_count=Count("id", filter=Q(score__isnull=False, passed=True)),
        failed_count=Count("id", filter=Q(score__isnull=False, passed=False)),
        avg_score=Avg("score", filter=Q(score__isnull=False)),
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
    certificates_issued = _apply_window(Certificate.objects.all(), "created_at", window).count()

    # 5. Cohorts Breakdown
    cohorts_total = Cohort.objects.count()
    cohorts_active = Cohort.objects.filter(is_active=True).count()
    cohort_rows = (
        Cohort.objects.annotate(
            exam_count=Count("exam_sessions", filter=Q(exam_sessions__track="STUDENT"), distinct=True),
            submitted_count=Count(
                "exam_sessions",
                filter=Q(exam_sessions__track="STUDENT", exam_sessions__score__isnull=False),
                distinct=True,
            ),
            passed_count=Count(
                "exam_sessions",
                filter=Q(exam_sessions__track="STUDENT", exam_sessions__passed=True),
                distinct=True,
            ),
            live_class_count=Count("live_classes", distinct=True),
            activity_count=Count("activities", distinct=True),
        )
        .order_by("-is_active", "-created_at")[:15]
    )
    cohorts = [
        {
            "id": str(c.id),
            "name": c.name,
            "code": c.code,
            "status": c.status,
            "is_active": c.is_active,
            "exam_count": int(c.exam_count or 0),
            "submitted_count": int(c.submitted_count or 0),
            "passed_count": int(c.passed_count or 0),
            "pass_rate": round(((c.passed_count or 0) / c.submitted_count) * 100, 1)
            if (c.submitted_count or 0) > 0
            else 0.0,
            "live_class_count": int(c.live_class_count or 0),
            "activity_count": int(c.activity_count or 0),
        }
        for c in cohort_rows
    ]

    # 6. Courses Breakdown
    course_rows = (
        Course.objects.annotate(
            num_modules=Count("modules", distinct=True),
            num_lessons=Count("modules__lessons", distinct=True),
            num_quizzes=Count("quizzes", distinct=True),
            num_activities=Count("cohort_activities", distinct=True),
            num_announcements=Count("announcements", distinct=True),
            num_discussions=Count("discussion_topics", distinct=True),
        )
        .order_by("-created_at")[:15]
    )
    courses = [
        {
            "id": str(c.id),
            "title": c.title,
            "modules": int(c.num_modules or 0),
            "lessons": int(c.num_lessons or 0),
            "quizzes": int(c.num_quizzes or 0),
            "activities": int(c.num_activities or 0),
            "announcements": int(c.num_announcements or 0),
            "discussions": int(c.num_discussions or 0),
        }
        for c in course_rows
    ]

    return {
        "summary": {
            "courses_total": courses_total,
            "modules_total": modules_total,
            "lessons_total": lessons_total,
            "activities_total": activities_total,
            "groups_total": groups_total,
            "announcements_count": announcements_count,
            "discussions_count": discussions_count,
            "replies_count": replies_count,
            "cohorts_total": cohorts_total,
            "cohorts_active": cohorts_active,
        },
        "submissions": {
            "total": int(sub_agg["total"] or 0),
            "graded": int(sub_agg["graded"] or 0),
            "pending": int(sub_agg["pending"] or 0),
            "avg_score": round(float(sub_agg["avg_score"] or 0), 1),
        },
        "live_classes": {
            "total": int(classes_agg["total"] or 0),
            "scheduled": int(classes_agg["scheduled"] or 0),
            "live": int(classes_agg["live"] or 0),
            "completed": int(classes_agg["completed"] or 0),
            "cancelled": int(classes_agg["cancelled"] or 0),
        },
        "attendance": {
            "total_records": att_total,
            "present": int(att_agg["present"] or 0),
            "late": int(att_agg["late"] or 0),
            "absent": int(att_agg["absent"] or 0),
            "attendance_rate": attendance_rate,
            "avg_minutes": round(float(att_agg["avg_minutes"] or 0), 1),
        },
        "exams": {
            "total_attempts": int(exam_agg["total_attempts"] or 0),
            "submitted": submitted,
            "passed": passed,
            "failed": int(exam_agg["failed_count"] or 0),
            "pass_rate": pass_rate,
            "avg_score": round(float(exam_agg["avg_score"] or 0), 1),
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
        "cohorts": cohorts,
        "courses": courses,
    }
