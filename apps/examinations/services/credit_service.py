"""
apps/examinations/services/credit_service.py
============================================
Manages exam purchase packages and credit ledger for Guest and Public candidates.
Enables paying per exam or purchasing multi-exam bundles via MoMo paying number.
"""

import json
import logging
import os
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

CREDITS_FILE = os.path.join(settings.BASE_DIR, "data", "exam_credits.json")
PACKAGES_CONFIG_FILE = os.path.join(settings.BASE_DIR, "data", "exam_packages_config.json")
PENDING_PAYMENTS_FILE = os.path.join(settings.BASE_DIR, "data", "pending_payments.json")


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

    @classmethod
    def _load_packages_config(cls) -> Dict[str, Dict[str, Any]]:
        packages_dict = {k: dict(v) for k, v in cls.PACKAGES.items()}
        if os.path.exists(PACKAGES_CONFIG_FILE):
            try:
                with open(PACKAGES_CONFIG_FILE, "r", encoding="utf-8") as f:
                    overrides = json.load(f)
                    if isinstance(overrides, dict):
                        for k, v in overrides.items():
                            k_upper = k.upper()
                            if k_upper in packages_dict and isinstance(v, dict):
                                packages_dict[k_upper].update(v)
                            elif isinstance(v, dict):
                                packages_dict[k_upper] = v
                    elif isinstance(overrides, list):
                        for item in overrides:
                            if isinstance(item, dict) and "key" in item:
                                k_upper = str(item["key"]).upper()
                                if k_upper in packages_dict:
                                    packages_dict[k_upper].update(item)
                                else:
                                    packages_dict[k_upper] = item
            except Exception as e:
                logger.error("Failed to load packages config: %s", e)
        return packages_dict

    @classmethod
    def save_packages_config(cls, packages: Any) -> Dict[str, Dict[str, Any]]:
        """Persists package overrides to data/exam_packages_config.json."""
        from apps.examinations.services.exam_service import ExamService
        is_published = ExamService.is_public_exam_published()

        current = cls._load_packages_config()
        if isinstance(packages, list):
            for item in packages:
                if isinstance(item, dict) and "key" in item:
                    k_upper = str(item["key"]).upper()
                    active_val = item.get("isActive", item.get("is_active", True)) if is_published else False
                    clean_item = dict(item)
                    clean_item["isActive"] = bool(active_val)
                    clean_item["is_active"] = bool(active_val)
                    if k_upper in current:
                        current[k_upper].update(clean_item)
                    else:
                        current[k_upper] = clean_item
        elif isinstance(packages, dict):
            for k, v in packages.items():
                if isinstance(v, dict):
                    k_upper = str(k).upper()
                    active_val = v.get("isActive", v.get("is_active", True)) if is_published else False
                    clean_v = dict(v)
                    clean_v["isActive"] = bool(active_val)
                    clean_v["is_active"] = bool(active_val)
                    if k_upper in current:
                        current[k_upper].update(clean_v)
                    else:
                        current[k_upper] = clean_v

        try:
            os.makedirs(os.path.dirname(PACKAGES_CONFIG_FILE), exist_ok=True)
            with open(PACKAGES_CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=2, ensure_ascii=False)
            logger.info("Exam packages config successfully saved to %s", PACKAGES_CONFIG_FILE)
        except Exception as e:
            logger.error("Failed to save packages config: %s", e)

        return current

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

    @classmethod
    def _ledger_lock(cls):
        """Process-safe exclusive file lock protecting JSON credit & payment ledgers."""
        import contextlib
        import fcntl

        @contextlib.contextmanager
        def _ctx():
            lock_path = f"{CREDITS_FILE}.lock"
            os.makedirs(os.path.dirname(lock_path), exist_ok=True)
            with open(lock_path, "a+") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

        return _ctx()

    @classmethod
    def _load_ledger(cls) -> Dict[str, Any]:
        if not os.path.exists(CREDITS_FILE):
            return {}
        try:
            with open(CREDITS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error("Failed to load exam credits ledger: %s", e)
            return {}

    @classmethod
    def _save_ledger(cls, ledger: Dict[str, Any]) -> None:
        try:
            os.makedirs(os.path.dirname(CREDITS_FILE), exist_ok=True)
            temp = f"{CREDITS_FILE}.tmp"
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(ledger, f, indent=2, ensure_ascii=False)
            os.replace(temp, CREDITS_FILE)
        except Exception as e:
            logger.error("Failed to save exam credits ledger: %s", e)

    @classmethod
    def _load_pending_payments(cls) -> Dict[str, Any]:
        if not os.path.exists(PENDING_PAYMENTS_FILE):
            return {}
        try:
            with open(PENDING_PAYMENTS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error("Failed to load pending payments: %s", e)
            return {}

    @classmethod
    def _save_pending_payments(cls, pending: Dict[str, Any]) -> None:
        try:
            os.makedirs(os.path.dirname(PENDING_PAYMENTS_FILE), exist_ok=True)
            temp = f"{PENDING_PAYMENTS_FILE}.tmp"
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(pending, f, indent=2, ensure_ascii=False)
            os.replace(temp, PENDING_PAYMENTS_FILE)
        except Exception as e:
            logger.error("Failed to save pending payments: %s", e)

    @classmethod
    def normalize_identifier(cls, phone_or_id: str) -> str:
        clean = (phone_or_id or "").strip()
        if "@" in clean:
            return clean.lower()
        # Strip spaces and formatting
        return clean.replace(" ", "").replace("-", "")

    @classmethod
    def get_candidate_name(cls, phone_or_id: str) -> str:
        """Looks up candidate's verified full name associated with a phone number or ID."""
        key = cls.normalize_identifier(phone_or_id)
        if not key:
            return ""

        ledger = cls._load_ledger()
        record = ledger.get(key, {})
        if record.get("full_name") and "***" not in str(record["full_name"]):
            return str(record["full_name"]).strip()

        # Try alternative Rwandan phone representations (+2507... vs 07...)
        alt_key = None
        if key.startswith("07"):
            alt_key = "+250" + key[1:]
        elif key.startswith("+250"):
            alt_key = "0" + key[4:]
        elif key.startswith("250"):
            alt_key = "0" + key[3:]

        if alt_key and alt_key in ledger and ledger[alt_key].get("full_name") and "***" not in str(ledger[alt_key]["full_name"]):
            return str(ledger[alt_key]["full_name"]).strip()

        # Check pending payments
        pending = cls._load_pending_payments()
        for p in pending.values():
            p_phone = cls.normalize_identifier(p.get("recipient_phone") or "")
            if (p_phone == key or (alt_key and p_phone == alt_key)) and p.get("full_name"):
                return str(p["full_name"]).strip()

        # Check registered accounts
        try:
            from apps.accounts.models import User
            u = User.objects.filter(phone_number=key).first()
            if not u and alt_key:
                u = User.objects.filter(phone_number=alt_key).first()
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

        ledger = cls._load_ledger()
        record = ledger.setdefault(key, {
            "phone_number": key,
            "credits": 0,
            "total_purchased": 0,
            "total_consumed": 0,
            "transactions": [],
        })
        record["full_name"] = name
        record["updated_at"] = timezone.now().isoformat()

        # Also link alternative Rwandan phone prefix if applicable
        alt_key = None
        if key.startswith("07"):
            alt_key = "+250" + key[1:]
        elif key.startswith("+250"):
            alt_key = "0" + key[4:]
        elif key.startswith("250"):
            alt_key = "0" + key[3:]

        if alt_key and alt_key in ledger:
            ledger[alt_key]["full_name"] = name

        cls._save_ledger(ledger)
        logger.info("Recorded candidate identity for %s: '%s'", key, name)

    @classmethod
    def get_credit_balance(cls, phone_or_id: str) -> Dict[str, Any]:
        key = cls.normalize_identifier(phone_or_id)
        ledger = cls._load_ledger()
        record = ledger.get(key)

        alt_key = None
        if key.startswith("07"):
            alt_key = "+250" + key[1:]
        elif key.startswith("+250"):
            alt_key = "0" + key[4:]
        elif key.startswith("250"):
            alt_key = "0" + key[3:]

        if not record and alt_key and alt_key in ledger:
            record = ledger[alt_key]

        candidate_name = cls.get_candidate_name(key)

        is_user = False
        try:
            from apps.accounts.models import User
            u = User.objects.filter(phone_number=key).first()
            if not u and alt_key:
                u = User.objects.filter(phone_number=alt_key).first()
            if u:
                is_user = True
        except Exception:
            pass

        has_activity = False
        if record:
            has_activity = (
                record.get("total_purchased", 0) > 0
                or record.get("total_consumed", 0) > 0
                or len(record.get("transactions", [])) > 0
                or record.get("credits", 0) > 0
                or bool(record.get("full_name"))
            )

        is_registered = bool(has_activity or is_user or candidate_name)
        credits_count = record.get("credits", 0) if record else 0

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
            "total_purchased": record.get("total_purchased", 0) if record else 0,
            "total_consumed": record.get("total_consumed", 0) if record else 0,
            "last_purchased_at": record.get("last_purchased_at") if record else None,
            "transactions_count": len(record.get("transactions", [])) if record else 0,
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
        """
        Simulates MoMo payment processing and issues exam credits to candidate account/phone.
        Supports dynamic exam counts within tier limits:
          - Basic: 1 - 5 exams (1000 RWF / exam)
          - Regular: 6 - 10 exams (800 RWF / exam)
          - Premium: 11 - 20 exams (700 RWF / exam)
        """
        from apps.examinations.services.exam_service import ExamService
        if not ExamService.is_public_exam_published():
            raise ValueError("The Public Examination is currently unpublished. Practice exam plans and packages cannot be purchased.")

        pkg_key = (package_key or "").upper()
        pkg = cls.get_package_definition(pkg_key)

        if pkg and (not pkg.get("is_active", True) or not pkg.get("isActive", True)):
            raise ValueError(f"The plan '{pkg.get('badge', package_key)}' is currently not active on public pricing.")

        if pkg:
            tier_key = pkg.get("key", pkg_key)
            badge = pkg.get("badge", "Exam")
            rate = pkg.get("price_per_exam_rwf", 1000)
            min_c = pkg.get("min_exams", 1)
            max_c = pkg.get("max_exams", 100)
            default_c = pkg.get("default_exams", pkg.get("credits", min_c))
        elif pkg_key in ("BASIC", "SINGLE"):
            tier_key = "BASIC"
            badge = "Basic"
            rate = 1000
            min_c, max_c = 1, 5
            default_c = 1
        elif pkg_key in ("REGULAR", "BUNDLE_5", "BUNDLE_10"):
            tier_key = "REGULAR"
            badge = "Regular"
            rate = 800
            min_c, max_c = 6, 10
            default_c = 6
        elif pkg_key in ("PREMIUM", "UNLIMITED_PASS"):
            tier_key = "PREMIUM"
            badge = "Premium"
            rate = 700
            min_c, max_c = 11, 20
            default_c = 11
        else:
            raise ValueError(f"Unknown package key '{package_key}'. Available: {list(cls.PACKAGES.keys())}")

        if exam_count is not None and exam_count > 0:
            count = max(min_c, min(exam_count, max_c)) if min_c and max_c else exam_count
            price_rwf = count * rate
        else:
            if pkg_key in cls.LEGACY_PACKAGES and "price_rwf" in cls.LEGACY_PACKAGES[pkg_key]:
                count = cls.LEGACY_PACKAGES[pkg_key]["credits"]
                price_rwf = cls.LEGACY_PACKAGES[pkg_key]["price_rwf"]
            else:
                count = default_c
                price_rwf = count * rate

        key = cls.normalize_identifier(phone_number)
        if not key:
            raise ValueError("Phone number is required to credit exam attempts.")

        clean_paying = cls.normalize_identifier(paying_number) or key
        now = timezone.now()
        tx_id = f"MOMO-{uuid.uuid4().hex[:10].upper()}"

        ledger = cls._load_ledger()
        record = ledger.setdefault(key, {
            "phone_number": key,
            "user_id": str(getattr(user, "id", "")) if user else None,
            "credits": 0,
            "total_purchased": 0,
            "total_consumed": 0,
            "transactions": [],
        })

        if full_name:
            record["full_name"] = str(full_name).strip()

        record["credits"] += count
        record["total_purchased"] += count
        record["last_purchased_at"] = now.isoformat()

        package_name = f"{count} Exam"
        tx_entry = {
            "tx_id": tx_id,
            "package": tier_key,
            "package_name": package_name,
            "credits_added": count,
            "amount_rwf": price_rwf,
            "paying_number": clean_paying,
            "recipient_phone": key,
            "status": "COMPLETED",
            "created_at": now.isoformat(),
        }
        record.setdefault("transactions", []).append(tx_entry)

        # If user id provided, map it also to user_id key
        if user and hasattr(user, "id"):
            u_id = str(user.id)
            if u_id != key:
                ledger[u_id] = record

        cls._save_ledger(ledger)
        logger.info(
            "Issued %d credits to %s for package %s (tx: %s, paying: %s, amount: %d RWF)",
            count, key, tier_key, tx_id, clean_paying, price_rwf
        )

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
            "current_balance": record["credits"],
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
        """
        Initiates real MoMo RequestToPay via MTN MoMo Collection API.
        Returns reference_id, amount_rwf, and status='PENDING'.
        """
        from apps.examinations.services.exam_service import ExamService
        from apps.payments.services.payment_service import PaymentService

        if not ExamService.is_public_exam_published():
            raise ValueError("The Public Examination is currently unpublished. Practice exam plans and packages cannot be purchased.")

        pkg_key = (package_key or "").upper()
        pkg = cls.get_package_definition(pkg_key)

        if pkg and (not pkg.get("is_active", True) or not pkg.get("isActive", True)):
            raise ValueError(f"The plan '{pkg.get('badge', package_key)}' is currently not active on public pricing.")

        if pkg:
            tier_key = pkg.get("key", pkg_key)
            badge = pkg.get("badge", "Exam")
            rate = pkg.get("price_per_exam_rwf", 1000)
            min_c = pkg.get("min_exams", 1)
            max_c = pkg.get("max_exams", 100)
            default_c = pkg.get("default_exams", pkg.get("credits", min_c))
        elif pkg_key in ("BASIC", "SINGLE"):
            tier_key = "BASIC"
            badge = "Basic"
            rate = 1000
            min_c, max_c = 1, 5
            default_c = 1
        elif pkg_key in ("REGULAR", "BUNDLE_5", "BUNDLE_10"):
            tier_key = "REGULAR"
            badge = "Regular"
            rate = 800
            min_c, max_c = 6, 10
            default_c = 6
        elif pkg_key in ("PREMIUM", "UNLIMITED_PASS"):
            tier_key = "PREMIUM"
            badge = "Premium"
            rate = 700
            min_c, max_c = 11, 20
            default_c = 11
        else:
            raise ValueError(f"Unknown package key '{package_key}'. Available: {list(cls.PACKAGES.keys())}")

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
        elif exam_count is not None and exam_count > 0:
            count = max(min_c, min(exam_count, max_c)) if min_c and max_c else exam_count
            price_rwf = count * rate
        else:
            if pkg_key in cls.LEGACY_PACKAGES and "price_rwf" in cls.LEGACY_PACKAGES[pkg_key]:
                count = cls.LEGACY_PACKAGES[pkg_key]["credits"]
                price_rwf = cls.LEGACY_PACKAGES[pkg_key]["price_rwf"]
            else:
                count = default_c
                price_rwf = count * rate

        key = cls.normalize_identifier(phone_number)
        if not key:
            raise ValueError("Phone number or email is required to receive exam credits.")

        if full_name and tier_key != "ENTERPRISE":
            cls.record_candidate_identity(key, full_name)

        clean_paying = cls.normalize_identifier(paying_number) or key
        package_name = f"Enterprise ({ent_duration.title()})" if tier_key == "ENTERPRISE" else (f"{count} Exam" if count == 1 else f"{count} Exams")
        external_id = f"SIFO-{uuid.uuid4().hex[:8].upper()}"
        agent_id = str(user.id) if user and getattr(user, "role", None) == "AGENT" else None

        # Trigger MTN MoMo RequestToPay and record pending transaction in PostgreSQL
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
                "agent_id": agent_id,
                "enterprise_id": enterprise_id,
                "enterprise_duration": ent_duration,
            },
        )

        ref_id = momo_res["reference_id"]
        now = timezone.now()

        # Save pending purchase record
        pending = cls._load_pending_payments()
        pending[ref_id] = {
            "reference_id": ref_id,
            "external_id": external_id,
            "recipient_phone": key,
            "paying_number": clean_paying,
            "full_name": full_name or "",
            "user_id": str(getattr(user, "id", "")) if user else None,
            "agent_id": agent_id,
            "enterprise_id": enterprise_id,
            "enterprise_name": enterprise_name,
            "enterprise_duration": ent_duration,
            "package_key": tier_key,
            "package_name": package_name,
            "credits": count,
            "amount_rwf": price_rwf,
            "status": "PENDING",
            "created_at": now.isoformat(),
        }
        cls._save_pending_payments(pending)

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
        Idempotently fulfills exam credits upon verified MoMo payment.
        Used by both live status polling and asynchronous webhooks.
        """
        ref = str(reference_id)
        with cls._ledger_lock():
            return cls._fulfill_successful_momo_payment_locked(
                reference_id=ref,
                financial_transaction_id=financial_transaction_id,
                webhook_payload=webhook_payload,
            )

    @classmethod
    def _fulfill_successful_momo_payment_locked(
        cls,
        reference_id: str,
        financial_transaction_id: Optional[str] = None,
        webhook_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ref = str(reference_id)
        pending = cls._load_pending_payments()
        record_info = pending.get(ref)

        if not record_info:
            # Fallback: check if already in ledger
            ledger = cls._load_ledger()
            for recipient, rec in ledger.items():
                for tx in rec.get("transactions", []):
                    if tx.get("reference_id") == ref or tx.get("tx_id", "").endswith(ref[:8].upper()):
                        return {
                            "reference_id": ref,
                            "status": "SUCCESSFUL",
                            "credits_added": tx.get("credits_added", 0),
                            "current_balance": rec.get("credits", 0),
                            "amount_rwf": tx.get("amount_rwf", 0),
                            "access_token": cls.generate_candidate_access_token(recipient),
                            "message": "Payment confirmed! Your exam credits are ready.",
                        }
            return {
                "reference_id": ref,
                "status": "FAILED",
                "message": "Transaction reference not found in pending payments.",
            }

        # If already completed, return without re-adding credits (Idempotency)
        if record_info.get("status") == "COMPLETED":
            ledger = cls._load_ledger()
            rec = ledger.get(record_info["recipient_phone"], {})
            by_agent = bool(record_info.get("agent_id"))
            return {
                "reference_id": ref,
                "status": "SUCCESSFUL",
                "credits_added": record_info["credits"],
                "current_balance": rec.get("credits", 0),
                "is_enterprise": record_info.get("package_key") == "ENTERPRISE",
                "is_unlimited": record_info.get("package_key") == "ENTERPRISE",
                "enterprise_name": record_info.get("enterprise_name", ""),
                "amount_rwf": record_info["amount_rwf"],
                "access_token": cls.generate_candidate_access_token(record_info["recipient_phone"], issued_by_agent=by_agent),
                "session_ttl_seconds": cls.AGENT_CANDIDATE_ACCESS_MAX_AGE if by_agent else cls.CANDIDATE_ACCESS_MAX_AGE,
                "message": "Payment confirmed! Your exam credits are ready.",
            }

        # Fulfill the purchase
        key = record_info["recipient_phone"]
        count = record_info["credits"]
        price_rwf = record_info["amount_rwf"]
        clean_paying = record_info["paying_number"]
        tier_key = record_info["package_key"]
        package_name = record_info["package_name"]
        agent_id = record_info.get("agent_id")
        ent_id = record_info.get("enterprise_id")
        ent_duration = record_info.get("enterprise_duration", "")
        now = timezone.now()
        tx_id = f"MOMO-{ref[:8].upper()}"

        agent_user = None
        if agent_id:
            try:
                from apps.accounts.models import User
                agent_user = User.objects.filter(id=agent_id).first()
            except Exception:
                agent_user = None

        is_enterprise = tier_key == "ENTERPRISE" and bool(ent_id)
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
            ledger = cls._load_ledger()
            rec = ledger.setdefault(key, {
                "phone_number": key,
                "user_id": record_info.get("user_id"),
                "credits": 0,
                "total_purchased": 0,
                "total_consumed": 0,
                "transactions": [],
            })
            if record_info.get("full_name"):
                rec["full_name"] = str(record_info["full_name"]).strip()

            rec["credits"] += count
            rec["total_purchased"] += count
            rec["last_purchased_at"] = now.isoformat()

            tx_entry = {
                "tx_id": tx_id,
                "reference_id": ref,
                "financial_transaction_id": financial_transaction_id,
                "package": tier_key,
                "package_name": package_name,
                "credits_added": count,
                "amount_rwf": price_rwf,
                "paying_number": clean_paying,
                "recipient_phone": key,
                "status": "COMPLETED",
                "created_at": now.isoformat(),
            }
            rec.setdefault("transactions", []).append(tx_entry)

            # Map user_id if present
            u_id = record_info.get("user_id")
            if u_id and u_id != key:
                ledger[u_id] = rec

            cls._save_ledger(ledger)
            current_balance = rec["credits"]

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
                client_name=record_info.get("enterprise_name") or record_info.get("full_name") or "",
                client_phone=key,
                notes=f"Exam purchase ({package_name}) for {key}",
            )

        # Mark pending as COMPLETED
        record_info["status"] = "COMPLETED"
        record_info["completed_at"] = now.isoformat()
        if financial_transaction_id:
            record_info["financial_transaction_id"] = financial_transaction_id
        if webhook_payload:
            record_info["webhook_payload"] = webhook_payload
        cls._save_pending_payments(pending)

        from apps.core.utils import PhoneNumberUtils
        logger.info(
            "Fulfilled MoMo purchase: %s for %s (ref: %s, amount: %d RWF)",
            package_name, PhoneNumberUtils.obfuscate(key), ref, price_rwf
        )

        by_agent = bool(agent_id)
        return {
            "reference_id": ref,
            "status": "SUCCESSFUL",
            "credits_added": count,
            "current_balance": current_balance,
            "is_enterprise": is_enterprise,
            "is_unlimited": is_enterprise,
            "enterprise_name": record_info.get("enterprise_name", ""),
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
        """Marks a pending payment as FAILED."""
        ref = str(reference_id)
        with cls._ledger_lock():
            return cls._fulfill_successful_momo_payment_locked(
                reference_id=ref,
                financial_transaction_id=financial_transaction_id,
                webhook_payload=webhook_payload,
            )

    @classmethod
    def _fulfill_successful_momo_payment_locked(
        cls,
        reference_id: str,
        financial_transaction_id: Optional[str] = None,
        webhook_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ref = str(reference_id)
        pending = cls._load_pending_payments()
        record_info = pending.get(ref)
        if record_info:
            record_info["status"] = "FAILED"
            record_info["failed_at"] = timezone.now().isoformat()
            if reason:
                record_info["failed_reason"] = reason
            if webhook_payload:
                record_info["webhook_payload"] = webhook_payload
            cls._save_pending_payments(pending)

        return {
            "reference_id": ref,
            "status": "FAILED",
            "message": reason or "Payment was rejected or timed out on your phone.",
        }

    @classmethod
    def check_payment_status(cls, reference_id: str) -> Dict[str, Any]:
        """
        Polls MTN MoMo for payment confirmation.
        Once SUCCESSFUL, automatically adds credits to the recipient phone ledger and PostgreSQL.
        """
        from apps.payments.services.payment_service import PaymentService

        ref = str(reference_id)
        with cls._ledger_lock():
            return cls._fulfill_successful_momo_payment_locked(
                reference_id=ref,
                financial_transaction_id=financial_transaction_id,
                webhook_payload=webhook_payload,
            )

    @classmethod
    def _fulfill_successful_momo_payment_locked(
        cls,
        reference_id: str,
        financial_transaction_id: Optional[str] = None,
        webhook_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ref = str(reference_id)
        pending = cls._load_pending_payments()
        record_info = pending.get(ref)

        if not record_info:
            # Check completed transactions in ledger as fallback
            ledger = cls._load_ledger()
            for recipient, rec in ledger.items():
                for tx in rec.get("transactions", []):
                    if tx.get("reference_id") == ref or tx.get("tx_id", "").endswith(ref[:8].upper()):
                        return {
                            "reference_id": ref,
                            "status": "SUCCESSFUL",
                            "credits_added": tx.get("credits_added", 0),
                            "current_balance": rec.get("credits", 0),
                            "amount_rwf": tx.get("amount_rwf", 0),
                            "message": "Payment confirmed! Your exam credits are ready.",
                        }
            return {
                "reference_id": ref,
                "status": "FAILED",
                "message": "Transaction reference not found.",
            }

        if record_info.get("status") == "COMPLETED":
            ledger = cls._load_ledger()
            rec = ledger.get(record_info["recipient_phone"], {})
            return {
                "reference_id": ref,
                "status": "SUCCESSFUL",
                "credits_added": record_info["credits"],
                "current_balance": rec.get("credits", 0),
                "amount_rwf": record_info["amount_rwf"],
                "message": "Payment confirmed! Your exam credits are ready.",
            }

        # Query MTN MoMo API
        momo_status = PaymentService.check_momo_status(ref)
        raw_status = (momo_status.get("status") or "PENDING").upper()

        if raw_status == "SUCCESSFUL":
            financial_tx_id = momo_status.get("financial_transaction_id")
            result = cls.fulfill_successful_momo_payment(
                reference_id=ref,
                financial_transaction_id=financial_tx_id,
            )
            # Record success in PostgreSQL
            PaymentService.record_successful_transaction(
                reference_id=ref,
                financial_transaction_id=financial_tx_id,
            )
            return result

        elif raw_status == "FAILED":
            reason = momo_status.get("reason") or "Payment was rejected or timed out on your phone."
            result = cls.mark_payment_failed(reference_id=ref, reason=reason)
            # Record failure in PostgreSQL
            PaymentService.record_failed_transaction(
                reference_id=ref,
                reason=reason,
            )
            return result

        return {
            "reference_id": ref,
            "status": "PENDING",
            "message": "Waiting for Mobile Money PIN confirmation on your phone...",
        }

    @classmethod
    def consume_credit(cls, phone_or_id: str) -> bool:
        """
        Atomically consumes 1 exam credit under an exclusive file lock upon launching an exam attempt.
        """
        from apps.core.utils import PhoneNumberUtils
        key = cls.normalize_identifier(phone_or_id)
        with cls._ledger_lock():
            ledger = cls._load_ledger()
            record = ledger.get(key)
            if not record or record.get("credits", 0) < 1:
                return False

            record["credits"] -= 1
            record["total_consumed"] = record.get("total_consumed", 0) + 1
            record["updated_at"] = timezone.now().isoformat()
            cls._save_ledger(ledger)
            remaining = record["credits"]
        logger.info("Consumed 1 exam credit for %s. Remaining: %d", PhoneNumberUtils.obfuscate(key), remaining)
        return True

    @classmethod
    def get_all_transactions(cls) -> List[Dict[str, Any]]:
        """
        Retrieves all MoMo exam purchase transactions across all guest and public candidates.
        """
        ledger = cls._load_ledger()
        all_txs = []
        seen_tx_ids = set()
        for key, record in ledger.items():
            txs = record.get("transactions", [])
            for tx in txs:
                tx_id = tx.get("tx_id")
                if tx_id and tx_id in seen_tx_ids:
                    continue
                if tx_id:
                    seen_tx_ids.add(tx_id)
                item = dict(tx)
                if not item.get("recipient_phone"):
                    item["recipient_phone"] = record.get("phone_number", key)
                all_txs.append(item)
        all_txs.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return all_txs
