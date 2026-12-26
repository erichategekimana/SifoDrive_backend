from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import serializers

from apps.core.validators import validate_image_upload
from apps.accounts.constants import UserRole
from apps.accounts.models import StudentProfile

User = get_user_model()


class UserProfileSerializer(serializers.ModelSerializer):
    """
    GET / PATCH /api/v1/auth/me/
    Full profile for the authenticated user. Sensitive fields are excluded.
    """

    full_name = serializers.CharField(read_only=True)
    has_accepted_terms = serializers.BooleanField(read_only=True)
    has_accepted_privacy_policy = serializers.BooleanField(read_only=True)
    terms_accepted = serializers.BooleanField(source="has_accepted_terms", read_only=True)
    privacy_accepted = serializers.BooleanField(source="has_accepted_privacy_policy", read_only=True)
    enrollment_status = serializers.SerializerMethodField()
    tuition_payment_status = serializers.SerializerMethodField()
    tuition_payment_method = serializers.SerializerMethodField()
    tuition_payment_reference = serializers.SerializerMethodField()
    cohort_name = serializers.SerializerMethodField()
    cohort_code = serializers.SerializerMethodField()
    cohort_start_date = serializers.SerializerMethodField()
    cohort_end_date = serializers.SerializerMethodField()
    cohort_phase = serializers.SerializerMethodField()
    reserved_cohort_name = serializers.SerializerMethodField()
    reserved_cohort_start_date = serializers.SerializerMethodField()
    reserved_cohort_end_date = serializers.SerializerMethodField()
    reservation_expires_at = serializers.SerializerMethodField()
    tuition_fee_rwf = serializers.SerializerMethodField()
    has_active_tuition = serializers.SerializerMethodField()

    def _get_student_profile(self, obj):
        if not hasattr(obj, "_cached_student_profile"):
            fields_cache = getattr(obj._state, "fields_cache", {})
            if "student_profile" in fields_cache:
                obj._cached_student_profile = fields_cache["student_profile"]
            else:
                obj._cached_student_profile = (
                    StudentProfile.objects.select_related("reserved_cohort")
                    .filter(user=obj)
                    .first()
                )
        return obj._cached_student_profile

    def _get_enrolled_cohort(self, obj):
        if not hasattr(obj, "_cached_enrolled_cohort"):
            cohorts = list(obj.enrolled_cohorts.order_by("-start_date"))
            active_non_ended = next(
                (c for c in cohorts if c.is_active and c.status != "ended"),
                None,
            )
            obj._cached_enrolled_cohort = active_non_ended or (cohorts[0] if cohorts else None)
        return obj._cached_enrolled_cohort

    def _has_active_tuition(self, obj) -> bool:
        if not hasattr(obj, "_cached_has_active_tuition"):
            from apps.payments.services.payment_service import PaymentService
            obj._cached_has_active_tuition = PaymentService.has_active_tuition(obj)
        return obj._cached_has_active_tuition

    def get_enrollment_status(self, obj) -> str:
        if obj.role != UserRole.STUDENT:
            return "NOT_APPLICABLE"
        profile = self._get_student_profile(obj)
        has_tuition = self._has_active_tuition(obj)

        # Unpaid students can never be considered ENROLLED, even if linked to a cohort
        if not has_tuition:
            if profile and profile.reserved_cohort_id and profile.reservation_expires_at:
                if profile.reservation_expires_at > timezone.now():
                    return "SEAT_RESERVED"
                return "RESERVATION_EXPIRED"
            return "UNENROLLED"

        cohort = self._get_enrolled_cohort(obj)
        if cohort is not None:
            today = timezone.now().date()
            if cohort.status == "ended" or not cohort.is_active or (cohort.end_date and today > cohort.end_date):
                return "ENDED"
            return "ENROLLED"

        return "ENROLLED"

    def get_tuition_payment_status(self, obj):
        if obj.role != UserRole.STUDENT:
            return None
        profile = self._get_student_profile(obj)
        if profile and profile.tuition_payment_status:
            return profile.tuition_payment_status
        return "PAID" if self._has_active_tuition(obj) else "UNPAID"

    def get_tuition_payment_method(self, obj):
        if obj.role != UserRole.STUDENT:
            return None
        profile = self._get_student_profile(obj)
        return profile.tuition_payment_method if profile else None

    def get_tuition_payment_reference(self, obj):
        if obj.role != UserRole.STUDENT:
            return ""
        profile = self._get_student_profile(obj)
        return (profile.tuition_payment_reference or "") if profile else ""

    def get_cohort_name(self, obj):
        if obj.role != UserRole.STUDENT:
            return None
        cohort = self._get_enrolled_cohort(obj)
        return cohort.name if cohort else None

    def get_cohort_code(self, obj):
        if obj.role != UserRole.STUDENT:
            return None
        cohort = self._get_enrolled_cohort(obj)
        return cohort.code if cohort else None

    def get_cohort_start_date(self, obj):
        if obj.role != UserRole.STUDENT:
            return None
        cohort = self._get_enrolled_cohort(obj)
        return cohort.start_date.isoformat() if (cohort and cohort.start_date) else None

    def get_cohort_end_date(self, obj):
        if obj.role != UserRole.STUDENT:
            return None
        cohort = self._get_enrolled_cohort(obj)
        return cohort.end_date.isoformat() if (cohort and cohort.end_date) else None

    def get_cohort_phase(self, obj):
        if obj.role != UserRole.STUDENT:
            return None
        cohort = self._get_enrolled_cohort(obj)
        if not cohort:
            return None
        today = timezone.now().date()
        if cohort.status == "ended" or not cohort.is_active or (cohort.end_date and today > cohort.end_date):
            return "ENDED"
        if cohort.start_date and today < cohort.start_date:
            return "UPCOMING"
        return "ACTIVE"

    def get_reserved_cohort_name(self, obj):
        if obj.role != UserRole.STUDENT or (self._has_active_tuition(obj) and self._get_enrolled_cohort(obj) is not None):
            return None
        profile = self._get_student_profile(obj)
        if profile and profile.reserved_cohort_id and profile.reserved_cohort:
            return profile.reserved_cohort.name
        return None

    def get_reserved_cohort_start_date(self, obj):
        if obj.role != UserRole.STUDENT or (self._has_active_tuition(obj) and self._get_enrolled_cohort(obj) is not None):
            return None
        profile = self._get_student_profile(obj)
        if profile and profile.reserved_cohort_id and profile.reserved_cohort and profile.reserved_cohort.start_date:
            return profile.reserved_cohort.start_date.isoformat()
        return None

    def get_reserved_cohort_end_date(self, obj):
        if obj.role != UserRole.STUDENT or (self._has_active_tuition(obj) and self._get_enrolled_cohort(obj) is not None):
            return None
        profile = self._get_student_profile(obj)
        if profile and profile.reserved_cohort_id and profile.reserved_cohort and profile.reserved_cohort.end_date:
            return profile.reserved_cohort.end_date.isoformat()
        return None

    def get_reservation_expires_at(self, obj):
        if obj.role != UserRole.STUDENT or (self._has_active_tuition(obj) and self._get_enrolled_cohort(obj) is not None):
            return None
        profile = self._get_student_profile(obj)
        if profile and profile.reservation_expires_at:
            return profile.reservation_expires_at.isoformat()
        return None

    def get_tuition_fee_rwf(self, obj) -> int:
        from apps.payments.models import TuitionConfig
        return int(TuitionConfig.get_active().tuition_fee_rwf)

    def get_has_active_tuition(self, obj) -> bool:
        return self._has_active_tuition(obj)

    def validate_profile_photo(self, file_obj):
        return validate_image_upload(file_obj, max_size_mb=5)

    class Meta:
        model = User
        fields = [
            "id",
            "phone_number",
            "email",
            "first_name",
            "last_name",
            "full_name",
            "role",
            "status",
            "student_id",
            "enrollment_status",
            "tuition_payment_status",
            "tuition_payment_method",
            "tuition_payment_reference",
            "cohort_name",
            "cohort_code",
            "cohort_start_date",
            "cohort_end_date",
            "cohort_phase",
            "reserved_cohort_name",
            "reserved_cohort_start_date",
            "reserved_cohort_end_date",
            "reservation_expires_at",
            "tuition_fee_rwf",
            "has_active_tuition",
            "profile_photo",
            "biography",
            "links",
            "contact_methods",
            "two_factor_enabled",
            "two_factor_method",
            "date_of_birth",
            # Consent state (read-only; use /consent/ endpoints to change)
            "has_accepted_terms",
            "has_accepted_privacy_policy",
            "terms_accepted",
            "privacy_accepted",
            "terms_of_service_accepted_at",
            "privacy_policy_accepted_at",
            "created_at",
            "last_login",
            "last_login_ip",
        ]
        read_only_fields = [
            "id",
            "phone_number",
            "role",
            "status",
            "student_id",
            "enrollment_status",
            "tuition_payment_status",
            "tuition_payment_method",
            "tuition_payment_reference",
            "cohort_name",
            "cohort_code",
            "cohort_start_date",
            "cohort_end_date",
            "cohort_phase",
            "reserved_cohort_name",
            "reserved_cohort_start_date",
            "reserved_cohort_end_date",
            "reservation_expires_at",
            "tuition_fee_rwf",
            "has_active_tuition",
            "has_accepted_terms",
            "has_accepted_privacy_policy",
            "terms_accepted",
            "privacy_accepted",
            "terms_of_service_accepted_at",
            "privacy_policy_accepted_at",
            "created_at",
            "last_login",
            "last_login_ip",
        ]



class StudentProfileSerializer(serializers.ModelSerializer):
    """Student-specific extended profile (language, license category, streak)."""

    class Meta:
        model = StudentProfile
        fields = [
            "preferred_language",
            "license_category",
            "enrollment_date",
            "current_streak_days",
            "longest_streak_days",
            "last_activity_date",
        ]
        read_only_fields = [
            "enrollment_date",
            "current_streak_days",
            "longest_streak_days",
            "last_activity_date",
        ]


class StudentEligibilitySerializer(serializers.Serializer):
    """Response serializer for 3-pillar student exam eligibility."""

    eligible = serializers.BooleanField()
    reasons = serializers.ListField(child=serializers.CharField())
    criteria = serializers.DictField()

