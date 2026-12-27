from __future__ import annotations

from django.db.models import Count, Q
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek

from apps.accounts.models import AgentProfile, EnterpriseRegistration, User

from ..timeframe import TimeWindow, bucket_label, pct_change


def _apply_window(qs, field: str, window: TimeWindow):
    if window.start:
        return qs.filter(**{f"{field}__gte": window.start, f"{field}__lte": window.end})
    return qs.filter(**{f"{field}__lte": window.end})


def _apply_prev_window(qs, field: str, window: TimeWindow):
    if not window.previous_start or not window.previous_end:
        return qs.none()
    return qs.filter(**{f"{field}__gte": window.previous_start, f"{field}__lte": window.previous_end})


def _trunc_fn(bucket: str):
    if bucket == "day":
        return TruncDay
    if bucket == "week":
        return TruncWeek
    return TruncMonth


def get_users_analytics(window: TimeWindow) -> dict:
    all_users = User.objects.all()
    total_users = all_users.count()
    period_users = _apply_window(all_users, "created_at", window)
    new_users = period_users.count()
    prev_new_users = _apply_prev_window(all_users, "created_at", window).count()

    role_rows = all_users.values("role").annotate(count=Count("id")).order_by("-count")
    by_role = [{"role": r["role"] or "UNKNOWN", "count": int(r["count"])} for r in role_rows]

    status_rows = all_users.values("status").annotate(count=Count("id")).order_by("-count")
    by_status = [{"status": r["status"] or "UNKNOWN", "count": int(r["count"])} for r in status_rows]

    tfa_enabled = all_users.filter(two_factor_enabled=True).count()
    tfa_rate = round((tfa_enabled / total_users) * 100, 1) if total_users > 0 else 0.0

    trunc = _trunc_fn(window.bucket)
    trend_rows = (
        period_users.annotate(period=trunc("created_at"))
        .values("period")
        .annotate(count=Count("id"))
        .order_by("period")
    )
    signup_trend = [
        {
            "period": bucket_label(r["period"], window.bucket),
            "iso": r["period"].isoformat() if r["period"] else None,
            "count": int(r["count"] or 0),
        }
        for r in trend_rows
        if r["period"]
    ]

    # Institutions & Agents overview
    inst_agg = EnterpriseRegistration.objects.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status="PENDING")),
        approved=Count("id", filter=Q(status="APPROVED")),
        rejected=Count("id", filter=Q(status="REJECTED")),
    )
    agent_agg = AgentProfile.objects.aggregate(
        total=Count("id"),
        approved=Count("id", filter=Q(is_approved=True)),
        pending=Count("id", filter=Q(is_approved=False)),
    )

    return {
        "total_users": total_users,
        "new_users": new_users,
        "previous_new_users": prev_new_users,
        "new_users_change_pct": pct_change(new_users, prev_new_users),
        "by_role": by_role,
        "by_status": by_status,
        "two_factor": {
            "enabled": tfa_enabled,
            "rate": tfa_rate,
        },
        "signup_trend": signup_trend,
        "institutions": {
            "total": int(inst_agg["total"] or 0),
            "pending": int(inst_agg["pending"] or 0),
            "approved": int(inst_agg["approved"] or 0),
            "rejected": int(inst_agg["rejected"] or 0),
        },
        "agents": {
            "total": int(agent_agg["total"] or 0),
            "approved": int(agent_agg["approved"] or 0),
            "pending": int(agent_agg["pending"] or 0),
        },
    }
