import logging
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.accounts.constants import UserRole
from apps.accounts.models import ReviewerProfile

User = get_user_model()
logger = logging.getLogger(__name__)


class ReviewerService:
    """Service layer for Board Reviewers and Exam Integrity Examiners."""

    @staticmethod
    def _default_profile_values(user: User) -> dict:
        return {
            "reviewer_code": f"SIFO-REV-{str(user.id)[:6].upper()}",
            "inspector_badge_number": f"INSP-{str(user.id)[:4].upper()}",
        }

    @classmethod
    def get_profile(cls, user: User) -> ReviewerProfile:
        """
        Read-only profile lookup for GET endpoints: never writes to the database.
        Returns an unsaved default profile when the reviewer has none yet.
        """
        if user.role != UserRole.BOARD_REVIEWER:
            raise ValueError("Only users with role BOARD_REVIEWER can have a ReviewerProfile.")
        profile = ReviewerProfile.objects.filter(user=user).first()
        return profile or ReviewerProfile(user=user, **cls._default_profile_values(user))

    @classmethod
    def get_or_create_profile(cls, user: User) -> ReviewerProfile:
        """Retrieve or initialize a ReviewerProfile (use only from write endpoints)."""
        if user.role != UserRole.BOARD_REVIEWER:
            raise ValueError("Only users with role BOARD_REVIEWER can have a ReviewerProfile.")
        profile, _ = ReviewerProfile.objects.get_or_create(user=user, defaults=cls._default_profile_values(user))
        return profile

    @classmethod
    def get_reviewer_dashboard_stats(cls, user: User) -> dict:
        """
        Caseload + exam analytics. Board Reviewers see every exam (student and public)
        for statistics, but only student/B2B sessions form the review queue.
        """
        from django.db.models import Avg, Count, Q
        from apps.examinations.models import ExamSession, ExamSessionStatus

        profile = cls.get_profile(user)
        sessions = ExamSession.objects.all()
        finished = sessions.exclude(status__in=[ExamSessionStatus.ACTIVE, ExamSessionStatus.PENDING])
        student = finished.filter(track__in=ExamSession.REVIEWED_TRACKS)
        public = finished.filter(track__in=("PUBLIC", "GUEST"))

        queue = sessions.filter(
            track__in=ExamSession.REVIEWED_TRACKS,
            status__in=[ExamSessionStatus.SUBMITTED, ExamSessionStatus.BOARD_REVIEW, ExamSessionStatus.FLAGGED],
        )
        mine = sessions.filter(board_reviewer=user)

        def pass_rate(qs) -> float:
            agg = qs.aggregate(total=Count("id"), passed=Count("id", filter=Q(passed=True)))
            return round(agg["passed"] * 100 / agg["total"], 1) if agg["total"] else 0.0

        return {
            "reviewer_code": profile.reviewer_code,
            "inspector_badge_number": profile.inspector_badge_number,
            "accreditation_authority": profile.accreditation_authority,
            "total_reviews_completed": max(profile.total_reviews_completed, mine.count()),
            "total_certifications_approved": max(profile.total_certifications_approved, mine.filter(board_decision="APPROVE").count()),
            "total_violations_confirmed": max(profile.total_violations_confirmed, mine.filter(board_decision="REJECT").count()),
            "pending_queue_count": queue.count(),
            "flagged_count": queue.filter(status=ExamSessionStatus.FLAGGED).count(),
            "student_attempts": student.count(),
            "student_pass_rate": pass_rate(student),
            "public_attempts": public.count(),
            "public_pass_rate": pass_rate(public),
            "avg_integrity_score": round(student.aggregate(v=Avg("integrity_score"))["v"] or 100, 1),
            "is_active": profile.is_active_reviewer,
        }

    @classmethod
    def get_flagged_queue(cls) -> list[dict]:
        """Student/B2B sessions awaiting board evaluation, flagged and most-violated first."""
        from apps.examinations.models import ExamSession, ExamSessionStatus

        sessions = (
            ExamSession.objects.filter(
                track__in=ExamSession.REVIEWED_TRACKS,
                status__in=[ExamSessionStatus.SUBMITTED, ExamSessionStatus.BOARD_REVIEW, ExamSessionStatus.FLAGGED],
            )
            .select_related("student", "exam")
            .order_by("-violation_count", "-created_at")[:50]
        )
        results = []
        for s in sessions:
            name = s.candidate_name or (s.student.get_full_name() if s.student_id else "") or s.candidate_phone or "Candidate"
            score_pct = round(s.score * 100 / s.total_questions, 1) if (s.score is not None and s.total_questions) else 0.0
            results.append({
                "session_id": str(s.id),
                "candidate_name": name,
                "candidate_phone": s.candidate_phone or (s.student.phone_number if s.student_id else ""),
                "student_id": getattr(s.student, "student_id", None) if s.student_id else None,
                "exam_title": s.exam.title if s.exam_id else "",
                "score_percentage": score_pct,
                "flagged_reason": (
                    f"{s.violation_count} violations \u00b7 integrity {s.integrity_score}%"
                    if s.violation_count else "Awaiting review"
                ),
                "created_at": s.created_at.isoformat() if s.created_at else None,
            })
        return results

    @classmethod
    def certify_exam_session(
        cls,
        reviewer_user: User,
        session_id: str,
        action: str,  # 'APPROVE' or 'DISQUALIFY' / 'REJECT'
        remarks: str = "",
    ) -> dict:
        """
        Examiner adjudication: Certify grade or reject session.
        Advances state through ExamWorkflowService and updates examiner records.
        """
        profile = cls.get_or_create_profile(reviewer_user)
        decision = "APPROVE" if action.upper() in ("APPROVE", "CERTIFY") else "REJECT"

        try:
            from apps.examinations.services.workflow_service import ExamWorkflowService
            review_note = remarks.strip() if remarks and remarks.strip() else f"Board evaluation certified by {profile.reviewer_code}"
            session = ExamWorkflowService.board_review_decision(
                session_id=session_id,
                reviewer=reviewer_user,
                decision=decision,
                notes=review_note,
            )

            profile.total_reviews_completed += 1
            if decision == "APPROVE":
                profile.total_certifications_approved += 1
            else:
                profile.total_violations_confirmed += 1
            profile.save(update_fields=[
                "total_reviews_completed",
                "total_certifications_approved",
                "total_violations_confirmed",
            ])

            return {
                "session_id": session_id,
                "status": session.status,
                "adjudicated_by": profile.reviewer_code,
                "message": f"Session marked as {session.status}.",
            }
        except Exception as e:
            logger.error("Error adjudicating exam session %s: %s", session_id, e)
            raise
