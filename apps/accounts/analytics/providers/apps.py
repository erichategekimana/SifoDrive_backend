from __future__ import annotations

from django.db.models import Avg, Count, Q

from apps.booking.models import BookingApplication, BookingState
from apps.examinations.models import ExamSession
from apps.live_classes.models import Cohort, LiveClass
from apps.lms.models import Announcement, Course, DiscussionTopic
from apps.notifications.models import SMSApiClient

from ..timeframe import TimeWindow


def _apply_window(qs, field: str, window: TimeWindow):
    if window.start:
        return qs.filter(**{f"{field}__gte": window.start, f"{field}__lte": window.end})
    return qs.filter(**{f"{field}__lte": window.end})


def get_apps_analytics(window: TimeWindow) -> dict:
    # 1. Public / Guest Exams (non-student tracks)
    pub_qs = _apply_window(ExamSession.objects.exclude(track="STUDENT"), "created_at", window)
    pub_agg = pub_qs.aggregate(
        total=Count("id"),
        submitted=Count("id", filter=Q(score__isnull=False)),
        passed_count=Count("id", filter=Q(score__isnull=False, passed=True)),
        avg_score=Avg("score", filter=Q(score__isnull=False)),
    )
    pub_submitted = int(pub_agg["submitted"] or 0)
    pub_passed = int(pub_agg["passed_count"] or 0)

    # 2. Irembo Bookings
    bk_qs = _apply_window(BookingApplication.objects.all(), "submitted_at", window)
    bk_agg = bk_qs.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(state=BookingState.PENDING)),
        processing=Count("id", filter=Q(state=BookingState.PROCESSING)),
        slots_unavailable=Count("id", filter=Q(state=BookingState.SLOTS_UNAVAILABLE)),
        completed=Count("id", filter=Q(state=BookingState.COMPLETED)),
        cancelled=Count("id", filter=Q(state=BookingState.CANCELLED)),
    )
    bk_total = int(bk_agg["total"] or 0)
    bk_completed = int(bk_agg["completed"] or 0)

    bk_districts = list(
        bk_qs.exclude(preferred_district__isnull=True)
        .exclude(preferred_district="")
        .values("preferred_district")
        .annotate(count=Count("id"))
        .order_by("-count")[:6]
    )
    bk_categories = list(
        bk_qs.exclude(license_category__isnull=True)
        .exclude(license_category="")
        .values("license_category")
        .annotate(count=Count("id"))
        .order_by("-count")
    )

    # 3. External SMS API Clients (Connected Apps)
    clients_qs = SMSApiClient.objects.all().order_by("-total_sent_count")
    sms_apps = [
        {
            "id": str(c.id),
            "name": c.name,
            "app_slug": c.app_slug,
            "is_active": c.is_active,
            "total_sent_count": int(c.total_sent_count or 0),
            "daily_limit": int(c.daily_limit or 0),
            "last_used_at": c.last_used_at.isoformat() if c.last_used_at else None,
        }
        for c in clients_qs
    ]

    # 4. LMS & Live Classes Content Summary
    courses_total = Course.objects.count()
    cohorts_active = Cohort.objects.filter(is_active=True).count()
    classes_qs = _apply_window(LiveClass.objects.all(), "scheduled_date", window)
    classes_agg = classes_qs.aggregate(
        total=Count("id"),
        completed=Count("id", filter=Q(status__iexact="COMPLETED")),
        scheduled=Count("id", filter=Q(status__iexact="SCHEDULED")),
        cancelled=Count("id", filter=Q(status__iexact="CANCELLED")),
    )
    announcements_count = _apply_window(Announcement.objects.all(), "created_at", window).count()
    discussions_count = _apply_window(DiscussionTopic.objects.all(), "created_at", window).count()

    return {
        "public_exams": {
            "total_attempts": int(pub_agg["total"] or 0),
            "submitted": pub_submitted,
            "passed": pub_passed,
            "pass_rate": round((pub_passed / pub_submitted) * 100, 1) if pub_submitted > 0 else 0.0,
            "avg_score": round(float(pub_agg["avg_score"] or 0), 1),
        },
        "bookings": {
            "total": bk_total,
            "pending": int(bk_agg["pending"] or 0),
            "processing": int(bk_agg["processing"] or 0),
            "slots_unavailable": int(bk_agg["slots_unavailable"] or 0),
            "completed": bk_completed,
            "cancelled": int(bk_agg["cancelled"] or 0),
            "completion_rate": round((bk_completed / bk_total) * 100, 1) if bk_total > 0 else 0.0,
            "by_district": [
                {"district": r["preferred_district"], "count": int(r["count"])}
                for r in bk_districts
            ],
            "by_category": [
                {"category": r["license_category"], "count": int(r["count"])}
                for r in bk_categories
            ],
        },
        "sms_api_clients": {
            "total": len(sms_apps),
            "active": sum(1 for a in sms_apps if a["is_active"]),
            "total_sent": sum(a["total_sent_count"] for a in sms_apps),
            "apps": sms_apps,
        },
        "lms_content": {
            "courses_total": courses_total,
            "active_cohorts": cohorts_active,
            "live_classes_total": int(classes_agg["total"] or 0),
            "live_classes_completed": int(classes_agg["completed"] or 0),
            "live_classes_scheduled": int(classes_agg["scheduled"] or 0),
            "live_classes_cancelled": int(classes_agg["cancelled"] or 0),
            "announcements_count": announcements_count,
            "discussions_count": discussions_count,
        },
    }
