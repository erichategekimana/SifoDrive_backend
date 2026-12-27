from __future__ import annotations

from collections import defaultdict
from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import TruncDay, TruncMonth, TruncWeek

from apps.accounts.models import AgentCommission, AgentProfile, StudentProfile
from apps.booking.models import BookingApplication, BookingState
from apps.payments.models import Transaction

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


def get_finance_analytics(window: TimeWindow) -> dict:
    # 1. Transactions
    tx_qs = _apply_window(Transaction.objects.all(), "created_at", window)
    prev_tx_qs = _apply_prev_window(Transaction.objects.all(), "created_at", window)

    success_statuses = ["SUCCESSFUL", "SUCCESS", "COMPLETED", "PAID"]
    pending_statuses = ["PENDING", "PROCESSING", "INITIATED"]
    failed_statuses = ["FAILED", "CANCELLED", "EXPIRED", "TIMEOUT", "REFUNDED"]

    tx_agg = tx_qs.aggregate(
        total_count=Count("id"),
        success_count=Count("id", filter=Q(status__in=success_statuses)),
        pending_count=Count("id", filter=Q(status__in=pending_statuses)),
        failed_count=Count("id", filter=Q(status__in=failed_statuses)),
        gross_revenue=Sum("amount", filter=Q(status__in=success_statuses)),
        avg_ticket=Avg("amount", filter=Q(status__in=success_statuses)),
        pending_amount=Sum("amount", filter=Q(status__in=pending_statuses)),
        failed_amount=Sum("amount", filter=Q(status__in=failed_statuses)),
    )
    prev_gross = prev_tx_qs.filter(
        status__in=success_statuses
    ).aggregate(total=Sum("amount"))["total"] or 0

    gross_revenue = int(tx_agg["gross_revenue"] or 0)
    total_count = int(tx_agg["total_count"] or 0)
    success_count = int(tx_agg["success_count"] or 0)
    success_rate = round((success_count / total_count) * 100, 1) if total_count > 0 else 0.0

    # Revenue time series (real DB buckets — no synthetic multipliers)
    trunc = _trunc_fn(window.bucket)
    trend_rows = (
        tx_qs.filter(status__in=success_statuses)
        .annotate(period=trunc("created_at"))
        .values("period")
        .annotate(
            revenue=Sum("amount"),
            count=Count("id"),
            momo=Sum("amount", filter=Q(provider__icontains="MTN") | Q(provider__icontains="MOMO")),
        )
        .order_by("period")
    )
    revenue_trend = [
        {
            "period": bucket_label(r["period"], window.bucket),
            "iso": r["period"].isoformat() if r["period"] else None,
            "revenue": int(r["revenue"] or 0),
            "momo": int(r["momo"] or 0),
            "count": int(r["count"] or 0),
        }
        for r in trend_rows
        if r["period"]
    ]

    # Revenue by fee type (exam purchase, school fee/tuition, booking, etc.)
    fee_rows = (
        tx_qs.filter(status__in=success_statuses)
        .values("fee_type")
        .annotate(amount=Sum("amount"), count=Count("id"))
        .order_by("-amount")
    )
    fee_streams = [
        {
            "key": r["fee_type"] or "OTHER",
            "amount": int(r["amount"] or 0),
            "count": int(r["count"] or 0),
            "percentage": float(round((float(r["amount"] or 0) / gross_revenue) * 100, 1)) if gross_revenue > 0 else 0.0,
        }
        for r in fee_rows
    ]

    # Revenue by payment provider
    provider_rows = (
        tx_qs.values("provider")
        .annotate(
            total_count=Count("id"),
            success_count=Count("id", filter=Q(status__in=success_statuses)),
            amount=Sum("amount", filter=Q(status__in=success_statuses)),
        )
        .order_by("-amount")
    )
    providers = [
        {
            "provider": r["provider"] or "UNKNOWN",
            "amount": int(r["amount"] or 0),
            "total_count": int(r["total_count"] or 0),
            "success_count": int(r["success_count"] or 0),
        }
        for r in provider_rows
    ]

    # 2. Student Tuition & Sponsorship Snapshot
    sp_qs = StudentProfile.objects.all()
    tuition_agg = sp_qs.aggregate(
        total=Count("id"),
        paid=Count("id", filter=Q(tuition_payment_status="PAID")),
        conditional=Count("id", filter=Q(tuition_payment_status="CONDITIONAL")),
        unpaid=Count("id", filter=Q(tuition_payment_status="UNPAID") | Q(tuition_payment_status__isnull=True)),
        exempt=Count("id", filter=Q(tuition_exempt=True)),
        momo=Count("id", filter=Q(tuition_payment_method="MOMO")),
        bank_transfer=Count("id", filter=Q(tuition_payment_method="BANK_TRANSFER")),
        sponsored=Count("id", filter=Q(tuition_payment_method="SPONSORED")),
    )

    # 3. Booking Financial Summary
    bk_qs = _apply_window(BookingApplication.objects.all(), "submitted_at", window)
    bk_agg = bk_qs.aggregate(
        total_count=Count("id"),
        completed_count=Count("id", filter=Q(state=BookingState.COMPLETED)),
        total_value=Sum("price_rwf"),
        completed_value=Sum("price_rwf", filter=Q(state=BookingState.COMPLETED)),
        pending_value=Sum("price_rwf", filter=Q(state__in=[BookingState.PENDING, BookingState.PROCESSING, BookingState.SLOTS_UNAVAILABLE])),
    )

    # 4. Agent Commissions
    comm_qs = _apply_window(AgentCommission.objects.all(), "created_at", window)
    comm_agg = comm_qs.aggregate(
        total_records=Count("id"),
        accrued_rwf=Sum("commission_amount_rwf"),
        paid_rwf=Sum("commission_amount_rwf", filter=Q(status="PAID")),
        unpaid_rwf=Sum("commission_amount_rwf", filter=Q(status__in=["ACCRUED", "PENDING", "APPROVED"])),
        client_volume_rwf=Sum("amount_paid_by_client_rwf"),
    )
    comm_by_service_rows = (
        comm_qs.values("service_type")
        .annotate(
            count=Count("id"),
            commission_rwf=Sum("commission_amount_rwf"),
            client_volume_rwf=Sum("amount_paid_by_client_rwf"),
        )
        .order_by("-commission_rwf")
    )
    agent_balances = AgentProfile.objects.aggregate(
        lifetime_accrued_rwf=Sum("total_accrued_rwf"),
        lifetime_paid_rwf=Sum("total_paid_out_rwf"),
    )

    # Group transaction failure reasons if available
    fail_rows = (
        tx_qs.filter(status__in=failed_statuses)
        .exclude(failed_reason__isnull=True)
        .exclude(failed_reason="")
        .values("failed_reason")
        .annotate(count=Count("id"))
        .order_by("-count")[:5]
    )

    return {
        "gross_revenue_rwf": gross_revenue,
        "previous_revenue_rwf": int(prev_gross),
        "revenue_change_pct": pct_change(gross_revenue, int(prev_gross)),
        "avg_ticket_rwf": int(round(tx_agg["avg_ticket"] or 0)),
        "transactions": {
            "total": total_count,
            "success": success_count,
            "pending": int(tx_agg["pending_count"] or 0),
            "failed": int(tx_agg["failed_count"] or 0),
            "success_rate": success_rate,
            "pending_amount_rwf": int(tx_agg["pending_amount"] or 0),
            "failed_amount_rwf": int(tx_agg["failed_amount"] or 0),
        },
        "revenue_trend": revenue_trend,
        "fee_streams": fee_streams,
        "providers": providers,
        "failure_reasons": [{"reason": r["failed_reason"], "count": int(r["count"])} for r in fail_rows],
        "tuition": {
            "total": int(tuition_agg["total"] or 0),
            "paid": int(tuition_agg["paid"] or 0),
            "conditional": int(tuition_agg["conditional"] or 0),
            "unpaid": int(tuition_agg["unpaid"] or 0),
            "exempt": int(tuition_agg["exempt"] or 0),
            "by_method": {
                "MOMO": int(tuition_agg["momo"] or 0),
                "BANK_TRANSFER": int(tuition_agg["bank_transfer"] or 0),
                "SPONSORED": int(tuition_agg["sponsored"] or 0),
            },
        },
        "bookings": {
            "total_count": int(bk_agg["total_count"] or 0),
            "completed_count": int(bk_agg["completed_count"] or 0),
            "total_value_rwf": int(bk_agg["total_value"] or 0),
            "completed_value_rwf": int(bk_agg["completed_value"] or 0),
            "pending_value_rwf": int(bk_agg["pending_value"] or 0),
        },
        "commissions": {
            "period_records": int(comm_agg["total_records"] or 0),
            "period_accrued_rwf": int(comm_agg["accrued_rwf"] or 0),
            "period_paid_rwf": int(comm_agg["paid_rwf"] or 0),
            "period_unpaid_rwf": int(comm_agg["unpaid_rwf"] or 0),
            "period_client_volume_rwf": int(comm_agg["client_volume_rwf"] or 0),
            "lifetime_accrued_rwf": int(agent_balances["lifetime_accrued_rwf"] or 0),
            "lifetime_paid_rwf": int(agent_balances["lifetime_paid_rwf"] or 0),
            "lifetime_unpaid_rwf": int(
                (agent_balances["lifetime_accrued_rwf"] or 0)
                - (agent_balances["lifetime_paid_rwf"] or 0)
            ),
            "by_service": [
                {
                    "service_type": r["service_type"],
                    "count": int(r["count"] or 0),
                    "commission_rwf": int(r["commission_rwf"] or 0),
                    "client_volume_rwf": int(r["client_volume_rwf"] or 0),
                }
                for r in comm_by_service_rows
            ],
        },
    }
