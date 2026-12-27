from __future__ import annotations

import time
from django.db import connection
from django.db.models import Count, Q
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.notifications.models import SMSNotification

from ..timeframe import TimeWindow


def _apply_window(qs, field: str, window: TimeWindow):
    if window.start:
        return qs.filter(**{f"{field}__gte": window.start, f"{field}__lte": window.end})
    return qs.filter(**{f"{field}__lte": window.end})


def get_operations_analytics(window: TimeWindow) -> dict:
    # 1. Live Database Health Check
    db_ok = True
    db_latency_ms = 0.0
    db_error = ""
    t0 = time.perf_counter()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        db_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    except Exception as exc:
        db_ok = False
        db_error = str(exc)[:200]

    # 2. SMS Delivery Health
    sms_qs = _apply_window(SMSNotification.objects.all(), "created_at", window)
    sms_agg = sms_qs.aggregate(
        total=Count("id"),
        delivered=Count("id", filter=Q(status__in=["DELIVERED", "SENT"])),
        failed=Count("id", filter=Q(status="FAILED")),
        pending=Count("id", filter=Q(status__in=["PENDING", "QUEUED"])),
    )
    sms_total = int(sms_agg["total"] or 0)
    sms_delivered = int(sms_agg["delivered"] or 0)
    sms_delivery_rate = round((sms_delivered / sms_total) * 100, 1) if sms_total > 0 else 0.0

    sms_by_app_rows = (
        sms_qs.values("source_app")
        .annotate(
            total=Count("id"),
            delivered=Count("id", filter=Q(status__in=["DELIVERED", "SENT"])),
            failed=Count("id", filter=Q(status="FAILED")),
        )
        .order_by("-total")
    )
    sms_errors_rows = (
        sms_qs.filter(status="FAILED")
        .exclude(error_message__isnull=True)
        .exclude(error_message="")
        .values("error_message")
        .annotate(count=Count("id"))
        .order_by("-count")[:5]
    )

    # 3. Audit Log, Bugs, Errors & Security Telemetry
    audit_qs = _apply_window(AuditLog.objects.all(), "timestamp", window)
    audit_agg = audit_qs.aggregate(
        total=Count("id"),
        info=Count("id", filter=Q(severity="INFO")),
        warning=Count("id", filter=Q(severity="WARNING")),
        error=Count("id", filter=Q(severity="ERROR")),
        critical=Count("id", filter=Q(severity="CRITICAL")),
    )
    top_actions = list(
        audit_qs.values("action").annotate(count=Count("id")).order_by("-count")[:8]
    )
    recent_alerts = list(
        audit_qs.filter(severity__in=["WARNING", "ERROR", "CRITICAL"])
        .order_by("-timestamp")
        .values("id", "action", "severity", "endpoint", "http_method", "timestamp")[:15]
    )

    return {
        "health": {
            "status": "HEALTHY" if db_ok else "DEGRADED",
            "database_ok": db_ok,
            "database_latency_ms": db_latency_ms,
            "database_error": db_error,
            "checked_at": timezone.now().isoformat(),
        },
        "sms": {
            "total": sms_total,
            "delivered": sms_delivered,
            "failed": int(sms_agg["failed"] or 0),
            "pending": int(sms_agg["pending"] or 0),
            "delivery_rate": sms_delivery_rate,
            "by_app": [
                {
                    "source_app": r["source_app"] or "sifodrive",
                    "total": int(r["total"] or 0),
                    "delivered": int(r["delivered"] or 0),
                    "failed": int(r["failed"] or 0),
                }
                for r in sms_by_app_rows
            ],
            "failure_reasons": [
                {"reason": r["error_message"][:160], "count": int(r["count"])}
                for r in sms_errors_rows
            ],
        },
        "audit": {
            "total": int(audit_agg["total"] or 0),
            "info": int(audit_agg["info"] or 0),
            "warning": int(audit_agg["warning"] or 0),
            "error": int(audit_agg["error"] or 0),
            "critical": int(audit_agg["critical"] or 0),
            "alerts_total": int((audit_agg["warning"] or 0) + (audit_agg["error"] or 0) + (audit_agg["critical"] or 0)),
            "top_actions": [{"action": r["action"], "count": int(r["count"])} for r in top_actions],
            "recent_alerts": [
                {
                    "id": str(r["id"]),
                    "action": r["action"],
                    "severity": r["severity"],
                    "endpoint": r["endpoint"] or "",
                    "http_method": r["http_method"] or "",
                    "timestamp": r["timestamp"].isoformat() if r["timestamp"] else None,
                }
                for r in recent_alerts
            ],
        },
    }
