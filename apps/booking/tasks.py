"""
apps/booking/tasks.py
=====================
Scheduled Celery retention tasks for Irembo booking National IDs and confirmation PDFs
(Rwanda Law No. 058/2021).
"""

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger("apps.booking.tasks")


@shared_task(name="booking.purge_expired_bookings")
def purge_expired_bookings_task():
    from apps.audit.services.audit_service import AuditService
    from apps.booking.models import BookingApplication

    days = int(
        getattr(settings, "COMPLIANCE", {}).get(
            "IREMBO_BOOKING_RETENTION_DAYS",
            getattr(settings, "IREMBO_BOOKING_RETENTION_DAYS", 365),
        )
    )
    cutoff = timezone.now() - timedelta(days=days)
    purged = 0

    qs = BookingApplication.objects.filter(created_at__lt=cutoff).filter(
        national_id_encrypted__gt=""
    )
    for booking in qs.iterator():
        if booking.confirmation_pdf:
            booking.confirmation_pdf.delete(save=False)
            booking.confirmation_pdf = ""
        booking.national_id_encrypted = ""
        booking.national_id_hash = ""
        booking.save(update_fields=["national_id_encrypted", "national_id_hash", "confirmation_pdf", "updated_at"])
        purged += 1

    if purged > 0:
        try:
            AuditService.log_data_retention_run(
                performed_by=None,
                purge_type="IREMBO_BOOKING_NID",
                record_count=purged,
            )
        except Exception:
            pass

    logger.info("Purged encrypted NID/PDF data from %d booking(s) older than %d days", purged, days)
    return purged
