"""
apps/notifications/providers/console.py
=======================================
Console/Mock SMS provider for local development, CI pipelines, and unit tests.
Outputs formatted SMS message blocks to Python logging and returns simulated success.
"""

import logging
import uuid
from django.conf import settings
from apps.core.utils import PhoneNumberUtils, redact_otp_in_text
from apps.notifications.providers.base import BaseSMSProvider, SMSDeliveryResult

logger = logging.getLogger("apps.notifications.sms.console")


class ConsoleSMSProvider(BaseSMSProvider):
    """Logs SMS content directly to console/logger without external network calls."""

    def get_provider_name(self) -> str:
        return "CONSOLE_MOCK"

    def send_sms(
        self,
        recipient: str,
        message: str,
        sender_id: str = "SIFO_DRIVE",
    ) -> SMSDeliveryResult:
        simulated_id = f"mock-sms-{uuid.uuid4().hex[:12]}"
        display_body = message if settings.DEBUG else redact_otp_in_text(message)
        display_recipient = recipient if settings.DEBUG else PhoneNumberUtils.obfuscate(recipient)

        logger.info(
            "\n"
            "┌──────────────────────────────────────────────────────────\n"
            "│ 📱 [CONSOLE SMS DISPATCH]\n"
            "│ From:      %s\n"
            "│ To:        %s\n"
            "│ ID:        %s\n"
            "│ Body:      %s\n"
            "└──────────────────────────────────────────────────────────",
            sender_id,
            display_recipient,
            simulated_id,
            display_body,
        )

        return SMSDeliveryResult(
            success=True,
            message_id=simulated_id,
            status="SENT",
            raw_response={
                "provider": "console",
                "recipient": PhoneNumberUtils.obfuscate(recipient),
                "sender_id": sender_id,
            },
        )
