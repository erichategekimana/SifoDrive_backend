from __future__ import annotations

from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek

from apps.accounts.models import EnterpriseRegistration, PublicPageEvent
from apps.examinations.models import ExamSession
from apps.payments.models import Transaction

from ..timeframe import TimeWindow, bucket_label


def _apply_window(qs, field: str, window: TimeWindow):
    if window.start:
        return qs.filter(**{f"{field}__gte": window.start, f"{field}__lte": window.end})
    return qs.filter(**{f"{field}__lte": window.end})


def _trunc_fn(bucket: str):
    if bucket == "day":
        return TruncDay
    if bucket == "week":
        return TruncWeek
    return TruncMonth


def get_public_analytics(window: TimeWindow) -> dict:
    # 1. Cookie-free Anonymous Page Events
    ev_qs = _apply_window(PublicPageEvent.objects.all(), "created_at", window)
    pv_qs = ev_qs.filter(event_type=PublicPageEvent.EventType.PAGE_VIEW)

    total_page_views = pv_qs.count()
    unique_sessions = pv_qs.values("session_key").distinct().count()

    trunc = _trunc_fn(window.bucket)
    trend_rows = (
        pv_qs.annotate(period=trunc("created_at"))
        .values("period")
        .annotate(
            views=Count("id"),
            sessions=Count("session_key", distinct=True),
        )
        .order_by("period")
    )
    visits_trend = [
        {
            "period": bucket_label(r["period"], window.bucket),
            "iso": r["period"].isoformat() if r["period"] else None,
            "views": int(r["views"] or 0),
            "sessions": int(r["sessions"] or 0),
        }
        for r in trend_rows
        if r["period"]
    ]

    top_pages_rows = (
        pv_qs.values("page_path")
        .annotate(
            views=Count("id"),
            sessions=Count("session_key", distinct=True),
        )
        .order_by("-views")[:12]
    )
    top_pages = [
        {
            "page_path": r["page_path"],
            "views": int(r["views"] or 0),
            "sessions": int(r["sessions"] or 0),
        }
        for r in top_pages_rows
    ]

    interactions_rows = (
        ev_qs.filter(
            event_type__in=[
                PublicPageEvent.EventType.TAB_CLICK,
                PublicPageEvent.EventType.CTA_CLICK,
            ]
        )
        .exclude(target_label="")
        .values("target_label", "event_type")
        .annotate(count=Count("id"))
        .order_by("-count")[:12]
    )
    top_interactions = [
        {
            "label": r["target_label"],
            "event_type": r["event_type"],
            "count": int(r["count"] or 0),
        }
        for r in interactions_rows
    ]

    device_rows = (
        pv_qs.values("device_type")
        .annotate(count=Count("id"))
        .order_by("-count")
    )
    by_device = [
        {"device": (r["device_type"] or "desktop").lower(), "count": int(r["count"] or 0)}
        for r in device_rows
    ]

    lang_rows = (
        pv_qs.values("language")
        .annotate(count=Count("id"))
        .order_by("-count")
    )
    by_language = [
        {"language": (r["language"] or "en").lower(), "count": int(r["count"] or 0)}
        for r in lang_rows
    ]

    # 2. Public Exams Bought (Transactions)
    success_statuses = ["SUCCESSFUL", "SUCCESS", "COMPLETED", "PAID"]
    tx_qs = _apply_window(
        Transaction.objects.filter(
            fee_type="PRACTICE_EXAM_CREDITS",
            status__in=success_statuses,
        ),
        "created_at",
        window,
    )
    tx_agg = tx_qs.aggregate(
        purchases_count=Count("id"),
        revenue_rwf=Sum("amount"),
        credits_sold=Sum("credits_added"),
    )

    # 3. Public / Guest Exam Sessions
    pub_qs = _apply_window(ExamSession.objects.exclude(track="STUDENT"), "created_at", window)
    pub_agg = pub_qs.aggregate(
        total_attempts=Count("id"),
        submitted=Count("id", filter=Q(score__isnull=False)),
        passed_count=Count("id", filter=Q(score__isnull=False, passed=True)),
        failed_count=Count("id", filter=Q(score__isnull=False, passed=False)),
        avg_score=Avg("score", filter=Q(score__isnull=False)),
    )
    submitted = int(pub_agg["submitted"] or 0)
    passed = int(pub_agg["passed_count"] or 0)
    pass_rate = round((passed / submitted) * 100, 1) if submitted > 0 else 0.0

    # 4. Partner / Institution Inquiries submitted in period
    inquiries_count = _apply_window(EnterpriseRegistration.objects.all(), "created_at", window).count()

    return {
        "visits": {
            "total_page_views": total_page_views,
            "unique_sessions": unique_sessions,
            "trend": visits_trend,
            "by_device": by_device,
            "by_language": by_language,
        },
        "top_pages": top_pages,
        "top_interactions": top_interactions,
        "exam_purchases": {
            "count": int(tx_agg["purchases_count"] or 0),
            "revenue_rwf": int(tx_agg["revenue_rwf"] or 0),
            "credits_sold": int(tx_agg["credits_sold"] or 0),
        },
        "public_exams": {
            "total_attempts": int(pub_agg["total_attempts"] or 0),
            "submitted": submitted,
            "passed": passed,
            "failed": int(pub_agg["failed_count"] or 0),
            "pass_rate": pass_rate,
            "avg_score": round(float(pub_agg["avg_score"] or 0), 1),
        },
        "inquiries_count": inquiries_count,
    }
