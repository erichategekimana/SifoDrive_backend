from django.utils import timezone
from rest_framework import serializers

from apps.core.utils import PhoneNumberUtils
from apps.notifications.models import NotificationType, SMSApiClient, SMSNotification


class SMSApiClientSerializer(serializers.ModelSerializer):
    """Admin serializer for viewing & updating external SMS API clients (never exposes key_hash)."""

    sent_today = serializers.SerializerMethodField()

    class Meta:
        model = SMSApiClient
        fields = [
            "id",
            "name",
            "app_slug",
            "description",
            "key_prefix",
            "sender_id_override",
            "daily_limit",
            "rate_limit_per_minute",
            "allow_single_sms",
            "allow_template_sms",
            "allowed_ips",
            "is_active",
            "last_used_at",
            "total_sent_count",
            "sent_today",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "app_slug",
            "key_prefix",
            "last_used_at",
            "total_sent_count",
            "sent_today",
            "created_at",
            "updated_at",
        ]

    def get_sent_today(self, obj: SMSApiClient) -> int:
        annotated = getattr(obj, "_sent_today", None)
        if annotated is not None:
            return annotated
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        return SMSNotification.objects.filter(api_client=obj, created_at__gte=today_start).count()


class SMSApiClientCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    sender_id_override = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    daily_limit = serializers.IntegerField(min_value=1, max_value=100000, default=500)
    rate_limit_per_minute = serializers.IntegerField(min_value=1, max_value=600, default=30)
    allow_single_sms = serializers.BooleanField(default=True)
    allow_template_sms = serializers.BooleanField(default=True)
    allowed_ips = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_name(self, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("App name is required.")
        return cleaned


class ExternalSMSSendSerializer(serializers.Serializer):
    """Payload for POST /api/v1/notifications/external/sms/send/"""

    to = serializers.CharField(max_length=25)
    message = serializers.CharField(max_length=480)
    message_type = serializers.ChoiceField(
        choices=NotificationType.choices,
        default=NotificationType.GENERAL,
        required=False,
    )
    reference = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    idempotency_key = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")

    def validate_to(self, value: str) -> str:
        normalized = PhoneNumberUtils.normalize(value, default_region="RW")
        if not normalized:
            raise serializers.ValidationError("Invalid Rwandan phone number format.")
        return normalized

    def validate_message(self, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("Message cannot be empty.")
        return cleaned


class ExternalSMSTemplateSendSerializer(serializers.Serializer):
    """Payload for POST /api/v1/notifications/external/sms/template/"""

    to = serializers.CharField(max_length=25)
    template_code = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    notification_type = serializers.ChoiceField(
        choices=NotificationType.choices,
        required=False,
    )
    language = serializers.ChoiceField(choices=["rw", "en", "fr"], default="rw", required=False)
    context = serializers.DictField(required=False, default=dict)
    reference = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    idempotency_key = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")

    def validate_to(self, value: str) -> str:
        normalized = PhoneNumberUtils.normalize(value, default_region="RW")
        if not normalized:
            raise serializers.ValidationError("Invalid Rwandan phone number format.")
        return normalized

    def validate(self, attrs):
        if not attrs.get("template_code") and not attrs.get("notification_type"):
            raise serializers.ValidationError(
                {"template_code": "Provide either 'template_code' or 'notification_type'."}
            )
        return attrs
