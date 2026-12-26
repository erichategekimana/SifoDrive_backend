from rest_framework import serializers

from apps.core.utils import PhoneNumberUtils, redact_otp_in_text
from apps.notifications.models import NotificationType, SMSNotification


class SMSNotificationSerializer(serializers.ModelSerializer):
    """Administrative serializer for reviewing outbound SMS logs and gateway health."""

    phone_obfuscated = serializers.SerializerMethodField()

    class Meta:
        model = SMSNotification
        fields = [
            "id",
            "recipient_phone",
            "phone_obfuscated",
            "message_type",
            "message_body",
            "sender_id",
            "provider",
            "provider_message_id",
            "source_app",
            "external_reference",
            "status",
            "retry_count",
            "error_message",
            "provider_response",
            "sent_at",
            "delivered_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_phone_obfuscated(self, obj: SMSNotification) -> str:
        return PhoneNumberUtils.obfuscate(obj.recipient_phone)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.message_type == NotificationType.OTP:
            data["message_body"] = redact_otp_in_text(data.get("message_body") or "")
            raw_resp = data.get("provider_response")
            if isinstance(raw_resp, dict):
                data["provider_response"] = {
                    k: (redact_otp_in_text(v) if k in ("message", "text", "body") and isinstance(v, str) else v)
                    for k, v in raw_resp.items()
                }
        return data


class DirectSMSRequestSerializer(serializers.Serializer):
    """Payload validation for manual admin SMS test tool."""

    phone_number = serializers.CharField(max_length=25)
    message = serializers.CharField(max_length=480)
    message_type = serializers.ChoiceField(
        choices=NotificationType.choices,
        default=NotificationType.GENERAL,
    )

    def validate_phone_number(self, value):
        normalized = PhoneNumberUtils.normalize(value, default_region="RW")
        if not normalized:
            raise serializers.ValidationError("Invalid Rwandan phone number format.")
        return normalized
