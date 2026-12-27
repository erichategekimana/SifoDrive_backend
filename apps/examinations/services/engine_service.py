"""
apps/examinations/services/engine_service.py
============================================
Core domain logic for driving theory exam sessions (PostgreSQL-backed).

Guarantees:
  - 20 questions randomly sampled across official domains:
      Priority: 4, Signage: 4, Speed: 4, Legal: 3, Safety: 3, Parking: 2
  - Exact 20-minute server countdown
  - 1 point per question, passing mark: 12/20
  - Frozen question snapshot on every attempt (edits never alter past exams)
  - Auto-grading and score immutability (not even System Admin can edit)
  - Student exams route to the Board \u2192 Training \u2192 System review pipeline;
    Guest & Public exams are published instantly.
  - Proctoring evidence is validated and stored server-side as files (never inside JSON);
    violation flags and the integrity score are derived on the server, never trusted from the client.

Public candidates may be anonymous (verified phone number only), so ``ExamSession.student``
is nullable and ``candidate_phone`` identifies them.

Sessions are exposed to views as plain dicts (``serialize_session``) so the candidate and admin
formatters keep a stable contract.
"""

import base64
import binascii
import json
import logging
import os
import random
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.examinations.models import (
    Exam,
    ExamSession,
    ExamSessionStatus,
    ProctoringEvent,
    SessionQuestion,
)
from apps.lms.models import QuizDomain, QuizQuestion

logger = logging.getLogger(__name__)

PARSED_QUESTIONS_FILE = os.path.join(settings.BASE_DIR, "data", "parsed_questions.json")

PUBLIC_EXAM_ID = "e2222222-2222-4222-8222-222222222222"

MAX_SNAPSHOT_BYTES = 700 * 1024          # a 640x480 JPEG is ~50-100 KB; reject anything abusive
MAX_METADATA_CHARS = 2000
MAX_EVENTS_PER_SESSION = 1500
IMAGE_SIGNATURES = {
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG\r\n\x1a\n": "png",
}


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _file_url(field) -> Optional[str]:
    try:
        return field.url if field else None
    except ValueError:
        return None


def normalize_identifier(value: str) -> str:
    return (value or "").strip().replace(" ", "").replace("-", "")


def decode_image(data_uri: str) -> Optional[ContentFile]:
    """
    Validates and decodes a base64/data-URI image sent by the browser.
    Only real JPEG/PNG bytes under MAX_SNAPSHOT_BYTES are accepted; anything else is dropped.
    """
    if not data_uri or not isinstance(data_uri, str):
        return None
    payload = data_uri.split(",", 1)[1] if data_uri.startswith("data:") and "," in data_uri else data_uri
    if len(payload) > MAX_SNAPSHOT_BYTES * 4 // 3 + 16:
        return None
    try:
        raw = base64.b64decode(payload, validate=False)
    except (binascii.Error, ValueError):
        return None
    if not raw or len(raw) > MAX_SNAPSHOT_BYTES:
        return None
    for signature, ext in IMAGE_SIGNATURES.items():
        if raw.startswith(signature):
            return ContentFile(raw, name=f"{uuid.uuid4().hex}.{ext}")
    return None


class ExamEngineService:
    """Core domain logic for driving theory exam sessions."""

    DOMAIN_DISTRIBUTION = {
        "PRIORITY": 4,
        "SIGNAGE": 4,
        "SPEED": 4,
        "LEGAL": 3,
        "SAFETY": 3,
        "PARKING": 2,
    }

    TOTAL_QUESTIONS = 20
    DURATION_MINUTES = 20
    PASSING_SCORE = 12
    POINTS_PER_QUESTION = 1

    EXAM_SESSION_SALT = "sifo-exam-session-salt-v1"
    EXAM_SESSION_MAX_AGE = 60 * 60 * 24  # 24 hours valid
    EXAM_LAUNCH_SALT = "sifo-exam-launch-salt-v1"
    EXAM_LAUNCH_MAX_AGE = 60 * 5  # 5 minutes to claim launch URL

    # Sessions in these states are "open": still being sat by the candidate.
    OPEN_STATES = (ExamSessionStatus.ACTIVE, ExamSessionStatus.PENDING)

    # ── Tokens ───────────────────────────────────────────────────────────────

    @classmethod
    def generate_launch_token(cls, session_id: str) -> str:
        """Issues a short-lived, one-time launch token for opening an exam tab."""
        from django.core import signing
        payload = {
            "session_id": str(session_id),
            "type": "exam_launch",
            "iat": timezone.now().isoformat(),
        }
        return signing.dumps(payload, salt=cls.EXAM_LAUNCH_SALT)

    @classmethod
    def claim_launch_token(cls, token: Optional[str], session_id: str) -> Optional[str]:
        """Verifies and atomically claims a one-time launch token, returning the real session_token."""
        from django.core import signing
        if not token or not isinstance(token, str):
            return None
        try:
            payload = signing.loads(token.strip(), salt=cls.EXAM_LAUNCH_SALT, max_age=cls.EXAM_LAUNCH_MAX_AGE)
            if not isinstance(payload, dict) or payload.get("type") != "exam_launch":
                return None
            if str(payload.get("session_id")) != str(session_id):
                return None
        except Exception:
            return None

        with transaction.atomic():
            session = ExamSession.objects.select_for_update().filter(id=session_id).first()
            if not session or session.launch_token_claimed:
                return None
            session.launch_token_claimed = True
            session.save(update_fields=["launch_token_claimed", "updated_at"])
        return cls.generate_session_token(str(session_id), cls._candidate_key(session))

    @classmethod
    def generate_session_token(cls, session_id: str, candidate_identifier: str = "") -> str:
        """Issues a signed, tamper-proof session token bound to a specific exam session."""
        from django.core import signing
        payload = {
            "session_id": str(session_id),
            "candidate_id": str(candidate_identifier or ""),
            "type": "exam_session",
            "iat": timezone.now().isoformat(),
        }
        return signing.dumps(payload, salt=cls.EXAM_SESSION_SALT)

    @classmethod
    def verify_session_token(cls, token: Optional[str], session_id: str) -> bool:
        """Verifies a session token is authentic, unexpired, and bound to session_id."""
        from django.core import signing
        if not token or not isinstance(token, str):
            return False
        try:
            payload = signing.loads(token.strip(), salt=cls.EXAM_SESSION_SALT, max_age=cls.EXAM_SESSION_MAX_AGE)
            if not isinstance(payload, dict) or payload.get("type") != "exam_session":
                return False
            return str(payload.get("session_id")) == str(session_id)
        except Exception:
            return False

    @staticmethod
    def _candidate_key(session: ExamSession) -> str:
        return str(session.student_id) if session.student_id else session.candidate_phone

    # ── Question sampling ────────────────────────────────────────────────────

    @classmethod
    def _load_questions_pool_from_file(cls) -> List[Dict[str, Any]]:
        """Fallback question pool loader from data/parsed_questions.json."""
        if not os.path.exists(PARSED_QUESTIONS_FILE):
            return []
        try:
            with open(PARSED_QUESTIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else data.get("questions", [])
        except Exception as e:
            logger.error("Failed to load parsed questions from file: %s", e)
            return []

    @classmethod
    def _get_active_question_id_pools(cls) -> Dict[str, List[Any]]:
        """Cache active QuizQuestion IDs grouped by domain so exam starts never scan the full table."""
        from django.core.cache import cache

        cache_key = "exams:active_question_id_pools:v1"
        pools = cache.get(cache_key)
        if pools is not None:
            return pools

        pools = {}
        rows = (
            QuizQuestion.objects.filter(is_active=True, is_deleted=False)
            .values_list("domain", "id")
        )
        for domain_val, q_id in rows:
            pools.setdefault(str(domain_val), []).append(q_id)
        cache.set(cache_key, pools, timeout=300)
        return pools

    @classmethod
    def sample_20_questions(cls) -> List[Dict[str, Any]]:
        """
        Pulls exactly 20 random questions following the domain distribution:
        Priority: 4, Signage: 4, Speed: 4, Legal: 3, Safety: 3, Parking: 2.
        No duplicates within the same attempt.
        """
        id_pools: Dict[str, List[Any]] = {}
        try:
            id_pools = cls._get_active_question_id_pools()
        except Exception:
            id_pools = {}

        if id_pools:
            selected_ids: List[Any] = []
            selected_set = set()

            for domain_str, count in cls.DOMAIN_DISTRIBUTION.items():
                domain_val = str(getattr(QuizDomain, domain_str, domain_str))
                candidates = [qid for qid in id_pools.get(domain_val, []) if qid not in selected_set]
                if candidates:
                    sampled = random.sample(candidates, min(len(candidates), count))
                    selected_ids.extend(sampled)
                    selected_set.update(sampled)

            if len(selected_ids) < cls.TOTAL_QUESTIONS:
                needed = cls.TOTAL_QUESTIONS - len(selected_ids)
                backfill = [
                    qid
                    for pool in id_pools.values()
                    for qid in pool
                    if qid not in selected_set
                ]
                if backfill:
                    extra = random.sample(backfill, min(len(backfill), needed))
                    selected_ids.extend(extra)
                    selected_set.update(extra)

            # Single query fetching only the 20 sampled rows
            rows = list(QuizQuestion.objects.filter(id__in=selected_ids))
            selected_items = [cls._serialize_quiz_question(q) for q in rows]
            random.shuffle(selected_items)
            return selected_items

        # Fallback to parsed_questions.json
        file_pool = cls._load_questions_pool_from_file()
        if not file_pool:
            return []

        selected_items = []
        selected_numbers = set()

        for domain_str, count in cls.DOMAIN_DISTRIBUTION.items():
            domain_pool = [
                q for q in file_pool
                if q.get("domain") == domain_str and q.get("question_number") not in selected_numbers
            ]
            sampled = random.sample(domain_pool, min(len(domain_pool), count))
            for q in sampled:
                selected_numbers.add(q.get("question_number"))
                selected_items.append(cls._normalize_question_dict(q))

        if len(selected_items) < cls.TOTAL_QUESTIONS:
            needed = cls.TOTAL_QUESTIONS - len(selected_items)
            backfill = [
                q for q in file_pool
                if q.get("question_number") not in selected_numbers
            ]
            if backfill:
                extra = random.sample(backfill, min(len(backfill), needed))
                for q in extra:
                    selected_numbers.add(q.get("question_number"))
                    selected_items.append(cls._normalize_question_dict(q))

        random.shuffle(selected_items)
        return selected_items

    @staticmethod
    def _serialize_quiz_question(q: QuizQuestion) -> Dict[str, Any]:
        return {
            "id": str(q.id),
            "question_number": q.question_number,
            "domain": q.domain,
            "question_text": q.question_text,
            "question_text_kinyarwanda": q.question_text_kinyarwanda,
            "question_text_french": q.question_text_french or "",
            "option_a": q.option_a,
            "option_b": q.option_b,
            "option_c": q.option_c,
            "option_d": q.option_d,
            "option_a_kinyarwanda": q.option_a_kinyarwanda,
            "option_b_kinyarwanda": q.option_b_kinyarwanda,
            "option_c_kinyarwanda": q.option_c_kinyarwanda,
            "option_d_kinyarwanda": q.option_d_kinyarwanda,
            "option_a_french": q.option_a_french or "",
            "option_b_french": q.option_b_french or "",
            "option_c_french": q.option_c_french or "",
            "option_d_french": q.option_d_french or "",
            "correct_option": q.correct_option,
            "explanation": q.explanation or "",
            "explanation_kinyarwanda": q.explanation_kinyarwanda or "",
            "explanation_french": q.explanation_french or "",
            "image": q.image.url if getattr(q, "image", None) and hasattr(q.image, "url") else None,
        }

    @staticmethod
    def _normalize_question_dict(q: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": str(q.get("id", q.get("question_number", ""))),
            "question_number": q.get("question_number"),
            "domain": q.get("domain", "GENERAL"),
            "question_text": q.get("question_text", ""),
            "question_text_kinyarwanda": q.get("question_text_kinyarwanda", ""),
            "question_text_french": q.get("question_text_french", ""),
            "option_a": q.get("option_a", ""),
            "option_b": q.get("option_b", ""),
            "option_c": q.get("option_c", ""),
            "option_d": q.get("option_d", ""),
            "option_a_kinyarwanda": q.get("option_a_kinyarwanda", ""),
            "option_b_kinyarwanda": q.get("option_b_kinyarwanda", ""),
            "option_c_kinyarwanda": q.get("option_c_kinyarwanda", ""),
            "option_d_kinyarwanda": q.get("option_d_kinyarwanda", ""),
            "option_a_french": q.get("option_a_french", ""),
            "option_b_french": q.get("option_b_french", ""),
            "option_c_french": q.get("option_c_french", ""),
            "option_d_french": q.get("option_d_french", ""),
            "correct_option": (q.get("correct_option") or "A").strip().upper(),
            "explanation": q.get("explanation", ""),
            "explanation_kinyarwanda": q.get("explanation_kinyarwanda", ""),
            "explanation_french": q.get("explanation_french", ""),
            "image": q.get("image"),
        }

    # ── Serialization ────────────────────────────────────────────────────────

    @classmethod
    def serialize_session(
        cls,
        s: ExamSession,
        include_questions: bool = True,
        include_events: bool = False,
    ) -> Dict[str, Any]:
        """Plain-dict view of a session (stable contract for candidate/admin formatters)."""
        student = s.student if s.student_id else None
        cohort = s.cohort if s.cohort_id else None
        name = s.candidate_name or (student.get_full_name() if student else "") or s.candidate_phone or "Candidate"
        certificate = getattr(s, "certificate", None) if s.pk else None

        data: Dict[str, Any] = {
            "id": str(s.id),
            "student_id": str(s.student_id) if s.student_id else s.candidate_phone,
            "user_id": str(s.student_id) if s.student_id else "",
            "candidate_phone": s.candidate_phone,
            "student_phone": s.candidate_phone or (student.phone_number if student else ""),
            "student_code": (getattr(student, "student_id", "") if student else "") or s.candidate_phone,
            "student_name": name,
            "exam_id": str(s.exam_id) if s.exam_id else None,
            "cohort_id": str(s.cohort_id) if s.cohort_id else None,
            "cohort_name": cohort.name if cohort else "",
            "track": s.track,
            "status": s.status,
            "started_at": _iso(s.started_at),
            "expires_at": _iso(s.expires_at),
            "submitted_at": _iso(s.submitted_at),
            "duration_minutes": s.duration_minutes,
            "score": s.score,
            "total_questions": s.total_questions,
            "passing_score": cls.PASSING_SCORE,
            "passed": s.passed,
            "violation_count": s.violation_count,
            "integrity_score": s.integrity_score,
            "is_published": s.is_published,
            "published_at": _iso(s.published_at),
            "approved_at": _iso(s.approved_at),
            "has_certificate": certificate is not None,
            "certificate_number": certificate.certificate_number if certificate is not None else "",
            "board_decision": s.board_decision,
            "board_notes": s.board_notes,
            "board_reviewed_at": _iso(s.board_reviewed_at),
            "training_decision": s.training_decision,
            "training_notes": s.training_notes,
            "training_reviewed_at": _iso(s.training_reviewed_at),
            "approval_notes": s.approval_notes,
            "identity_image": _file_url(s.identity_image),
            "preflight_checks": s.preflight_checks or {},
            "created_at": _iso(s.created_at),
            "updated_at": _iso(s.updated_at),
        }

        if include_questions:
            data["session_questions"] = [
                {
                    "sequence_number": q.sequence_number,
                    "selected_option": q.selected_option,
                    "is_correct": q.is_correct,
                    "answered_at": _iso(q.answered_at),
                    "frozen_data": q.frozen_data or {},
                }
                for q in s.session_questions.all()
            ]

        if include_events:
            data["proctoring_events"] = [
                {
                    "id": str(e.id),
                    "session_id": str(s.id),
                    "event_type": e.event_type,
                    "severity": e.severity,
                    "sequence_number": e.sequence_number,
                    "snapshot_image": _file_url(e.snapshot_image),
                    "media_file": _file_url(e.media_file),
                    "metadata": e.metadata or {},
                    "is_violation": e.is_violation,
                    "created_at": _iso(e.created_at),
                }
                for e in s.proctoring_events.all()
            ]
        return data

    # ── Lifecycle ────────────────────────────────────────────────────────────

    @classmethod
    def start_exam_session(
        cls,
        student: Any,
        exam_id: Optional[str] = None,
        track: str = "STUDENT",
        duration_minutes: int = 20,
        student_name: Optional[str] = None,
        request_meta: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Initiates a 20-minute exam attempt with 20 fresh randomly pulled questions.
        ``student`` is a User instance, or a phone-number string for anonymous public candidates.
        Frozen question payloads guarantee historical immutability.
        """
        now = timezone.now()
        request_meta = request_meta or {}
        track = (track or "STUDENT").upper()

        sampled_questions = cls.sample_20_questions()
        if len(sampled_questions) < cls.TOTAL_QUESTIONS:
            logger.warning("Sampled %d questions instead of 20.", len(sampled_questions))

        user = student if hasattr(student, "pk") else None
        phone = normalize_identifier(getattr(user, "phone_number", "") if user else str(student or ""))
        name = (student_name or (user.get_full_name() if user else "") or "").strip()
        if not name:
            from apps.examinations.services.credit_service import ExamCreditService
            name = ExamCreditService.get_candidate_name(phone) or "Candidate"

        if not exam_id and track in ("PUBLIC", "GUEST") and Exam.objects.filter(id=PUBLIC_EXAM_ID).exists():
            exam_id = PUBLIC_EXAM_ID

        exam = Exam.objects.select_related("cohort").filter(id=exam_id).first() if exam_id else None
        cohort = exam.cohort if exam and exam.cohort_id else None
        if cohort is None and user is not None and track in ExamSession.REVIEWED_TRACKS:
            today = timezone.now().date()
            cohort = (
                user.enrolled_cohorts.filter(is_active=True)
                .exclude(status="ended")
                .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
                .order_by("-start_date")
                .first()
            )

        with transaction.atomic():
            session = ExamSession.objects.create(
                student=user,
                candidate_phone=phone,
                candidate_name=name,
                exam=exam,
                cohort=cohort,
                track=track,
                status=ExamSessionStatus.ACTIVE,
                started_at=now,
                expires_at=now + timedelta(minutes=duration_minutes),
                duration_minutes=duration_minutes,
                total_questions=len(sampled_questions),
                device_fingerprint=(request_meta.get("device_fingerprint") or "")[:200],
                ip_address=request_meta.get("ip") or None,
                user_agent=(request_meta.get("user_agent") or "")[:300],
            )

            known_ids = set()
            candidate_ids = [q.get("id") for q in sampled_questions if q.get("id")]
            valid_uuids = []
            for cid in candidate_ids:
                try:
                    valid_uuids.append(uuid.UUID(str(cid)))
                except (ValueError, AttributeError):
                    continue
            if valid_uuids:
                known_ids = {str(i) for i in QuizQuestion.objects.filter(id__in=valid_uuids).values_list("id", flat=True)}

            SessionQuestion.objects.bulk_create([
                SessionQuestion(
                    session=session,
                    question_id=q["id"] if str(q.get("id")) in known_ids else None,
                    frozen_data=q,
                    sequence_number=seq + 1,
                )
                for seq, q in enumerate(sampled_questions)
            ])
            ProctoringEvent.objects.create(
                session=session,
                event_type="SESSION_START",
                metadata={"ip": request_meta.get("ip"), "user_agent": (request_meta.get("user_agent") or "")[:200]},
            )
            if user is not None:
                from apps.audit.services.audit_service import AuditService
                AuditService.log_exam_started(session, user)

        logger.info("Created ExamSession %s for %s (track=%s) with %d questions.",
                    session.id, phone or getattr(user, "id", "?"), track, len(sampled_questions))
        return cls.serialize_session(cls._load(session.id))

    @classmethod
    def _load(cls, session_id: Any, include_events: bool = False) -> Optional[ExamSession]:
        try:
            prefetches = ["session_questions", "proctoring_events"] if include_events else ["session_questions"]
            return (
                ExamSession.objects.select_related("student", "cohort", "exam", "certificate")
                .prefetch_related(*prefetches)
                .get(id=session_id)
            )
        except Exception:
            return None

    @classmethod
    def get_session(cls, session_id: str, include_events: bool = False) -> Optional[Dict[str, Any]]:
        session = cls._load(session_id, include_events=include_events)
        if not session:
            return None
        return cls.serialize_session(session, include_events=include_events)

    @classmethod
    def record_answer(cls, session_id: str, sequence_number: int, selected_option: str) -> Dict[str, Any]:
        clean_opt = (selected_option or "").strip().upper()
        if clean_opt not in ("A", "B", "C", "D"):
            raise ValueError("Invalid answer option. Must be A, B, C, or D.")

        expired = False
        with transaction.atomic():
            session = ExamSession.objects.select_for_update().filter(id=session_id).first()
            if not session:
                raise ValueError(f"Exam session {session_id} not found.")
            if session.status != ExamSessionStatus.ACTIVE:
                raise ValueError(f"Cannot record answer: Session status is '{session.status}'.")

            now = timezone.now()
            if session.expires_at and now > session.expires_at:
                session.status = ExamSessionStatus.EXPIRED
                session.save(update_fields=["status", "updated_at"])
                expired = True
            else:
                target = SessionQuestion.objects.filter(session=session, sequence_number=sequence_number).first()
                if not target:
                    raise ValueError(f"Question #{sequence_number} not found in this exam session.")

                correct_opt = ((target.frozen_data or {}).get("correct_option") or "").strip().upper()
                target.selected_option = clean_opt
                target.answered_at = now
                target.is_correct = clean_opt == correct_opt
                target.save(update_fields=["selected_option", "answered_at", "is_correct", "updated_at"])

        if expired:
            raise ValueError("Exam session time limit (20 min) has expired.")

        return {
            "sequence_number": target.sequence_number,
            "selected_option": target.selected_option,
            "answered_at": _iso(target.answered_at),
            "is_correct": target.is_correct,
        }

    @classmethod
    def grade_session(cls, session_id: str) -> Dict[str, Any]:
        """
        Auto-grades the session once. Grades are immutable: calling again returns the stored result.
        Student/B2B sessions enter board review (or FLAGGED if integrity threshold is breached);
        Guest/Public sessions are published immediately.
        """
        with transaction.atomic():
            session = ExamSession.objects.select_for_update().filter(id=session_id).first()
            if not session:
                raise ValueError(f"Exam session {session_id} not found.")

            if session.status not in (ExamSessionStatus.ACTIVE, ExamSessionStatus.EXPIRED, ExamSessionStatus.PENDING):
                return cls.serialize_session(cls._load(session.id))

            now = timezone.now()
            questions = list(session.session_questions.all())
            correct_count = 0
            for q in questions:
                correct_opt = ((q.frozen_data or {}).get("correct_option") or "").strip().upper()
                is_correct = bool(q.selected_option) and q.selected_option.strip().upper() == correct_opt
                if q.is_correct != is_correct:
                    q.is_correct = is_correct
                    q.save(update_fields=["is_correct", "updated_at"])
                if is_correct:
                    correct_count += cls.POINTS_PER_QUESTION

            session.score = correct_count
            session.passed = correct_count >= cls.PASSING_SCORE
            session.total_questions = len(questions) or session.total_questions
            # A session graded after its deadline is stamped with the deadline, not the grading time.
            session.submitted_at = min(now, session.expires_at) if session.expires_at else now

            if session.requires_review:
                threshold = getattr(settings, "COMPLIANCE", {}).get(
                    "EXAM_MAX_VIOLATIONS_BEFORE_FLAG",
                    getattr(settings, "EXAM_MAX_VIOLATIONS_BEFORE_FLAG", 3),
                )
                session.status = (
                    ExamSessionStatus.FLAGGED if session.violation_count >= threshold
                    else ExamSessionStatus.BOARD_REVIEW
                )
            else:
                session.status = ExamSessionStatus.PUBLISHED
                session.is_published = True
                session.published_at = now

            session.save()
            ProctoringEvent.objects.create(
                session=session,
                event_type="SESSION_END",
                metadata={"status": session.status, "violations": session.violation_count},
            )
            if session.student_id:
                from apps.audit.services.audit_service import AuditService
                AuditService.log_exam_submitted(session, session.student, correct_count, bool(session.passed))
                if session.status == ExamSessionStatus.FLAGGED:
                    AuditService.log_exam_flagged(
                        session, session.student, "THRESHOLD_EXCEEDED", session.violation_count
                    )

        logger.info("Graded ExamSession %s: %d/%d (passed=%s) -> %s",
                    session.id, correct_count, len(questions), session.passed, session.status)
        return cls.serialize_session(cls._load(session.id))

    # ── Proctoring ───────────────────────────────────────────────────────────

    @classmethod
    def record_heartbeat(cls, session_id: str) -> Dict[str, Any]:
        """Liveness ping. Updates ``last_heartbeat_at`` while session is active and unexpired."""
        session = ExamSession.objects.filter(id=session_id).first()
        if not session:
            raise ValueError(f"Exam session {session_id} not found.")
        now = timezone.now()
        if session.status != ExamSessionStatus.ACTIVE or (session.expires_at and now > session.expires_at):
            return {"status": session.status, "time_remaining_seconds": 0}
        ExamSession.objects.filter(id=session.id).update(last_heartbeat_at=now)
        remaining = max(0, int((session.expires_at - now).total_seconds())) if session.expires_at else 0
        return {"status": session.status, "time_remaining_seconds": remaining}

    @classmethod
    def record_proctoring_event(
        cls,
        session_id: str,
        event_type: str,
        snapshot_image: str = "",
        media_file: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
        request_meta: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Logs a proctoring event.

        The violation flag and integrity score are derived here from the event type; whatever the
        client claims is ignored. Images are decoded, validated and stored as files, and are only
        kept for sessions that go through board review.
        """
        event_type = (event_type or "").strip().upper()
        valid_types = {t for t, _ in ProctoringEvent.EVENT_TYPES}
        if event_type not in valid_types:
            raise ValueError(f"Unknown proctoring event type '{event_type}'.")
        if event_type == "HEARTBEAT":
            hb = cls.record_heartbeat(session_id)
            return {"event_type": "HEARTBEAT", "is_violation": False, **hb}
        request_meta = request_meta or {}

        # Pre-check session state & upload evidence BEFORE acquiring the DB row lock
        # so object-storage network latency never stalls concurrent answer/heartbeat writes.
        session_meta = (
            ExamSession.objects.filter(id=session_id)
            .values("id", "status", "expires_at", "track")
            .first()
        )
        if not session_meta:
            raise ValueError(f"Exam session {session_id} not found.")
        if session_meta["status"] != ExamSessionStatus.ACTIVE:
            raise ValueError(f"Session is not active (status '{session_meta['status']}').")
        now_pre = timezone.now()
        if session_meta["expires_at"] and now_pre > session_meta["expires_at"]:
            raise ValueError("Examination session has expired.")

        proctored_pre = session_meta["track"] in ExamSession.REVIEWED_TRACKS
        weight = ProctoringEvent.VIOLATION_WEIGHTS.get(event_type, 0)
        is_violation_pre = proctored_pre and (weight > 0 or event_type in ProctoringEvent.FLAG_MEDIA_TYPES)

        saved_snapshot_name = ""
        saved_media_name = ""
        if proctored_pre and (event_type in ProctoringEvent.EVIDENCE_TYPES or is_violation_pre):
            if snapshot_image:
                image_file = decode_image(snapshot_image)
                if image_file:
                    tmp_evt = ProctoringEvent()
                    tmp_evt.snapshot_image.save(image_file.name, image_file, save=False)
                    saved_snapshot_name = tmp_evt.snapshot_image.name
            if media_file:
                from apps.core.validators import validate_proctoring_media_upload
                try:
                    safe_media = validate_proctoring_media_upload(media_file, max_size_mb=25)
                    tmp_evt = ProctoringEvent()
                    tmp_evt.media_file.save(safe_media.name, safe_media, save=False)
                    saved_media_name = tmp_evt.media_file.name
                except Exception:
                    pass

        with transaction.atomic():
            session = ExamSession.objects.select_for_update().filter(id=session_id).first()
            if not session:
                raise ValueError(f"Exam session {session_id} not found.")
            if session.status != ExamSessionStatus.ACTIVE:
                raise ValueError(f"Session is not active (status '{session.status}').")

            now = timezone.now()
            if session.expires_at and now > session.expires_at:
                raise ValueError("Examination session has expired.")
            proctored = session.requires_review
            is_violation = proctored and (weight > 0 or event_type in ProctoringEvent.FLAG_MEDIA_TYPES)
            if is_violation:
                severity = "FLAG"
            elif event_type in ProctoringEvent.ATTENTION_TYPES:
                severity = "ATTENTION"
            else:
                severity = "INFO"

            seq_num = session.proctoring_events.count()

            # Hard cap on stored rows; violations are always kept.
            if not is_violation and seq_num >= MAX_EVENTS_PER_SESSION:
                return {"event_type": event_type, "severity": severity, "is_violation": False, "stored": False}

            clean_meta = metadata if isinstance(metadata, dict) else {}
            if len(json.dumps(clean_meta, default=str)) > MAX_METADATA_CHARS:
                clean_meta = {"truncated": True}

            event = ProctoringEvent(
                session=session,
                event_type=event_type,
                severity=severity,
                sequence_number=seq_num,
                metadata=clean_meta,
                is_violation=is_violation,
            )
            if saved_snapshot_name:
                event.snapshot_image.name = saved_snapshot_name
            if saved_media_name:
                event.media_file.name = saved_media_name
            event.save()

            updates: Dict[str, Any] = {"last_heartbeat_at": now}
            if is_violation:
                updates["violation_count"] = F("violation_count") + 1
            ExamSession.objects.filter(id=session.id).update(**updates)

            if proctored:
                cls._detect_environment_change(session, request_meta)
            session.refresh_from_db(fields=["violation_count"])
            if is_violation:
                cls._recompute_integrity(session)

        return {
            "id": str(event.id),
            "session_id": str(session.id),
            "event_type": event_type,
            "severity": severity,
            "sequence_number": seq_num,
            "is_violation": is_violation,
            "snapshot_image": _file_url(event.snapshot_image),
            "media_file": _file_url(event.media_file),
            "created_at": _iso(event.created_at),
            "violation_count": session.violation_count,
            "integrity_score": session.integrity_score,
            "max_violations": getattr(settings, "COMPLIANCE", {}).get(
                "EXAM_MAX_VIOLATIONS_BEFORE_FLAG",
                getattr(settings, "EXAM_MAX_VIOLATIONS_BEFORE_FLAG", 3),
            ),
        }

    @classmethod
    def _recompute_integrity(cls, session: ExamSession) -> None:
        """integrity_score = 100 - sum(weight x count of violation events), floored at 0."""
        penalty = 0
        counts = (
            session.proctoring_events.filter(is_violation=True)
            .values_list("event_type")
            .order_by()
        )
        tally: Dict[str, int] = {}
        for (etype,) in counts:
            tally[etype] = tally.get(etype, 0) + 1
        for etype, n in tally.items():
            penalty += ProctoringEvent.VIOLATION_WEIGHTS.get(etype, 0) * n
        score = max(0, 100 - penalty)
        ExamSession.objects.filter(id=session.id).update(integrity_score=score)
        session.integrity_score = score

    @classmethod
    def _detect_environment_change(cls, session: ExamSession, request_meta: Dict[str, str]) -> None:
        """Mid-exam IP or device changes are recorded as violations (once per distinct new value)."""
        ip = request_meta.get("ip")
        if ip and session.ip_address and str(session.ip_address) != ip:
            if not session.proctoring_events.filter(event_type="IP_CHANGE", metadata__ip=ip).exists():
                ProctoringEvent.objects.create(
                    session=session, event_type="IP_CHANGE", is_violation=True,
                    metadata={"ip": ip, "original_ip": str(session.ip_address)},
                )
                ExamSession.objects.filter(id=session.id).update(violation_count=F("violation_count") + 1)
                session.refresh_from_db(fields=["violation_count"])
                cls._recompute_integrity(session)

        fingerprint = (request_meta.get("device_fingerprint") or "")[:200]
        if fingerprint and session.device_fingerprint and session.device_fingerprint != fingerprint:
            if not session.proctoring_events.filter(event_type="DEVICE_CHANGE", metadata__device=fingerprint).exists():
                ProctoringEvent.objects.create(
                    session=session, event_type="DEVICE_CHANGE", is_violation=True,
                    metadata={"device": fingerprint},
                )
                ExamSession.objects.filter(id=session.id).update(violation_count=F("violation_count") + 1)
                session.refresh_from_db(fields=["violation_count"])
                cls._recompute_integrity(session)

    @classmethod
    def record_preflight_identity(
        cls,
        session_id: str,
        selfie_image: str,
        preflight_checks: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Stores the pre-flight identity selfie (as a file) and hardware diagnostics."""
        session = ExamSession.objects.filter(id=session_id).first()
        if not session:
            return
        checks = preflight_checks if isinstance(preflight_checks, dict) else {}
        if len(json.dumps(checks, default=str)) > MAX_METADATA_CHARS:
            checks = {"truncated": True}
        session.preflight_checks = checks

        image_file = decode_image(selfie_image) if selfie_image else None
        if image_file:
            session.identity_image.save(image_file.name, image_file, save=False)
        session.save(update_fields=["identity_image", "preflight_checks", "updated_at"])
        ProctoringEvent.objects.create(
            session=session,
            event_type="IDENTITY_CHECK",
            metadata={"has_selfie": bool(image_file), "checks": checks},
            is_violation=False,
        )

    # ── Student exam listing ─────────────────────────────────────────────────

    @classmethod
    def get_student_attempt_for_exam(cls, student_id: str, exam_id: str) -> Optional[Dict[str, Any]]:
        """Finds the student's attempt for a specific scheduled exam (1-attempt policy)."""
        session = (
            ExamSession.objects.filter(student_id=student_id, exam_id=exam_id)
            .select_related("student", "cohort", "exam")
            .prefetch_related("session_questions")
            .order_by("-created_at")
            .first()
        )
        return cls.serialize_session(session) if session else None

    @classmethod
    def list_student_available_exams(cls, student: Any) -> List[Dict[str, Any]]:
        """
        Lists the official exams an enrolled student may sit, with their attempt state.
        Score and pass/fail are hidden until the result is PUBLISHED.
        """
        from apps.examinations.services.exam_service import ExamService
        from apps.accounts.services.student_service import StudentService

        today = timezone.now().date()
        active_cohorts = (
            student.enrolled_cohorts.filter(is_active=True)
            .exclude(status="ended")
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
            if hasattr(student, "enrolled_cohorts")
            else None
        )
        enrolled = {str(c.id) for c in active_cohorts} if active_cohorts is not None else set()
        if not enrolled:
            return []  # not enrolled in any active non-ended cohort -> no official exams

        elig = StudentService.check_exam_eligibility(student)
        now = timezone.now()
        matching_exams = [
            exam
            for exam in ExamService.list_exams(exam_type="STUDENT", status="PUBLISHED")
            if not exam.get("cohort_id") or str(exam.get("cohort_id")) in enrolled
        ]
        if not matching_exams:
            return []

        exam_ids = [exam["id"] for exam in matching_exams]
        latest_attempt_by_exam: Dict[str, Any] = {}
        for sess in (
            ExamSession.objects.filter(student_id=student.id, exam_id__in=exam_ids)
            .only("id", "exam_id", "status", "expires_at", "score", "passed", "created_at")
            .order_by("created_at")
        ):
            latest_attempt_by_exam[str(sess.exam_id)] = sess

        results = []
        for exam in matching_exams:
            def _parse(v):
                try:
                    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None
                except Exception:
                    return None

            open_dt = _parse(exam.get("open_date"))
            close_candidates = [d for d in (_parse(exam.get("closing_date")), _parse(exam.get("due_date"))) if d]
            close_dt = min(close_candidates) if close_candidates else None
            is_upcoming = bool(open_dt and now < open_dt)
            is_closed = bool(close_dt and now > close_dt)
            is_open = not is_upcoming and not is_closed

            attempt = latest_attempt_by_exam.get(str(exam["id"]))
            is_expired = False
            if attempt and attempt.status == ExamSessionStatus.ACTIVE:
                if attempt.expires_at and now > attempt.expires_at:
                    is_expired = True

            published = bool(attempt and attempt.status == ExamSessionStatus.PUBLISHED)
            remaining = 0
            if attempt and attempt.status == ExamSessionStatus.ACTIVE and not is_expired:
                remaining = max(0, int((attempt.expires_at - now).total_seconds())) if attempt.expires_at else 0

            effective_status = (
                "EXPIRED"
                if is_expired
                else (attempt.status if attempt else "NOT_STARTED")
            )
            item = dict(exam)
            item["window_status"] = "UPCOMING" if is_upcoming else ("CLOSED" if is_closed else "OPEN")
            item["eligibility"] = elig
            item["can_start"] = (
                is_open
                and bool(elig.get("eligible"))
                and (not attempt or (attempt.status == ExamSessionStatus.ACTIVE and not is_expired))
            )
            item["attempt"] = {
                "has_attempt": bool(attempt),
                "attempt_id": str(attempt.id) if attempt else None,
                "status": effective_status,
                "score": attempt.score if published else None,
                "passed": attempt.passed if published else None,
                "total_questions": 20,
                "passing_score": cls.PASSING_SCORE,
                "time_remaining_seconds": remaining,
            }
            results.append(item)
        return results

    # ── Admin / reviewer listing ─────────────────────────────────────────────

    @classmethod
    def list_all_sessions(
        cls,
        cohort_id: Optional[str] = None,
        stage: Optional[str] = None,
        track: Optional[str] = None,
        search: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Summary rows (no questions / events) for admin analytics tables."""
        qs = ExamSession.objects.select_related("student", "cohort", "exam", "certificate").order_by("-created_at")
        if stage and stage.upper() != "ALL":
            qs = qs.filter(status=stage.upper())
        if track and track.upper() != "ALL":
            t = track.upper()
            if t == "STUDENT_GROUP":
                qs = qs.filter(track__in=ExamSession.REVIEWED_TRACKS)
            elif t == "PUBLIC_GROUP":
                qs = qs.filter(track__in=("PUBLIC", "GUEST"))
            else:
                qs = qs.filter(track=t)
        if cohort_id and cohort_id != "ALL":
            qs = qs.filter(cohort_id=cohort_id)
        if search and search.strip():
            s = search.strip()
            qs = qs.filter(
                Q(candidate_phone__icontains=s)
                | Q(candidate_name__icontains=s)
                | Q(student__first_name__icontains=s)
                | Q(student__last_name__icontains=s)
                | Q(student__phone_number__icontains=s)
            )
        if limit:
            qs = qs[:limit]
        return [cls.serialize_session(s, include_questions=False) for s in qs]
