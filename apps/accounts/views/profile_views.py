"""
apps/accounts/views/profile_views.py
======================================
User self-service profile views.

Endpoints:
  GET  /auth/me/                 → UserProfileView (retrieve)
  PATCH /auth/me/                → UserProfileView (update)
  GET  /auth/me/student-profile/ → StudentProfileView (retrieve)
  PATCH /auth/me/student-profile/ → StudentProfileView (update)
"""

import logging

from rest_framework import generics, permissions
from rest_framework.exceptions import NotFound

from apps.core.mixins import SuccessResponseMixin
from apps.accounts.serializers import (
    StudentProfileSerializer,
    UserProfileSerializer,
)

logger = logging.getLogger(__name__)


class UserProfileView(SuccessResponseMixin, generics.RetrieveUpdateAPIView):
    """
    GET  /api/v1/auth/me/  — Retrieve authenticated user's profile.
    PATCH /api/v1/auth/me/ — Update profile fields (first_name, last_name, email,
                              profile_photo, date_of_birth).
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = UserProfileSerializer

    def get_object(self):
        return self.request.user

    def retrieve(self, request, *args, **kwargs):
        return self.success_response(data=self.get_serializer(self.get_object()).data)

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(data=serializer.data, message="Profile updated.")


class StudentProfileView(SuccessResponseMixin, generics.RetrieveUpdateAPIView):
    """
    GET  /api/v1/auth/me/student-profile/
    PATCH /api/v1/auth/me/student-profile/

    Student-specific extended profile: preferred language, license category, streak.
    Only accessible to authenticated users with a StudentProfile (STUDENT role).
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = StudentProfileSerializer

    def get_object(self):
        try:
            return self.request.user.student_profile
        except AttributeError:
            raise NotFound("Student profile not found. Are you registered as a student?")

    def retrieve(self, request, *args, **kwargs):
        return self.success_response(data=self.get_serializer(self.get_object()).data)

    def update(self, request, *args, **kwargs):
        serializer = self.get_serializer(self.get_object(), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(data=serializer.data, message="Student profile updated.")


class StudentEligibilityView(SuccessResponseMixin, generics.GenericAPIView):
    """
    GET /api/v1/auth/me/student-profile/eligibility/
    Evaluates 3-pillar criteria: tuition paid, live class attendance >= 75%, foundational modules 100%.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from apps.accounts.services.student_service import StudentService
        data = StudentService.check_exam_eligibility(request.user)
        return self.success_response(data=data)


class UserDataExportView(SuccessResponseMixin, generics.GenericAPIView):
    """
    GET /api/v1/auth/me/export/
    Rwanda Law No. 058/2021 (Art. 18 & 20 — Right of Access & Data Portability).
    Exports the authenticated user's personal profile, consent records, bookings,
    exam sessions, certificates, and payment history as JSON.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from django.utils import timezone
        from apps.booking.models import BookingApplication
        from apps.examinations.models import Certificate, ExamSession
        from apps.payments.models import Transaction

        user = request.user

        bookings = list(
            BookingApplication.objects.filter(applicant=user)
            .values(
                "id", "ticket_number", "license_category", "state",
                "preferred_district", "testing_center", "confirmed_test_date",
                "price_rwf", "submitted_at", "completed_at",
            )
        )
        exams = list(
            ExamSession.objects.filter(student=user)
            .values(
                "id", "track", "status", "score", "total_questions",
                "passed", "started_at", "submitted_at", "published_at",
            )
        )
        certificates = list(
            Certificate.objects.filter(student=user)
            .values("id", "certificate_number", "issue_date", "is_valid")
        )
        transactions = list(
            Transaction.objects.filter(payer=user)
            .values("id", "fee_type", "amount", "currency", "status", "provider", "created_at", "completed_at")
        )

        export_payload = {
            "exported_at": timezone.now().isoformat(),
            "law_reference": "Rwanda Law No. 058/2021 (Articles 18 & 20)",
            "account": {
                "id": str(user.id),
                "first_name": user.first_name,
                "last_name": user.last_name,
                "phone_number": user.phone_number,
                "email": user.email,
                "role": user.role,
                "status": user.status,
                "student_id": user.student_id,
                "date_of_birth": user.date_of_birth.isoformat() if user.date_of_birth else None,
                "biography": user.biography,
                "created_at": user.created_at.isoformat() if user.created_at else None,
                "last_login": user.last_login.isoformat() if user.last_login else None,
            },
            "consents": {
                "terms_of_service_accepted": user.terms_of_service_accepted,
                "terms_of_service_accepted_at": (
                    user.terms_of_service_accepted_at.isoformat() if user.terms_of_service_accepted_at else None
                ),
                "privacy_policy_accepted": user.privacy_policy_accepted,
                "privacy_policy_accepted_at": (
                    user.privacy_policy_accepted_at.isoformat() if user.privacy_policy_accepted_at else None
                ),
            },
            "bookings": bookings,
            "exam_sessions": exams,
            "certificates": certificates,
            "payments": transactions,
        }
        return self.success_response(data=export_payload, message="Personal data export generated.")


class UserDataErasureView(SuccessResponseMixin, generics.GenericAPIView):
    """
    POST /api/v1/auth/me/delete/
    Rwanda Law No. 058/2021 (Art. 22 — Right to Erasure / Anonymization).
    Requires current_password and confirm=True. Anonymizes personal identifiers and
    purges biometric/proctoring media & NIDs while preserving anonymized statutory
    financial and audit records.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        import uuid
        from django.db import transaction as db_tx
        from rest_framework import status as drf_status
        from rest_framework.response import Response
        from apps.accounts.constants import AccountStatus
        from apps.booking.models import BookingApplication
        from apps.core.utils import blacklist_all_user_tokens
        from apps.examinations.models import ExamSession, ProctoringEvent

        user = request.user
        current_password = str(request.data.get("current_password") or "")
        confirmed = bool(request.data.get("confirm", False))

        if not confirmed:
            return Response(
                {"success": False, "error": {"code": "confirmation_required", "message": "Please set confirm=true to permanently erase your personal data."}},
                status=drf_status.HTTP_400_BAD_REQUEST,
            )
        if not current_password or not user.check_password(current_password):
            return Response(
                {"success": False, "error": {"code": "invalid_password", "message": "Current password is incorrect."}},
                status=drf_status.HTTP_400_BAD_REQUEST,
            )

        with db_tx.atomic():
            # Purge biometric/proctoring media linked to the user's exam sessions
            sessions = ExamSession.objects.filter(student=user)
            for sess in sessions.exclude(identity_image=""):
                sess.identity_image.delete(save=False)
                sess.identity_image = ""
                sess.save(update_fields=["identity_image", "updated_at"])
            for ev in ProctoringEvent.objects.filter(session__in=sessions).exclude(snapshot_image=""):
                ev.snapshot_image.delete(save=False)
                ev.snapshot_image = ""
                ev.save(update_fields=["snapshot_image", "updated_at"])
            for ev in ProctoringEvent.objects.filter(session__in=sessions).exclude(media_file=""):
                ev.media_file.delete(save=False)
                ev.media_file = ""
                ev.save(update_fields=["media_file", "updated_at"])

            # Purge encrypted NIDs and confirmation PDFs from user's bookings
            for booking in BookingApplication.objects.filter(applicant=user):
                if booking.confirmation_pdf:
                    booking.confirmation_pdf.delete(save=False)
                    booking.confirmation_pdf = ""
                booking.national_id_encrypted = ""
                booking.national_id_hash = ""
                booking.first_name = "Anonymized"
                booking.last_name = "Applicant"
                booking.phone_number = ""
                booking.save(update_fields=[
                    "national_id_encrypted", "national_id_hash", "confirmation_pdf",
                    "first_name", "last_name", "phone_number", "updated_at",
                ])

            # Anonymize User PII while keeping row integrity for statutory audit/financial trails
            if user.profile_photo:
                user.profile_photo.delete(save=False)
                user.profile_photo = ""
            anon_token = uuid.uuid4().hex[:12]
            user.first_name = "Anonymized"
            user.last_name = "User"
            user.email = None
            user.phone_number = f"del-{anon_token}"
            user.national_id_encrypted = ""
            user.date_of_birth = None
            user.biography = ""
            user.links = []
            user.contact_methods = []
            user.status = AccountStatus.DEACTIVATED
            user.is_active = False
            user.set_unusable_password()
            user.save()

        blacklist_all_user_tokens(user)
        return self.success_response(
            message="Your account and personal data have been anonymized and deactivated."
        )


class WithdrawPrivacyConsentView(SuccessResponseMixin, generics.GenericAPIView):
    """
    POST /api/v1/auth/consent/withdraw/
    Rwanda Law No. 058/2021 (Art. 8 — Right to Withdraw Consent).
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        user = request.user
        user.privacy_policy_accepted = False
        user.privacy_policy_accepted_at = None
        user.save(update_fields=["privacy_policy_accepted", "privacy_policy_accepted_at", "updated_at"])
        try:
            from apps.audit.models import AuditAction, AuditLog
            AuditLog.objects.create_log(
                action=AuditAction.CONSENT_PRIVACY,
                performed_by=user,
                target_user=user,
                request=request,
                context={"policy": "privacy_policy", "withdrawn": True},
            )
        except Exception:
            pass
        return self.success_response(
            message="Privacy Policy consent withdrawn. Identity-requiring features are now restricted."
        )

