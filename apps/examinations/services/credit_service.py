"""
apps/examinations/services/credit_service.py
============================================
Manages exam purchase packages and credit ledger for Guest and Public candidates.
Backed 100% by PostgreSQL (`ExamPackage`, `ExamCreditAccount`, `ExamCreditLedgerEntry`,
and `Transaction`) with row-level `select_for_update()` locking and Redis package caching.
"""

import logging
import uuid
from typing import Any, Dict, List, Optional

from django.core.cache import cache
from django.db import IntegrityError, transaction as db_tx
from django.db.models import Q
from django.utils import timezone

from apps.examinations.models.credits import (
    EXAM_PACKAGES_CACHE_KEY,
    ExamCreditAccount,
    ExamCreditEntryType,
    ExamCreditLedgerEntry,
    ExamPackage,
)

logger = logging.getLogger(__name__)


class ExamCreditService:
    """Manages practice exam credits and MoMo purchases for Guest/Public users."""

    CANDIDATE_ACCESS_SALT = "sifo-candidate-access-salt-v1"
    CANDIDATE_ACCESS_MAX_AGE = 60 * 60 * 5  # 5 hours valid
    AGENT_CANDIDATE_ACCESS_MAX_AGE = 180  # 3 minutes when issued by an agent

    @classmethod
    def generate_candidate_access_token(cls, phone_or_id: str, issued_by_agent: bool = False) -> str:
        """Issues a cryptographically signed, tamper-proof access token for a candidate."""
        from django.core import signing
        key = cls.normalize_identifier(phone_or_id)
        payload = {
            "sub": key,
            "type": "candidate_access",
            "by_agent": bool(issued_by_agent),
            "iat": timezone.now().isoformat(),
        }
        return signing.dumps(payload, salt=cls.CANDIDATE_ACCESS_SALT)

    @classmethod
    def decode_candidate_access_token(cls, token: Optional[str], expected_phone: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Decodes and validates candidate access token, enforcing 3-min TTL if issued by an agent."""
        from django.core import signing
        if not token or not isinstance(token, str):
            return None
        try:
            payload = signing.loads(token.strip(), salt=cls.CANDIDATE_ACCESS_SALT, max_age=cls.CANDIDATE_ACCESS_MAX_AGE)
            if not isinstance(payload, dict) or payload.get("type") != "candidate_access":
                return None
            if payload.get("by_agent"):
                payload = signing.loads(
                    token.strip(),
                    salt=cls.CANDIDATE_ACCESS_SALT,
                    max_age=cls.AGENT_CANDIDATE_ACCESS_MAX_AGE,
                )
            if expected_phone:
                expected_key = cls.normalize_identifier(expected_phone)
                token_phone = cls.normalize_identifier(payload.get("sub", ""))
                if expected_key != token_phone:
                    clean_expected = "".join(ch for ch in expected_key if ch.isdigit())[-9:]
                    clean_token = "".join(ch for ch in token_phone if ch.isdigit())[-9:]
                    if not clean_expected or clean_expected != clean_token:
                        return None
            return payload
        except Exception:
            return None

    @classmethod
    def verify_candidate_access_token(cls, token: Optional[str], expected_phone: Optional[str] = None) -> bool:
        """Verifies if the provided candidate access token is cryptographically authentic and not expired."""
        return cls.decode_candidate_access_token(token, expected_phone) is not None

    PACKAGES = {
        "BASIC": {
            "key": "BASIC",
            "name": "Exam",
            "name_kinyarwanda": "Exam",
            "name_french": "Exam",
            "credits": 1,
            "min_exams": 1,
            "max_exams": 5,
            "default_exams": 1,
            "price_per_exam_rwf": 1000,
            "price_rwf": 1000,
            "badge": "Basic",
            "is_active": True,
            "isActive": True,
            "description": "Full 20-minute, 20-question timed exam with instant results and question rationale.",
        },
        "REGULAR": {
            "key": "REGULAR",
            "name": "Exam",
            "name_kinyarwanda": "Exam",
            "name_french": "Exam",
            "credits": 6,
            "min_exams": 6,
            "max_exams": 10,
            "default_exams": 6,
            "price_per_exam_rwf": 800,
            "price_rwf": 4800,
            "badge": "Regular",
            "is_active": True,
            "isActive": True,
            "description": "6 to 10 distinct randomly generated 20-question practice attempts across official domains.",
        },
        "PREMIUM": {
            "key": "PREMIUM",
            "name": "Exam",
            "name_kinyarwanda": "Exam",
            "name_french": "Exam",
            "credits": 11,
            "min_exams": 11,
            "max_exams": 20,
            "default_exams": 11,
            "price_per_exam_rwf": 700,
            "price_rwf": 7700,
            "badge": "Premium",
            "is_active": True,
            "isActive": True,
            "description": "11 to 20 full mock exams pulling from all official Rwanda Traffic Police theory domains.",
        },
        "ENTERPRISE": {
            "key": "ENTERPRISE",
            "name": "Exam",
            "name_kinyarwanda": "Exam",
            "name_french": "Exam",
            "credits": 9999,
            "min_exams": 0,
            "max_exams": 999999,
            "default_exams": 1,
            "price_per_exam_rwf": 50000,
            "price_rwf": 50000,
            "weekly_price_rwf": 15000,
            "monthly_price_rwf": 50000,
            "annual_price_rwf": 500000,
            "badge": "Enterprise",
            "is_active": True,
            "isActive": True,
            "description": "Unlimited practice exam attempts for driving schools, academies, and institutional cohorts.",
        },
    }

    LEGACY_PACKAGES = {
        "SINGLE": {
            "key": "SINGLE",
            "name": "1 Exam",
            "name_kinyarwanda": "1 Exam",
            "name_french": "1 Exam",
            "credits": 1,
            "min_exams": 1,
            "max_exams": 5,
            "default_exams": 1,
            "price_per_exam_rwf": 1000,
            "price_rwf": 1000,
            "badge": "Basic",
            "description": "Full 20-minute, 20-question timed exam with instant results and question rationale.",
        },
        "BUNDLE_5": {
            "key": "BUNDLE_5",
            "name": "5 Exam",
            "name_kinyarwanda": "5 Exam",
            "name_french": "5 Exam",
            "credits": 5,
            "min_exams": 6,
            "max_exams": 10,
            "default_exams": 6,
            "price_per_exam_rwf": 800,
            "price_rwf": 4000,
            "badge": "Regular",
            "description": "5 distinct randomly generated 20-question practice attempts across official domains.",
        },
        "BUNDLE_10": {
            "key": "BUNDLE_10",
            "name": "10 Exam",
            "name_kinyarwanda": "10 Exam",
            "name_french": "10 Exam",
            "credits": 10,
            "min_exams": 6,
            "max_exams": 10,
            "default_exams": 10,
            "price_per_exam_rwf": 800,
            "price_rwf": 7000,
            "badge": "Regular",
            "description": "10 full mock exams pulling from all official Rwanda Traffic Police theory domains.",
        },
        "UNLIMITED_PASS": {
            "key": "UNLIMITED_PASS",
            "name": "Unlimited Exam",
            "name_kinyarwanda": "Unlimited Exam",
            "name_french": "Unlimited Exam",
            "credits": 50,
            "min_exams": 11,
            "max_exams": 20,
            "default_exams": 20,
            "price_per_exam_rwf": 700,
            "price_rwf": 15000,
            "badge": "Enterprise",
            "description": "Comprehensive 30-day exam readiness marathon with in-depth explanations.",
        },
    }

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    @classmethod
    def normalize_identifier(cls, phone_or_id: str) -> str:
        clean = (phone_or_id or "").strip()
        if "@" in clean:
            return clean.lower()
        return clean.replace(" ", "").replace("-", "")

    @classmethod
    def _alt_phone_key(cls, key: str) -> Optional[str]:
        if key.startswith("07"):
            return "+250" + key[1:]
        if key.startswith("+250"):
            return "0" + key[4:]
        if key.startswith("250"):
            return "0" + key[3:]
        return None

    @classmethod
    def _find_account(cls, phone_or_id: str, for_update: bool = False) -> Optional[ExamCreditAccount]:
        key = cls.normalize_identifier(phone_or_id)
        if not key:
            return None
        alt = cls._alt_phone_key(key)
        qs = ExamCreditAccount.objects.select_for_update() if for_update else ExamCreditAccount.objects.all()
        if alt:
            acc = qs.filter(Q(identifier=key) | Q(identifier=alt)).order_by("-credits_balance", "-updated_at").first()
        else:
            acc = qs.filter(identifier=key).first()
        return acc

    @classmethod
    def _parse_uuid(cls, ref: Any) -> Optional[uuid.UUID]:
        if isinstance(ref, uuid.UUID):
            return ref
        try:
            return uuid.UUID(str(ref))
        except Exception:
            return None

    # -----------------------------------------------------------------------
    # Package Catalog (PostgreSQL + Redis Cache)
    # -----------------------------------------------------------------------

    @classmethod
    def _load_packages_config(cls) -> Dict[str, Dict[str, Any]]:
        cached = cache.get(EXAM_PACKAGES_CACHE_KEY)
        if isinstance(cached, dict) and cached:
            return cached

        packages_dict = {k: dict(v) for k, v in cls.PACKAGES.items()}
        try:
            for row in ExamPackage.objects.all().order_by("sort_order", "price_per_exam_rwf", "key"):
                packages_dict[row.key.upper()] = row.to_dict()
        except Exception as exc:
            logger.warning("Could not load ExamPackage rows from DB (using defaults): %s", exc)

        try:
            cache.set(EXAM_PACKAGES_CACHE_KEY, packages_dict, timeout=600)
        except Exception:
            pass
        return packages_dict

    @classmethod
    def save_packages_config(cls, packages: Any) -> Dict[str, Dict[str, Any]]:
        """Persists package overrides to PostgreSQL `ExamPackage` and clears cache."""
        from apps.examinations.services.exam_service import ExamService
        is_published = ExamService.is_public_exam_published()

        items: List[Dict[str, Any]] = []
        if isinstance(packages, list):
            for item in packages:
                if isinstance(item, dict) and item.get("key"):
                    items.append(item)
        elif isinstance(packages, dict):
            for k, v in packages.items():
                if isinstance(v, dict):
                    merged = dict(v)
                    merged.setdefault("key", k)
                    items.append(merged)

        order_map = {"BASIC": 1, "REGULAR": 2, "PREMIUM": 3, "ENTERPRISE": 4}
        with db_tx.atomic():
            for item in items:
                k_upper = str(item["key"]).strip().upper()
                base = dict(cls.PACKAGES.get(k_upper, {}))
                base.update(item)
                active_val = bool(base.get("isActive", base.get("is_active", True))) if is_published else False

                ExamPackage.objects.update_or_create(
                    key=k_upper,
                    defaults={
                        "name": str(base.get("name", "Exam")),
                        "name_kinyarwanda": str(base.get("name_kinyarwanda", base.get("name", "Exam"))),
                        "name_french": str(base.get("name_french", base.get("name", "Exam"))),
                        "badge": str(base.get("badge", k_upper.title())),
                        "description": str(base.get("description", "")),
                        "credits": int(base.get("credits", 1) or 1),
                        "min_exams": int(base.get("min_exams", 0) or 0),
                        "max_exams": int(base.get("max_exams", 100) or 100),
                        "default_exams": int(base.get("default_exams", 1) or 1),
                        "price_per_exam_rwf": int(base.get("price_per_exam_rwf", 1000) or 0),
                        "price_rwf": int(base.get("price_rwf", 1000) or 0),
                        "weekly_price_rwf": int(base["weekly_price_rwf"]) if base.get("weekly_price_rwf") is not None else None,
                        "monthly_price_rwf": int(base["monthly_price_rwf"]) if base.get("monthly_price_rwf") is not None else None,
                        "annual_price_rwf": int(base["annual_price_rwf"]) if base.get("annual_price_rwf") is not None else None,
                        "is_active": active_val,
                        "sort_order": int(base.get("sort_order", order_map.get(k_upper, 99))),
                    },
                )

        try:
            cache.delete(EXAM_PACKAGES_CACHE_KEY)
        except Exception:
            pass
        return cls._load_packages_config()

    @classmethod
    def get_package_definition(cls, package_key: str) -> Optional[Dict[str, Any]]:
        k = (package_key or "").upper()
        all_pkgs = cls._load_packages_config()
        if k in all_pkgs:
            return all_pkgs[k]
        if k in cls.LEGACY_PACKAGES:
            return cls.LEGACY_PACKAGES[k]
        return None

    @classmethod
    def list_packages(cls) -> List[Dict[str, Any]]:
        from apps.examinations.services.exam_service import ExamService
        if not ExamService.is_public_exam_published():
            return []
        all_pkgs = cls._load_packages_config()
        return [
            pkg for pkg in all_pkgs.values()
            if pkg.get("is_active", True) is not False and pkg.get("isActive", True) is not False
        ]

    # -----------------------------------------------------------------------
    # Candidate Identity & Balances
    # -----------------------------------------------------------------------

    @classmethod
    def get_candidate_name(cls, phone_or_id: str) -> str:
        """Looks up candidate's verified full name from DB credit account, transactions, or User."""
        key = cls.normalize_identifier(phone_or_id)
        if not key:
            return ""
        alt_key = cls._alt_phone_key(key)

        acc = cls._find_account(key)
        if acc and acc.full_name and "***" not in acc.full_name:
            return acc.full_name.strip()

        try:
            from apps.payments.models import Transaction
            q = Q(recipient_phone=key) | (Q(recipient_phone=alt_key) if alt_key else Q(pk__in=[]))
            tx = Transaction.objects.filter(q, fee_type="PRACTICE_EXAM_CREDITS").only("metadata").order_by("-created_at").first()
            if tx and isinstance(tx.metadata, dict) and tx.metadata.get("full_name"):
                name = str(tx.metadata["full_name"]).strip()
                if name and "***" not in name:
                    return name
        except Exception:
            pass

        try:
            from apps.accounts.models import User
            q = Q(phone_number=key) | (Q(phone_number=alt_key) if alt_key else Q(pk__in=[]))
            u = User.objects.filter(q).only("first_name", "last_name").first()
            if u:
                name = (getattr(u, "full_name", None) or f"{u.first_name} {u.last_name}").strip()
                if name:
                    return name
        except Exception:
            pass

        return ""

    @classmethod
    def record_candidate_identity(cls, phone_or_id: str, full_name: str) -> None:
        name = (full_name or "").strip()
        if not name or "***" in name:
            return
        key = cls.normalize_identifier(phone_or_id)
        if not key:
            return

        with db_tx.atomic():
            acc = cls._find_account(key, for_update=True)
            if acc:
                if acc.full_name != name:
                    acc.full_name = name
                    acc.save(update_fields=["full_name", "updated_at"])
            else:
                ExamCreditAccount.objects.create(identifier=key, full_name=name)
        logger.info("Recorded candidate identity for %s", key)

    @classmethod
    def get_credit_balance(cls, phone_or_id: str) -> Dict[str, Any]:
        key = cls.normalize_identifier(phone_or_id)
        alt_key = cls._alt_phone_key(key)
        acc = cls._find_account(key)

        candidate_name = acc.full_name.strip() if (acc and acc.full_name and "***" not in acc.full_name) else cls.get_candidate_name(key)

        is_user = False
        try:
            from apps.accounts.models import User
            q = Q(phone_number=key) | (Q(phone_number=alt_key) if alt_key else Q(pk__in=[]))
            is_user = User.objects.filter(q).exists()
        except Exception:
            pass

        tx_count = 0
        has_activity = False
        if acc:
            tx_count = acc.ledger_entries.filter(entry_type=ExamCreditEntryType.PURCHASE).count()
            has_activity = (
                acc.total_purchased > 0
                or acc.total_consumed > 0
                or tx_count > 0
                or acc.credits_balance > 0
                or bool(acc.full_name)
            )

        is_registered = bool(has_activity or is_user or candidate_name)
        credits_count = acc.credits_balance if acc else 0

        is_enterprise = False
        is_unlimited = False
        enterprise_name = ""
        membership_expires_at = None
        membership_duration = ""
        try:
            from apps.accounts.models.enterprise import EnterpriseRegistration
            from apps.examinations.models.enterprise_membership import EnterpriseExamMembership

            ent_reg = EnterpriseRegistration.find_by_identifier(key)
            if ent_reg:
                is_registered = True
                enterprise_name = ent_reg.institution_name
                membership = EnterpriseExamMembership.get_active_for_identifier(key)
                if membership:
                    is_enterprise = True
                    is_unlimited = True
                    membership_expires_at = membership.expires_at.isoformat()
                    membership_duration = membership.plan_duration
                    candidate_name = ent_reg.institution_name
        except Exception:
            pass

        return {
            "identifier": key,
            "is_registered": is_registered,
            "full_name": candidate_name,
            "candidate_name": candidate_name,
            "credits": credits_count,
            "is_enterprise": is_enterprise,
            "is_unlimited": is_unlimited,
            "enterprise_name": enterprise_name,
            "membership_expires_at": membership_expires_at,
            "membership_duration": membership_duration,
            "total_purchased": acc.total_purchased if acc else 0,
            "total_consumed": acc.total_consumed if acc else 0,
            "last_purchased_at": acc.last_purchased_at.isoformat() if (acc and acc.last_purchased_at) else None,
            "transactions_count": tx_count,
        }

    # -----------------------------------------------------------------------
    # Purchasing, MoMo Initiation, Idempotent Fulfillment & Consumption
    # -----------------------------------------------------------------------

    @classmethod
    def _resolve_package_pricing(
        cls,
        package_key: str,
        exam_count: Optional[int],
    ) -> Dict[str, Any]:
        pkg_key = (package_key or "").upper()
        pkg = cls.get_package_definition(pkg_key)

        if pkg and (not pkg.get("is_active", True) or not pkg.get("isActive", True)):
            raise ValueError(f"The plan '{pkg.get('badge', package_key)}' is currently not active on public pricing.")

        if pkg:
            tier_key = pkg.get("key", pkg_key)
            badge = pkg.get("badge", "Exam")
            rate = int(pkg.get("price_per_exam_rwf", 1000))
            min_c = int(pkg.get("min_exams", 1))
            max_c = int(pkg.get("max_exams", 100))
            default_c = int(pkg.get("default_exams", pkg.get("credits", min_c)))
        elif pkg_key in ("BASIC", "SINGLE"):
            tier_key, badge, rate, min_c, max_c, default_c = "BASIC", "Basic", 1000, 1, 5, 1
        elif pkg_key in ("REGULAR", "BUNDLE_5", "BUNDLE_10"):
            tier_key, badge, rate, min_c, max_c, default_c = "REGULAR", "Regular", 800, 6, 10, 6
        elif pkg_key in ("PREMIUM", "UNLIMITED_PASS"):
            tier_key, badge, rate, min_c, max_c, default_c = "PREMIUM", "Premium", 700, 11, 20, 11
        else:
            raise ValueError(f"Unknown package key '{package_key}'. Available: {list(cls.PACKAGES.keys())}")

        if exam_count is not None and exam_count > 0:
            count = max(min_c, min(exam_count, max_c)) if min_c and max_c else exam_count
            price_rwf = count * rate
        elif pkg_key in cls.LEGACY_PACKAGES and "price_rwf" in cls.LEGACY_PACKAGES[pkg_key]:
            count = int(cls.LEGACY_PACKAGES[pkg_key]["credits"])
            price_rwf = int(cls.LEGACY_PACKAGES[pkg_key]["price_rwf"])
        else:
            count = default_c
            price_rwf = count * rate

        return {
            "pkg": pkg,
            "tier_key": tier_key,
            "badge": badge,
            "count": count,
            "price_rwf": price_rwf,
        }

    @classmethod
    def purchase_package(
        cls,
        phone_number: str,
        paying_number: str,
        package_key: str,
        exam_count: Optional[int] = None,
        user: Optional[Any] = None,
        full_name: str = "",
    ) -> Dict[str, Any]:
        """Direct/simulated purchase issuing exam credits atomically in PostgreSQL."""
        from apps.examinations.services.exam_service import ExamService
        if not ExamService.is_public_exam_published():
            raise ValueError("The Public Examination is currently unpublished. Practice exam plans and packages cannot be purchased.")

        resolved = cls._resolve_package_pricing(package_key, exam_count)
        tier_key = resolved["tier_key"]
        badge = resolved["badge"]
        count = resolved["count"]
        price_rwf = resolved["price_rwf"]

        key = cls.normalize_identifier(phone_number)
        if not key:
            raise ValueError("Phone number is required to credit exam attempts.")

        clean_paying = cls.normalize_identifier(paying_number) or key
        now = timezone.now()
        tx_id = f"MOMO-{uuid.uuid4().hex[:10].upper()}"
        package_name = f"{count} Exam"

        with db_tx.atomic():
            acc = cls._find_account(key, for_update=True)
            if not acc:
                acc = ExamCreditAccount.objects.create(
                    identifier=key,
                    user=user if (user and getattr(user, "is_authenticated", False)) else None,
                    full_name=(full_name or "").strip(),
                )
            elif full_name:
                acc.full_name = str(full_name).strip()

            acc.credits_balance += count
            acc.total_purchased += count
            acc.last_purchased_at = now
            acc.save(update_fields=["full_name", "credits_balance", "total_purchased", "last_purchased_at", "updated_at"])

            ExamCreditLedgerEntry.objects.create(
                account=acc,
                entry_type=ExamCreditEntryType.PURCHASE,
                delta=count,
                balance_after=acc.credits_balance,
                tx_id=tx_id,
                reference_id=None,
                package_key=tier_key,
                package_name=package_name,
                amount_rwf=price_rwf,
                paying_number=clean_paying,
                status="COMPLETED",
            )
            current_balance = acc.credits_balance

        return {
            "tx_id": tx_id,
            "status": "COMPLETED",
            "package": {
                "key": tier_key,
                "name": package_name,
                "credits": count,
                "price_rwf": price_rwf,
                "badge": badge,
            },
            "credits_added": count,
            "current_balance": current_balance,
            "paying_number": clean_paying,
            "recipient_phone": key,
            "message": f"Successfully purchased {package_name}. {count} exam credits added.",
        }

    @classmethod
    def initiate_momo_purchase(
        cls,
        phone_number: str,
        paying_number: str,
        package_key: str,
        exam_count: Optional[int] = None,
        full_name: str = "",
        user: Optional[Any] = None,
        enterprise_duration: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Initiates MoMo RequestToPay and persists the pending `Transaction` in PostgreSQL."""
        from apps.examinations.services.exam_service import ExamService
        from apps.payments.services.payment_service import PaymentService

        if not ExamService.is_public_exam_published():
            raise ValueError("The Public Examination is currently unpublished. Practice exam plans and packages cannot be purchased.")

        resolved = cls._resolve_package_pricing(package_key, exam_count)
        pkg = resolved["pkg"]
        tier_key = resolved["tier_key"]
        count = resolved["count"]
        price_rwf = resolved["price_rwf"]

        enterprise_id = ""
        enterprise_name = ""
        ent_duration = ""

        if tier_key == "ENTERPRISE":
            from apps.accounts.constants import CommissionServiceType, UserRole
            from apps.accounts.models.enterprise import EnterpriseRegistration
            from apps.accounts.services.agent_service import AgentService

            if not user or not getattr(user, "is_authenticated", False) or getattr(user, "role", None) != UserRole.AGENT:
                raise ValueError("The Enterprise plan can only be purchased by an approved Sifo Drive Agent.")
            AgentService.validate_active_agent(user, CommissionServiceType.EXAM_PURCHASE)

            ent_reg = EnterpriseRegistration.find_by_identifier(phone_number)
            if not ent_reg:
                raise ValueError(
                    "Enterprise must be registered first via 'Register Your Institution or School' before purchasing an Enterprise plan."
                )

            ent_duration = (enterprise_duration or "MONTHLY").strip().upper()
            if ent_duration not in ("WEEKLY", "MONTHLY", "ANNUAL"):
                ent_duration = "MONTHLY"

            default_ent_prices = {"WEEKLY": 15000, "MONTHLY": 50000, "ANNUAL": 500000}
            field_name = f"{ent_duration.lower()}_price_rwf"
            price_rwf = int((pkg or {}).get(field_name) or default_ent_prices[ent_duration])
            count = 1
            enterprise_id = str(ent_reg.id)
            enterprise_name = ent_reg.institution_name
            full_name = enterprise_name

        key = cls.normalize_identifier(phone_number)
        if not key:
            raise ValueError("Phone number or email is required to receive exam credits.")

        if full_name and tier_key != "ENTERPRISE":
            cls.record_candidate_identity(key, full_name)

        clean_paying = cls.normalize_identifier(paying_number) or key
        package_name = (
            f"Enterprise ({ent_duration.title()})"
            if tier_key == "ENTERPRISE"
            else (f"{count} Exam" if count == 1 else f"{count} Exams")
        )
        external_id = f"SIFO-{uuid.uuid4().hex[:8].upper()}"
        agent_id = str(user.id) if user and getattr(user, "role", None) == "AGENT" else None

        momo_res = PaymentService.initiate_momo_charge(
            amount=price_rwf,
            payer_phone=clean_paying,
            external_id=external_id,
            payer_message=f"SifoDrive: Pay {price_rwf} RWF for {package_name}",
            payee_note=f"SifoDrive - {key}",
            recipient_phone=key,
            package_key=tier_key,
            credits_added=count,
            user=user,
            fee_type="PRACTICE_EXAM_CREDITS",
            metadata={
                "full_name": full_name or "",
                "exam_count": count,
                "package_name": package_name,
                "agent_id": agent_id,
                "enterprise_id": enterprise_id,
                "enterprise_name": enterprise_name,
                "enterprise_duration": ent_duration,
            },
        )

        ref_id = momo_res["reference_id"]
        return {
            "reference_id": ref_id,
            "status": "PENDING",
            "package_name": package_name,
            "credits": count,
            "amount_rwf": price_rwf,
            "paying_number": clean_paying,
            "phone_number": key,
            "message": f"Payment request of {price_rwf} RWF sent to {clean_paying}. Please check your phone to confirm.",
        }

    @classmethod
    def fulfill_successful_momo_payment(
        cls,
        reference_id: str,
        financial_transaction_id: Optional[str] = None,
        webhook_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Idempotently fulfills exam credits in PostgreSQL upon verified MoMo payment.
        Uses row-level locking on `Transaction` & `ExamCreditAccount` plus a unique
        constraint on `ExamCreditLedgerEntry.reference_id`.
        """
        from apps.payments.models import Transaction

        ref = str(reference_id)
        ref_uuid = cls._parse_uuid(ref)
        if not ref_uuid:
            return {
                "reference_id": ref,
                "status": "FAILED",
                "message": "Invalid transaction reference.",
            }

        with db_tx.atomic():
            tx = Transaction.objects.select_for_update().filter(idempotency_key=ref_uuid).first()
            if not tx:
                # Fallback check if already fulfilled in ledger
                existing = ExamCreditLedgerEntry.objects.select_related("account").filter(reference_id=ref).first()
                if existing:
                    return {
                        "reference_id": ref,
                        "status": "SUCCESSFUL",
                        "credits_added": existing.delta,
                        "current_balance": existing.account.credits_balance,
                        "amount_rwf": existing.amount_rwf,
                        "access_token": cls.generate_candidate_access_token(existing.account.identifier),
                        "message": "Payment confirmed! Your exam credits are ready.",
                    }
                return {
                    "reference_id": ref,
                    "status": "FAILED",
                    "message": "Transaction reference not found.",
                }

            meta = tx.metadata if isinstance(tx.metadata, dict) else {}
            key = cls.normalize_identifier(tx.recipient_phone or tx.phone_number)
            count = int(tx.credits_added or meta.get("exam_count") or 0)
            price_rwf = int(tx.amount or 0)
            tier_key = (tx.package_key or "").upper()
            package_name = str(meta.get("package_name") or (f"{count} Exam" if count == 1 else f"{count} Exams"))
            agent_id = meta.get("agent_id")
            ent_id = meta.get("enterprise_id")
            ent_name = str(meta.get("enterprise_name") or "")
            ent_duration = str(meta.get("enterprise_duration") or "")
            by_agent = bool(agent_id)
            is_enterprise = tier_key == "ENTERPRISE" and bool(ent_id)
            now = timezone.now()
            tx_id = f"MOMO-{ref[:8].upper()}"

            # Idempotency: already marked SUCCESSFUL
            if tx.status == "SUCCESSFUL":
                acc = cls._find_account(key)
                return {
                    "reference_id": ref,
                    "status": "SUCCESSFUL",
                    "credits_added": count,
                    "current_balance": acc.credits_balance if acc else 0,
                    "is_enterprise": is_enterprise,
                    "is_unlimited": is_enterprise,
                    "enterprise_name": ent_name,
                    "amount_rwf": price_rwf,
                    "access_token": cls.generate_candidate_access_token(key, issued_by_agent=by_agent),
                    "session_ttl_seconds": cls.AGENT_CANDIDATE_ACCESS_MAX_AGE if by_agent else cls.CANDIDATE_ACCESS_MAX_AGE,
                    "message": "Payment confirmed! Your exam credits are ready.",
                }

            agent_user = None
            if agent_id:
                try:
                    from apps.accounts.models import User
                    agent_user = User.objects.filter(id=agent_id).first()
                except Exception:
                    agent_user = None

            membership_expires_at = None
            current_balance = 0

            if is_enterprise:
                from apps.accounts.models.enterprise import EnterpriseRegistration
                from apps.examinations.models.enterprise_membership import EnterpriseExamMembership

                ent_reg = EnterpriseRegistration.objects.filter(id=ent_id).first()
                if ent_reg:
                    membership = EnterpriseExamMembership.grant_or_extend(
                        enterprise=ent_reg,
                        duration=ent_duration,
                        agent_user=agent_user,
                        reference_id=ref,
                    )
                    membership_expires_at = membership.expires_at.isoformat()
            else:
                # Double-check ledger entry uniqueness for idempotency
                existing = ExamCreditLedgerEntry.objects.select_related("account").filter(reference_id=ref).first()
                if existing:
                    current_balance = existing.account.credits_balance
                else:
                    acc = cls._find_account(key, for_update=True)
                    if not acc:
                        acc = ExamCreditAccount.objects.create(
                            identifier=key,
                            user=tx.payer,
                            full_name=str(meta.get("full_name") or "").strip(),
                        )
                    elif meta.get("full_name"):
                        acc.full_name = str(meta["full_name"]).strip()

                    acc.credits_balance += count
                    acc.total_purchased += count
                    acc.last_purchased_at = now
                    acc.save(update_fields=["full_name", "credits_balance", "total_purchased", "last_purchased_at", "updated_at"])

                    try:
                        ExamCreditLedgerEntry.objects.create(
                            account=acc,
                            entry_type=ExamCreditEntryType.PURCHASE,
                            delta=count,
                            balance_after=acc.credits_balance,
                            tx_id=tx_id,
                            reference_id=ref,
                            financial_transaction_id=str(financial_transaction_id or ""),
                            package_key=tier_key,
                            package_name=package_name,
                            amount_rwf=price_rwf,
                            paying_number=tx.phone_number,
                            status="COMPLETED",
                        )
                    except IntegrityError:
                        pass
                    current_balance = acc.credits_balance

            # Mark Transaction SUCCESSFUL
            tx.status = "SUCCESSFUL"
            if financial_transaction_id:
                tx.provider_transaction_id = str(financial_transaction_id)
            tx.completed_at = now
            if webhook_payload:
                tx.webhook_payload = webhook_payload
            tx.save(update_fields=["status", "provider_transaction_id", "completed_at", "webhook_payload", "updated_at"])

            if agent_user:
                from apps.accounts.constants import CommissionServiceType
                from apps.accounts.services.agent_service import AgentService
                AgentService.try_record_public_service_commission(
                    user=agent_user,
                    service_type=CommissionServiceType.EXAM_PURCHASE,
                    service_reference=ref,
                    amount_paid_by_client=price_rwf,
                    exam_count=count,
                    enterprise_duration=ent_duration,
                    client_name=ent_name or str(meta.get("full_name") or ""),
                    client_phone=key,
                    notes=f"Exam purchase ({package_name}) for {key}",
                )

        from apps.core.utils import PhoneNumberUtils
        logger.info(
            "Fulfilled MoMo purchase: %s for %s (ref: %s, amount: %d RWF)",
            package_name, PhoneNumberUtils.obfuscate(key), ref, price_rwf
        )

        return {
            "reference_id": ref,
            "status": "SUCCESSFUL",
            "credits_added": count,
            "current_balance": current_balance,
            "is_enterprise": is_enterprise,
            "is_unlimited": is_enterprise,
            "enterprise_name": ent_name,
            "membership_expires_at": membership_expires_at,
            "amount_rwf": price_rwf,
            "tx_id": tx_id,
            "financial_transaction_id": financial_transaction_id,
            "access_token": cls.generate_candidate_access_token(key, issued_by_agent=by_agent),
            "session_ttl_seconds": cls.AGENT_CANDIDATE_ACCESS_MAX_AGE if by_agent else cls.CANDIDATE_ACCESS_MAX_AGE,
            "message": f"Payment of {price_rwf:,} RWF confirmed!",
        }

    @classmethod
    def mark_payment_failed(
        cls,
        reference_id: str,
        reason: Optional[str] = None,
        webhook_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Atomically marks a pending MoMo payment as FAILED unless already SUCCESSFUL."""
        from apps.payments.models import Transaction

        ref = str(reference_id)
        ref_uuid = cls._parse_uuid(ref)
        if ref_uuid:
            with db_tx.atomic():
                tx = Transaction.objects.select_for_update().filter(idempotency_key=ref_uuid).first()
                if tx and tx.status == "SUCCESSFUL":
                    return {
                        "reference_id": ref,
                        "status": "SUCCESSFUL",
                        "message": "Payment was already confirmed.",
                    }
                if tx and tx.status != "FAILED":
                    tx.status = "FAILED"
                    tx.failed_reason = (reason or "Payment was rejected or timed out on your phone.")[:500]
                    if webhook_payload:
                        tx.webhook_payload = webhook_payload
                    tx.save(update_fields=["status", "failed_reason", "webhook_payload", "updated_at"])

        return {
            "reference_id": ref,
            "status": "FAILED",
            "message": reason or "Payment was rejected or timed out on your phone.",
        }

    @classmethod
    def check_payment_status(cls, reference_id: str) -> Dict[str, Any]:
        """
        Checks PostgreSQL `Transaction` first; if still pending, polls MTN MoMo outside
        any DB lock and idempotently fulfills or fails.
        """
        from apps.payments.models import Transaction
        from apps.payments.services.payment_service import PaymentService

        ref = str(reference_id)
        ref_uuid = cls._parse_uuid(ref)
        if not ref_uuid:
            return {"reference_id": ref, "status": "FAILED", "message": "Transaction reference not found."}

        tx = Transaction.objects.filter(idempotency_key=ref_uuid).first()
        if not tx:
            existing = ExamCreditLedgerEntry.objects.select_related("account").filter(reference_id=ref).first()
            if existing:
                return {
                    "reference_id": ref,
                    "status": "SUCCESSFUL",
                    "credits_added": existing.delta,
                    "current_balance": existing.account.credits_balance,
                    "amount_rwf": existing.amount_rwf,
                    "message": "Payment confirmed! Your exam credits are ready.",
                }
            return {"reference_id": ref, "status": "FAILED", "message": "Transaction reference not found."}

        if tx.status == "SUCCESSFUL":
            key = cls.normalize_identifier(tx.recipient_phone or tx.phone_number)
            acc = cls._find_account(key)
            return {
                "reference_id": ref,
                "status": "SUCCESSFUL",
                "credits_added": int(tx.credits_added or 0),
                "current_balance": acc.credits_balance if acc else 0,
                "amount_rwf": int(tx.amount or 0),
                "message": "Payment confirmed! Your exam credits are ready.",
            }

        if tx.status == "FAILED":
            return {
                "reference_id": ref,
                "status": "FAILED",
                "message": tx.failed_reason or "Payment was rejected or timed out on your phone.",
            }

        # Poll MTN MoMo API outside any database lock
        momo_status = PaymentService.check_momo_status(ref)
        raw_status = (momo_status.get("status") or "PENDING").upper()

        if raw_status == "SUCCESSFUL":
            return cls.fulfill_successful_momo_payment(
                reference_id=ref,
                financial_transaction_id=momo_status.get("financial_transaction_id"),
            )

        if raw_status == "FAILED":
            reason = momo_status.get("reason") or "Payment was rejected or timed out on your phone."
            return cls.mark_payment_failed(reference_id=ref, reason=reason)

        return {
            "reference_id": ref,
            "status": "PENDING",
            "message": "Waiting for Mobile Money PIN confirmation on your phone...",
        }

    @classmethod
    def consume_credit(cls, phone_or_id: str) -> bool:
        """Atomically consumes 1 exam credit using row-level PostgreSQL locking."""
        from apps.core.utils import PhoneNumberUtils

        key = cls.normalize_identifier(phone_or_id)
        with db_tx.atomic():
            acc = cls._find_account(key, for_update=True)
            if not acc or acc.credits_balance < 1:
                return False
            acc.credits_balance -= 1
            acc.total_consumed += 1
            acc.save(update_fields=["credits_balance", "total_consumed", "updated_at"])
            ExamCreditLedgerEntry.objects.create(
                account=acc,
                entry_type=ExamCreditEntryType.CONSUME,
                delta=-1,
                balance_after=acc.credits_balance,
                status="COMPLETED",
            )
            remaining = acc.credits_balance

        logger.info("Consumed 1 exam credit for %s. Remaining: %d", PhoneNumberUtils.obfuscate(key), remaining)
        return True

    @classmethod
    def get_all_transactions(cls) -> List[Dict[str, Any]]:
        """Retrieves all guest/public exam purchase transactions from PostgreSQL."""
        entries = (
            ExamCreditLedgerEntry.objects.filter(entry_type=ExamCreditEntryType.PURCHASE)
            .select_related("account")
            .order_by("-created_at")[:500]
        )
        return [
            {
                "tx_id": e.tx_id,
                "reference_id": e.reference_id or "",
                "financial_transaction_id": e.financial_transaction_id,
                "package": e.package_key,
                "package_name": e.package_name,
                "credits_added": e.delta,
                "amount_rwf": e.amount_rwf,
                "paying_number": e.paying_number,
                "recipient_phone": e.account.identifier,
                "status": e.status,
                "created_at": e.created_at.isoformat(),
            }
            for e in entries
        ]
