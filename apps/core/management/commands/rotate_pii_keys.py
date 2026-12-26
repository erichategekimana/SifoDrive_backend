"""
Zero-downtime PII Fernet key rotation management command.
Requires PII_ENCRYPTION_KEYS=[new_key, old_key, ...] to be configured in environment.

    python manage.py rotate_pii_keys
    python manage.py rotate_pii_keys --dry-run
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from apps.booking.models import BookingApplication
from apps.core.utils import get_pii_encryptor


class Command(BaseCommand):
    help = "Re-encrypts encrypted PII columns with the primary (newest) MultiFernet key."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count eligible rows without modifying DB.")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        encryptor = get_pii_encryptor()
        User = get_user_model()

        user_count = 0
        for u in User.objects.exclude(national_id_encrypted="").exclude(national_id_encrypted__isnull=True).iterator():
            rotated = encryptor.re_encrypt(u.national_id_encrypted)
            if rotated:
                user_count += 1
                if not dry:
                    u.national_id_encrypted = rotated
                    u.save(update_fields=["national_id_encrypted", "updated_at"])

        booking_count = 0
        for b in BookingApplication.objects.exclude(national_id_encrypted="").exclude(national_id_encrypted__isnull=True).iterator():
            rotated = encryptor.re_encrypt(b.national_id_encrypted)
            if rotated:
                booking_count += 1
                if not dry:
                    b.national_id_encrypted = rotated
                    b.save(update_fields=["national_id_encrypted", "updated_at"])

        prefix = "DRY RUN — " if dry else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix}Rotated PII encryption on {user_count} user(s) and {booking_count} booking(s)."
            )
        )
