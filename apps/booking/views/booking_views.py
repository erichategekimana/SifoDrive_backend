import logging
from django.db import models
from rest_framework import generics, status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.booking.models import BookingApplication, BookingState
from apps.booking.serializers import (
    AdminBookingCompleteSerializer,
    AdminBookingStatusUpdateSerializer,
    BookingApplicationCreateSerializer,
    BookingApplicationDetailSerializer,
    BookingApplicationListSerializer,
)
from apps.booking.services import BookingService
from apps.core.mixins import SuccessResponseMixin
from apps.core.pagination import StandardResultsPagination
from apps.core.permissions import HasAcceptedPrivacyPolicy, IsSystemAdmin, IsTrainingAdminOrAbove

logger = logging.getLogger("apps.booking.views.booking_views")


class BookingApplicationCreateView(SuccessResponseMixin, APIView):
    """
    Submit a driving test booking application.
    Requires authentication and explicit Privacy Policy consent (Rwanda Law No 058/2021).
    """
    permission_classes = [IsAuthenticated, HasAcceptedPrivacyPolicy]
    throttle_scope = "public_form"

    def post(self, request, *args, **kwargs):
        serializer = BookingApplicationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        booking = BookingService.apply_for_booking(
            applicant=request.user,
            first_name=data["first_name"],
            last_name=data["last_name"],
            phone_number=data["phone_number"],
            national_id=data.get("national_id"),
            date_of_birth=data.get("date_of_birth"),
            license_category=data.get("license_category"),
            provisional_license_number=data.get("provisional_license_number"),
            preferred_district=data.get("preferred_district"),
            testing_center=data.get("testing_center"),
            working_site=data.get("working_site"),
            teacher_name=data.get("teacher_name"),
            partner_teacher_id=data.get("partner_teacher_id"),
            request=request,
        )

        # Commission is accrued upon booking completion (not unpaid application submission).

        out_serializer = BookingApplicationDetailSerializer(booking, context={"request": request})
        return self.created_response(
            data=out_serializer.data,
            message=f"Booking application {booking.ticket_number} submitted successfully.",
        )


class MyBookingsListView(SuccessResponseMixin, generics.ListAPIView):
    """
    List driving test booking applications submitted by the current user.
    """
    permission_classes = [IsAuthenticated]
    serializer_class = BookingApplicationListSerializer
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        return (
            BookingApplication.objects.filter(applicant=self.request.user)
            .select_related("partner_teacher")
            .order_by("-submitted_at")
        )


class BookingDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """
    Retrieve full details of a booking application.
    Restricted to applicant or authorized administrative staff.
    """
    permission_classes = [IsAuthenticated]
    serializer_class = BookingApplicationDetailSerializer

    def get_queryset(self):
        user = self.request.user
        base = BookingApplication.objects.select_related("partner_teacher", "assigned_agent", "applicant")
        if user.is_superuser or getattr(user, "role", None) == "SYSTEM_ADMIN":
            return base.all()
        return base.filter(models.Q(applicant=user) | models.Q(assigned_agent=user))


class BookingCancelView(SuccessResponseMixin, APIView):
    """
    Cancel an uncompleted booking application.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk, *args, **kwargs):
        reason = request.data.get("reason", "")
        booking = BookingService.cancel_booking(
            booking_id=str(pk),
            user=request.user,
            reason=reason,
            request=request,
        )
        serializer = BookingApplicationDetailSerializer(booking, context={"request": request})
        return self.success_response(
            data=serializer.data,
            message=f"Booking {booking.ticket_number} has been cancelled.",
        )


class AdminBookingOrderListView(SuccessResponseMixin, generics.ListAPIView):
    """
    Admin queue: list all booking orders with advanced filtering and search.
    Restricted to Admin Level (Enterprise Admin, Board Reviewer, System Admin).
    """
    permission_classes = [IsAuthenticated, IsTrainingAdminOrAbove]
    serializer_class = BookingApplicationListSerializer
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        qs = (
            BookingApplication.objects.select_related("partner_teacher", "assigned_agent")
            .all()
            .order_by("-submitted_at")
        )

        # Filters (accept both 'state' and legacy 'status' query params)
        state_param = self.request.query_params.get("state") or self.request.query_params.get("status")
        if state_param and state_param.upper() != "ALL":
            qs = qs.filter(state=state_param.upper())

        cat_param = self.request.query_params.get("category")
        if cat_param:
            qs = qs.filter(license_category=cat_param.upper())

        district_param = self.request.query_params.get("district")
        if district_param:
            qs = qs.filter(preferred_district__iexact=district_param)

        teacher_param = self.request.query_params.get("teacher_id")
        if teacher_param:
            qs = qs.filter(partner_teacher_id=teacher_param)

        # Search
        search = self.request.query_params.get("search")
        if search:
            qs = qs.filter(
                models.Q(ticket_number__icontains=search)
                | models.Q(phone_number__icontains=search)
                | models.Q(first_name__icontains=search)
                | models.Q(last_name__icontains=search)
                | models.Q(irembo_billing_number__icontains=search)
            )

        return qs


class AdminBookingOrderDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """
    Admin detail view for a booking application. Exposes decrypted NID to authorized admin.
    """
    permission_classes = [IsAuthenticated, IsTrainingAdminOrAbove]
    serializer_class = BookingApplicationDetailSerializer
    queryset = BookingApplication.objects.select_related("partner_teacher", "assigned_agent", "applicant").all()


class AdminBookingAssignAgentView(SuccessResponseMixin, APIView):
    """
    Assign an agent/admin to process the booking. Transitions state to PROCESSING.
    """
    permission_classes = [IsAuthenticated, IsTrainingAdminOrAbove]

    def post(self, request, pk, *args, **kwargs):
        target_agent = request.user
        agent_id = request.data.get("agent_id")
        if agent_id and request.user.role == "SYSTEM_ADMIN":
            from apps.accounts.models import User
            try:
                target_agent = User.objects.get(id=agent_id, is_active=True)
            except User.DoesNotExist:
                return self.error_response(
                    code="NOT_FOUND",
                    message="Target agent user not found or inactive.",
                    status_code=status.HTTP_404_NOT_FOUND,
                )
            if getattr(target_agent, "role", None) not in ("AGENT", "TRAINING_ADMIN", "SYSTEM_ADMIN"):
                return self.error_response(
                    code="INVALID_AGENT_ROLE",
                    message="Selected user must be an active Agent, Training Admin, or System Admin.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        booking = BookingService.assign_agent(
            booking_id=str(pk),
            agent=target_agent,
            request=request,
        )
        serializer = BookingApplicationDetailSerializer(booking, context={"request": request})
        return self.success_response(
            data=serializer.data,
            message=f"Booking {booking.ticket_number} assigned to {target_agent.get_full_name() or target_agent.phone_number}.",
        )


class AdminBookingStatusUpdateView(SuccessResponseMixin, APIView):
    """
    Update booking state (e.g. SLOTS_UNAVAILABLE, CANCELLED).
    """
    permission_classes = [IsAuthenticated, IsTrainingAdminOrAbove]

    def patch(self, request, pk, *args, **kwargs):
        serializer = AdminBookingStatusUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        new_state = serializer.validated_data["state"]
        notes = serializer.validated_data.get("agent_notes", "")

        if new_state == BookingState.SLOTS_UNAVAILABLE:
            booking = BookingService.mark_slots_unavailable(
                booking_id=str(pk),
                agent=request.user,
                agent_notes=notes,
                request=request,
            )
        elif new_state == BookingState.CANCELLED:
            booking = BookingService.cancel_booking(
                booking_id=str(pk),
                user=request.user,
                reason=notes,
                request=request,
            )
        elif new_state == BookingState.COMPLETED:
            return self.error_response(
                code="USE_COMPLETE_ENDPOINT",
                message="Use the Complete action (with Irembo billing number) to complete a booking.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        else:
            booking = BookingApplication.objects.filter(id=pk).first()
            if not booking:
                return self.error_response(
                    code="NOT_FOUND",
                    message="Booking application not found.",
                    status_code=status.HTTP_404_NOT_FOUND,
                )
            if booking.state in (BookingState.COMPLETED, BookingState.CANCELLED):
                return self.error_response(
                    code="INVALID_STATE_TRANSITION",
                    message=f"Cannot modify a booking that is already {booking.state}.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            old_state = booking.state
            booking.state = new_state
            if notes:
                booking.agent_notes = notes
            booking.save(update_fields=["state", "agent_notes", "updated_at"])
            try:
                from apps.audit.services.audit_service import AuditService
                AuditService.log_booking_state_changed(
                    booking=booking,
                    old_state=old_state,
                    new_state=new_state,
                    performed_by=request.user,
                    request=request,
                )
            except Exception:
                pass

        out_serializer = BookingApplicationDetailSerializer(booking, context={"request": request})
        return self.success_response(
            data=out_serializer.data,
            message=f"Booking {booking.ticket_number} status updated to {booking.state}.",
        )


class AdminBookingCompleteView(SuccessResponseMixin, APIView):
    """
    Complete booking: attach Irembo billing number and notify applicant.
    Supports multipart form for confirmation PDF upload.
    """
    permission_classes = [IsAuthenticated, IsTrainingAdminOrAbove]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request, pk, *args, **kwargs):
        serializer = AdminBookingCompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        booking = BookingService.complete_booking(
            booking_id=str(pk),
            agent=request.user,
            irembo_billing_number=data["irembo_billing_number"],
            test_date=data.get("confirmed_test_date"),
            test_time=data.get("confirmed_test_time"),
            venue=data.get("confirmed_venue", ""),
            confirmation_pdf=data.get("confirmation_pdf"),
            agent_notes=data.get("agent_notes", ""),
            irembo_application_number=data.get("irembo_application_number", ""),
            request=request,
        )

        out_serializer = BookingApplicationDetailSerializer(booking, context={"request": request})
        return self.success_response(
            data=out_serializer.data,
            message=f"Booking {booking.ticket_number} completed with Irembo billing number {booking.irembo_billing_number}.",
        )


class AgentBookingOrderListView(SuccessResponseMixin, generics.ListAPIView):
    """GET /api/v1/booking/agent/orders/ — List booking orders assigned to the logged-in agent."""
    serializer_class = BookingApplicationListSerializer

    def get_permissions(self):
        from apps.core.permissions import IsAgent
        return [IsAuthenticated(), IsAgent()]

    def get_queryset(self):
        qs = BookingApplication.objects.filter(
            assigned_agent=self.request.user
        ).select_related("applicant", "assigned_agent", "partner_teacher").order_by("-created_at")
        st = self.request.query_params.get("state")
        if st and st.upper() != "ALL":
            qs = qs.filter(state=st.upper())
        return qs


class AgentBookingOrderCompleteView(SuccessResponseMixin, APIView):
    """POST /api/v1/booking/agent/orders/<uuid:pk>/complete/ — Assigned agent completes booking and earns BOOKING commission."""
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_permissions(self):
        from apps.core.permissions import IsAgent
        return [IsAuthenticated(), IsAgent()]

    def post(self, request, pk, *args, **kwargs):
        from apps.accounts.services import AgentService
        from apps.accounts.constants import CommissionServiceType
        try:
            AgentService.validate_active_agent(request.user, service_type=CommissionServiceType.BOOKING)
        except ValueError as err:
            return self.error_response(code="AGENT_NOT_PERMITTED", message=str(err), status_code=status.HTTP_403_FORBIDDEN)

        booking = BookingApplication.objects.filter(id=pk, assigned_agent=request.user).first()
        if not booking:
            return self.error_response(code="NOT_FOUND", message="Assigned booking order not found.", status_code=status.HTTP_404_NOT_FOUND)

        serializer = AdminBookingCompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        booking = BookingService.complete_booking(
            booking_id=str(pk),
            agent=request.user,
            irembo_billing_number=data["irembo_billing_number"],
            test_date=data.get("confirmed_test_date"),
            test_time=data.get("confirmed_test_time"),
            venue=data.get("confirmed_venue", ""),
            confirmation_pdf=data.get("confirmation_pdf"),
            agent_notes=data.get("agent_notes", ""),
            irembo_application_number=data.get("irembo_application_number", ""),
            request=request,
        )

        # Automatically accrue BOOKING commission once for this ticket_number
        try:
            AgentService.record_service_commission(
                agent=request.user,
                client=booking.applicant,
                service_type=CommissionServiceType.BOOKING,
                service_reference=booking.ticket_number,
                notes=f"Irembo booking {booking.ticket_number} completed",
            )
        except ValueError:
            pass

        out_serializer = BookingApplicationDetailSerializer(booking, context={"request": request})
        return self.success_response(
            data=out_serializer.data,
            message=f"Booking {booking.ticket_number} completed.",
        )
