"""
One-off migration of the legacy file-backed exam data into PostgreSQL.

    python manage.py import_json_exam_data            # import data/exam_sessions.json + data/exams.json
    python manage.py import_json_exam_data --dry-run  # report only, write nothing
    python manage.py import_json_exam_data --archive  # rename the JSON files to *.imported afterwards

Safe to run more than once: sessions/exams that already exist (same id) are skipped.
Base64 images embedded in the JSON are decoded into real files under MEDIA_ROOT.
"""

import json
import os
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts.models import User
from apps.examinations.models import (
    Exam,
    ExamSession,
    ExamSessionStatus,
    ProctoringEvent,
    SessionQuestion,
)
from apps.examinations.services.engine_service import (
    PUBLIC_EXAM_ID,
    ExamEngineService,
    decode_image,
    normalize_identifier,
)
from apps.lms.models import QuizQuestion

DATA_DIR = os.path.join(settings.BASE_DIR, "data")
SESSIONS_FILE = os.path.join(DATA_DIR, "exam_sessions.json")
EXAMS_FILE = os.path.join(DATA_DIR, "exams.json")
STANDARD_IDS = {"e1111111-1111-4111-8111-111111111111", PUBLIC_EXAM_ID}
VALID_STATUSES = {c for c, _ in ExamSessionStatus.choices}
VALID_EVENTS = {t for t, _ in ProctoringEvent.EVENT_TYPES}


def _dt(value):
    return parse_datetime(value) if value else None


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


class Command(BaseCommand):
    help = "Imports legacy data/exam_sessions.json and data/exams.json into the database."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would be imported without writing.")
        parser.add_argument("--archive", action="store_true", help="Rename the JSON files to *.imported after a successful import.")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        stats = {"exams": 0, "sessions": 0, "skipped": 0, "events": 0, "images": 0, "failed": 0}

        for item in self._load(EXAMS_FILE):
            if item.get("id") in STANDARD_IDS or not _is_uuid(item.get("id")):
                continue
            if Exam.objects.filter(id=item["id"]).exists():
                continue
            stats["exams"] += 1
            if not dry:
                Exam.objects.create(
                    id=item["id"],
                    title=item.get("title") or "Imported Exam",
                    title_kinyarwanda=item.get("title_kinyarwanda", ""),
                    title_french=item.get("title_french", ""),
                    exam_type=item.get("exam_type") or "STUDENT",
                    status=item.get("status") or "DRAFT",
                    cohort_id=item.get("cohort_id") or None,
                    open_date=_dt(item.get("open_date")),
                    due_date=_dt(item.get("due_date")),
                    closing_date=_dt(item.get("closing_date")),
                    instructions=item.get("instructions", ""),
                    rubric=item.get("rubric", ""),
                    is_published=bool(item.get("is_published")),
                )

        for item in self._load(SESSIONS_FILE):
            sid = item.get("id")
            if not _is_uuid(sid) or ExamSession.objects.filter(id=sid).exists():
                stats["skipped"] += 1
                continue
            if dry:
                stats["sessions"] += 1
                continue
            try:
                with transaction.atomic():
                    self._import_session(item, stats)
                stats["sessions"] += 1
            except Exception as exc:  # keep going; report at the end
                stats["failed"] += 1
                self.stderr.write(self.style.ERROR(f"Session {sid} failed: {exc}"))

        if not dry:
            self._settle_expired()

        label = "DRY RUN \u2014 " if dry else ""
        self.stdout.write(self.style.SUCCESS(
            f"{label}exams={stats['exams']} sessions={stats['sessions']} skipped={stats['skipped']} "
            f"events={stats['events']} images={stats['images']} failed={stats['failed']}"
        ))

        if opts["archive"] and not dry and not stats["failed"]:
            for path in (SESSIONS_FILE, EXAMS_FILE):
                if os.path.exists(path):
                    os.replace(path, path + ".imported")
                    self.stdout.write(f"Archived {os.path.basename(path)} -> {os.path.basename(path)}.imported")

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _load(path):
        if not os.path.exists(path):
            return []
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []

    def _import_session(self, item, stats):
        track = (item.get("track") or "STUDENT").upper()
        raw_student = str(item.get("student_id") or "")
        user = User.objects.filter(id=raw_student).first() if _is_uuid(raw_student) else None
        phone = normalize_identifier(user.phone_number if user else raw_student)
        status = item.get("status") if item.get("status") in VALID_STATUSES else ExamSessionStatus.EXPIRED

        exam_id = item.get("exam_id")
        if not exam_id and track in ("PUBLIC", "GUEST"):
            exam_id = PUBLIC_EXAM_ID
        exam = Exam.objects.filter(id=exam_id).first() if exam_id and _is_uuid(exam_id) else None
        cohort = exam.cohort if exam and exam.cohort_id else None
        if cohort is None and user is not None and track in ExamSession.REVIEWED_TRACKS:
            cohort = user.enrolled_cohorts.filter(is_active=True).first() or user.enrolled_cohorts.first()

        session = ExamSession.objects.create(
            id=item["id"],
            student=user,
            candidate_phone=phone,
            candidate_name=(item.get("student_name") or "")[:255],
            exam=exam,
            cohort=cohort,
            track=track if track in dict(ExamSession.TRACKS) else "STUDENT",
            status=status,
            started_at=_dt(item.get("started_at")),
            submitted_at=_dt(item.get("submitted_at")),
            expires_at=_dt(item.get("expires_at")),
            duration_minutes=item.get("duration_minutes") or 20,
            score=item.get("score"),
            total_questions=item.get("total_questions") or 20,
            passed=item.get("passed"),
            violation_count=item.get("violation_count") or 0,
            preflight_checks=item.get("preflight_checks") or {},
            board_decision=item.get("board_decision") or "",
            board_notes=item.get("board_notes") or "",
            board_reviewed_at=_dt(item.get("board_reviewed_at")),
            training_decision=item.get("training_decision") or "",
            training_notes=item.get("training_notes") or "",
            training_reviewed_at=_dt(item.get("training_reviewed_at")),
            approval_notes=item.get("approval_notes") or "",
            approved_at=_dt(item.get("approved_at")),
            is_published=bool(item.get("is_published")),
            published_at=_dt(item.get("published_at")),
        )

        image = decode_image(item.get("identity_image") or "")
        if image:
            session.identity_image.save(image.name, image, save=False)
            session.save(update_fields=["identity_image"])
            stats["images"] += 1

        question_ids = set()
        for q in item.get("session_questions", []):
            fid = (q.get("frozen_data") or {}).get("id")
            if _is_uuid(fid):
                question_ids.add(str(fid))
        known = {str(i) for i in QuizQuestion.objects.filter(id__in=question_ids).values_list("id", flat=True)} if question_ids else set()
        SessionQuestion.objects.bulk_create([
            SessionQuestion(
                session=session,
                question_id=(q.get("frozen_data") or {}).get("id") if str((q.get("frozen_data") or {}).get("id")) in known else None,
                frozen_data=q.get("frozen_data") or {},
                selected_option=q.get("selected_option") or "",
                is_correct=q.get("is_correct"),
                answered_at=_dt(q.get("answered_at")),
                sequence_number=q.get("sequence_number") or idx + 1,
            )
            for idx, q in enumerate(item.get("session_questions", []))
        ])

        for ev in item.get("proctoring_events", []):
            etype = ev.get("event_type")
            if etype not in VALID_EVENTS:
                etype = "SNAPSHOT" if ev.get("snapshot_image") else None
            if not etype:
                continue
            if etype == "IDENTITY_CHECK":
                continue  # already represented by session.identity_image
            event = ProctoringEvent(
                session=session,
                event_type=etype,
                metadata=ev.get("metadata") or {},
                is_violation=bool(ev.get("is_violation")) and etype in ProctoringEvent.VIOLATION_WEIGHTS,
            )
            img = decode_image(ev.get("snapshot_image") or "") if track in ExamSession.REVIEWED_TRACKS else None
            if img:
                event.snapshot_image.save(img.name, img, save=False)
                stats["images"] += 1
            event.save()
            if ev.get("created_at"):
                ProctoringEvent.objects.filter(id=event.id).update(created_at=_dt(ev["created_at"]) or event.created_at)
            stats["events"] += 1

        # Preserve original timestamps.
        ExamSession.objects.filter(id=session.id).update(
            created_at=_dt(item.get("created_at")) or session.created_at,
            updated_at=_dt(item.get("updated_at")) or session.updated_at,
        )
        # Derive integrity from the imported violation events.
        ExamEngineService._recompute_integrity(session)

    @staticmethod
    def _settle_expired():
        """Grade imported sessions that were left ACTIVE past their deadline."""
        now = timezone.now()
        for s in ExamSession.objects.filter(status=ExamSessionStatus.ACTIVE, expires_at__lt=now):
            ExamEngineService.grade_session(str(s.id))
