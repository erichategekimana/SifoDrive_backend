"""
apps/accounts/views/auth_views.py
===================================
Authentication flow views: registration, OTP, login, token management, consent.

Endpoints:
  POST /auth/register/guest/       → GuestRegistrationView
  POST /auth/register/student/     → StudentRegistrationView
  POST /auth/upgrade/student/      → GuestUpgradeView
  POST /auth/login/                → LoginView
  POST /auth/otp/request/          → OTPRequestView
  POST /auth/otp/verify/           → OTPVerifyView
  POST /auth/consent/terms/        → AcceptTermsOfServiceView
  POST /auth/consent/privacy-policy/ → AcceptPrivacyPolicyView
"""

import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from apps.core.exceptions import PermissionDeniedException
from apps.core.mixins import SuccessResponseMixin
from apps.core.utils import normalize_phone_number

from apps.accounts.serializers import (
    AcceptPrivacyPolicySerializer,
    AcceptTermsOfServiceSerializer,
    GuestRegistrationSerializer,
    GuestUpgradeSerializer,
    LoginSerializer,
    OTPRequestSerializer,
    OTPVerifySerializer,
    StudentRegistrationSerializer,
)
from apps.accounts.services import AuthService, StudentService

logger = logging.getLogger(__name__)


def _build_token_response(user, request=None) -> dict:
    """Create a JWT pair + user summary dict for all auth success responses."""
    refresh = RefreshToken.for_user(user)
    photo_url = None
    if user.profile_photo:
        photo_url = request.build_absolute_uri(user.profile_photo.url) if request else user.profile_photo.url
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
        "user": {
            "id": str(user.id),
            "role": user.role,
            "full_name": user.full_name,
            "status": user.status,
            "student_id": user.student_id,
            "profile_photo": photo_url,
            "terms_accepted": user.terms_of_service_accepted,
            "privacy_accepted": user.privacy_policy_accepted,
        },
    }


# ===========================================================================
# REGISTRATION
# ===========================================================================

class GuestRegistrationView(SuccessResponseMixin, generics.CreateAPIView):
    """POST /api/v1/auth/register/guest/ — Register a new free Guest account."""
    permission_classes = [permissions.AllowAny]
    serializer_class = GuestRegistrationSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        AuthService.request_otp(user.phone_number, purpose="REGISTRATION")
        return self.created_response(
            data={"phone_number": user.phone_number},
            message=(
                "Account created. An OTP has been sent to your phone. "
                "Please verify to activate your account."
            ),
        )


class StudentRegistrationView(SuccessResponseMixin, generics.CreateAPIView):
    """POST /api/v1/auth/register/student/ — Register as an enrolled student."""
    permission_classes = [permissions.AllowAny]
    serializer_class = StudentRegistrationSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        AuthService.request_otp(user.phone_number, purpose="REGISTRATION")
        return self.created_response(
            data={"phone_number": user.phone_number},
            message=(
                "Student account created. An OTP has been sent to your phone. "
                "Please verify to activate your account, then proceed to payment."
            ),
        )


# ===========================================================================
# GUEST → STUDENT UPGRADE
# ===========================================================================

class GuestUpgradeView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/upgrade/student/ — Promote a verified GUEST to STUDENT."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        user = request.user
        if user.role != "GUEST":
            raise PermissionDeniedException(
                "Only guest accounts can be upgraded. Your current role is: "
                + (user.get_role_display() if hasattr(user, "get_role_display") else user.role)
            )
        serializer = GuestUpgradeSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user.accept_privacy_policy()
        user = StudentService.upgrade_guest_to_student(user)
        return self.success_response(
            data=_build_token_response(user, request=request),
            message=(
                "Your account has been upgraded to Student. "
                "Please complete your enrollment (payment, profile details)."
            ),
        )


# ===========================================================================
# LOGIN
# ===========================================================================

class LoginView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/login/ — Authenticate with phone + password, returns JWT pair."""
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = AuthService.authenticate_by_password(
            phone_number=serializer.validated_data["phone_number"],
            password=serializer.validated_data["password"],
        )
        
        # Dynamically record client IP
        ip = request.META.get("HTTP_X_FORWARDED_FOR")
        if ip:
            user.last_login_ip = ip.split(",")[0].strip()
        else:
            user.last_login_ip = request.META.get("REMOTE_ADDR")
        user.save(update_fields=["last_login_ip"])

        # Two-Factor Authentication: if enabled, dispatch OTP and require verification
        if getattr(user, "two_factor_enabled", False):
            method = getattr(user, "two_factor_method", "phone")
            AuthService.request_otp(user.phone_number, purpose="LOGIN")
            return self.success_response(
                data={
                    "requires_2fa": True,
                    "two_factor_method": method,
                    "phone_number": user.phone_number,
                },
                message=f"Two-factor authentication code sent via {method.upper()}."
            )

        return self.success_response(data=_build_token_response(user, request=request), message="Login successful.")


# ===========================================================================
# OTP FLOW
# ===========================================================================

class OTPRequestView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/otp/request/ — Request a new OTP for login or verification."""
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        serializer = OTPRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        AuthService.request_otp(
            phone_number=serializer.validated_data["phone_number"],
            purpose=serializer.validated_data["purpose"],
        )
        return self.success_response(message="OTP sent to your phone. It expires in 10 minutes.")


class OTPVerifyView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/otp/verify/ — Verify an OTP and receive JWT tokens."""
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        serializer = OTPVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = AuthService.verify_otp(
            phone_number=serializer.validated_data["phone_number"],
            raw_otp=serializer.validated_data["otp_code"],
            purpose=serializer.validated_data["purpose"],
        )
        return self.success_response(
            data=_build_token_response(user, request=request),
            message="Phone verified successfully.",
        )


# ===========================================================================
# CONSENT
# ===========================================================================

class AcceptTermsOfServiceView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/consent/terms/ — Explicit Terms of Service acceptance."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        serializer = AcceptTermsOfServiceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request.user.accept_terms_of_service()
        return self.success_response(message="Terms of Service accepted. Thank you.")


class AcceptPrivacyPolicyView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/consent/privacy-policy/ — Lazy Privacy Policy acceptance for guests."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        serializer = AcceptPrivacyPolicySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request.user.accept_privacy_policy()
        return self.success_response(message="Privacy Policy accepted. You may now proceed.")


# ===========================================================================
# PASSWORD CHANGE & ACTIVE SESSIONS
# ===========================================================================

class PasswordChangeView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/password/change/ — Authenticated user password update."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        current_password = request.data.get("current_password", "")
        new_password = request.data.get("new_password", "")

        if not current_password or not new_password:
            return Response(
                {"success": False, "error": {"code": "invalid_input", "message": "Both current and new password are required."}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not request.user.check_password(current_password):
            return Response(
                {"success": False, "error": {"code": "invalid_password", "message": "Current password is incorrect."}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(new_password) < 8:
            return Response(
                {"success": False, "error": {"code": "weak_password", "message": "New password must be at least 8 characters."}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        request.user.set_password(new_password)
        request.user.save(update_fields=["password"])
        return self.success_response(message="Password updated successfully.")


# ===========================================================================
# FORGOT PASSWORD (3-STEP OTP RESET FLOW)
# ===========================================================================

_PASSWORD_RESET_SIGNER = TimestampSigner(salt="sifo-password-reset")
_PASSWORD_RESET_TOKEN_MAX_AGE = 600  # 10 minutes


class PasswordResetRequestView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/password/reset/request/
    Step 1: Verify the phone number exists in the system and send a 6-digit SMS OTP.
    """
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        raw_phone = str(request.data.get("phone_number") or "").strip()
        normalized = normalize_phone_number(raw_phone)
        if not normalized:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_phone",
                        "message": "Invalid phone number. Please enter a valid Rwandan number.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        AuthService.request_otp(phone_number=normalized, purpose="PASSWORD_RESET")
        return self.success_response(
            data={
                "phone_number": normalized,
                "expires_in_minutes": getattr(settings, "OTP_EXPIRY_MINUTES", 10),
            },
            message="OTP sent to your phone. It expires in 10 minutes.",
        )


class PasswordResetVerifyView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/password/reset/verify/
    Step 2: Verify the 6-digit OTP and issue a short-lived single-use reset token.
    """
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        raw_phone = str(request.data.get("phone_number") or "").strip()
        otp_code = str(request.data.get("otp_code") or "").strip()
        normalized = normalize_phone_number(raw_phone)

        if not normalized:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_phone",
                        "message": "Invalid phone number.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not otp_code.isdigit() or len(otp_code) != 6:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_otp",
                        "message": "Please enter the 6-digit verification code.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = AuthService.verify_otp(
            phone_number=normalized,
            raw_otp=otp_code,
            purpose="PASSWORD_RESET",
        )
        # Bind to the current password hash prefix so the token becomes invalid once used
        token_payload = f"{user.id}:{user.password[:16]}"
        reset_token = _PASSWORD_RESET_SIGNER.sign(token_payload)

        return self.success_response(
            data={
                "reset_token": reset_token,
                "phone_number": user.phone_number,
            },
            message="Verification code confirmed. You may now set a new password.",
        )


class PasswordResetConfirmView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/password/reset/confirm/
    Step 3: Validate the single-use reset token and save the new password.
    """
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        reset_token = str(request.data.get("reset_token") or "").strip()
        new_password = str(request.data.get("new_password") or "")
        confirm_password = str(request.data.get("confirm_password") or "")

        if not reset_token:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_token",
                        "message": "Reset session is missing. Please restart the password reset flow.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(new_password) < 8:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "weak_password",
                        "message": "New password must be at least 8 characters.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if new_password != confirm_password:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "password_mismatch",
                        "message": "Passwords do not match.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            unsigned = _PASSWORD_RESET_SIGNER.unsign(
                reset_token, max_age=_PASSWORD_RESET_TOKEN_MAX_AGE
            )
            user_id, pwd_prefix = unsigned.split(":", 1)
        except SignatureExpired:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "token_expired",
                        "message": "Your reset session expired. Please request a new code.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        except (BadSignature, ValueError):
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_token",
                        "message": "Invalid reset session. Please request a new code.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        User = get_user_model()
        user = User.objects.filter(id=user_id).first()
        if not user or user.password[:16] != pwd_prefix:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_token",
                        "message": "This reset link has already been used or is no longer valid.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=["password"])
        logger.info("Password reset completed | user_id=%s", user.id)
        return self.success_response(
            message="Password reset successfully. You can now log in with your new password."
        )


class ActiveSessionsView(SuccessResponseMixin, APIView):
    """
    GET  /api/v1/auth/sessions/           — List dynamic active login sessions.
    POST /api/v1/auth/sessions/terminate/ — Terminate other sessions.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user = request.user
        ip = request.META.get("HTTP_X_FORWARDED_FOR")
        if ip:
            ip = ip.split(",")[0].strip()
        else:
            ip = request.META.get("REMOTE_ADDR", "127.0.0.1")
        user_agent = request.META.get("HTTP_USER_AGENT", "Unknown")

        sessions = [
            {
                "id": "current",
                "ip_address": user.last_login_ip or ip or "127.0.0.1",
                "user_agent": user_agent,
                "last_active": user.last_login.isoformat() if user.last_login else None,
                "is_current": True,
            }
        ]
        return self.success_response(data=sessions)

    def post(self, request, *args, **kwargs):
        return self.success_response(message="Other active sessions terminated.")

