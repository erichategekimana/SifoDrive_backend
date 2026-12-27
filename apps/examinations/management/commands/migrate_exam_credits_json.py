"""
Management command: migrate_exam_credits_json
=============================================
Idempotently imports legacy JSON files (`exam_packages_config.json`, `exam_credits.json`,
`pending_payments.json`) into PostgreSQL (`ExamPackage`, `ExamCreditAccount`,
`ExamCreditLedgerEntry`, `Transaction`).

Usage:
    python manage.py migrate_exam_credits_json            # dry-run preview
    python manage.py migrate_exam_credits_json --apply    # import into PostgreSQL
    python manage.py migrate_exam_credits_json --apply --archive  # also rename *.json -> *.json.bak
"""

import json
import os
import shutil
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.dateparse import parse_datetime
from django.utils import timezone

from apps.examinations.models import (
    ExamCreditAccount,
    ExamCreditEntryType,
    ExamCreditLedgerEntry,
    ExamPackage,
)
from apps.examinations.services.credit_service import ExamCreditService
from apps.payments.models import Transaction


class Command(BaseCommand):
    help = "Import legacy exam credit/package/pending payment JSON files into PostgreSQL."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write records to PostgreSQL (default is dry-run).")
        parser.add_argument("--archive", action="store_true", help="Rename imported JSON files to .json.bak after --apply.")

    def _read_json(self, path):
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        archive = options["archive"]

        data_dir = os.path.join(settings.BASE_DIR, "data")
        pkg_path = os.path.join(data_dir, "exam_packages_config.json")
        cred_path = os.path.join(data_dir, "exam_credits.json")
        pend_path = os.path.join(data_dir, "pending_payments.json")

        pkg_data = self._read_json(pkg_path) or {}
        cred_data = self._read_json(cred_path) or {}
        pend_data = self._read_json(pend_path) or {}

        mode = "APPLY" if apply_changes else "DRY-RUN"
        self.stdout.write(f"[{mode}] Found: {len(pkg_data)} packages, {len(cred_data)} credit entries, {len(pend_data)} pending payments.")

        # 1. Seed default + override ExamPackage rows
        merged_pkgs = {k: dict(v) for k, v in ExamCreditService.PACKAGES.items()}
        if isinstance(pkg_data, dict):
            for k, v in pkg_data.items():
                if isinstance(v, dict):
                    ku = k.upper()
                    if ku in merged_pkgs:
                        merged_pkgs[ku].update(v)
                    else:
                        merged_pkgs[ku] = v

        order_map = {"BASIC": 1, "REGULAR": 2, "PREMIUM": 3, "ENTERPRISE": 4}
        pkg_count = 0
        acc_count = 0
        ledg_count = 0
        tx_count = 0

        if apply_changes:
            with transaction.atomic():
                for key, item in merged_pkgs.items():
                    ku = key.upper()
                    is_act = bool(item.get("is_active", item.get("isActive", True)))
                    ExamPackage.objects.update_or_create(
                        key=ku,
                        defaults={
                            "name": item.get("name", "Exam"),
                            "name_kinyarwanda": item.get("name_kinyarwanda", item.get("name", "Exam")),
                            "name_french": item.get("name_french", item.get("name", "Exam")),
                            "badge": item.get("badge", ku.title()),
                            "description": item.get("description", ""),
                            "credits": int(item.get("credits", 1) or 1),
                            "min_exams": int(item.get("min_exams", 0) or 0),
                            "max_exams": int(item.get("max_exams", 100) or 100),
                            "default_exams": int(item.get("default_exams", 1) or 1),
                            "price_per_exam_rwf": int(item.get("price_per_exam_rwf", 1000) or 0),
                            "price_rwf": int(item.get("price_rwf", 1000) or 0),
                            "weekly_price_rwf": int(item["weekly_price_rwf"]) if item.get("weekly_price_rwf") is not None else None,
                            "monthly_price_rwf": int(item["monthly_price_rwf"]) if item.get("monthly_price_rwf") is not None else None,
                            "annual_price_rwf": int(item["annual_price_rwf"]) if item.get("annual_price_rwf") is not None else None,
                            "is_active": is_act,
                            "sort_order": order_map.get(ku, 99),
                        },
                    )
                    pkg_count += 1

                # 2. Import credit accounts (skip duplicate UUID-aliased entries pointing to same phone)
                for raw_key, rec in cred_data.items():
                    if not isinstance(rec, dict):
                        continue
                    phone_key = ExamCreditService.normalize_identifier(rec.get("phone_number") or raw_key)
                    if not phone_key:
                        continue
                    # Skip non-phone UUID alias keys when phone_number exists
                    if raw_key != phone_key and len(raw_key) == 36 and "-" in raw_key:
                        continue

                    last_p = parse_datetime(rec["last_purchased_at"]) if rec.get("last_purchased_at") else None
                    acc, created = ExamCreditAccount.objects.get_or_create(
                        identifier=phone_key,
                        defaults={
                            "full_name": str(rec.get("full_name") or "").strip(),
                            "credits_balance": max(0, int(rec.get("credits", 0) or 0)),
                            "total_purchased": max(0, int(rec.get("total_purchased", 0) or 0)),
                            "total_consumed": max(0, int(rec.get("total_consumed", 0) or 0)),
                            "last_purchased_at": last_p,
                        },
                    )
                    if created:
                        acc_count += 1

                    running_balance = 0
                    for tx in rec.get("transactions", []):
                        ref_id = str(tx.get("reference_id") or "").strip() or None
                        tx_id = str(tx.get("tx_id") or "").strip()
                        if ref_id and ExamCreditLedgerEntry.objects.filter(reference_id=ref_id).exists():
                            continue
                        if tx_id and ExamCreditLedgerEntry.objects.filter(account=acc, tx_id=tx_id).exists():
                            continue
                        delta = int(tx.get("credits_added", 0) or 0)
                        running_balance += max(0, delta)
                        entry = ExamCreditLedgerEntry.objects.create(
                            account=acc,
                            entry_type=ExamCreditEntryType.PURCHASE,
                            delta=delta,
                            balance_after=running_balance,
                            tx_id=tx_id,
                            reference_id=ref_id,
                            financial_transaction_id=str(tx.get("financial_transaction_id") or ""),
                            package_key=str(tx.get("package") or ""),
                            package_name=str(tx.get("package_name") or ""),
                            amount_rwf=max(0, int(tx.get("amount_rwf", 0) or 0)),
                            paying_number=str(tx.get("paying_number") or ""),
                            status=str(tx.get("status") or "COMPLETED"),
                        )
                        if tx.get("created_at"):
                            dt = parse_datetime(tx["created_at"])
                            if dt:
                                ExamCreditLedgerEntry.objects.filter(id=entry.id).update(created_at=dt)
                        ledg_count += 1

                # 3. Import pending/historical MoMo payments into Transaction table
                for ref_str, p in pend_data.items():
                    if not isinstance(p, dict):
                        continue
                    try:
                        ref_uuid = uuid.UUID(str(p.get("reference_id") or ref_str))
                    except ValueError:
                        continue
                    raw_status = str(p.get("status") or "PENDING").upper()
                    mapped_status = "SUCCESSFUL" if raw_status == "COMPLETED" else raw_status
                    if mapped_status not in ("INITIATED", "PENDING", "SUCCESSFUL", "FAILED"):
                        mapped_status = "PENDING"
                    ftx = str(p.get("financial_transaction_id") or "").strip() or None
                    if ftx and Transaction.objects.filter(provider_transaction_id=ftx).exclude(idempotency_key=ref_uuid).exists():
                        ftx = None
                    meta = {
                        "full_name": p.get("full_name", ""),
                        "exam_count": p.get("credits", 0),
                        "agent_id": p.get("agent_id"),
                        "enterprise_id": p.get("enterprise_id", ""),
                        "enterprise_name": p.get("enterprise_name", ""),
                        "enterprise_duration": p.get("enterprise_duration", ""),
                        "package_name": p.get("package_name", ""),
                        "external_id": p.get("external_id", ""),
                        "imported_from_json": True,
                    }
                    _, created = Transaction.objects.get_or_create(
                        idempotency_key=ref_uuid,
                        defaults={
                            "phone_number": str(p.get("paying_number") or p.get("recipient_phone") or ""),
                            "recipient_phone": str(p.get("recipient_phone") or ""),
                            "provider": "MTN",
                            "fee_type": "PRACTICE_EXAM_CREDITS",
                            "amount": Decimal(str(p.get("amount_rwf", 0) or 0)),
                            "currency": "RWF",
                            "status": mapped_status,
                            "provider_transaction_id": ftx,
                            "external_id": str(p.get("external_id") or "")[:120],
                            "package_key": str(p.get("package_key") or ""),
                            "credits_added": max(0, int(p.get("credits", 0) or 0)),
                            "webhook_payload": p.get("webhook_payload"),
                            "failed_reason": str(p.get("failed_reason") or "")[:500],
                            "metadata": meta,
                            "completed_at": parse_datetime(p["completed_at"]) if p.get("completed_at") else None,
                        },
                    )
                    if created:
                        tx_count += 1

            self.stdout.write(self.style.SUCCESS(
                f"Imported: {pkg_count} packages, {acc_count} accounts, {ledg_count} ledger entries, {tx_count} transactions."
            ))

            if archive:
                ts = timezone.now().strftime("%Y%m%d%H%M%S")
                for path in (pkg_path, cred_path, pend_path):
                    if os.path.exists(path):
                        bak_path = f"{path}.{ts}.json.bak" if not path.endswith(".json") else f"{path}.bak"
                        if os.path.exists(bak_path):
                            bak_path = f"{path}.{ts}.bak"
                        shutil.move(path, bak_path)
                        self.stdout.write(self.style.WARNING(f"Archived {os.path.basename(path)} -> {os.path.basename(bak_path)}"))
        else:
            self.stdout.write("Run with --apply to import into PostgreSQL (and --archive to keep .json.bak copies).")
