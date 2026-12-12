"""
apps/examinations/services/exam_service.py
=========================================
Service layer managing official theory Exam entities (PostgreSQL-backed).
Completely decoupled from LMS quizzes.
Enforces engine constants:
  - 20 questions
  - 20 minutes duration
  - 1 point per question
  - Passing score: 12

The two permanent exam windows (Student official + Public) are seeded by migration 0005.
"""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.examinations.models import Exam, ExamSession, ExamSessionStatus

logger = logging.getLogger(__name__)

STUDENT_TRACKS = ("STUDENT", "B2B", "B2C")
PUBLIC_TRACKS = ("PUBLIC", "GUEST")
PUBLIC_EXAM_ID = "e2222222-2222-4222-8222-222222222222"
STUDENT_EXAM_ID = "e1111111-1111-4111-8111-111111111111"


def _coerce_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    parsed = parse_datetime(str(value))
    return parsed


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


class ExamService:
    """CRUD and lifecycle operations for official Examinations."""

    # ── Serialization ────────────────────────────────────────────────────────

    @staticmethod
    def serialize_exam(exam: Exam, counts: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
        counts = counts or {}
        cohort = exam.cohort
        if cohort:
            cohort_name = cohort.name
        elif exam.exam_type == "STUDENT":
            cohort_name = "Curriculum (All Enrolled Students)"
        else:
            cohort_name = "Public & Permanent Guests"
        creator = exam.created_by
        return {
            "id": str(exam.id),
            "title": exam.title,
            "title_kinyarwanda": exam.title_kinyarwanda,
            "title_french": exam.title_french,
            "exam_type": exam.exam_type,
            "status": exam.status,
            "cohort_id": str(exam.cohort_id) if exam.cohort_id else None,
            "cohort_name": cohort_name,
            "open_date": _iso(exam.open_date),
            "due_date": _iso(exam.due_date),
            "closing_date": _iso(exam.closing_date),
            "instructions": exam.instructions,
            "instructions_kinyarwanda": exam.instructions_kinyarwanda,
            "instructions_french": exam.instructions_french,
            "rubric": exam.rubric,
            "rubric_kinyarwanda": exam.rubric_kinyarwanda,
            "rubric_french": exam.rubric_french,
            "is_published": exam.is_published,
            "total_questions": Exam.TOTAL_QUESTIONS,
            "duration_minutes": Exam.DURATION_MINUTES,
            "points_per_question": Exam.POINTS_PER_QUESTION,
            "passing_score": Exam.PASSING_SCORE,
            "created_at": _iso(exam.created_at),
            "updated_at": _iso(exam.updated_at),
            "created_by_name": (creator.get_full_name() or creator.phone_number) if creator else "System",
            "active_sessions_count": counts.get("active", 0),
            "completed_sessions_count": counts.get("completed", 0),
        }

    @staticmethod
    def _session_counts(exam_ids: List[Any]) -> Dict[str, Dict[str, int]]:
        rows = (
            ExamSession.objects.filter(exam_id__in=exam_ids)
            .values("exam_id")
            .annotate(
                active=Count("id", filter=Q(status=ExamSessionStatus.ACTIVE)),
                completed=Count("id", filter=~Q(status__in=[ExamSessionStatus.ACTIVE, ExamSessionStatus.PENDING])),
            )
        )
        return {str(r["exam_id"]): {"active": r["active"], "completed": r["completed"]} for r in rows}

    # ── Reads ────────────────────────────────────────────────────────────────

    @classmethod
    def get_exam(cls, exam_id: str) -> Optional[Dict[str, Any]]:
        try:
            exam = Exam.objects.select_related("cohort", "created_by").get(id=exam_id)
        except Exception:
            return None
        counts = cls._session_counts([exam.id]).get(str(exam.id), {})
        return cls.serialize_exam(exam, counts)

    @classmethod
    def load_all_exams(cls) -> List[Dict[str, Any]]:
        return cls.list_exams()

    @classmethod
    def list_exams(
        cls,
        search: Optional[str] = None,
        cohort_id: Optional[str] = None,
        status: Optional[str] = None,
        exam_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        qs = Exam.objects.select_related("cohort", "created_by")
        if cohort_id and cohort_id != "ALL":
            qs = qs.filter(cohort_id=cohort_id)
        if status and status != "ALL":
            qs = qs.filter(status=status.upper())
        if exam_type and exam_type != "ALL":
            qs = qs.filter(exam_type=exam_type.upper())
        if search and search.strip():
            s = search.strip()
            qs = qs.filter(
                Q(title__icontains=s)
                | Q(title_kinyarwanda__icontains=s)
                | Q(title_french__icontains=s)
                | Q(cohort__name__icontains=s)
                | Q(instructions__icontains=s)
            )
        exams = list(qs.order_by("-created_at"))
        counts = cls._session_counts([e.id for e in exams])
        return [cls.serialize_exam(e, counts.get(str(e.id), {})) for e in exams]

    # ── Writes ───────────────────────────────────────────────────────────────

    @classmethod
    def create_exam(cls, data: Dict[str, Any], user: Any) -> Dict[str, Any]:
        """Creates an official Exam window with immutable engine defaults."""
        is_published = bool(data.get("is_published", False))
        exam_status = "PUBLISHED" if is_published else (data.get("status") or "DRAFT")
        cohort_id = data.get("cohort_id") or data.get("cohort") or None
        if hasattr(cohort_id, "id"):
            cohort_id = cohort_id.id

        exam = Exam.objects.create(
            title=(data.get("title") or "").strip() or "Official Driving Theory Exam",
            title_kinyarwanda=(data.get("title_kinyarwanda") or "").strip(),
            title_french=(data.get("title_french") or "").strip(),
            exam_type=data.get("exam_type") or "STUDENT",
            status=exam_status,
            cohort_id=cohort_id or None,
            open_date=_coerce_dt(data.get("open_date")),
            due_date=_coerce_dt(data.get("due_date")),
            closing_date=_coerce_dt(data.get("closing_date")),
            instructions=(data.get("instructions") or "").strip(),
            instructions_kinyarwanda=(data.get("instructions_kinyarwanda") or "").strip(),
            instructions_french=(data.get("instructions_french") or "").strip(),
            rubric=(data.get("rubric") or "").strip(),
            rubric_kinyarwanda=(data.get("rubric_kinyarwanda") or "").strip(),
            rubric_french=(data.get("rubric_french") or "").strip(),
            is_published=is_published,
            created_by=user if getattr(user, "is_authenticated", False) else None,
        )
        logger.info("Created Exam %s by %s", exam.id, getattr(user, "id", None))
        return cls.get_exam(str(exam.id))

    @classmethod
    def update_exam(cls, exam_id: str, data: Dict[str, Any], user: Any) -> Optional[Dict[str, Any]]:
        try:
            exam = Exam.objects.get(id=exam_id)
        except Exam.DoesNotExist:
            return None

        for field in (
            "title", "title_kinyarwanda", "title_french",
            "instructions", "instructions_kinyarwanda", "instructions_french",
            "rubric", "rubric_kinyarwanda", "rubric_french",
        ):
            if field in data:
                setattr(exam, field, data[field] or "")
        for field in ("open_date", "due_date", "closing_date"):
            if field in data:
                setattr(exam, field, _coerce_dt(data[field]))
        if "cohort_id" in data or "cohort" in data:
            cohort_id = data.get("cohort_id") or data.get("cohort") or None
            exam.cohort_id = getattr(cohort_id, "id", cohort_id) or None
        if "status" in data and data["status"]:
            exam.status = data["status"]
            if exam.status in ("DRAFT", "CLOSED") and "is_published" not in data:
                exam.is_published = False
        if "is_published" in data:
            exam.is_published = bool(data["is_published"])
            if exam.is_published:
                exam.status = "PUBLISHED"
            elif exam.status == "PUBLISHED":
                exam.status = "DRAFT"
        exam.save()
        return cls.get_exam(str(exam.id))

    @classmethod
    def delete_exam(cls, exam_id: str) -> bool:
        if str(exam_id) in (STUDENT_EXAM_ID, PUBLIC_EXAM_ID):
            return False  # the two permanent windows can never be deleted
        deleted, _ = Exam.objects.filter(id=exam_id).delete()
        return deleted > 0

    @classmethod
    def is_public_exam_published(cls) -> bool:
        return Exam.objects.filter(exam_type="PUBLIC_PRACTICE", is_published=True).exists()

    @classmethod
    def toggle_publish(cls, exam_id: str) -> Optional[Dict[str, Any]]:
        try:
            exam = Exam.objects.select_related("cohort").get(id=exam_id)
        except Exam.DoesNotExist:
            return None

        if not exam.is_published and exam.cohort_id:
            if not exam.cohort.is_active or exam.cohort.status == "ended":
                raise ValueError("Cannot publish an examination for an ended or inactive cohort.")

        exam.is_published = not exam.is_published
        exam.status = "PUBLISHED" if exam.is_published else "DRAFT"
        exam.save(update_fields=["is_published", "status", "updated_at"])

        # Unpublishing the Public Examination deactivates all pricing packages.
        if exam.exam_type == "PUBLIC_PRACTICE" and not exam.is_published:
            try:
                from apps.examinations.services.credit_service import ExamCreditService
                current_pkgs = ExamCreditService._load_packages_config()
                for pkg in current_pkgs.values():
                    pkg["isActive"] = False
                    pkg["is_active"] = False
                ExamCreditService.save_packages_config(current_pkgs)
                logger.info("Public Examination unpublished: deactivated all exam pricing packages.")
            except Exception as err:
                logger.error("Failed to sync package deactivation on exam unpublish: %s", err)

        return cls.get_exam(str(exam.id))

    # ── Audit & Analytics ────────────────────────────────────────────────────

    @classmethod
    def get_exam_audit_data(cls, exam_id_or_type: str) -> Dict[str, Any]:
        """
        Audit dossier for an exam: attempts, pass rate, average score, violations,
        review-pipeline counts and (for public) MoMo revenue.
        Aggregated in the database — never loads whole session payloads.
        """
        from apps.examinations.services.credit_service import ExamCreditService
        from apps.examinations.services.engine_service import ExamEngineService

        key = (exam_id_or_type or "").lower()
        is_student = key in ("student", "students", "cohort", "curriculum") or exam_id_or_type == STUDENT_EXAM_ID

        target = None
        if not is_student and key not in ("public", "public_practice", "guest"):
            target = Exam.objects.filter(id=exam_id_or_type).first() if _looks_like_uuid(exam_id_or_type) else None
            if target:
                is_student = target.exam_type == "STUDENT"
        if target is None:
            target = Exam.objects.filter(exam_type="STUDENT" if is_student else "PUBLIC_PRACTICE").order_by("created_at").first()

        tracks = STUDENT_TRACKS if is_student else PUBLIC_TRACKS
        qs = ExamSession.objects.filter(track__in=tracks)
        finished = qs.exclude(status__in=[ExamSessionStatus.ACTIVE, ExamSessionStatus.PENDING])

        agg = finished.aggregate(
            attempts=Count("id"),
            passed=Count("id", filter=Q(passed=True)),
            violations=Count("id", filter=Q(violation_count__gt=0)),
        )
        scores = list(finished.exclude(score__isnull=True).values_list("score", flat=True))
        total_attempts = agg["attempts"] or 0
        avg_score = round(sum(scores) / len(scores), 1) if scores else 0
        pass_rate = round((agg["passed"] / total_attempts) * 100, 1) if total_attempts else 0
        total_violations = sum(qs.values_list("violation_count", flat=True))
        in_review = qs.filter(status__in=[
            ExamSessionStatus.SUBMITTED, ExamSessionStatus.BOARD_REVIEW, ExamSessionStatus.FLAGGED,
            ExamSessionStatus.TRAINING_REVIEW, ExamSessionStatus.SYSTEM_REVIEW,
        ]).count()
        certified = qs.filter(certificate__isnull=False).count()

        transactions: List[Dict[str, Any]] = []
        total_revenue_rwf = 0
        total_packages_sold = 0
        if not is_student:
            transactions = ExamCreditService.get_all_transactions()
            total_packages_sold = len(transactions)
            total_revenue_rwf = sum(tx.get("amount_rwf", 0) for tx in transactions)

        counts = cls._session_counts([target.id]).get(str(target.id), {}) if target else {}
        return {
            "exam": cls.serialize_exam(target, counts) if target else {},
            "exam_type": "STUDENT" if is_student else "PUBLIC_PRACTICE",
            "kpis": {
                "total_attempts": total_attempts,
                "passed_attempts": agg["passed"] or 0,
                "pass_rate_percentage": pass_rate,
                "average_score": avg_score,
                "total_violations": total_violations,
                "in_review_count": in_review,
                "certified_count": certified,
                "total_packages_sold": total_packages_sold,
                "total_revenue_rwf": total_revenue_rwf,
            },
            "sessions": ExamEngineService.list_all_sessions(track="STUDENT_GROUP" if is_student else "PUBLIC_GROUP", limit=200),
            "transactions": transactions,
            "packages": ExamCreditService.list_packages() if not is_student else [],
        }


def _looks_like_uuid(value: str) -> bool:
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False
