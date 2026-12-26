"""
apps/core/utils.py
===================
Shared utility functions and classes across all Sifo Drive apps.

Sections:
  PIIEncryptor            — AES-256 Fernet encryption for National ID columns
  PhoneNumberUtils        — E.164 normalization, MoMo provider detection, validation
  OTPUtils                — Cryptographically secure OTP generation
  IDGenerators            — Student ID, Booking ticket number generators
  SecurityUtils           — HMAC webhook signature verification, token generation
  DateTimeUtils           — Timezone-aware date helpers for Rwandan business hours
"""

import hashlib
import hmac
import secrets
import string
from datetime import date, datetime, time
from typing import Optional
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.utils import timezone


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

RWANDA_TZ = ZoneInfo("Africa/Kigali")


# ===========================================================================
# PII Encryption — AES-256 via Fernet
# ===========================================================================

class PIIEncryptor:
    """
    Fernet (AES-128-CBC + HMAC-SHA256) encryption / decryption for PII fields,
    supporting zero-downtime key rotation via MultiFernet.

    Used for:
      - User.national_id_encrypted   (Indangamuntu — 16-digit NID)
      - BookingApplication.national_id_encrypted
      - AgentProfile.national_id_number

    Compliance: Rwanda Law No 058/2021, Article 40.
    Key source: settings.PII_ENCRYPTION_KEYS (list/CSV, newest first) or settings.PII_ENCRYPTION_KEY.
    """

    def __init__(self) -> None:
        raw_keys = getattr(settings, "PII_ENCRYPTION_KEYS", None)
        keys = []
        if isinstance(raw_keys, (list, tuple)):
            keys = [k.strip() for k in raw_keys if k and str(k).strip()]
        elif isinstance(raw_keys, str) and raw_keys.strip():
            keys = [k.strip() for k in raw_keys.split(",") if k.strip()]

        if not keys:
            single_key = getattr(settings, "PII_ENCRYPTION_KEY", None)
            if single_key:
                keys = [single_key.strip()] if isinstance(single_key, str) else [single_key]

        if not keys:
            raise ImproperlyConfigured(
                "PII_ENCRYPTION_KEY is not set in settings. "
                "Generate one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            )

        fernets = [Fernet(k.encode() if isinstance(k, str) else k) for k in keys]
        self._fernet = MultiFernet(fernets) if len(fernets) > 1 else fernets[0]

    def encrypt(self, plaintext: str) -> str:
        """
        Encrypt plaintext PII with the primary (newest) key.
        Returns a URL-safe base64 Fernet token (str).
        Empty/None input is returned unchanged.
        """
        if not plaintext:
            return plaintext or ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> Optional[str]:
        """
        Decrypt Fernet ciphertext using any configured key.
        Returns None on any failure — never raises.
        Callers must handle None as "decryption not possible".
        """
        if not ciphertext:
            return None
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except (InvalidToken, Exception):
            # Do NOT log the ciphertext — it is still sensitive even if invalid
            return None

    def re_encrypt(self, ciphertext: str) -> Optional[str]:
        """
        Decrypt with any configured key and re-encrypt with the primary (newest) key.
        Used for zero-downtime key rotation.
        """
        if not ciphertext:
            return None
        if isinstance(self._fernet, MultiFernet):
            try:
                return self._fernet.rotate(ciphertext.encode("utf-8")).decode("utf-8")
            except (InvalidToken, Exception):
                return None
        plaintext = self.decrypt(ciphertext)
        if plaintext is None:
            return None
        return self.encrypt(plaintext)


# Module-level singleton
_pii_encryptor: Optional[PIIEncryptor] = None


def get_pii_encryptor() -> PIIEncryptor:
    """Return the shared PIIEncryptor singleton (lazy initialised)."""
    global _pii_encryptor
    if _pii_encryptor is None:
        _pii_encryptor = PIIEncryptor()
    return _pii_encryptor


# Convenience shortcut
def ImproperlyConfigured(msg: str):
    from django.core.exceptions import ImproperlyConfigured as _IC
    return _IC(msg)


# ===========================================================================
# Phone Number Utilities
# ===========================================================================

class PhoneNumberUtils:
    """
    Utilities for Rwandan phone numbers.
    All methods that return a normalized number use E.164 format (+250XXXXXXXXX).
    """

    # Current Rwanda MoMo prefix mappings (as of 2025)
    _MTN_PREFIXES    = {"078", "079", "072"}
    _AIRTEL_PREFIXES = {"073", "074"}

    @classmethod
    def normalize(cls, phone: str, default_region: str = "RW") -> Optional[str]:
        """
        Parse and normalize a phone number to E.164 (+250XXXXXXXXX).
        Returns None if the number is invalid for Rwanda.

        Accepts:
          0781234567      → +250781234567
          250781234567    → +250781234567
          +250781234567   → +250781234567
        """
        import phonenumbers

        try:
            parsed = phonenumbers.parse(phone, default_region)
            if phonenumbers.is_valid_number(parsed):
                if default_region == "RW" and parsed.country_code != 250:
                    return None
                return phonenumbers.format_number(
                    parsed, phonenumbers.PhoneNumberFormat.E164
                )
            return None
        except phonenumbers.NumberParseException:
            return None

    @classmethod
    def is_valid(cls, phone: str) -> bool:
        return cls.normalize(phone) is not None

    @classmethod
    def detect_momo_provider(cls, phone: str) -> Optional[str]:
        """
        Return 'MTN' or 'AIRTEL' based on phone prefix.
        Returns None if the prefix is unrecognised or the number is invalid.
        """
        normalized = cls.normalize(phone)
        if not normalized:
            return None
        # Strip +250 country code → local 10-digit number
        local = normalized[4:]       # e.g. 0781234567
        prefix = local[:3]           # e.g. 078
        if prefix in cls._MTN_PREFIXES:
            return "MTN"
        if prefix in cls._AIRTEL_PREFIXES:
            return "AIRTEL"
        return None

    @classmethod
    def obfuscate(cls, phone: str, visible_digits: int = 4) -> str:
        """
        Return a privacy-safe version of a phone number for display/logging.
        Example: +250781234567 → +250***4567
        """
        if not phone or len(phone) < visible_digits:
            return phone
        return phone[:-visible_digits].replace(phone[:-visible_digits], "*" * len(phone[:-visible_digits])) + phone[-visible_digits:]


# Module-level convenience wrappers
def normalize_phone_number(phone: str, country_code: str = "RW") -> Optional[str]:
    return PhoneNumberUtils.normalize(phone, country_code)


def detect_momo_provider(phone: str) -> Optional[str]:
    return PhoneNumberUtils.detect_momo_provider(phone)


# ===========================================================================
# OTP Utilities
# ===========================================================================

class OTPUtils:
    """Cryptographically secure OTP generation helpers."""

    @staticmethod
    def generate_numeric(length: int = 6) -> str:
        """
        Generate a cryptographically secure numeric OTP.
        Uses secrets.choice — never random.randint.
        """
        if length < 4:
            raise ValueError("OTP length must be at least 4 digits.")
        return "".join(secrets.choice(string.digits) for _ in range(length))

    @staticmethod
    def generate_alphanumeric(length: int = 8) -> str:
        """Generate a mixed-case alphanumeric token (for email verification, etc.)."""
        alphabet = string.ascii_letters + string.digits
        return "".join(secrets.choice(alphabet) for _ in range(length))


def generate_numeric_otp(length: int = 6) -> str:
    """Convenience wrapper for OTPUtils.generate_numeric()."""
    return OTPUtils.generate_numeric(length)


# ===========================================================================
# ID Generators
# ===========================================================================

def generate_student_id_for_cohort(cohort, year: Optional[int] = None) -> str:
    """
    Generate a unique Sifo Drive Student ID for a student enrolled in a cohort.
    Format: Starts with 'SDS' followed by 11 numbers/characters:
      - 3-digit cohort identifier (e.g. '001')
      - 4-digit academic year (e.g. '2026')
      - 4-digit student unique sequence ID in that cohort and year (e.g. '0001')
    Total: 14 characters (3 + 11), e.g. SDS00120260001.
    """
    from django.utils import timezone
    from django.contrib.auth import get_user_model

    User = get_user_model()

    if year is None:
        year = timezone.now().year

    cohort_id_str = getattr(cohort, "identifier", None)
    if not cohort_id_str:
        seq_num = getattr(cohort, "sequence_number", 1) or 1
        cohort_id_str = f"{seq_num:03d}"

    prefix = f"SDS{cohort_id_str}{year}"

    from django.db import transaction

    qs = User.objects.filter(student_id__startswith=prefix)
    if transaction.get_connection().in_atomic_block:
        qs = qs.select_for_update()
    existing_ids = list(qs.values_list("student_id", flat=True))
    max_num = 0
    for sid in existing_ids:
        suffix = sid[len(prefix):]
        try:
            val = int(suffix)
            if val > max_num:
                max_num = val
        except ValueError:
            pass

    next_num = max_num + 1
    return f"{prefix}{next_num:04d}"


def generate_student_id(cohort=None, year: Optional[int] = None, sequence: Optional[int] = None) -> str:
    """
    Generate a unique Student ID starting with 'SDS' followed by 11 chars
    (3-digit cohort unique ID + 4-digit year + 4-digit student ID).
    Example: SDS00120260001.
    """
    if cohort is not None:
        return generate_student_id_for_cohort(cohort, year)

    from django.utils import timezone
    if year is None:
        year = timezone.now().year

    from apps.live_classes.models import Cohort
    open_cohort = Cohort.objects.filter(status="open", is_active=True).first()
    if open_cohort:
        return generate_student_id_for_cohort(open_cohort, year)

    first_cohort = Cohort.objects.order_by("created_at").first()
    if first_cohort:
        return generate_student_id_for_cohort(first_cohort, year)

    prefix = f"SDS001{year}"
    from apps.accounts.models import User
    existing = User.objects.filter(student_id__startswith=prefix).count()
    return f"{prefix}{existing + 1:04d}"


def generate_booking_ticket(prefix: str = "SIFO-BKG") -> str:
    """
    Generate a unique booking ticket number.
    Format: SIFO-BKG-{6 uppercase alphanumeric chars}
    Example: SIFO-BKG-A3F9X2
    """
    alphabet = string.ascii_uppercase + string.digits
    suffix = "".join(secrets.choice(alphabet) for _ in range(6))
    return f"{prefix}-{suffix}"


# ===========================================================================
# Security Utilities
# ===========================================================================

class SecurityUtils:
    """
    Security-critical utilities: webhook signature verification,
    secure token generation, constant-time comparisons.
    """

    @staticmethod
    def verify_webhook_signature(payload: bytes, signature: str, secret: str) -> bool:
        """
        Verify an HMAC-SHA256 webhook signature.
        Used to authenticate incoming MoMo payment callbacks.

        Args:
            payload:   Raw request body bytes.
            signature: The signature header value (hex digest).
            secret:    The shared secret configured with the payment provider.

        Returns True only if the signature is valid.
        Uses hmac.compare_digest (constant-time) to prevent timing attacks.
        """
        expected = hmac.new(
            key=secret.encode("utf-8"),
            msg=payload,
            digestmod=hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    @staticmethod
    def generate_secure_token(n_bytes: int = 32) -> str:
        """
        Generate a URL-safe cryptographically secure random token.
        Used for password reset links, email verification tokens, etc.
        """
        return secrets.token_urlsafe(n_bytes)

    @staticmethod
    def sha256_hex(data: str) -> str:
        """Return the SHA-256 hex digest of a UTF-8 string."""
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    @staticmethod
    def constant_time_equal(a: str, b: str) -> bool:
        """Compare two strings in constant time (prevents timing attacks)."""
        return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# Convenience wrappers
def verify_webhook_signature(payload: bytes, signature: str, secret: str) -> bool:
    return SecurityUtils.verify_webhook_signature(payload, signature, secret)


def get_client_ip(request) -> str:
    """
    Safely extract client IP address.
    Only trusts X-Forwarded-For when REMOTE_ADDR belongs to settings.TRUSTED_PROXY_IPS,
    selecting the rightmost untrusted IP to prevent header-spoofing bypasses.
    """
    remote_addr = (request.META.get("REMOTE_ADDR") or "").strip()
    trusted_proxies = set(getattr(settings, "TRUSTED_PROXY_IPS", []) or [])
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if xff and remote_addr in trusted_proxies:
        chain = [ip.strip() for ip in xff.split(",") if ip.strip()]
        for ip in reversed(chain):
            if ip not in trusted_proxies:
                return ip
        if chain:
            return chain[0]
    return remote_addr


def redact_otp_in_text(text: str) -> str:
    """Replace 4-8 digit OTP sequences in SMS text with [REDACTED] before persisting or displaying."""
    import re
    if not text:
        return ""
    return re.sub(r"(?<!\d)\d{4,8}(?!\d)", "[REDACTED]", str(text))


def blacklist_all_user_tokens(user) -> int:
    """
    Blacklist all outstanding SimpleJWT refresh tokens for `user`.
    Used on password change, password reset, account suspension, and session termination.
    """
    try:
        from rest_framework_simplejwt.token_blacklist.models import (
            BlacklistedToken,
            OutstandingToken,
        )
        tokens = OutstandingToken.objects.filter(user=user)
        revoked = 0
        for token in tokens:
            _, created = BlacklistedToken.objects.get_or_create(token=token)
            if created:
                revoked += 1
        return revoked
    except Exception:
        return 0


# ===========================================================================
# Date / Time Utilities
# ===========================================================================

class DateTimeUtils:
    """
    Timezone-aware date/time helpers calibrated to Rwanda (Africa/Kigali, UTC+2).
    """

    RWANDA_TZ = RWANDA_TZ
    BUSINESS_START = time(8, 0)   # 08:00 local time
    BUSINESS_END   = time(17, 0)  # 17:00 local time

    @classmethod
    def now_rwanda(cls) -> datetime:
        """Return the current datetime in Kigali local time."""
        return timezone.now().astimezone(cls.RWANDA_TZ)

    @classmethod
    def today_rwanda(cls) -> date:
        """Return today's date in Kigali local time."""
        return cls.now_rwanda().date()

    @classmethod
    def is_business_hours(cls) -> bool:
        """
        Returns True if the current Kigali time is within business hours
        (Mon–Fri, 08:00–17:00).
        """
        now = cls.now_rwanda()
        if now.weekday() >= 5:  # Saturday=5, Sunday=6
            return False
        return cls.BUSINESS_START <= now.time() <= cls.BUSINESS_END

    @classmethod
    def days_until(cls, target_date: date) -> int:
        """Return the number of days from today (Kigali) until target_date."""
        return (target_date - cls.today_rwanda()).days

    @classmethod
    def format_for_sms(cls, dt: datetime) -> str:
        """Format a datetime for inclusion in an SMS (concise, local time)."""
        local = dt.astimezone(cls.RWANDA_TZ)
        return local.strftime("%d %b %Y at %H:%M")
