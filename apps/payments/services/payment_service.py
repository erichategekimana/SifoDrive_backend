"""
apps/payments/services/payment_service.py
=========================================
MTN and Airtel MoMo payment orchestration service.
Handles payment initiation, polling status, PostgreSQL transaction logging,
and asynchronous webhook fulfillment.
"""
import logging
import uuid
from typing import Any, Dict, Optional

from decimal import Decimal
from django.db import transaction as db_transaction
from django.utils import timezone

from apps.payments.services.momo_client import MTNMomoClient, MTNMomoException

logger = logging.getLogger(__name__)


class PaymentService:
    """Orchestrates mobile money transactions across MTN and Airtel."""

    @classmethod
    def initiate_momo_charge(
        cls,
        amount: int,
        payer_phone: str,
        external_id: str,
        payer_message: str = "Payment for exam practice",
        payee_note: str = "SifoDrive Exam Credits",
        reference_id: Optional[str] = None,
        recipient_phone: Optional[str] = None,
        package_key: str = "",
        credits_added: int = 0,
        user: Optional[Any] = None,
        fee_type: str = "PRACTICE_EXAM_CREDITS",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Initiates a MoMo RequestToPay on the customer's phone and logs the
        initial transaction to PostgreSQL.
        """
        ref_id = reference_id or str(uuid.uuid4())
        client = MTNMomoClient()

        # Persist Transaction in PostgreSQL BEFORE invoking external MTN API
        cls.record_pending_transaction(
            reference_id=ref_id,
            amount=amount,
            payer_phone=payer_phone,
            recipient_phone=recipient_phone or payer_phone,
            external_id=external_id,
            fee_type=fee_type,
            package_key=package_key,
            credits_added=credits_added,
            user=user,
            metadata=metadata,
            initial_status="INITIATED",
        )

        # Send RequestToPay to MTN MoMo
        try:
            result = client.request_to_pay(
                reference_id=ref_id,
                amount=amount,
                payer_phone=payer_phone,
                external_id=external_id,
                payer_message=payer_message,
                payee_note=payee_note,
            )
        except Exception as exc:
            cls.record_failed_transaction(reference_id=ref_id, reason=str(exc))
            raise

        # Advance DB record to PENDING now that MTN accepted the request
        try:
            from apps.payments.models import Transaction
            ref_uuid = uuid.UUID(ref_id) if isinstance(ref_id, str) else ref_id
            Transaction.objects.filter(idempotency_key=ref_uuid, status="INITIATED").update(
                status="PENDING", updated_at=timezone.now()
            )
        except Exception as exc:
            logger.warning("Could not advance Transaction to PENDING in PostgreSQL: %s", exc)

        return result

    @classmethod
    def record_pending_transaction(
        cls,
        reference_id: str,
        amount: int,
        payer_phone: str,
        recipient_phone: str,
        external_id: str,
        fee_type: str = "PRACTICE_EXAM_CREDITS",
        package_key: str = "",
        credits_added: int = 0,
        user: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
        initial_status: str = "PENDING",
    ):
        """Attempts to log the initiated transaction into PostgreSQL Transaction table."""
        try:
            from apps.payments.models import Transaction
            from apps.core.utils import PhoneNumberUtils

            payer_user = user if (user and getattr(user, 'is_authenticated', False)) else None
            clean_payer = PhoneNumberUtils.normalize(payer_phone) or payer_phone
            clean_recipient = PhoneNumberUtils.normalize(recipient_phone) or recipient_phone

            meta = dict(metadata or {})
            meta["external_id"] = external_id

            ref_uuid = uuid.UUID(reference_id) if isinstance(reference_id, str) else reference_id

            Transaction.objects.create(
                payer=payer_user,
                phone_number=clean_payer,
                recipient_phone=clean_recipient,
                provider="MTN",
                fee_type=fee_type,
                amount=amount,
                currency="RWF",
                status=initial_status,
                external_id=str(external_id or "")[:120],
                idempotency_key=ref_uuid,
                package_key=package_key,
                credits_added=credits_added,
                metadata=meta,
            )
            logger.info(
                "Recorded Transaction in PostgreSQL [%s]: ref=%s, phone=%s, amount=%s",
                initial_status,
                reference_id,
                PhoneNumberUtils.obfuscate(clean_payer),
                amount,
            )
        except Exception as exc:
            logger.warning("Could not persist Transaction in PostgreSQL (fallback to JSON ledger active): %s", exc)

    @classmethod
    def record_successful_transaction(
        cls,
        reference_id: str,
        financial_transaction_id: Optional[str] = None,
        webhook_payload: Optional[Dict[str, Any]] = None,
    ):
        """Atomically updates PostgreSQL Transaction record to SUCCESSFUL (idempotent)."""
        try:
            from django.db import transaction as db_tx
            from apps.payments.models import Transaction
            ref_uuid = uuid.UUID(reference_id) if isinstance(reference_id, str) else reference_id
            with db_tx.atomic():
                tx = Transaction.objects.select_for_update().filter(idempotency_key=ref_uuid).first()
                if not tx or tx.status == "SUCCESSFUL":
                    return
                tx.status = "SUCCESSFUL"
                if financial_transaction_id:
                    tx.provider_transaction_id = str(financial_transaction_id)
                tx.completed_at = timezone.now()
                if webhook_payload:
                    tx.webhook_payload = webhook_payload
                tx.save(update_fields=["status", "provider_transaction_id", "completed_at", "webhook_payload", "updated_at"])
                logger.info("Updated Transaction in PostgreSQL [SUCCESSFUL]: ref=%s, tx_id=%s", reference_id, financial_transaction_id)
        except Exception as exc:
            logger.warning("Could not update Transaction in PostgreSQL: %s", exc)

    @classmethod
    def record_failed_transaction(
        cls,
        reference_id: str,
        reason: Optional[str] = None,
        webhook_payload: Optional[Dict[str, Any]] = None,
    ):
        """Atomically updates PostgreSQL Transaction record to FAILED unless already SUCCESSFUL."""
        try:
            from django.db import transaction as db_tx
            from apps.payments.models import Transaction
            ref_uuid = uuid.UUID(reference_id) if isinstance(reference_id, str) else reference_id
            with db_tx.atomic():
                tx = Transaction.objects.select_for_update().filter(idempotency_key=ref_uuid).first()
                if not tx or tx.status in ("SUCCESSFUL", "FAILED"):
                    return
                tx.status = "FAILED"
                tx.failed_reason = reason or "Payment failed or rejected"
                if webhook_payload:
                    tx.webhook_payload = webhook_payload
                tx.save(update_fields=["status", "failed_reason", "webhook_payload", "updated_at"])
                logger.info("Updated Transaction in PostgreSQL [FAILED]: ref=%s, reason=%s", reference_id, reason)
        except Exception as exc:
            logger.warning("Could not update Transaction to FAILED in PostgreSQL: %s", exc)

    @classmethod
    def check_momo_status(cls, reference_id: str) -> Dict[str, Any]:
        """Polls the status of an ongoing MoMo transaction from MTN."""
        client = MTNMomoClient()
        return client.get_transaction_status(reference_id)

    @classmethod
    def handle_momo_webhook(
        cls,
        payload: Dict[str, Any],
        headers: Dict[str, Any],
        query_params: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Processes incoming webhook callbacks from MTN MoMo.
        Extracts reference ID and status, fulfills exam credits, and updates PostgreSQL.
        """
        from apps.examinations.services.credit_service import ExamCreditService

        # Extract transaction reference from headers, query params, or body
        ref_id = (
            headers.get("X-Reference-Id")
            or headers.get("x-reference-id")
            or query_params.get("ref")
            or query_params.get("reference_id")
            or payload.get("referenceId")
            or payload.get("reference_id")
        )

        financial_tx_id = payload.get("financialTransactionId") or payload.get("financial_transaction_id")
        raw_status = (payload.get("status") or "").upper()

        # If reference ID is missing in header/body, look up indexed external_id in PostgreSQL
        if not ref_id and payload.get("externalId"):
            ext_id = str(payload.get("externalId"))
            try:
                from apps.payments.models import Transaction
                tx_match = (
                    Transaction.objects.filter(external_id=ext_id)
                    .only("idempotency_key")
                    .first()
                )
                if tx_match:
                    ref_id = str(tx_match.idempotency_key)
            except Exception as exc:
                logger.warning("Failed indexed external_id lookup in webhook: %s", exc)

        if not ref_id:
            logger.error("MoMo webhook received without reference ID: %s", payload)
            return {
                "success": False,
                "message": "Missing transaction reference ID in webhook callback.",
            }

        ref_str = str(ref_id)
        logger.info("Processing MoMo webhook for ref=%s, claimed_status=%s, tx_id=%s", ref_str, raw_status, financial_tx_id)

        # Always verify transaction status authoritatively with MTN MoMo Collection API
        # (never trust client-supplied webhook payload alone).
        try:
            verified = cls.check_momo_status(ref_str)
        except Exception as exc:
            logger.error("MoMo webhook verification failed against MTN API for ref=%s: %s", ref_str, exc)
            return {
                "success": False,
                "reference_id": ref_str,
                "payment_status": "UNVERIFIED",
                "message": "Could not verify transaction status with MTN MoMo.",
            }

        verified_status = (verified.get("status") or "PENDING").upper()
        verified_tx_id = verified.get("financialTransactionId") or financial_tx_id

        # Verify expected amount & currency against our PostgreSQL Transaction record when present
        try:
            from apps.payments.models import Transaction
            ref_uuid = uuid.UUID(ref_str)
            with db_transaction.atomic():
                tx = Transaction.objects.select_for_update().filter(idempotency_key=ref_uuid).first()
                if tx and verified_status in ("SUCCESS", "SUCCESSFUL"):
                    momo_amount = verified.get("amount")
                    momo_currency = (verified.get("currency") or "").upper()
                    if momo_amount is not None and Decimal(str(momo_amount)) < Decimal(str(tx.amount)):
                        logger.error(
                            "MoMo amount mismatch for ref=%s: expected=%s got=%s",
                            ref_str, tx.amount, momo_amount,
                        )
                        return {
                            "success": False,
                            "reference_id": ref_str,
                            "payment_status": "AMOUNT_MISMATCH",
                            "message": "Verified payment amount does not match expected amount.",
                        }
                    if momo_currency and tx.currency and momo_currency != tx.currency.upper():
                        logger.error(
                            "MoMo currency mismatch for ref=%s: expected=%s got=%s",
                            ref_str, tx.currency, momo_currency,
                        )
                        return {
                            "success": False,
                            "reference_id": ref_str,
                            "payment_status": "CURRENCY_MISMATCH",
                            "message": "Verified payment currency does not match expected currency.",
                        }
        except ValueError:
            pass

        if verified_status in ("SUCCESS", "SUCCESSFUL"):
            fulfillment = ExamCreditService.fulfill_successful_momo_payment(
                reference_id=ref_str,
                financial_transaction_id=verified_tx_id,
                webhook_payload=verified,
            )
            cls.record_successful_transaction(
                reference_id=ref_str,
                financial_transaction_id=verified_tx_id,
                webhook_payload=verified,
            )
            tuition_result = cls.fulfill_student_tuition(ref_str)
            return {
                "success": True,
                "reference_id": ref_str,
                "payment_status": "SUCCESSFUL",
                "message": (tuition_result or {}).get("message")
                or fulfillment.get("message", "Payment fulfilled successfully."),
            }

        elif verified_status in ("FAIL", "FAILED", "REJECTED", "TIMEOUT"):
            reason = verified.get("reason") or payload.get("reason") or "Payment was rejected or cancelled on customer device."
            ExamCreditService.mark_payment_failed(
                reference_id=ref_str,
                reason=reason,
                webhook_payload=verified,
            )
            cls.record_failed_transaction(
                reference_id=ref_str,
                reason=reason,
                webhook_payload=verified,
            )
            return {
                "success": True,
                "reference_id": ref_str,
                "payment_status": "FAILED",
                "message": reason,
            }

        return {
            "success": True,
            "reference_id": ref_str,
            "payment_status": verified_status or "PENDING",
            "message": "Callback received for pending transaction.",
        }

    @classmethod
    def fulfill_student_tuition(cls, reference_id: str) -> Optional[Dict[str, Any]]:
        """
        Idempotently fulfills a successful STUDENT_TUITION payment:
        upgrades an active GUEST payer to STUDENT and ensures student_id assignment.
        """
        try:
            from apps.payments.models import Transaction
            from apps.accounts.constants import AccountStatus, UserRole
            from apps.accounts.services.student_service import StudentService

            ref_uuid = uuid.UUID(reference_id) if isinstance(reference_id, str) else reference_id
            tx = (
                Transaction.objects.select_related("payer")
                .filter(idempotency_key=ref_uuid, fee_type="STUDENT_TUITION")
                .first()
            )
            if not tx or not tx.payer:
                return None

            payer = tx.payer
            if payer.role == UserRole.GUEST and payer.status == AccountStatus.ACTIVE and payer.is_active:
                # Never fabricate Privacy Policy consent (Rwanda Law No. 058/2021 Art. 6 & 17).
                # Explicit consent is enforced when initiating tuition payment or upgrading.
                StudentService.upgrade_guest_to_student(payer)

            if payer.role == UserRole.STUDENT:
                from apps.accounts.models.student import (
                    StudentProfile,
                    TuitionPaymentMethod,
                    TuitionPaymentStatus,
                )
                from apps.live_classes.services import CohortService

                profile, _ = StudentProfile.objects.get_or_create(user=payer)
                profile.tuition_payment_status = TuitionPaymentStatus.PAID
                profile.tuition_payment_method = TuitionPaymentMethod.MOMO
                # Auto-assign MTN MoMo transaction reference just like payment status
                profile.tuition_payment_reference = (
                    (tx.provider_transaction_id or "").strip() or str(reference_id)
                )
                profile.tuition_updated_at = timezone.now()
                profile.save(
                    update_fields=[
                        "tuition_payment_status",
                        "tuition_payment_method",
                        "tuition_payment_reference",
                        "tuition_updated_at",
                        "updated_at",
                    ]
                )

                CohortService.confirm_reserved_or_enroll_student(payer)
                if not payer.student_id:
                    StudentService.assign_student_id(payer)

            return {
                "upgraded": True,
                "role": payer.role,
                "student_id": payer.student_id,
                "message": "Tuition payment confirmed and student access activated.",
            }
        except Exception as exc:
            logger.error("Failed to fulfill student tuition for ref=%s: %s", reference_id, exc)
            return None

    @classmethod
    def check_tuition_payment_status(cls, reference_id: str, user) -> Dict[str, Any]:
        """
        Checks the MoMo status for a STUDENT_TUITION transaction belonging to `user`,
        fulfilling upgrade immediately when SUCCESSFUL.
        """
        from apps.payments.models import Transaction

        ref_uuid = uuid.UUID(reference_id) if isinstance(reference_id, str) else reference_id
        tx = Transaction.objects.filter(
            idempotency_key=ref_uuid,
            payer=user,
            fee_type="STUDENT_TUITION",
        ).first()
        if not tx:
            raise ValueError("Tuition transaction not found.")

        if tx.status == "SUCCESSFUL":
            cls.fulfill_student_tuition(reference_id)
            return {"reference_id": reference_id, "status": "SUCCESSFUL", "upgraded": True}

        if tx.status == "FAILED":
            return {"reference_id": reference_id, "status": "FAILED", "reason": tx.failed_reason}

        momo_res = cls.check_momo_status(reference_id)
        raw_status = (momo_res.get("status") or "PENDING").upper()

        if raw_status in ("SUCCESS", "SUCCESSFUL"):
            cls.record_successful_transaction(
                reference_id=reference_id,
                financial_transaction_id=momo_res.get("financialTransactionId"),
                webhook_payload=momo_res,
            )
            cls.fulfill_student_tuition(reference_id)
            return {"reference_id": reference_id, "status": "SUCCESSFUL", "upgraded": True}

        if raw_status in ("FAIL", "FAILED", "REJECTED", "TIMEOUT"):
            reason = momo_res.get("reason") or "Payment was rejected or cancelled."
            cls.record_failed_transaction(reference_id=reference_id, reason=reason, webhook_payload=momo_res)
            return {"reference_id": reference_id, "status": "FAILED", "reason": reason}

        return {"reference_id": reference_id, "status": "PENDING"}

    @classmethod
    def has_active_tuition(cls, user, *, use_cache: bool = True) -> bool:
        """
        Check if a student has PAID, CONDITIONAL, or tuition-exempt standing,
        or a confirmed SUCCESSFUL STUDENT_TUITION transaction.
        Cohort membership alone NEVER grants active tuition status.
        Result is memoized on the in-memory User instance for the duration of the request.
        """
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if use_cache and hasattr(user, "_cached_has_active_tuition"):
            return bool(user._cached_has_active_tuition)

        from apps.accounts.models.student import StudentProfile, TuitionPaymentStatus
        from apps.payments.models import Transaction

        profile = getattr(user, "_cached_student_profile", None)
        if profile is None and "student_profile" in getattr(user._state, "fields_cache", {}):
            profile = user._state.fields_cache.get("student_profile")
        if profile is None:
            profile = StudentProfile.objects.filter(user=user).only(
                "tuition_payment_status", "tuition_exempt"
            ).first()

        result = bool(
            profile
            and (
                profile.tuition_exempt
                or profile.tuition_payment_status in (TuitionPaymentStatus.PAID, TuitionPaymentStatus.CONDITIONAL)
            )
        )
        if not result:
            result = Transaction.objects.filter(
                payer=user,
                fee_type="STUDENT_TUITION",
                status="SUCCESSFUL",
            ).exists()

        user._cached_has_active_tuition = result
        return result
