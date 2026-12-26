import logging
from typing import Optional

from django.conf import settings

from apps.core.utils import PhoneNumberUtils, redact_otp_in_text
from apps.notifications.models import (
    Notification,
    NotificationType,
    SMSNotification,
)
from apps.notifications.providers import BaseSMSProvider, SMSDeliveryResult, get_sms_provider

logger = logging.getLogger("apps.notifications.services.sms_service")


class SMSDispatcherService:
    """
    Direct SMS sending, normalization, audit logging, and provider error containment.
    """

    @classmethod
    def send_sms(
        cls,
        phone_number: str,
        message: str,
        message_type: str = NotificationType.GENERAL,
        sender_id: Optional[str] = None,
        parent_notification: Optional[Notification] = None,
        provider_name: Optional[str] = None,
        existing_log: Optional[SMSNotification] = None,
        api_client=None,
        source_app: str = "SifoDrive",
        external_reference: str = "",
        idempotency_key: str = "",
    ) -> SMSDeliveryResult:
        """
        Normalize phone number and dispatch SMS via configured gateway.
        Logs every attempt to the SMSNotification table (or updates `existing_log` in-place on retry).
        """
        normalized_phone = PhoneNumberUtils.normalize(phone_number, default_region="RW")
        if not normalized_phone:
            logger.error("SMS dispatch aborted: invalid phone number '%s'", PhoneNumberUtils.obfuscate(str(phone_number)))
            return SMSDeliveryResult(
                success=False,
                status="FAILED",
                error_message="Invalid phone number for Rwanda.",
            )

        provider: BaseSMSProvider = get_sms_provider(provider_name)
        active_sender = sender_id or getattr(settings, "SMS_SENDER_ID", "PindoTest")

        stored_message = (
            redact_otp_in_text(message)
            if message_type == NotificationType.OTP
            else message
        )

        # 1. Create PENDING audit log record or reuse existing record on retry
        if existing_log is not None:
            sms_log = existing_log
            sms_log.retry_count = (sms_log.retry_count or 0) + 1
            sms_log.sender_id = active_sender
            sms_log.provider = provider.get_provider_name()
            sms_log.status = "PENDING"
            sms_log.save(update_fields=["retry_count", "sender_id", "provider", "status", "updated_at"])
        else:
            sms_log = SMSNotification.objects.create(
                notification=parent_notification,
                api_client=api_client,
                source_app=(source_app or "SifoDrive")[:100],
                external_reference=(external_reference or "")[:120],
                idempotency_key=(idempotency_key or "")[:120],
                recipient_phone=normalized_phone,
                message_type=message_type,
                message_body=stored_message,
                sender_id=active_sender,
                provider=provider.get_provider_name(),
                status="PENDING",
            )

        # 2. Dispatch through provider
        try:
            result = provider.send_sms(
                recipient=normalized_phone,
                message=message,
                sender_id=active_sender,
            )

            stored_raw_response = result.raw_response
            if message_type == NotificationType.OTP and isinstance(stored_raw_response, dict):
                stored_raw_response = {
                    k: (redact_otp_in_text(v) if k in ("message", "text", "body") and isinstance(v, str) else v)
                    for k, v in stored_raw_response.items()
                }

            if result.success:
                sms_log.mark_sent(result.message_id or "", stored_raw_response)
                logger.info(
                    "SMS sent successfully | to=…%s type=%s provider=%s id=%s",
                    normalized_phone[-4:],
                    message_type,
                    provider.get_provider_name(),
                    result.message_id,
                )
            else:
                sms_log.mark_failed(result.error_message or "Provider rejected message", stored_raw_response)
                logger.warning(
                    "SMS delivery failed | to=…%s type=%s provider=%s error=%s",
                    normalized_phone[-4:],
                    message_type,
                    provider.get_provider_name(),
                    result.error_message,
                )
            result.log_id = str(sms_log.id)
            return result

        except Exception as exc:
            logger.error(
                "Unexpected exception during SMS dispatch | to=…%s error=%s",
                normalized_phone[-4:],
                exc,
                exc_info=True,
            )
            sms_log.mark_failed(str(exc))
            return SMSDeliveryResult(
                success=False,
                status="FAILED",
                error_message=str(exc),
                log_id=str(sms_log.id),
            )
