"""
apps/examinations/tasks.py
==========================
Scheduled Celery retention tasks for proctoring snapshots, identity selfies, and media clips.
"""

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger("apps.examinations.tasks")


@shared_task(name="examinations.purge_proctoring_snapshots")
def purge_proctoring_snapshots_task():
    from apps.audit.services.audit_service import AuditService
    from apps.examinations.models import ExamSession, ProctoringEvent

    days = int(
        getattr(settings, "COMPLIANCE", {}).get(
            "PROCTORING_SNAPSHOT_RETENTION_DAYS",
            getattr(settings, "PROCTORING_SNAPSHOT_RETENTION_DAYS", 30),
        )
    )
    cutoff = timezone.now() - timedelta(days=days)
    purged = 0

    for ev in ProctoringEvent.objects.filter(created_at__lt=cutoff).exclude(snapshot_image="").iterator():
        ev.snapshot_image.delete(save=False)
        ev.snapshot_image = ""
        ev.save(update_fields=["snapshot_image", "updated_at"])
        purged += 1

    for ev in ProctoringEvent.objects.filter(created_at__lt=cutoff).exclude(media_file="").iterator():
        ev.media_file.delete(save=False)
        ev.media_file = ""
        ev.save(update_fields=["media_file", "updated_at"])
        purged += 1

    for sess in ExamSession.objects.filter(created_at__lt=cutoff).exclude(identity_image="").iterator():
        sess.identity_image.delete(save=False)
        sess.identity_image = ""
        sess.save(update_fields=["identity_image", "updated_at"])
        purged += 1

    if purged > 0:
        AuditService.log_snapshot_purge(performed_by=None, purged_count=purged)

    logger.info("Purged %d proctoring media file(s) older than %d days", purged, days)
    return purged
