from datetime import date
from rest_framework import serializers

from apps.core.validators import validate_pdf_upload

from apps.booking.models import (
    BookingApplication,
    BookingState,
    KicukiroWorkingSite,
    LicenseCategory,
    RwandaDistrict,
)
from apps.core.utils import PhoneNumberUtils
from .partner_teacher_serializers import PartnerTeacherDropdownSerializer


class BookingApplicationCreateSerializer(serializers.Serializer):
    """Validation serializer for user driving test booking submission."""

    first_name = serializers.CharField(max_length=100)
    last_name = serializers.CharField(max_length=100)
    phone_number = serializers.CharField(max_length=25)
    national_id = serializers.CharField(max_length=16, required=False, allow_null=True, allow_blank=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    license_category = serializers.ChoiceField(
        choices=LicenseCategory.choices,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    provisional_license_number = serializers.CharField(
        max_length=50,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    preferred_district = serializers.CharField(
        max_length=50,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    testing_center = serializers.CharField(
        max_length=255,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    working_site = serializers.CharField(
        max_length=100,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    teacher_name = serializers.CharField(
        max_length=150,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    partner_teacher_id = serializers.UUIDField(required=False, allow_null=True)

    def validate_national_id(self, value):
        if not value:
            return None
        cleaned = value.strip()
        if not (cleaned.isdigit() and len(cleaned) == 16):
            raise serializers.ValidationError("Rwandan National ID must be exactly 16 numeric digits.")
        return cleaned

    def validate_phone_number(self, value):
        normalized = PhoneNumberUtils.normalize(value, default_region="RW")
        if not normalized:
            raise serializers.ValidationError("Enter a valid Rwandan phone number (e.g. +250788123456).")
        return normalized

    def validate_date_of_birth(self, value):
        if not value:
            return None
        today = date.today()
        age = today.year - value.year - ((today.month, today.day) < (value.month, value.day))
        if age < 18:
            raise serializers.ValidationError("Applicant must be at least 18 years old to apply.")
        return value

    def validate(self, attrs):
        district = (attrs.get("preferred_district") or "").upper()
        site = attrs.get("working_site")

        # Specific business rule: If Kicukiro, working_site is mandatory
        if district == RwandaDistrict.KICUKIRO:
            if not site:
                raise serializers.ValidationError({
                    "working_site": (
                        "For Kicukiro district, selecting a working site is required. "
                        "Choose either 'BUSANZA AUTOMATED CENTER' or 'BUSANZA SITE (KIC)'."
                    )
                })
            clean_site = site.strip().upper()
            if clean_site not in [s.upper() for s in KicukiroWorkingSite.values]:
                raise serializers.ValidationError({
                    "working_site": f"Invalid site for Kicukiro. Must be one of: {list(KicukiroWorkingSite.values)}"
                })

        return attrs


class BookingApplicationListSerializer(serializers.ModelSerializer):
    """Summary list serializer for user inbox and admin queues."""

    full_name = serializers.CharField(read_only=True)
    partner_teacher_name = serializers.SerializerMethodField()
    assigned_agent_name = serializers.SerializerMethodField()
    phone_masked = serializers.SerializerMethodField()

    class Meta:
        model = BookingApplication
        fields = [
            "id",
            "ticket_number",
            "first_name",
            "last_name",
            "full_name",
            "phone_number",
            "phone_masked",
            "license_category",
            "provisional_license_number",
            "preferred_district",
            "testing_center",
            "working_site",
            "price_rwf",
            "state",
            "partner_teacher_name",
            "teacher_name",
            "assigned_agent",
            "assigned_agent_name",
            "irembo_billing_number",
            "irembo_application_number",
            "confirmed_test_date",
            "confirmed_test_time",
            "confirmed_venue",
            "submitted_at",
            "completed_at",
        ]
        read_only_fields = fields

    def get_partner_teacher_name(self, obj: BookingApplication):
        return obj.partner_teacher.full_name if obj.partner_teacher else None

    def get_assigned_agent_name(self, obj: BookingApplication):
        if obj.assigned_agent:
            return obj.assigned_agent.get_full_name() or obj.assigned_agent.phone_number
        return None

    def get_phone_masked(self, obj: BookingApplication):
        return PhoneNumberUtils.obfuscate(obj.phone_number)


class BookingApplicationDetailSerializer(serializers.ModelSerializer):
    """Comprehensive detail serializer for a single booking application."""

    full_name = serializers.CharField(read_only=True)
    partner_teacher = PartnerTeacherDropdownSerializer(read_only=True)
    assigned_agent_name = serializers.SerializerMethodField()
    decrypted_national_id = serializers.SerializerMethodField()
    commission_info = serializers.SerializerMethodField()
    is_self_assigned = serializers.SerializerMethodField()

    class Meta:
        model = BookingApplication
        fields = [
            "id",
            "ticket_number",
            "applicant",
            "first_name",
            "last_name",
            "full_name",
            "phone_number",
            "date_of_birth",
            "decrypted_national_id",
            "license_category",
            "provisional_license_number",
            "preferred_district",
            "testing_center",
            "working_site",
            "price_rwf",
            "partner_teacher",
            "teacher_name",
            "state",
            "assigned_agent",
            "assigned_agent_name",
            "irembo_billing_number",
            "irembo_application_number",
            "confirmed_test_date",
            "confirmed_test_time",
            "confirmed_venue",
            "confirmation_pdf",
            "agent_notes",
            "commission_info",
            "is_self_assigned",
            "submitted_at",
            "completed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_assigned_agent_name(self, obj: BookingApplication):
        if obj.assigned_agent:
            return obj.assigned_agent.get_full_name() or obj.assigned_agent.phone_number
        return None

    def get_is_self_assigned(self, obj: BookingApplication) -> bool:
        return bool(obj.assigned_agent_id and obj.assigned_agent_id == obj.applicant_id)

    def get_commission_info(self, obj: BookingApplication):
        try:
            from apps.accounts.models import AgentCommission
            from apps.accounts.constants import CommissionServiceType

            comm = AgentCommission.objects.filter(
                service_type=CommissionServiceType.BOOKING,
                service_reference=obj.ticket_number,
            ).first()
            if not comm:
                return None
            return {
                "amount_rwf": comm.commission_amount_rwf,
                "status": comm.status,
                "agent_name": comm.agent.get_full_name() or comm.agent.phone_number,
            }
        except Exception:
            return None

    def get_decrypted_national_id(self, obj: BookingApplication):
        request = self.context.get("request")
        if not request or not request.user or not request.user.is_authenticated:
            return None

        # Strictly restrict NID decryption to applicant, assigned agent, or SYSTEM_ADMIN
        user = request.user
        is_owner = obj.applicant_id == user.id
        is_assigned_agent = obj.assigned_agent_id == user.id
        is_sys_admin = user.is_superuser or getattr(user, "role", None) == "SYSTEM_ADMIN"
        if not (is_owner or is_assigned_agent or is_sys_admin):
            return None

        nid = obj.get_decrypted_national_id()
        if nid and not is_owner:
            try:
                from apps.audit.services.audit_service import AuditService
                AuditService.log_nid_access(
                    accessing_user=user,
                    target_user=obj.applicant,
                    reason=f"Booking detail view ({obj.ticket_number})",
                    request=request,
                )
            except Exception:
                pass
        return nid


class AdminBookingStatusUpdateSerializer(serializers.Serializer):
    """Payload validation for changing booking status."""

    state = serializers.ChoiceField(choices=BookingState.choices)
    agent_notes = serializers.CharField(required=False, allow_blank=True)


class AdminBookingCompleteSerializer(serializers.Serializer):
    """Payload validation for completing a booking and attaching Irembo billing number."""

    irembo_billing_number = serializers.CharField(max_length=100)
    irembo_application_number = serializers.CharField(max_length=100, required=False, allow_blank=True)
    confirmed_test_date = serializers.DateField(required=False, allow_null=True)
    confirmed_test_time = serializers.TimeField(required=False, allow_null=True)
    confirmed_venue = serializers.CharField(max_length=255, required=False, allow_blank=True)
    confirmation_pdf = serializers.FileField(required=False, allow_null=True)
    agent_notes = serializers.CharField(required=False, allow_blank=True)

    def validate_confirmation_pdf(self, file_obj):
        return validate_pdf_upload(file_obj, max_size_mb=10)
