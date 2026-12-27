"""
Regression tests for PostgreSQL-backed ExamCreditService, row-level locking,
idempotent fulfillment, mark_payment_failed, and package cache invalidation.
"""

import uuid
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from apps.examinations.models import (
    ExamCreditAccount,
    ExamCreditEntryType,
    ExamCreditLedgerEntry,
    ExamPackage,
)
from apps.examinations.services.credit_service import ExamCreditService
from apps.payments.models import Transaction
from apps.payments.services.payment_service import PaymentService


class ExamCreditServicePostgresTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_package_catalog_caches_and_invalidates_on_save(self):
        pkg = ExamPackage.objects.create(
            key="BASIC",
            badge="Basic",
            price_per_exam_rwf=1000,
            price_rwf=1000,
            is_active=True,
        )
        loaded = ExamCreditService._load_packages_config()
        self.assertEqual(loaded["BASIC"]["price_per_exam_rwf"], 1000)

        pkg.price_per_exam_rwf = 1200
        pkg.save()
        reloaded = ExamCreditService._load_packages_config()
        self.assertEqual(reloaded["BASIC"]["price_per_exam_rwf"], 1200)

    def test_fulfill_successful_momo_payment_is_idempotent(self):
        ref_id = str(uuid.uuid4())
        Transaction.objects.create(
            phone_number="+250788000111",
            recipient_phone="+250788000111",
            provider="MTN",
            fee_type="PRACTICE_EXAM_CREDITS",
            amount=Decimal("2000"),
            currency="RWF",
            status="PENDING",
            external_id="SIFO-IDEMP1",
            idempotency_key=uuid.UUID(ref_id),
            package_key="BASIC",
            credits_added=2,
            metadata={"full_name": "Test Candidate", "exam_count": 2},
        )

        res1 = ExamCreditService.fulfill_successful_momo_payment(
            reference_id=ref_id,
            financial_transaction_id="MTN-FTX-001",
        )
        res2 = ExamCreditService.fulfill_successful_momo_payment(
            reference_id=ref_id,
            financial_transaction_id="MTN-FTX-001",
        )

        self.assertEqual(res1["status"], "SUCCESSFUL")
        self.assertEqual(res2["status"], "SUCCESSFUL")
        acc = ExamCreditAccount.objects.get(identifier="+250788000111")
        self.assertEqual(acc.credits_balance, 2)
        self.assertEqual(
            ExamCreditLedgerEntry.objects.filter(
                reference_id=ref_id, entry_type=ExamCreditEntryType.PURCHASE
            ).count(),
            1,
        )

    def test_mark_payment_failed_never_overwrites_successful(self):
        ref_id = str(uuid.uuid4())
        tx = Transaction.objects.create(
            phone_number="+250788000222",
            recipient_phone="+250788000222",
            provider="MTN",
            fee_type="PRACTICE_EXAM_CREDITS",
            amount=Decimal("1000"),
            currency="RWF",
            status="SUCCESSFUL",
            idempotency_key=uuid.UUID(ref_id),
            package_key="BASIC",
            credits_added=1,
        )
        res = ExamCreditService.mark_payment_failed(ref_id, reason="Late failure")
        self.assertEqual(res["status"], "SUCCESSFUL")
        tx.refresh_from_db()
        self.assertEqual(tx.status, "SUCCESSFUL")

        # Also verify PaymentService terminal-state guard
        PaymentService.record_failed_transaction(ref_id, reason="Webhook late fail")
        tx.refresh_from_db()
        self.assertEqual(tx.status, "SUCCESSFUL")

    @patch("apps.payments.services.payment_service.PaymentService.check_momo_status")
    def test_check_payment_status_fulfills_outside_lock(self, mock_status):
        ref_id = str(uuid.uuid4())
        Transaction.objects.create(
            phone_number="+250788000333",
            recipient_phone="+250788000333",
            provider="MTN",
            fee_type="PRACTICE_EXAM_CREDITS",
            amount=Decimal("3000"),
            currency="RWF",
            status="PENDING",
            idempotency_key=uuid.UUID(ref_id),
            package_key="BASIC",
            credits_added=3,
            metadata={"exam_count": 3},
        )
        mock_status.return_value = {"status": "SUCCESSFUL", "financial_transaction_id": "FTX-999"}

        res = ExamCreditService.check_payment_status(ref_id)
        self.assertEqual(res["status"], "SUCCESSFUL")
        self.assertEqual(res["current_balance"], 3)
        self.assertTrue(ExamCreditService.consume_credit("+250788000333"))
        acc = ExamCreditAccount.objects.get(identifier="+250788000333")
        self.assertEqual(acc.credits_balance, 2)
