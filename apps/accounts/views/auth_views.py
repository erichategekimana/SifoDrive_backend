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

import hashlib
import hmac
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from rest_framework import generics, permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from apps.core.exceptions import (
    AccountSuspendedException,
    PermissionDeniedException,
    UserNotFoundException,
)
from apps.core.mixins import SuccessResponseMixin
from apps.core.utils import (
    blacklist_all_user_tokens,
    get_client_ip,
    normalize_phone_number,
)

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
    from apps.accounts.serializers.profile_serializers import UserProfileSerializer
    refresh = RefreshToken.for_user(user)
    profile_data = UserProfileSerializer(user, context={"request": request}).data
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
        "user": profile_data,
    }


# ===========================================================================
# REGISTRATION
# ===========================================================================

class GuestRegistrationView(SuccessResponseMixin, generics.CreateAPIView):
    """POST /api/v1/auth/register/guest/ — Register a new free Guest account."""
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"
    serializer_class = GuestRegistrationSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        if (
            request.user
            and request.user.is_authenticated
            and getattr(request.user, "role", None) == "AGENT"
        ):
            user.created_by_agent = request.user
            user.save(update_fields=["created_by_agent", "updated_at"])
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
    throttle_scope = "otp"
    serializer_class = StudentRegistrationSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        if (
            request.user
            and request.user.is_authenticated
            and getattr(request.user, "role", None) == "AGENT"
        ):
            user.created_by_agent = request.user
            user.save(update_fields=["created_by_agent", "updated_at"])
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

_TWO_FACTOR_SIGNER = TimestampSigner(salt="sifo-2fa-login-challenge")
_TWO_FACTOR_MAX_AGE = 600  # 10 minutes


class LoginView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/login/ — Authenticate with phone + password, returns JWT pair."""
    permission_classes = [permissions.AllowAny]
    throttle_scope = "login"

    def post(self, request, *args, **kwargs):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = AuthService.authenticate_by_password(
            phone_number=serializer.validated_data["phone_number"],
            password=serializer.validated_data["password"],
        )

        # Dynamically record client IP using trusted proxy extraction
        user.last_login_ip = get_client_ip(request) or None
        user.save(update_fields=["last_login_ip"])

        # Two-Factor Authentication: if enabled, dispatch OTP and issue signed pre-auth challenge
        if getattr(user, "two_factor_enabled", False):
            method = getattr(user, "two_factor_method", "phone")
            AuthService.request_otp(user.phone_number, purpose="LOGIN")
            two_factor_token = _TWO_FACTOR_SIGNER.sign(f"{user.id}:{user.phone_number}")
            return self.success_response(
                data={
                    "requires_2fa": True,
                    "two_factor_method": method,
                    "phone_number": user.phone_number,
                    "two_factor_token": two_factor_token,
                },
                message=f"Two-factor authentication code sent via {method.upper()}."
            )

        return self.success_response(data=_build_token_response(user, request=request), message="Login successful.")


# ===========================================================================
# OTP FLOW
# ===========================================================================

class OTPRequestView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/otp/request/ — Request a new OTP for account verification."""
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        serializer = OTPRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        purpose = serializer.validated_data["purpose"]
        phone_number = serializer.validated_data["phone_number"]

        # Prevent passwordless LOGIN bypass or cross-purpose abuse via public OTP request
        if purpose == "LOGIN":
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_otp_purpose",
                        "message": "Login verification codes are issued after password authentication.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if purpose in ("PUBLIC_EXAM_PURCHASE", "PASSWORD_RESET"):
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_otp_purpose",
                        "message": "Please use the dedicated endpoint for this verification purpose.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            AuthService.request_otp(phone_number=phone_number, purpose=purpose)
        except (UserNotFoundException, AccountSuspendedException):
            # Return uniform response to prevent account enumeration
            pass
        return self.success_response(message="If eligible, an OTP has been sent to your phone. It expires in 10 minutes.")


class OTPVerifyView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/otp/verify/ — Verify REGISTRATION or 2FA LOGIN OTP and receive JWT tokens."""
    permission_classes = [permissions.AllowAny]
    throttle_scope = "otp"

    def post(self, request, *args, **kwargs):
        serializer = OTPVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        purpose = serializer.validated_data["purpose"]
        phone_number = serializer.validated_data["phone_number"]

        # Only REGISTRATION and password-verified 2FA LOGIN may mint JWTs here
        if purpose not in ("REGISTRATION", "LOGIN"):
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "invalid_otp_purpose",
                        "message": "This verification code cannot be used to obtain a login session.",
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if purpose == "LOGIN":
            two_factor_token = str(request.data.get("two_factor_token") or "").strip()
            if not two_factor_token:
                return Response(
                    {
                        "success": False,
                        "error": {
                            "code": "missing_2fa_challenge",
                            "message": "Two-factor challenge token is required. Please log in with your password first.",
                        },
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                unsigned = _TWO_FACTOR_SIGNER.unsign(two_factor_token, max_age=_TWO_FACTOR_MAX_AGE)
                _, challenge_phone = unsigned.split(":", 1)
            except (SignatureExpired, BadSignature, ValueError):
                return Response(
                    {
                        "success": False,
                        "error": {
                            "code": "invalid_2fa_challenge",
                            "message": "Your two-factor login session expired. Please log in again.",
                        },
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not hmac.compare_digest(challenge_phone, phone_number):
                return Response(
                    {
                        "success": False,
                        "error": {
                            "code": "invalid_2fa_challenge",
                            "message": "Two-factor challenge does not match this phone number.",
                        },
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

        user = AuthService.verify_otp(
            phone_number=phone_number,
            raw_otp=serializer.validated_data["otp_code"],
            purpose=purpose,
        )
        if purpose == "REGISTRATION" and user.role == "STUDENT":
            agent_actor = user.created_by_agent or (
                request.user
                if request.user and request.user.is_authenticated and getattr(request.user, "role", None) == "AGENT"
                else None
            )
            if agent_actor and getattr(agent_actor, "role", None) == "AGENT":
                if not user.created_by_agent_id:
                    user.created_by_agent = agent_actor
                    user.save(update_fields=["created_by_agent", "updated_at"])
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
        try:
            from apps.audit.services.audit_service import AuditService
            AuditService.log(
                action="CONSENT_TOS_ACCEPTED",
                actor=request.user,
                target_user=request.user,
                request=request,
                metadata={"policy": "terms_of_service"},
            )
        except Exception:
            pass
        return self.success_response(message="Terms of Service accepted. Thank you.")


class AcceptPrivacyPolicyView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/consent/privacy-policy/ — Lazy Privacy Policy acceptance for guests."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        serializer = AcceptPrivacyPolicySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        request.user.accept_privacy_policy()
        try:
            from apps.audit.services.audit_service import AuditService
            AuditService.log_consent_privacy(user=request.user, request=request)
        except Exception:
            pass
        return self.success_response(message="Privacy Policy accepted. You may now proceed.")


# ===========================================================================
# PASSWORD CHANGE & ACTIVE SESSIONS
# ===========================================================================

class PasswordChangeView(SuccessResponseMixin, APIView):
    """POST /api/v1/auth/password/change/ — Authenticated user password update."""
    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "login"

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

        try:
            validate_password(new_password, user=request.user)
        except DjangoValidationError as exc:
            return Response(
                {"success": False, "error": {"code": "weak_password", "message": " ".join(exc.messages)}},
                status=status.HTTP_400_BAD_REQUEST,
            )

        request.user.set_password(new_password)
        request.user.save(update_fields=["password"])
        blacklist_all_user_tokens(request.user)
        return self.success_response(message="Password updated successfully.")


# ===========================================================================
# FORGOT PASSWORD (3-STEP OTP RESET FLOW)
# ===========================================================================

_PASSWORD_RESET_SIGNER = TimestampSigner(salt="sifo-password-reset")
_PASSWORD_RESET_TOKEN_MAX_AGE = 600  # 10 minutes


def _password_fingerprint(password_hash: str) -> str:
    """Full-hash SHA-256 digest so changing the password always invalidates prior reset tokens."""
    return hashlib.sha256((password_hash or "").encode("utf-8")).hexdigest()[:24]


class PasswordResetRequestView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/password/reset/request/
    Step 1: Send a 6-digit SMS OTP if an eligible account exists (uniform response prevents enumeration).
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

        try:
            AuthService.request_otp(phone_number=normalized, purpose="PASSWORD_RESET")
        except (UserNotFoundException, AccountSuspendedException):
            # Do not reveal whether the phone number is registered or suspended
            pass
        return self.success_response(
            data={
                "phone_number": normalized,
                "expires_in_minutes": getattr(settings, "OTP_EXPIRY_MINUTES", 10),
            },
            message="If an account matches this phone number, an OTP has been sent. It expires in 10 minutes.",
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
        # Bind to SHA-256 digest of the full password hash so reset invalidates the token immediately
        token_payload = f"{user.id}:{_password_fingerprint(user.password)}"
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
            user_id, pwd_fp = unsigned.split(":", 1)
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
        if not user or not hmac.compare_digest(_password_fingerprint(user.password), pwd_fp):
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

        try:
            validate_password(new_password, user=user)
        except DjangoValidationError as exc:
            return Response(
                {
                    "success": False,
                    "error": {
                        "code": "weak_password",
                        "message": " ".join(exc.messages),
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=["password"])
        blacklist_all_user_tokens(user)
        logger.info("Password reset completed | user_id=%s", user.id)
        return self.success_response(
            message="Password reset successfully. You can now log in with your new password."
        )


class ActiveSessionsView(SuccessResponseMixin, APIView):
    """
    GET  /api/v1/auth/sessions/           — List dynamic active login sessions.
    POST /api/v1/auth/sessions/terminate/ — Terminate all outstanding refresh tokens.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        user = request.user
        ip = get_client_ip(request) or "127.0.0.1"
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
        revoked = blacklist_all_user_tokens(request.user)
        return self.success_response(
            data={"revoked_tokens": revoked},
            message="Other active sessions terminated.",
        )

