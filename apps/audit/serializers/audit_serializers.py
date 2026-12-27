from rest_framework import serializers as drf_serializers

from apps.accounts.models import User
from apps.audit.models import AuditLog

ACTION_SUMMARIES: dict[str, str] = {
    "ADMIN_LOGIN": "Signed in to admin console",
    "ADMIN_LOGOUT": "Signed out of admin console",
    "LOGIN": "Signed in",
    "LOGOUT": "Signed out",
    "LOGIN_FAILED": "Failed sign-in attempt",
    "PASSWORD_RESET": "Reset account password",
    "PASSWORD_CHANGED": "Changed account password",
    "USER_CREATED": "Created user account",
    "USER_ROLE_CHANGED": "Changed user role",
    "USER_STATUS_CHANGED": "Updated account status",
    "CONSENT_TOS": "Accepted Terms of Service",
    "CONSENT_PRIVACY": "Accepted Privacy Policy",
    "PII_EXPORT": "Exported personal data",
    "NID_ACCESS": "Viewed National ID",
    "NID_WRITE": "Updated National ID",
    "NID_PURGED": "Purged expired National ID",
    "DATA_RETENTION_RUN": "Ran data retention / erasure action",
    "SYSTEM_CONFIG": "Updated system or schedule configuration",
    "CONTENT_PUBLISHED": "Updated LMS course content",
    "QUESTION_CREATED": "Updated question bank",
    "COHORT_ASSIGNED": "Assigned student to cohort",
    "BOOKING_CREATED": "Submitted booking application",
    "BOOKING_LOCKED": "Assigned booking to agent",
    "BOOKING_CONFIRMED": "Completed booking with Irembo reference",
    "BOOKING_STATE_CHANGED": "Updated booking status",
    "BOOKING_ACCESSED": "Updated booking record",
    "EXAM_STARTED": "Started exam session",
    "EXAM_SUBMITTED": "Submitted exam session",
    "EXAM_CERTIFIED": "Approved/certified exam session",
    "EXAM_REJECTED": "Rejected exam session",
    "PAYMENT_COMPLETED": "Completed payment",
    "PAYMENT_FAILED": "Payment failed",
}


def build_user_lookup(logs) -> dict[str, dict[str, str]]:
    """
    Single batched lookup returning phone + role ONLY (no names) for all actor
    and target UUIDs on the current page. Zero N+1 queries.
    """
    ids: set[str] = set()
    for log in logs:
        if log.performed_by_id:
            ids.add(str(log.performed_by_id))
        if log.target_user_id:
            ids.add(str(log.target_user_id))
    if not ids:
        return {}

    users = User.objects.filter(id__in=list(ids)).only("id", "phone_number", "role")
    return {
        str(u.id): {
            "phone": u.phone_number or "",
            "role": u.role or "",
        }
        for u in users
    }


def _humanize_action(action: str) -> str:
    if action in ACTION_SUMMARIES:
        return ACTION_SUMMARIES[action]
    return (action or "").replace("_", " ").capitalize()


class AuditLogListSerializer(drf_serializers.ModelSerializer):
    """Lightweight list serializer: phone + role + summary, zero per-row HMAC overhead."""

    created_at = drf_serializers.DateTimeField(source="timestamp", read_only=True)
    actor_phone = drf_serializers.SerializerMethodField()
    actor_role = drf_serializers.SerializerMethodField()
    target_phone = drf_serializers.SerializerMethodField()
    target_role = drf_serializers.SerializerMethodField()
    summary = drf_serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = [
            "id",
            "timestamp",
            "created_at",
            "action",
            "summary",
            "severity",
            "performed_by_id",
            "actor_phone",
            "actor_role",
            "target_user_id",
            "target_phone",
            "target_role",
            "object_type",
            "object_id",
            "http_method",
            "endpoint",
        ]
        read_only_fields = fields

    def _lookup(self, user_id) -> dict[str, str]:
        if not user_id:
            return {}
        user_map = self.context.get("user_map") or {}
        return user_map.get(str(user_id), {})

    def get_actor_phone(self, obj) -> str | None:
        if not obj.performed_by_id:
            return None
        info = self._lookup(obj.performed_by_id)
        return info.get("phone") or obj.performed_by_phone or None

    def get_actor_role(self, obj) -> str | None:
        if not obj.performed_by_id:
            return None
        return self._lookup(obj.performed_by_id).get("role") or None

    def get_target_phone(self, obj) -> str | None:
        if not obj.target_user_id:
            return None
        return self._lookup(obj.target_user_id).get("phone") or None

    def get_target_role(self, obj) -> str | None:
        if not obj.target_user_id:
            return None
        return self._lookup(obj.target_user_id).get("role") or None

    def get_summary(self, obj) -> str:
        return _humanize_action(obj.action)


class AuditLogDetailSerializer(AuditLogListSerializer):
    """Full single-record serializer including context JSON and hash verification."""

    hash_valid = drf_serializers.SerializerMethodField()

    class Meta(AuditLogListSerializer.Meta):
        fields = AuditLogListSerializer.Meta.fields + [
            "ip_address",
            "user_agent",
            "request_id",
            "context",
            "record_hash",
            "hash_valid",
        ]
        read_only_fields = fields

    def get_hash_valid(self, obj) -> bool | None:
        if not obj.record_hash:
            return None
        return obj.verify_hash()


# Backward compatibility alias
AuditLogSerializer = AuditLogDetailSerializer
