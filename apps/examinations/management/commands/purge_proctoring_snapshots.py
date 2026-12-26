"""
Deletes proctoring snapshot files older than PROCTORING_SNAPSHOT_RETENTION_DAYS (default 30).

    python manage.py purge_proctoring_snapshots
    python manage.py purge_proctoring_snapshots --dry-run
"""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.audit.services.audit_service import AuditService
from apps.examinations.models import ExamSession, ProctoringEvent


class Command(BaseCommand):
    help = "Purges proctoring snapshot and identity selfie files older than retention policy."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count eligible files without deleting.")

    def handle(self, *args, **opts):
        days = int(
            getattr(settings, "COMPLIANCE", {}).get(
                "PROCTORING_SNAPSHOT_RETENTION_DAYS",
                getattr(settings, "PROCTORING_SNAPSHOT_RETENTION_DAYS", 30),
            )
        )
        cutoff = timezone.now() - timedelta(days=days)
        dry = opts["dry_run"]
        purged = 0

        events = ProctoringEvent.objects.filter(created_at__lt=cutoff).exclude(snapshot_image="")
        for ev in events.iterator():
            purged += 1
            if not dry:
                ev.snapshot_image.delete(save=False)
                ev.snapshot_image = ""
                ev.save(update_fields=["snapshot_image", "updated_at"])

        media_events = ProctoringEvent.objects.filter(created_at__lt=cutoff).exclude(media_file="")
        for ev in media_events.iterator():
            purged += 1
            if not dry:
                ev.media_file.delete(save=False)
                ev.media_file = ""
                ev.save(update_fields=["media_file", "updated_at"])

        sessions = ExamSession.objects.filter(created_at__lt=cutoff).exclude(identity_image="")
        for sess in sessions.iterator():
            purged += 1
            if not dry:
                sess.identity_image.delete(save=False)
                sess.identity_image = ""
                sess.save(update_fields=["identity_image", "updated_at"])

        if not dry and purged > 0:
            AuditService.log_snapshot_purge(performed_by=None, purged_count=purged)

        label = "DRY RUN — " if dry else ""
        self.stdout.write(self.style.SUCCESS(f"{label}Purged {purged} proctoring file(s) older than {days} days."))
