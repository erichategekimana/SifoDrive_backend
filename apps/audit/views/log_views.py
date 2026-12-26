from datetime import timedelta
from django.utils import timezone
from rest_framework import generics
from rest_framework.views import APIView

from apps.accounts.constants import UserRole
from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import HasRole
from apps.audit.models import AuditLog
from apps.audit.serializers import AuditLogSerializer


class IsAuditViewer(HasRole):
    """Strictly restricts audit logs to SYSTEM_ADMIN and BOARD_REVIEWER."""
    allowed_roles = (UserRole.SYSTEM_ADMIN, UserRole.BOARD_REVIEWER)


class AuditLogListView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /api/v1/audit/logs/

    Paginated, filterable audit log stream.
    Accessible by SYSTEM_ADMIN and BOARD_REVIEWER.

    Query params:
      ?action=NID_ACCESS
      ?severity=CRITICAL
      ?performed_by_id=<uuid>
      ?target_user_id=<uuid>
      ?object_type=BookingOrder
    """

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogSerializer
    filterset_fields = ["action", "severity", "http_method", "object_type"]
    search_fields = [
        "performed_by_id",
        "target_user_id",
        "object_id",
        "request_id",
        "ip_address",
    ]
    ordering_fields = ["timestamp", "severity", "action"]
    ordering = ["-timestamp"]

    def get_queryset(self):
        qs = AuditLog.objects.all()
        params = self.request.query_params
        if uid := params.get("performed_by_id"):
            qs = qs.by_user(uid)
        if uid := params.get("target_user_id"):
            qs = qs.filter(target_user_id=uid)
        if obj_id := params.get("object_id"):
            qs = qs.filter(object_id=obj_id)
        return qs


class AuditLogDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """
    GET /api/v1/audit/logs/<uuid>/
    Retrieve a single audit log entry with hash verification status.
    """

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogSerializer
    queryset = AuditLog.objects.all()
    lookup_field = "id"


class UserAuditTrailView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /api/v1/audit/users/<user_id>/

    Complete audit trail for a specific user — all events performed BY them
    or targeting their account. Used by SYSTEM_ADMIN for compliance investigations.
    """

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogSerializer
    ordering = ["-timestamp"]

    def get_queryset(self):
        user_id = self.kwargs["user_id"]
        return AuditLog.objects.concerning_user(user_id)


class CriticalEventsView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /api/v1/audit/critical/

    Fast-access view for ops monitoring — returns only HIGH and CRITICAL events
    from the last 24 hours by default.
    """

    permission_classes = [IsAuditViewer]
    serializer_class = AuditLogSerializer
    ordering = ["-timestamp"]

    def get_queryset(self):
        since = timezone.now() - timedelta(hours=24)
        return AuditLog.objects.high_and_above().filter(timestamp__gte=since)


class IntegrityStatsView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/audit/integrity/
    Quick integrity summary: how many records pass/fail hash verification
    from the most recent 1000 entries.
    For full check, use: python manage.py verify_audit_integrity
    """

    permission_classes = [IsAuditViewer]

    def get(self, request, *args, **kwargs):
        recent = AuditLog.objects.order_by("-timestamp")[:1000]
        total = len(recent)
        failed = [log for log in recent if log.record_hash and not log.verify_hash()]
        return self.success_response(
            data={
                "checked": total,
                "passed": total - len(failed),
                "failed": len(failed),
                "all_passed": len(failed) == 0,
                "tampered_ids": [str(log.id) for log in failed],
            }
        )
