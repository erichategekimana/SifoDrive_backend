from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone
from rest_framework import generics
from rest_framework.pagination import PageNumberPagination
from rest_framework.views import APIView

from apps.accounts.constants import UserRole
from apps.accounts.models import User
from apps.audit.models import AuditAction, AuditLog
from apps.audit.serializers.audit_serializers import (
    AuditLogDetailSerializer,
    AuditLogListSerializer,
    build_user_lookup,
)
from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import HasRole


class IsAuditViewer(HasRole):
    """Restricts audit logs to SYSTEM_ADMIN and BOARD_REVIEWER."""
    allowed_roles = (UserRole.SYSTEM_ADMIN, UserRole.BOARD_REVIEWER)


class AuditPagination(PageNumberPagination):
    page_size = 25
    page_size_query_param = "page_size"
    max_page_size = 100


class _BatchedAuditListMixin:
    """Injects a single batched phone/role lookup map per page (zero N+1)."""

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = list(page) if page is not None else list(queryset)
        user_map = build_user_lookup(items)
        serializer = self.get_serializer(
            items,
            many=True,
            context={**self.get_serializer_context(), "user_map": user_map},
        )
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return self.success_response(data=serializer.data)


class AuditLogListView(_BatchedAuditListMixin, SuccessResponseMixin, generics.ListAPIView):
    """
    GET /api/v1/audit/logs/

    Optimized, paginated audit log stream answering What happened & Who did it.
    Query params:
      - include_reads: false (default) hides auto_logged GET access noise
      - search: phone number, action, endpoint, or object_id
      - action: exact AuditAction code
      - severity: CRITICAL | HIGH | MEDIUM | LOW
      - actor_id: UUID
      - date_from / date_to: YYYY-MM-DD
      - page / page_size (default 25, max 100)
    """

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogListSerializer
    pagination_class = AuditPagination
    ordering = ["-timestamp"]

    def get_queryset(self):
        qs = AuditLog.objects.only(
            "id",
            "timestamp",
            "action",
            "severity",
            "performed_by_id",
            "performed_by_phone",
            "target_user_id",
            "object_type",
            "object_id",
            "http_method",
            "endpoint",
        ).order_by("-timestamp")

        params = self.request.query_params

        # Hide noisy auto-logged GET reads by default
        include_reads = str(params.get("include_reads", "false")).lower() in ("true", "1", "yes")
        if not include_reads:
            qs = qs.exclude(http_method="GET", context__auto_logged=True)

        if action := (params.get("action") or "").strip():
            if action.upper() != "ALL":
                qs = qs.filter(action=action.upper())

        if severity := (params.get("severity") or "").strip():
            if severity.upper() != "ALL":
                qs = qs.filter(severity=severity.upper())

        if actor_id := (params.get("actor_id") or "").strip():
            qs = qs.filter(performed_by_id=actor_id)

        if target_id := (params.get("target_user_id") or "").strip():
            qs = qs.filter(target_user_id=target_id)

        if obj_id := (params.get("object_id") or "").strip():
            qs = qs.filter(object_id=obj_id)

        if df := (params.get("date_from") or "").strip():
            try:
                d = date.fromisoformat(df[:10])
                qs = qs.filter(timestamp__gte=timezone.make_aware(datetime.combine(d, time.min)))
            except ValueError:
                pass

        if dt := (params.get("date_to") or "").strip():
            try:
                d = date.fromisoformat(dt[:10])
                qs = qs.filter(timestamp__lte=timezone.make_aware(datetime.combine(d, time.max)))
            except ValueError:
                pass

        if search := (params.get("search") or "").strip():
            matched_user_ids = list(
                User.objects.filter(phone_number__icontains=search).values_list("id", flat=True)[:50]
            )
            q_filter = (
                Q(action__icontains=search)
                | Q(endpoint__icontains=search)
                | Q(object_id__icontains=search)
                | Q(performed_by_phone__icontains=search)
            )
            if matched_user_ids:
                q_filter |= Q(performed_by_id__in=matched_user_ids) | Q(target_user_id__in=matched_user_ids)
            qs = qs.filter(q_filter)

        return qs


class AuditLogDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """GET /api/v1/audit/logs/<uuid>/ — full detail + hash verification for a single record."""

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogDetailSerializer
    queryset = AuditLog.objects.all()
    lookup_field = "id"

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        user_map = build_user_lookup([instance])
        serializer = self.get_serializer(
            instance,
            context={**self.get_serializer_context(), "user_map": user_map},
        )
        return self.success_response(data=serializer.data)


class UserAuditTrailView(_BatchedAuditListMixin, SuccessResponseMixin, generics.ListAPIView):
    """GET /api/v1/audit/users/<user_id>/ — events by or targeting a user."""

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogListSerializer
    pagination_class = AuditPagination
    ordering = ["-timestamp"]

    def get_queryset(self):
        return AuditLog.objects.concerning_user(self.kwargs["user_id"])


class CriticalEventsView(_BatchedAuditListMixin, SuccessResponseMixin, generics.ListAPIView):
    """GET /api/v1/audit/critical/ — HIGH & CRITICAL events (last 24h, excluding auto GET noise)."""

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogListSerializer
    pagination_class = AuditPagination
    ordering = ["-timestamp"]

    def get_queryset(self):
        since = timezone.now() - timedelta(hours=24)
        return (
            AuditLog.objects.high_and_above()
            .filter(timestamp__gte=since)
            .exclude(http_method="GET", context__auto_logged=True)
        )


class IntegrityStatsView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/audit/integrity/
    Verifies HMAC hashes for the most recent 1,000 audit entries.
    Returns consistent status fields so UI never shows contradictory badges.
    """

    permission_classes = [IsAuditViewer]

    def get(self, request, *args, **kwargs):
        recent = list(AuditLog.objects.order_by("-timestamp")[:1000])
        total = len(recent)
        failed = [log for log in recent if log.record_hash and not log.verify_hash()]
        tampered_count = len(failed)
        return self.success_response(
            data={
                "status": "INTACT" if tampered_count == 0 else "TAMPERED",
                "checked": total,
                "total_records": total,
                "passed": total - tampered_count,
                "failed": tampered_count,
                "tampered_count": tampered_count,
                "all_passed": tampered_count == 0,
                "verified_at": timezone.now().isoformat(),
                "actions": [{"value": c[0], "label": c[0].replace("_", " ").title()} for c in AuditAction.choices],
            }
        )
