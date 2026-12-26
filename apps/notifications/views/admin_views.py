from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.core.mixins import SuccessResponseMixin
from apps.core.pagination import StandardResultsPagination
from apps.core.permissions import IsSystemAdmin
from apps.notifications.models import (
    NotificationChannel,
    NotificationTemplate,
    NotificationType,
    SMSApiClient,
    SMSNotification,
)
from apps.notifications.serializers import (
    BroadcastNotificationSerializer,
    DirectSMSRequestSerializer,
    NotificationTemplateSerializer,
    SMSApiClientCreateSerializer,
    SMSApiClientSerializer,
    SMSNotificationSerializer,
)
from apps.notifications.services import SMSDispatcherService, TemplateService


class AdminSMSLogListView(SuccessResponseMixin, generics.ListAPIView):
    """
    Admin audit view for SMS transmission logs.
    Restricted to System Administrators to protect sensitive OTP payloads.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]
    serializer_class = SMSNotificationSerializer
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        qs = SMSNotification.objects.all().order_by("-created_at")
        phone = self.request.query_params.get("phone")
        if phone:
            qs = qs.filter(recipient_phone__icontains=phone)

        msg_status = self.request.query_params.get("status")
        if msg_status:
            qs = qs.filter(status=msg_status.upper())

        provider = self.request.query_params.get("provider")
        if provider:
            qs = qs.filter(provider__iexact=provider)

        msg_type = self.request.query_params.get("type")
        if msg_type:
            qs = qs.filter(message_type=msg_type.upper())

        source_app = self.request.query_params.get("source_app")
        if source_app:
            qs = qs.filter(source_app__iexact=source_app)

        return qs


class AdminSMSLogDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """
    Detailed view of a single SMS transmission attempt.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]
    serializer_class = SMSNotificationSerializer
    queryset = SMSNotification.objects.all()


class AdminTemplateListCreateView(SuccessResponseMixin, generics.ListCreateAPIView):
    """
    List and create message templates.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]
    serializer_class = NotificationTemplateSerializer
    queryset = NotificationTemplate.objects.all().order_by("template_code", "language")


class AdminTemplateDetailView(SuccessResponseMixin, generics.RetrieveUpdateDestroyAPIView):
    """
    Retrieve, update or delete a message template.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]
    serializer_class = NotificationTemplateSerializer
    queryset = NotificationTemplate.objects.all()


class AdminTemplateSeedDefaultsView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/notifications/admin/templates/seed-defaults/
    Idempotently seeds built-in bilingual SMS templates without overwriting admin edits.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def post(self, request, *args, **kwargs):
        stats = TemplateService.seed_default_templates()
        templates = NotificationTemplate.objects.all().order_by("template_code", "language")
        return self.success_response(
            data={
                "stats": stats,
                "templates": NotificationTemplateSerializer(templates, many=True).data,
            },
            message=f"Synced SMS templates ({stats['created']} added, {stats['existing']} existing).",
        )


class AdminBroadcastView(SuccessResponseMixin, APIView):
    """
    Administrative mass announcement dispatcher.
    Supports role-based, cohort-based, or platform-wide broadcasts via SMS and In-App.
    Requires System Administrator privileges.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def post(self, request, *args, **kwargs):
        serializer = BroadcastNotificationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        audience = data.get("audience", "ALL").upper()
        cohort_id = data.get("cohort_id")
        target_role = data.get("target_role")
        channel = data.get("channel", NotificationChannel.SMS)

        from apps.accounts.models import User
        from apps.notifications.tasks import send_bulk_notification_task

        if audience == "COHORT":
            if not cohort_id:
                return self.error_response(
                    code="COHORT_REQUIRED",
                    message="Please select a target cohort for a cohort broadcast.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            from apps.live_classes.models import Cohort
            try:
                cohort = Cohort.objects.get(id=cohort_id, is_deleted=False)
                users = cohort.students.filter(is_active=True)
            except (Cohort.DoesNotExist, ValueError, TypeError):
                return self.error_response(
                    code="COHORT_NOT_FOUND",
                    message="Selected cohort does not exist.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
        elif audience == "STUDENTS" or target_role == "STUDENT":
            users = User.objects.filter(role="STUDENT", is_active=True)
        elif audience == "GUESTS" or target_role == "GUEST":
            users = User.objects.filter(role="GUEST", is_active=True)
        elif audience == "TUTORS" or target_role == "TUTOR":
            users = User.objects.filter(role="TUTOR", is_active=True)
        elif target_role:
            users = User.objects.filter(role=target_role, is_active=True)
        else:
            users = User.objects.filter(is_active=True)

        if channel == NotificationChannel.SMS:
            users = (
                users.exclude(phone_number__isnull=True)
                .exclude(phone_number="")
                .exclude(notification_preferences__sms_enabled=False)
            )

        recipient_ids = list(users.values_list("id", flat=True))
        recipient_count = len(recipient_ids)

        if recipient_count > 0:
            send_bulk_notification_task.delay(
                recipient_ids=[str(uid) for uid in recipient_ids],
                title=data["title"],
                body=data["body"],
                title_rw=data.get("title_rw", ""),
                body_rw=data.get("body_rw", ""),
                channel=channel,
                priority=data["priority"],
                action_url=data.get("action_url", ""),
            )

        return self.accepted_response(
            data={"queued_recipients": recipient_count, "audience": audience, "channel": channel},
            message=f"Broadcast queued for {recipient_count} recipients.",
        )


class AdminTestSMSView(SuccessResponseMixin, APIView):
    """
    Direct single SMS dispatch endpoint to send messages via Rwanda gateway (Pindo).
    Restricted to System Administrators.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def post(self, request, *args, **kwargs):
        serializer = DirectSMSRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        result = SMSDispatcherService.send_sms(
            phone_number=data["phone_number"],
            message=data["message"],
            message_type=data.get("message_type", NotificationType.GENERAL),
        )

        receipt = {
            "success": result.success,
            "message_id": result.message_id,
            "status": result.status,
            "error_message": result.error_message,
            "raw_response": result.raw_response,
        }

        if not result.success:
            return self.error_response(
                code="SMS_GATEWAY_REJECTED",
                message=f"SMS gateway returned error: {result.error_message}",
                status_code=status.HTTP_400_BAD_REQUEST,
                details=receipt,
            )

        return self.success_response(
            data=receipt,
            message="SMS message dispatched successfully.",
            status_code=status.HTTP_200_OK,
        )


class AdminGatewayStatusView(SuccessResponseMixin, APIView):
    """
    Operational diagnostic endpoint to check SMS gateway connectivity.
    Restricted to System Administrators.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def get(self, request, *args, **kwargs):
        from apps.notifications.providers import get_sms_provider
        provider = get_sms_provider()
        if hasattr(provider, "check_gateway_connectivity"):
            diag = provider.check_gateway_connectivity()
        else:
            diag = {
                "connected": True,
                "token_configured": True,
                "provider": provider.get_provider_name(),
                "endpoint": getattr(settings, "SMS_GATEWAY_URL", "") or "console://stdout",
                "send_endpoint": getattr(settings, "SMS_GATEWAY_URL", "") or "console://stdout",
                "sender_id": getattr(settings, "SMS_SENDER_ID", ""),
            }
        return self.success_response(data=diag, message="SMS Gateway status retrieved.")


class AdminSMSRetryView(SuccessResponseMixin, APIView):
    """
    Retry sending a previously failed or pending SMS from the audit log in-place (no duplicate rows).
    Restricted to System Administrators.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def post(self, request, pk, *args, **kwargs):
        try:
            sms_log = SMSNotification.objects.get(id=pk)
        except SMSNotification.DoesNotExist:
            return self.error_response(code="NOT_FOUND", message="SMS log record not found.", status_code=status.HTTP_404_NOT_FOUND)

        result = SMSDispatcherService.send_sms(
            phone_number=sms_log.recipient_phone,
            message=sms_log.message_body,
            message_type=sms_log.message_type,
            parent_notification=sms_log.notification,
            existing_log=sms_log,
        )

        sms_log.refresh_from_db()
        serialized = SMSNotificationSerializer(sms_log).data

        if not result.success:
            return self.error_response(
                code="SMS_RETRY_FAILED",
                message=f"SMS retry failed: {result.error_message}",
                status_code=status.HTTP_400_BAD_REQUEST,
                details=serialized,
            )

        return self.success_response(
            data=serialized,
            message="SMS retry dispatched successfully.",
            status_code=status.HTTP_200_OK,
        )


class AdminSMSApiClientListCreateView(SuccessResponseMixin, APIView):
    """
    GET  /api/v1/notifications/admin/api-keys/ — List connected Sifo Group apps & quotas
    POST /api/v1/notifications/admin/api-keys/ — Create a new API key (plaintext returned ONCE)
    """

    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def get(self, request, *args, **kwargs):
        today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        clients = (
            SMSApiClient.objects.filter(is_deleted=False)
            .annotate(_sent_today=Count("sms_logs", filter=Q(sms_logs__created_at__gte=today_start)))
            .order_by("-created_at")
        )
        return self.success_response(data=SMSApiClientSerializer(clients, many=True).data)

    def post(self, request, *args, **kwargs):
        serializer = SMSApiClientCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        raw_key, key_prefix, key_hash = SMSApiClient.generate_key_pair()
        client = SMSApiClient.objects.create(
            name=data["name"],
            app_slug=SMSApiClient.generate_unique_slug(data["name"]),
            description=data.get("description", ""),
            key_prefix=key_prefix,
            key_hash=key_hash,
            sender_id_override=data.get("sender_id_override", "").strip(),
            daily_limit=data["daily_limit"],
            rate_limit_per_minute=data["rate_limit_per_minute"],
            allow_single_sms=data["allow_single_sms"],
            allow_template_sms=data["allow_template_sms"],
            allowed_ips=data.get("allowed_ips", "").strip(),
            created_by=request.user,
        )

        payload = dict(SMSApiClientSerializer(client).data)
        payload["api_key"] = raw_key
        return self.success_response(
            data=payload,
            message="SMS API key created. Copy it now — it will not be shown again.",
            status_code=status.HTTP_201_CREATED,
        )


class AdminSMSApiClientDetailView(SuccessResponseMixin, APIView):
    """
    PATCH  /api/v1/notifications/admin/api-keys/<uuid:pk>/ — Update limits, sender override, or pause/enable
    DELETE /api/v1/notifications/admin/api-keys/<uuid:pk>/ — Revoke & soft-delete API key
    """

    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def patch(self, request, pk, *args, **kwargs):
        client = SMSApiClient.objects.filter(id=pk, is_deleted=False).first()
        if not client:
            return self.error_response(
                code="NOT_FOUND",
                message="SMS API client not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        serializer = SMSApiClientSerializer(client, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(
            data=serializer.data,
            message="SMS API client updated.",
        )

    def delete(self, request, pk, *args, **kwargs):
        client = SMSApiClient.objects.filter(id=pk, is_deleted=False).first()
        if not client:
            return self.error_response(
                code="NOT_FOUND",
                message="SMS API client not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        client.is_active = False
        client.save(update_fields=["is_active", "updated_at"])
        client.delete(deleted_by=request.user)
        return self.success_response(message="SMS API key revoked and deleted.")


class AdminSMSApiClientRotateKeyView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/notifications/admin/api-keys/<uuid:pk>/rotate/
    Immediately replaces the stored hash with a new key and returns the new plaintext key ONCE.
    """

    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def post(self, request, pk, *args, **kwargs):
        client = SMSApiClient.objects.filter(id=pk, is_deleted=False).first()
        if not client:
            return self.error_response(
                code="NOT_FOUND",
                message="SMS API client not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        raw_key, key_prefix, key_hash = SMSApiClient.generate_key_pair()
        client.key_prefix = key_prefix
        client.key_hash = key_hash
        client.save(update_fields=["key_prefix", "key_hash", "updated_at"])

        payload = dict(SMSApiClientSerializer(client).data)
        payload["api_key"] = raw_key
        return self.success_response(
            data=payload,
            message="API key rotated. Copy the new key now — the previous key is immediately invalid.",
        )
