"""
apps/payments/views/payment_views.py
====================================
Mobile Money Payments API views.
"""
import uuid
from django.conf import settings
from rest_framework import generics, permissions, status
from rest_framework.views import APIView
from apps.core.mixins import SuccessResponseMixin
from apps.accounts.constants import AccountStatus, UserRole
from apps.payments.models import Transaction, TuitionConfig
from apps.payments.serializers import TransactionSerializer
from apps.payments.services.payment_service import PaymentService
from apps.payments.services.momo_client import MTNMomoException


class TransactionListView(SuccessResponseMixin, generics.ListAPIView):
    """List authenticated user's transactions."""
    serializer_class = TransactionSerializer

    def get_queryset(self):
        return Transaction.objects.filter(payer=self.request.user)


class InitiateTuitionPaymentView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/payments/tuition/initiate/
    Initiates a real MTN MoMo RequestToPay for STUDENT_TUITION upgrade/activation.
    """
    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "payment"

    def post(self, request):
        user = request.user
        if user.status != AccountStatus.ACTIVE or not user.is_active:
            return self.error_response(
                code="account_inactive",
                message="Account must be verified and active before initiating tuition payment.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        if not getattr(user, "privacy_policy_accepted", False):
            return self.error_response(
                code="privacy_policy_required",
                message="Please accept the Privacy Policy before initiating tuition payment.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        payer_phone = (request.data.get("phone_number") or user.phone_number or "").strip()
        if not payer_phone:
            return self.error_response(
                code="invalid_phone",
                message="A valid Mobile Money phone number is required.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        config = TuitionConfig.get_active()
        if not config.momo_enabled:
            return self.error_response(
                code="momo_disabled",
                message="MTN Mobile Money tuition payments are currently disabled. Please use Bank Transfer or Sponsored enrollment.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        amount = int(config.tuition_fee_rwf)
        ref_id = str(uuid.uuid4())
        external_id = f"TUITION-{str(user.id)[:8]}-{ref_id[:8]}"

        try:
            PaymentService.initiate_momo_charge(
                amount=amount,
                payer_phone=payer_phone,
                external_id=external_id,
                payer_message="Sifo Drive Student Tuition Fee",
                payee_note="SifoDrive Student Tuition",
                reference_id=ref_id,
                recipient_phone=user.phone_number,
                fee_type="STUDENT_TUITION",
                user=user,
                metadata={"upgrade_user_id": str(user.id)},
            )
        except MTNMomoException as exc:
            return self.error_response(
                code="momo_initiation_failed",
                message=str(exc) or "Could not initiate Mobile Money payment.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )

        return self.success_response(
            data={
                "reference_id": ref_id,
                "amount": amount,
                "currency": "RWF",
                "status": "PENDING",
            },
            message="MoMo payment prompt sent to your phone.",
            status_code=status.HTTP_201_CREATED,
        )


class CheckTuitionPaymentStatusView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/payments/tuition/status/<reference_id>/
    Polls MoMo payment status for an authenticated user's tuition transaction.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, reference_id: str):
        try:
            result = PaymentService.check_tuition_payment_status(reference_id, request.user)
            return self.success_response(data=result)
        except ValueError as exc:
            return self.error_response(code="not_found", message=str(exc), status_code=status.HTTP_404_NOT_FOUND)
        except MTNMomoException as exc:
            return self.error_response(
                code="momo_status_failed",
                message=str(exc) or "Could not verify Mobile Money payment status.",
                status_code=status.HTTP_502_BAD_GATEWAY,
            )


class TuitionConfigView(SuccessResponseMixin, APIView):
    """
    GET   /api/v1/payments/tuition/config/ — Read live student tuition fee, hold hours, & payment methods.
    PATCH /api/v1/payments/tuition/config/ — System Admin updates student tuition pricing & payment controls.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        config = TuitionConfig.get_active()
        return self.success_response(data=config.to_dict())

    def patch(self, request):
        user = request.user
        if not (user.is_superuser or getattr(user, "role", None) == UserRole.SYSTEM_ADMIN):
            return self.error_response(
                code="forbidden",
                message="Only System Administrators can update student tuition settings.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        config = TuitionConfig.get_or_create_active()
        data = request.data

        if "tuition_fee_rwf" in data:
            try:
                fee = int(data["tuition_fee_rwf"])
                if fee < 100:
                    raise ValueError()
                config.tuition_fee_rwf = fee
            except (TypeError, ValueError):
                return self.error_response(
                    code="invalid_fee",
                    message="Tuition fee must be a valid amount in RWF (at least 100 RWF).",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        if "seat_hold_hours" in data:
            try:
                hours = int(data["seat_hold_hours"])
                if hours < 1 or hours > 720:
                    raise ValueError()
                config.seat_hold_hours = hours
            except (TypeError, ValueError):
                return self.error_response(
                    code="invalid_hold_hours",
                    message="Seat hold duration must be between 1 and 720 hours.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        for bool_field in ("momo_enabled", "bank_transfer_enabled", "sponsored_enabled"):
            if bool_field in data:
                setattr(config, bool_field, bool(data[bool_field]))

        if not (config.momo_enabled or config.bank_transfer_enabled or config.sponsored_enabled):
            return self.error_response(
                code="no_payment_method",
                message="At least one payment method must remain enabled.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        for str_field in ("bank_name", "bank_account_name", "bank_account_number", "bank_instructions"):
            if str_field in data and data[str_field] is not None:
                setattr(config, str_field, str(data[str_field]).strip())

        config.updated_by = user
        config.save()
        return self.success_response(
            data=config.to_dict(),
            message="Student tuition finance settings saved successfully.",
        )
