"""
apps/notifications/views/external_views.py
==========================================
External SMS Gateway API for sister Sifo Group applications.
Authenticated via `X-API-Key: sifo_sms_live_...` (or `Authorization: Bearer sifo_sms_live_...`).

Endpoints:
  POST /api/v1/notifications/external/sms/send/       — Send a direct single SMS
  POST /api/v1/notifications/external/sms/template/   — Render & send a managed template SMS
  GET  /api/v1/notifications/external/sms/<uuid:pk>/  — Check status of a message sent by this app
  GET  /api/v1/notifications/external/sms/logs/       — List recent messages sent by this app
"""

from django.core.cache import cache
from django.db.models import F
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.views import APIView

from apps.core.mixins import SuccessResponseMixin
from apps.core.pagination import StandardResultsPagination
from apps.notifications.authentication import HasValidSMSApiClient, SMSApiKeyAuthentication
from apps.notifications.models import (
    NotificationChannel,
    NotificationTemplate,
    NotificationType,
    SMSApiClient,
    SMSNotification,
)
from apps.notifications.serializers import (
    ExternalSMSSendSerializer,
    ExternalSMSTemplateSendSerializer,
    SMSNotificationSerializer,
)
from apps.notifications.services import SMSDispatcherService, TemplateService


def _resolve_idempotency_key(request, validated_data) -> str:
    header_key = (request.META.get("HTTP_IDEMPOTENCY_KEY") or "").strip()
    body_key = (validated_data.get("idempotency_key") or "").strip()
    return (header_key or body_key)[:120]


def _check_client_quotas(client: SMSApiClient):
    """
    Enforce per-minute burst limit (cache) and 24h UTC daily quota (DB).
    Returns (error_code, error_message, http_status) or None when within limits.
    """
    # 1. Per-minute rate limit (atomic counter)
    if client.rate_limit_per_minute:
        minute_bucket = timezone.now().strftime("%Y%m%d%H%M")
        rate_key = f"sms_api_rpm:{client.id}:{minute_bucket}"
        if cache.add(rate_key, 1, timeout=75):
            count_this_min = 1
        else:
            try:
                count_this_min = cache.incr(rate_key)
            except ValueError:
                cache.set(rate_key, 1, timeout=75)
                count_this_min = 1
        if count_this_min > client.rate_limit_per_minute:
            return (
                "RATE_LIMIT_EXCEEDED",
                f"Rate limit exceeded ({client.rate_limit_per_minute} requests/minute).",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )

    # 2. Daily quota
    if client.daily_limit:
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        sent_today = SMSNotification.objects.filter(
            api_client=client,
            created_at__gte=today_start,
        ).count()
        if sent_today >= client.daily_limit:
            return (
                "DAILY_QUOTA_EXCEEDED",
                f"Daily SMS limit reached ({client.daily_limit}/day) for {client.name}.",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )

    return None


def _build_external_receipt(sms_log: SMSNotification, idempotent_replay: bool = False) -> dict:
    return {
        "id": str(sms_log.id),
        "status": sms_log.status,
        "recipient_phone": sms_log.recipient_phone,
        "message_type": sms_log.message_type,
        "sender_id": sms_log.sender_id,
        "provider": sms_log.provider,
        "provider_message_id": sms_log.provider_message_id or None,
        "source_app": sms_log.source_app,
        "external_reference": sms_log.external_reference or None,
        "error_message": sms_log.error_message or None,
        "idempotent_replay": idempotent_replay,
        "sent_at": sms_log.sent_at.isoformat() if sms_log.sent_at else None,
        "created_at": sms_log.created_at.isoformat() if sms_log.created_at else None,
    }


class ExternalSMSSendView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/notifications/external/sms/send/
    Direct single SMS dispatch for authenticated Sifo Group sister apps.
    """

    authentication_classes = [SMSApiKeyAuthentication]
    permission_classes = [HasValidSMSApiClient]

    def post(self, request, *args, **kwargs):
        client: SMSApiClient = request.auth
        if not client.allow_single_sms:
            return self.error_response(
                code="SCOPE_DENIED",
                message="This API key is not authorized for single SMS sends.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        serializer = ExternalSMSSendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        idemp_key = _resolve_idempotency_key(request, data)

        # Idempotency check BEFORE consuming quota
        if idemp_key:
            existing = SMSNotification.objects.filter(
                api_client=client,
                idempotency_key=idemp_key,
            ).first()
            if existing:
                return self.success_response(
                    data=_build_external_receipt(existing, idempotent_replay=True),
                    message="Idempotent replay: returning previously recorded SMS.",
                    status_code=status.HTTP_200_OK,
                )

        quota_err = _check_client_quotas(client)
        if quota_err:
            code, msg, http_status = quota_err
            return self.error_response(code=code, message=msg, status_code=http_status)

        result = SMSDispatcherService.send_sms(
            phone_number=data["to"],
            message=data["message"],
            message_type=data.get("message_type", NotificationType.GENERAL),
            sender_id=client.sender_id_override or None,
            api_client=client,
            source_app=client.name,
            external_reference=data.get("reference", ""),
            idempotency_key=idemp_key,
        )

        SMSApiClient.objects.filter(id=client.id).update(
            last_used_at=timezone.now(),
            total_sent_count=F("total_sent_count") + 1,
        )

        sms_log = SMSNotification.objects.filter(id=result.log_id).first() if result.log_id else None
        receipt = _build_external_receipt(sms_log) if sms_log else {
            "id": result.log_id,
            "status": result.status,
            "error_message": result.error_message,
            "source_app": client.name,
            "idempotent_replay": False,
        }

        if not result.success:
            return self.error_response(
                code="SMS_GATEWAY_REJECTED",
                message=f"SMS gateway rejected message: {result.error_message}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                details=receipt,
            )

        return self.success_response(
            data=receipt,
            message="SMS dispatched successfully.",
            status_code=status.HTTP_201_CREATED,
        )


class ExternalSMSTemplateSendView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/notifications/external/sms/template/
    Render a centrally managed NotificationTemplate and dispatch via SMS.
    """

    authentication_classes = [SMSApiKeyAuthentication]
    permission_classes = [HasValidSMSApiClient]

    def post(self, request, *args, **kwargs):
        client: SMSApiClient = request.auth
        if not client.allow_template_sms:
            return self.error_response(
                code="SCOPE_DENIED",
                message="This API key is not authorized for template SMS sends.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        serializer = ExternalSMSTemplateSendSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        idemp_key = _resolve_idempotency_key(request, data)

        if idemp_key:
            existing = SMSNotification.objects.filter(
                api_client=client,
                idempotency_key=idemp_key,
            ).first()
            if existing:
                return self.success_response(
                    data=_build_external_receipt(existing, idempotent_replay=True),
                    message="Idempotent replay: returning previously recorded SMS.",
                    status_code=status.HTTP_200_OK,
                )

        template_code = (data.get("template_code") or "").strip()
        notif_type = data.get("notification_type")
        lang = data.get("language", "rw")
        ctx = data.get("context") or {}

        if template_code:
            db_tpl = NotificationTemplate.objects.filter(
                template_code=template_code,
                is_deleted=False,
            ).first()
            if not db_tpl:
                return self.error_response(
                    code="TEMPLATE_NOT_FOUND",
                    message=f"SMS template '{template_code}' does not exist.",
                    status_code=status.HTTP_404_NOT_FOUND,
                )
            if not db_tpl.is_active:
                return self.error_response(
                    code="TEMPLATE_DISABLED",
                    message=f"SMS template '{template_code}' is currently paused.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            _, rendered_body = db_tpl.render(ctx)
            effective_type = db_tpl.notification_type
        else:
            if not TemplateService.is_event_sms_enabled(notif_type, language=lang):
                return self.error_response(
                    code="TEMPLATE_DISABLED",
                    message=f"Automated SMS for '{notif_type}' is currently paused.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            _, rendered_body = TemplateService.render(
                notification_type=notif_type,
                channel=NotificationChannel.SMS,
                language=lang,
                context=ctx,
            )
            effective_type = notif_type

        quota_err = _check_client_quotas(client)
        if quota_err:
            code, msg, http_status = quota_err
            return self.error_response(code=code, message=msg, status_code=http_status)

        result = SMSDispatcherService.send_sms(
            phone_number=data["to"],
            message=rendered_body,
            message_type=effective_type,
            sender_id=client.sender_id_override or None,
            api_client=client,
            source_app=client.name,
            external_reference=data.get("reference", ""),
            idempotency_key=idemp_key,
        )

        SMSApiClient.objects.filter(id=client.id).update(
            last_used_at=timezone.now(),
            total_sent_count=F("total_sent_count") + 1,
        )

        sms_log = SMSNotification.objects.filter(id=result.log_id).first() if result.log_id else None
        receipt = _build_external_receipt(sms_log) if sms_log else {
            "id": result.log_id,
            "status": result.status,
            "error_message": result.error_message,
            "source_app": client.name,
            "idempotent_replay": False,
        }

        if not result.success:
            return self.error_response(
                code="SMS_GATEWAY_REJECTED",
                message=f"SMS gateway rejected message: {result.error_message}",
                status_code=status.HTTP_502_BAD_GATEWAY,
                details=receipt,
            )

        return self.success_response(
            data=receipt,
            message="Template SMS dispatched successfully.",
            status_code=status.HTTP_201_CREATED,
        )


class ExternalSMSStatusDetailView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/notifications/external/sms/<uuid:pk>/
    Strictly isolated: only returns logs owned by the authenticating API client.
    """

    authentication_classes = [SMSApiKeyAuthentication]
    permission_classes = [HasValidSMSApiClient]

    def get(self, request, pk, *args, **kwargs):
        client: SMSApiClient = request.auth
        sms_log = SMSNotification.objects.filter(id=pk, api_client=client).first()
        if not sms_log:
            return self.error_response(
                code="NOT_FOUND",
                message="SMS record not found for this API client.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        return self.success_response(data=_build_external_receipt(sms_log))


class ExternalSMSLogListView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /api/v1/notifications/external/sms/logs/
    Paginated history of SMS messages dispatched by the authenticating API client only.
    """

    authentication_classes = [SMSApiKeyAuthentication]
    permission_classes = [HasValidSMSApiClient]
    serializer_class = SMSNotificationSerializer
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        client: SMSApiClient = self.request.auth
        qs = SMSNotification.objects.filter(api_client=client).order_by("-created_at")
        status_param = self.request.query_params.get("status")
        if status_param:
            qs = qs.filter(status=status_param.upper())
        ref = self.request.query_params.get("reference")
        if ref:
            qs = qs.filter(external_reference__icontains=ref)
        return qs
