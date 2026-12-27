"""
apps/payments/views/webhook_views.py
====================================
Production webhook callback endpoints for Mobile Money providers (MTN & Airtel).
Receives asynchronous payment notifications when transactions are completed or failed.
"""
import hmac
import logging
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from django.conf import settings

from apps.core.utils import SecurityUtils
from apps.payments.services.payment_service import PaymentService

logger = logging.getLogger(__name__)

_SENSITIVE_HEADERS = frozenset({
    "authorization",
    "cookie",
    "x-callback-token",
    "x-webhook-signature",
    "x-api-key",
    "ocp-apim-subscription-key",
})


class MTNMomoWebhookView(APIView):
    """
    Receives incoming asynchronous payment notifications from MTN MoMo Collection API.
    Supports both POST and PUT methods as per MTN MoMo specification.
    """
    permission_classes = [AllowAny]
    authentication_classes = []  # Public endpoint called by MTN gateway
    throttle_scope = "momo_webhook"

    def _process_callback(self, request):
        payload = request.data or {}
        headers = request.headers or {}
        query_params = request.query_params or {}

        safe_headers = {
            k: ("[REDACTED]" if k.lower() in _SENSITIVE_HEADERS else v)
            for k, v in headers.items()
        }
        logger.info(
            "Received MTN MoMo callback: Headers=%s, ref=%s, status=%s",
            safe_headers,
            headers.get("X-Reference-Id") or payload.get("referenceId") or payload.get("reference_id"),
            payload.get("status"),
        )

        # Fail-closed webhook authentication in production; verify via header only (constant-time)
        configured_secret = (getattr(settings, "MTN_MOMO", {}).get("WEBHOOK_SECRET") or "").strip()
        if not configured_secret and not settings.DEBUG:
            logger.error("MTN MoMo webhook rejected: MTN_MOMO['WEBHOOK_SECRET'] is not configured.")
            return Response(
                {"error": "Webhook authentication is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if configured_secret:
            sig_header = (headers.get("X-Webhook-Signature") or "").strip()
            token_header = (headers.get("X-Callback-Token") or "").strip()
            authorized = False
            if sig_header:
                authorized = SecurityUtils.verify_webhook_signature(
                    request.body or b"", sig_header, configured_secret
                )
            elif token_header:
                authorized = hmac.compare_digest(token_header, configured_secret)

            if not authorized:
                logger.warning("MTN MoMo webhook rejected: Invalid or missing webhook authentication header.")
                return Response(
                    {"error": "Unauthorized webhook request."},
                    status=status.HTTP_401_UNAUTHORIZED,
                )

        # Process callback (server-to-server MTN MoMo verification enforced inside PaymentService)
        result = PaymentService.handle_momo_webhook(
            payload=payload,
            headers=headers,
            query_params=query_params,
        )

        return Response(
            {
                "status": "RECEIVED",
                "processed": result.get("success", False),
                "reference_id": result.get("reference_id"),
                "payment_status": result.get("payment_status"),
                "message": result.get("message", "Callback processed successfully."),
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request, *args, **kwargs):
        return self._process_callback(request)

    def put(self, request, *args, **kwargs):
        return self._process_callback(request)
