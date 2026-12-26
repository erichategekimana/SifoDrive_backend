from rest_framework import generics, permissions, serializers, status
from rest_framework.response import Response

from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import IsEnterpriseAdmin, IsSystemAdmin
from apps.accounts.constants import CommissionServiceType, UserRole
from apps.accounts.models.enterprise import EnterpriseRegistration
from apps.accounts.services.agent_service import AgentService
from apps.accounts.services.enterprise_service import EnterpriseService
from apps.accounts.serializers.enterprise_serializers import (
    EnterpriseBulkEnrollSerializer,
    EnterpriseProfileSerializer,
    EnterpriseStatsSerializer,
)


class EnterpriseStatsView(SuccessResponseMixin, generics.GenericAPIView):
    """
    GET /api/v1/auth/enterprise/stats/
    Returns driving school lab concurrency, seat allocation, and student stats.
    """
    permission_classes = [permissions.IsAuthenticated, IsEnterpriseAdmin]

    def get(self, request, *args, **kwargs):
        stats = EnterpriseService.get_enterprise_dashboard_stats(request.user)
        return self.success_response(data=stats)


class EnterpriseProfileView(SuccessResponseMixin, generics.RetrieveUpdateAPIView):
    """
    GET /api/v1/auth/enterprise/profile/
    PATCH /api/v1/auth/enterprise/profile/
    Retrieve or update driving school institutional profile.
    """
    permission_classes = [permissions.IsAuthenticated, IsEnterpriseAdmin]
    serializer_class = EnterpriseProfileSerializer

    def get_object(self):
        return EnterpriseService.get_or_create_profile(self.request.user)

    def retrieve(self, request, *args, **kwargs):
        serializer = self.get_serializer(self.get_object())
        return self.success_response(data=serializer.data)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(data=serializer.data, message="Driving school profile updated.")


class EnterpriseStudentsListView(SuccessResponseMixin, generics.GenericAPIView):
    """
    GET /api/v1/auth/enterprise/students/
    List students affiliated with this driving school.
    """
    permission_classes = [permissions.IsAuthenticated, IsEnterpriseAdmin]

    def get(self, request, *args, **kwargs):
        students = EnterpriseService.get_school_students(request.user)
        return self.success_response(data=students)


class EnterpriseBulkEnrollView(SuccessResponseMixin, generics.GenericAPIView):
    """
    POST /api/v1/auth/enterprise/students/bulk/
    Batch-enroll students under this driving school.
    """
    permission_classes = [permissions.IsAuthenticated, IsEnterpriseAdmin]
    serializer_class = EnterpriseBulkEnrollSerializer

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = EnterpriseService.bulk_enroll_students(
            enterprise_user=request.user,
            students_data=serializer.validated_data["students"],
        )
        return self.success_response(
            data=result,
            message=f"Bulk intake processed: {result['created_count']} created, {result['skipped_count']} skipped.",
            status_code=status.HTTP_201_CREATED,
        )


class EnterpriseRegistrationSerializer(serializers.ModelSerializer):
    """Serializer for public & admin-managed Enterprise / Institution registrations."""
    registered_by_agent_name = serializers.SerializerMethodField()

    def get_registered_by_agent_name(self, obj) -> str:
        agent = getattr(obj, "registered_by_agent", None)
        return (agent.full_name or agent.phone_number) if agent else ""

    class Meta:
        model = EnterpriseRegistration
        fields = [
            "id",
            "institution_name",
            "institution_type",
            "contact_person",
            "phone_number",
            "email",
            "student_volume",
            "notes",
            "status",
            "registered_by_agent",
            "registered_by_agent_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "registered_by_agent", "registered_by_agent_name", "created_at", "updated_at"]


class EnterpriseRegistrationCreateView(SuccessResponseMixin, generics.GenericAPIView):
    """
    POST /api/v1/auth/enterprise/register/
    Public endpoint for 'Register Your Institution or School'.
    If submitted by an authenticated approved AGENT, links the registration and
    awards ENTERPRISE_REGISTRATION commission.
    """
    permission_classes = [permissions.AllowAny]
    throttle_scope = "public_form"

    def post(self, request, *args, **kwargs):
        data = request.data or {}
        institution_name = str(data.get("institution_name") or data.get("institutionName") or "").strip()
        contact_person = str(data.get("contact_person") or data.get("contactPerson") or "").strip()
        raw_phone = str(data.get("phone_number") or data.get("phone") or "").strip()
        email = str(data.get("email") or "").strip().lower()
        institution_type = str(data.get("institution_type") or data.get("institutionType") or "auto_school").strip()
        student_volume = str(data.get("student_volume") or data.get("studentVolume") or "").strip()
        notes = str(data.get("notes") or "").strip()

        if not institution_name or not contact_person or not raw_phone:
            return Response(
                {"detail": "Institution name, contact person, and phone number are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        norm_phone = EnterpriseRegistration.normalize_phone(raw_phone)
        agent_user = (
            request.user
            if request.user and request.user.is_authenticated and getattr(request.user, "role", None) == UserRole.AGENT
            else None
        )

        registration = EnterpriseRegistration.objects.create(
            institution_name=institution_name,
            institution_type=institution_type,
            contact_person=contact_person,
            phone_number=norm_phone,
            email=email,
            student_volume=student_volume,
            notes=notes,
            registered_by_agent=agent_user,
        )

        # Commission is only accrued once a System Admin approves the institution registration
        # (prevents commission farming via fake public applications).

        # Send automated confirmation SMS (non-blocking, respects template toggle & rate limit)
        sms_status = {"sent": False, "skipped": True}
        try:
            from apps.notifications.models import NotificationType
            from apps.notifications.services import NotificationService

            req_lang = str(data.get("language") or "rw").strip().lower()
            ref_code = f"ENT-{str(registration.id)[:8].upper()}"
            sms_status = NotificationService.trigger_automated_sms(
                notification_type=NotificationType.INSTITUTION_REGISTRATION_RECEIVED,
                phone_number=registration.phone_number,
                context={
                    "contact_person": registration.contact_person,
                    "name": registration.contact_person,
                    "institution_name": registration.institution_name,
                    "reference": ref_code,
                },
                language=req_lang if req_lang in ("rw", "en") else "rw",
            )
        except Exception:
            pass

        response_data = dict(EnterpriseRegistrationSerializer(registration).data)
        response_data["sms_confirmation"] = sms_status

        return self.success_response(
            data=response_data,
            message="Enterprise registration submitted successfully.",
            status_code=status.HTTP_201_CREATED,
        )


class AdminEnterpriseRegistrationListView(SuccessResponseMixin, generics.GenericAPIView):
    """
    GET /api/v1/auth/enterprise/registrations/
    POST /api/v1/auth/enterprise/registrations/
    System Admin list and manual creation of institution registrations.
    """
    permission_classes = [permissions.IsAuthenticated, IsSystemAdmin]

    def get(self, request, *args, **kwargs):
        qs = EnterpriseRegistration.objects.select_related("registered_by_agent").order_by("-created_at")
        status_filter = request.query_params.get("status")
        if status_filter and status_filter.upper() != "ALL":
            qs = qs.filter(status=status_filter.upper())
        return self.success_response(data=EnterpriseRegistrationSerializer(qs, many=True).data)

    def post(self, request, *args, **kwargs):
        data = request.data or {}
        institution_name = str(data.get("institution_name") or data.get("institutionName") or "").strip()
        contact_person = str(data.get("contact_person") or data.get("contactPerson") or "").strip()
        raw_phone = str(data.get("phone_number") or data.get("phone") or "").strip()
        if not institution_name or not contact_person or not raw_phone:
            return Response(
                {"detail": "Institution name, contact person, and phone number are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        reg = EnterpriseRegistration.objects.create(
            institution_name=institution_name,
            institution_type=str(data.get("institution_type") or data.get("institutionType") or "auto_school").strip(),
            contact_person=contact_person,
            phone_number=EnterpriseRegistration.normalize_phone(raw_phone),
            email=str(data.get("email") or "").strip().lower(),
            student_volume=str(data.get("student_volume") or data.get("studentVolume") or "").strip(),
            notes=str(data.get("notes") or "").strip(),
            status=str(data.get("status") or "APPROVED").upper(),
        )
        return self.success_response(
            data=EnterpriseRegistrationSerializer(reg).data,
            message="Institution added.",
            status_code=status.HTTP_201_CREATED,
        )


class AdminEnterpriseRegistrationDetailView(SuccessResponseMixin, generics.GenericAPIView):
    """
    PATCH /api/v1/auth/enterprise/registrations/<uuid:pk>/
    DELETE /api/v1/auth/enterprise/registrations/<uuid:pk>/
    """
    permission_classes = [permissions.IsAuthenticated, IsSystemAdmin]

    def patch(self, request, pk, *args, **kwargs):
        reg = EnterpriseRegistration.objects.filter(id=pk).first()
        if not reg:
            return Response({"detail": "Institution registration not found."}, status=status.HTTP_404_NOT_FOUND)
        new_status = request.data.get("status")
        if new_status:
            previous_status = reg.status
            reg.status = str(new_status).upper()
            reg.save(update_fields=["status", "updated_at"])
            if reg.status == "APPROVED" and previous_status != "APPROVED" and reg.registered_by_agent:
                AgentService.try_record_public_service_commission(
                    user=reg.registered_by_agent,
                    service_type=CommissionServiceType.ENTERPRISE_REGISTRATION,
                    service_reference=f"ENT-{reg.id}",
                    client_name=reg.institution_name,
                    client_phone=reg.phone_number,
                    notes=f"Approved enterprise registration: {reg.institution_name}",
                )
        return self.success_response(data=EnterpriseRegistrationSerializer(reg).data, message="Updated.")

    def delete(self, request, pk, *args, **kwargs):
        reg = EnterpriseRegistration.objects.filter(id=pk).first()
        if not reg:
            return Response({"detail": "Institution registration not found."}, status=status.HTTP_404_NOT_FOUND)
        reg.delete()
        return self.success_response(message="Deleted.")
