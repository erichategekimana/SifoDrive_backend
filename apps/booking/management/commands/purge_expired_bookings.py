"""
Purges encrypted National IDs and confirmation PDFs from Irembo BookingApplication
records older than IREMBO_BOOKING_RETENTION_DAYS (default 365).

    python manage.py purge_expired_bookings
    python manage.py purge_expired_bookings --dry-run
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.audit.services.audit_service import AuditService
from apps.booking.models import BookingApplication


class Command(BaseCommand):
    help = "Purges encrypted National IDs and confirmation PDFs from expired Irembo bookings."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count eligible records without modifying DB.")

    def handle(self, *args, **opts):
        days = int(
            getattr(settings, "COMPLIANCE", {}).get(
                "IREMBO_BOOKING_RETENTION_DAYS",
                getattr(settings, "IREMBO_BOOKING_RETENTION_DAYS", 365),
            )
        )
        cutoff = timezone.now() - timedelta(days=days)
        dry = opts["dry_run"]
        purged = 0

        qs = BookingApplication.objects.filter(created_at__lt=cutoff).filter(
            national_id_encrypted__gt=""
        )
        for booking in qs.iterator():
            purged += 1
            if not dry:
                if booking.confirmation_pdf:
                    booking.confirmation_pdf.delete(save=False)
                    booking.confirmation_pdf = ""
                booking.national_id_encrypted = ""
                booking.national_id_hash = ""
                booking.save(update_fields=[
                    "national_id_encrypted", "national_id_hash", "confirmation_pdf", "updated_at"
                ])

        if not dry and purged > 0:
            try:
                AuditService.log_data_retention_run(
                    performed_by=None,
                    purge_type="IREMBO_BOOKING_NID",
                    record_count=purged,
                )
            except Exception:
                pass

        label = "DRY RUN — " if dry else ""
        self.stdout.write(
            self.style.SUCCESS(f"{label}Purged encrypted NID/PDF data from {purged} booking(s) older than {days} days.")
        )
