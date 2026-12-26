"""
apps/accounts/views/agent_views.py
==================================
API views for Agents & Staff administration, per-service commission
configurations, commission ledger, monthly payouts, and agent kiosk operations.
"""

import logging
from django.db.models import Q
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import IsAgent, IsSystemAdmin
from apps.accounts.constants import (
    AccountStatus,
    CommissionServiceType,
    CommissionStatus,
    UserRole,
)
from apps.accounts.models import (
    AgentCommission,
    ServiceCommissionConfig,
    User,
)
from apps.accounts.services import AgentService
from apps.accounts.serializers import (
    AgentCommissionSerializer,
    AgentFacilitateServiceSerializer,
    AgentOnboardClientSerializer,
    AgentPayoutSerializer,
    ServiceCommissionConfigSerializer,
    StaffUserCreateSerializer,
    StaffUserListSerializer,
    StaffUserUpdateSerializer,
)

logger = logging.getLogger("apps.accounts.views.agent_views")

STAFF_ROLES = [
    UserRole.AGENT,
    UserRole.TUTOR,
    UserRole.TRAINING_ADMIN,
    UserRole.BOARD_REVIEWER,
    UserRole.ENTERPRISE_ADMIN,
    UserRole.SYSTEM_ADMIN,
]


class StaffOverviewMetricsView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/auth/staff/metrics/
    Returns high-level statistics for the Agents & Staff control panel.
    """
    permission_classes = [IsSystemAdmin]

    def get(self, request, *args, **kwargs):
        metrics = AgentService.get_staff_overview_metrics()
        return self.success_response(data=metrics)


class StaffListCreateView(SuccessResponseMixin, generics.ListCreateAPIView):
    """
    GET /api/v1/auth/staff/
      List all staff members & agents with optional filtering by role and search.
    POST /api/v1/auth/staff/
      Create a new staff member or Sifo Drive field agent.
    """
    permission_classes = [IsSystemAdmin]

    def get_serializer_class(self):
        if self.request.method == "POST":
            return StaffUserCreateSerializer
        return StaffUserListSerializer

    def get_queryset(self):
        from django.db.models import Count
        queryset = (
            User.objects.filter(role__in=STAFF_ROLES)
            .select_related("agent_profile")
            .annotate(
                _clients_onboarded_count=Count("clients_onboarded", distinct=True),
                _assigned_cohorts_count=Count("assigned_cohorts", distinct=True),
            )
            .order_by("-created_at")
        )
        role = self.request.query_params.get("role")
        if role and role.upper() != "ALL":
            queryset = queryset.filter(role=role.upper())

        search = self.request.query_params.get("search")
        if search:
            search = search.strip()
            queryset = queryset.filter(
                Q(phone_number__icontains=search)
                | Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(email__icontains=search)
                | Q(agent_profile__agent_code__icontains=search)
                | Q(agent_profile__business_name__icontains=search)
            )
        return queryset

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        output = StaffUserListSerializer(user).data
        return self.success_response(
            data=output,
            message=f"Successfully created {user.role} user {user.phone_number}.",
            status_code=status.HTTP_201_CREATED,
        )


class StaffDetailView(SuccessResponseMixin, generics.RetrieveUpdateDestroyAPIView):
    """
    GET /api/v1/auth/staff/<id>/
      Retrieve details of a staff member / agent.
    PATCH /api/v1/auth/staff/<id>/
      Update staff information, status, or role.
    DELETE /api/v1/auth/staff/<id>/
      Deactivate staff member account.
    """
    permission_classes = [IsSystemAdmin]
    lookup_field = "id"
    lookup_url_kwarg = "staff_id"

    def get_queryset(self):
        from django.db.models import Count
        return (
            User.objects.filter(role__in=STAFF_ROLES)
            .select_related("agent_profile")
            .annotate(
                _clients_onboarded_count=Count("clients_onboarded", distinct=True),
                _assigned_cohorts_count=Count("assigned_cohorts", distinct=True),
            )
        )

    def get_serializer_class(self):
        if self.request.method in ["PATCH", "PUT"]:
            return StaffUserUpdateSerializer
        return StaffUserListSerializer

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.status = AccountStatus.DEACTIVATED
        instance.save(update_fields=["is_active", "status", "updated_at"])


class ServiceCommissionConfigView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/auth/agent-commissions/rates/
      List all per-service commission rates.
    PATCH /api/v1/auth/agent-commissions/rates/
      Update the commission fee in RWF for a given service type.
    """
    permission_classes = [IsSystemAdmin]

    def get(self, request, *args, **kwargs):
        AgentService.ensure_default_commission_configs()
        configs = ServiceCommissionConfig.objects.all().order_by("service_name")
        serializer = ServiceCommissionConfigSerializer(configs, many=True)
        return self.success_response(data=serializer.data)

    def patch(self, request, *args, **kwargs):
        service_type = request.data.get("service_type")
        commission_fee = request.data.get("commission_fee_rwf")
        client_price = request.data.get("default_client_price_rwf")
        commission_tiers = request.data.get("commission_tiers")
        is_active = request.data.get("is_active")
        notes = request.data.get("notes")

        if not service_type:
            return Response({"detail": "service_type is required."}, status=status.HTTP_400_BAD_REQUEST)

        AgentService.ensure_default_commission_configs()
        config = ServiceCommissionConfig.objects.filter(service_type=service_type).first()
        if not config:
            return Response({"detail": f"Service type {service_type} not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            if commission_fee is not None:
                val = int(commission_fee)
                if val < 0:
                    return Response({"detail": "commission_fee_rwf must be >= 0."}, status=status.HTTP_400_BAD_REQUEST)
                config.commission_fee_rwf = val
            if client_price is not None:
                val = int(client_price)
                if val < 0:
                    return Response({"detail": "default_client_price_rwf must be >= 0."}, status=status.HTTP_400_BAD_REQUEST)
                config.default_client_price_rwf = val
        except (TypeError, ValueError):
            return Response({"detail": "Invalid numeric value for commission or client price."}, status=status.HTTP_400_BAD_REQUEST)
        if commission_tiers is not None:
            if not isinstance(commission_tiers, list):
                return Response({"detail": "commission_tiers must be a list."}, status=status.HTTP_400_BAD_REQUEST)
            config.commission_tiers = commission_tiers
        if is_active is not None:
            config.is_active = bool(is_active)
        if notes is not None:
            config.notes = str(notes).strip()
        config.save()

        logger.info("Admin updated commission for %s to %d RWF", service_type, config.commission_fee_rwf)
        return self.success_response(
            data=ServiceCommissionConfigSerializer(config).data,
            message=f"Updated {config.service_name} commission rate to {config.commission_fee_rwf} RWF.",
        )


class AgentCommissionsListView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /api/v1/auth/agent-commissions/
      List commission ledger items. Restricted strictly to System Admin or the owning Agent.
    """
    permission_classes = [IsAuthenticated]
    serializer_class = AgentCommissionSerializer

    def get_queryset(self):
        user = self.request.user
        is_sys_admin = user.role == UserRole.SYSTEM_ADMIN or user.is_superuser
        if user.role != UserRole.AGENT and not is_sys_admin:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Only agents or System Admins may access commission ledgers.")

        queryset = (
            AgentCommission.objects.all()
            .select_related("agent", "agent__agent_profile", "client")
            .order_by("-created_at")
        )

        # Field agent can only view their own commissions
        if user.role == UserRole.AGENT:
            queryset = queryset.filter(agent=user)
        else:
            agent_id = self.request.query_params.get("agent_id")
            if agent_id:
                queryset = queryset.filter(agent_id=agent_id)

        service_type = self.request.query_params.get("service_type")
        if service_type and service_type.upper() != "ALL":
            queryset = queryset.filter(service_type=service_type.upper())

        comm_status = self.request.query_params.get("status")
        if comm_status and comm_status.upper() != "ALL":
            queryset = queryset.filter(status=comm_status.upper())

        return queryset


class AgentMonthlyPayoutView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/agent-commissions/payout/
      Admin settles monthly (30-day) accrued commission payout for an agent.
    """
    permission_classes = [IsSystemAdmin]

    def post(self, request, *args, **kwargs):
        serializer = AgentPayoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        agent_id = serializer.validated_data["agent_id"]
        payout_amount = serializer.validated_data.get("payout_amount")
        notes = serializer.validated_data.get("notes", "")

        try:
            agent = User.objects.get(id=agent_id, role=UserRole.AGENT)
        except User.DoesNotExist:
            return Response({"detail": "Agent not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            settled_amount, records_count = AgentService.settle_monthly_payout(
                agent=agent,
                admin_user=request.user,
                payout_amount=payout_amount,
                notes=notes,
            )
        except ValueError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)

        profile = agent.agent_profile
        return self.success_response(
            data={
                "agent_id": str(agent.id),
                "agent_code": profile.agent_code,
                "amount_settled_rwf": settled_amount,
                "records_settled_count": records_count,
                "remaining_pending_balance_rwf": profile.pending_balance_rwf,
                "last_payout_date": str(profile.last_payout_date),
            },
            message=f"Successfully settled {settled_amount} RWF monthly payout for Agent {profile.agent_code}.",
        )


class AgentOnboardClientView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/agent/onboard-client/
      Allows an agent to create/register a client account on their behalf.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        if request.user.role != UserRole.AGENT and request.user.role != UserRole.SYSTEM_ADMIN:
            return Response({"detail": "Only agents or administrators can onboard clients."}, status=status.HTTP_403_FORBIDDEN)

        serializer = AgentOnboardClientSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            client = AgentService.onboard_client_by_agent(
                agent=request.user,
                phone_number=serializer.validated_data["phone_number"],
                first_name=serializer.validated_data["first_name"],
                last_name=serializer.validated_data["last_name"],
                role=serializer.validated_data.get("role", UserRole.GUEST),
                email=serializer.validated_data.get("email"),
            )
        except ValueError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)
        return self.success_response(
            data={
                "id": str(client.id),
                "phone_number": client.phone_number,
                "full_name": client.full_name,
                "role": client.role,
                "created_by_agent": str(request.user.id),
            },
            message=f"Client {client.phone_number} successfully registered.",
            status_code=status.HTTP_201_CREATED,
        )


class AgentFacilitateServiceView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/agent/facilitate-service/
      System-Admin-only manual commission recording for a verified agent-facilitated service.
      Agents cannot self-mint commissions directly; commissions accrue automatically
      only upon verified payment/completion/approval events.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def post(self, request, *args, **kwargs):
        serializer = AgentFacilitateServiceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        target_agent_id = request.data.get("agent_id")
        target_agent = (
            User.objects.filter(id=target_agent_id, role=UserRole.AGENT).first()
            if target_agent_id
            else None
        )
        if not target_agent:
            return Response(
                {"detail": "A valid agent_id is required to record a verified service commission."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        client_phone = serializer.validated_data["client_phone"].strip()
        client = User.objects.filter(phone_number=client_phone).first()

        service_type = serializer.validated_data["service_type"]
        service_ref = (serializer.validated_data.get("service_reference") or "").strip()
        if not service_ref:
            return Response(
                {"detail": "A unique non-empty service_reference is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        client_paid = serializer.validated_data.get("amount_paid_by_client_rwf")
        notes = serializer.validated_data.get("notes", "")

        try:
            commission = AgentService.record_service_commission(
                agent=target_agent,
                client=client,
                service_type=service_type,
                service_reference=service_ref,
                amount_paid_by_client=client_paid,
                notes=notes,
            )
        except ValueError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)

        return self.success_response(
            data=AgentCommissionSerializer(commission).data,
            message=f"Service recorded. Earned {commission.commission_amount_rwf} RWF commission.",
            status_code=status.HTTP_201_CREATED,
        )


class AgentDashboardStatsView(SuccessResponseMixin, APIView):
    """GET /api/v1/auth/agent/dashboard/ — Real metrics, profile & allowed services for the logged-in agent."""
    permission_classes = [IsAuthenticated, IsAgent]

    def get(self, request, *args, **kwargs):
        metrics = AgentService.get_agent_metrics(request.user)
        configs = ServiceCommissionConfig.objects.all().order_by("service_name")
        allowed = set(metrics.get("allowed_services") or [])
        services = [
            {
                **ServiceCommissionConfigSerializer(cfg).data,
                "permitted_for_agent": cfg.service_type in allowed and cfg.is_active,
            }
            for cfg in configs
        ]
        return self.success_response(data={**metrics, "services": services})


class AgentClientsListView(SuccessResponseMixin, APIView):
    """GET /api/v1/auth/agent/clients/ — List clients onboarded by the logged-in agent."""
    permission_classes = [IsAuthenticated, IsAgent]

    def get(self, request, *args, **kwargs):
        clients = User.objects.filter(created_by_agent=request.user).order_by("-created_at")[:100]
        data = [
            {
                "id": str(c.id),
                "full_name": c.full_name or f"{c.first_name} {c.last_name}".strip() or c.phone_number,
                "phone_number": c.phone_number,
                "email": c.email or "",
                "role": c.role,
                "status": c.status,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in clients
        ]
        return self.success_response(data=data)


class AgentPayoutRequestView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/agent/payout-request/ — Notify System Admin that agent requests commission payout."""
    permission_classes = [IsAuthenticated, IsAgent]

    def post(self, request, *args, **kwargs):
        try:
            profile = AgentService.validate_active_agent(request.user)
        except ValueError as err:
            return Response({"detail": str(err)}, status=status.HTTP_403_FORBIDDEN)

        pending = profile.pending_balance_rwf
        if pending <= 0:
            return Response({"detail": "No pending commission balance available to request."}, status=status.HTTP_400_BAD_REQUEST)

        notes = str(request.data.get("notes") or "").strip()
        try:
            from apps.notifications.services import NotificationService
            admins = User.objects.filter(role=UserRole.SYSTEM_ADMIN, is_active=True)
            for adm in admins:
                NotificationService.send_in_app(
                    recipient=adm,
                    title="Agent Payout Request",
                    message=f"Agent {profile.agent_code} ({request.user.full_name}) requested {pending} RWF payout. {notes}".strip(),
                )
        except Exception:
            pass
        return self.success_response(
            data={"pending_balance_rwf": pending, "agent_code": profile.agent_code},
            message=f"Payout request for {pending} RWF sent to System Admin.",
        )


class StaffDirectMessageView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/staff/<uuid:staff_id>/message/ — System Admin sends direct message / ticket to Agent or Staff."""
    permission_classes = [IsSystemAdmin]

    def post(self, request, staff_id, *args, **kwargs):
        target = User.objects.filter(id=staff_id, is_active=True).first()
        if not target:
            return Response({"detail": "Staff or agent user not found."}, status=status.HTTP_404_NOT_FOUND)
        subject = str(request.data.get("subject") or "").strip() or "Message from System Admin"
        message = str(request.data.get("message") or "").strip()
        if not message:
            return Response({"detail": "Message content is required."}, status=status.HTTP_400_BAD_REQUEST)

        ticket_id = None
        try:
            from apps.lms.models import HelpTicket, TicketCategory, TicketPriority, TicketRecipientRole
            tkt = HelpTicket.objects.create(
                user=request.user,
                recipient_role=TicketRecipientRole.TRAINING_ADMIN,
                category=TicketCategory.ADMINISTRATIVE,
                priority=TicketPriority.MEDIUM,
                subject=subject,
                message=message,
                assigned_to=target,
                forwarded_by=request.user,
            )
            ticket_id = str(tkt.id)
        except Exception:
            pass

        try:
            from apps.notifications.services import NotificationService
            NotificationService.send_in_app(
                recipient=target,
                title=subject,
                message=message,
            )
        except Exception:
            pass

        return self.success_response(
            data={"recipient_id": str(target.id), "ticket_id": ticket_id},
            message=f"Message sent to {target.full_name or target.phone_number}.",
        )


class AgentApplicationSubmitView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/agents/apply/
    Public endpoint for 'Become a Sifo Agent' applications.
    Validates applicant info, logs submission, and dispatches an automated confirmation SMS
    (template-driven and per-phone rate-limited).
    """
    permission_classes = [AllowAny]
    throttle_scope = "public_form"

    def post(self, request, *args, **kwargs):
        import uuid
        from apps.core.utils import PhoneNumberUtils

        data = request.data or {}
        full_name = str(data.get("full_name") or data.get("fullName") or "").strip()
        raw_phone = str(data.get("phone") or data.get("phone_number") or "").strip()
        email = str(data.get("email") or "").strip().lower()
        business_name = str(data.get("business_name") or data.get("businessName") or "").strip()
        district = str(data.get("district") or "").strip()
        sector = str(data.get("sector") or "").strip()
        notes = str(data.get("notes") or "").strip()
        req_lang = str(data.get("language") or "rw").strip().lower()

        if not full_name or not raw_phone:
            return self.error_response(
                code="VALIDATION_ERROR",
                message="Full name and phone number are required.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        normalized_phone = PhoneNumberUtils.normalize(raw_phone, default_region="RW")
        if not normalized_phone:
            return self.error_response(
                code="INVALID_PHONE",
                message="Please enter a valid Rwandan phone number.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        ref_code = f"AGT-{uuid.uuid4().hex[:8].upper()}"

        # Dispatch automated confirmation SMS (non-blocking, respects template toggle & rate limit)
        sms_status = {"sent": False, "skipped": True}
        try:
            from apps.notifications.models import NotificationType
            from apps.notifications.services import NotificationService

            sms_status = NotificationService.trigger_automated_sms(
                notification_type=NotificationType.AGENT_APPLICATION_RECEIVED,
                phone_number=normalized_phone,
                context={
                    "name": full_name,
                    "reference": ref_code,
                    "business_name": business_name or "Sifo Agent",
                    "district": district or "Rwanda",
                    "sector": sector,
                },
                language=req_lang if req_lang in ("rw", "en") else "rw",
            )
        except Exception:
            pass

        return self.success_response(
            data={
                "reference": ref_code,
                "full_name": full_name,
                "phone_number": normalized_phone,
                "email": email,
                "business_name": business_name,
                "district": district,
                "sector": sector,
                "notes": notes,
                "sms_confirmation": sms_status,
            },
            message="Agent application submitted successfully.",
            status_code=status.HTTP_201_CREATED,
        )
