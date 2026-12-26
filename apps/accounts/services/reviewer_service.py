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
        finished_q = ~Q(status__in=[ExamSessionStatus.ACTIVE, ExamSessionStatus.PENDING])
        student_q = finished_q & Q(track__in=ExamSession.REVIEWED_TRACKS)
        public_q = finished_q & Q(track__in=("PUBLIC", "GUEST"))
        queue_q = Q(
            track__in=ExamSession.REVIEWED_TRACKS,
            status__in=[ExamSessionStatus.SUBMITTED, ExamSessionStatus.BOARD_REVIEW, ExamSessionStatus.FLAGGED],
        )
        mine_q = Q(board_reviewer=user)

        agg = ExamSession.objects.aggregate(
            mine_total=Count("id", filter=mine_q),
            mine_approved=Count("id", filter=mine_q & Q(board_decision="APPROVE")),
            mine_rejected=Count("id", filter=mine_q & Q(board_decision="REJECT")),
            queue_total=Count("id", filter=queue_q),
            queue_flagged=Count("id", filter=queue_q & Q(status=ExamSessionStatus.FLAGGED)),
            student_total=Count("id", filter=student_q),
            student_passed=Count("id", filter=student_q & Q(passed=True)),
            public_total=Count("id", filter=public_q),
            public_passed=Count("id", filter=public_q & Q(passed=True)),
            avg_integrity=Avg("integrity_score", filter=student_q),
        )

        student_total = agg["student_total"] or 0
        public_total = agg["public_total"] or 0

        return {
            "reviewer_code": profile.reviewer_code,
            "inspector_badge_number": profile.inspector_badge_number,
            "accreditation_authority": profile.accreditation_authority,
            "total_reviews_completed": max(profile.total_reviews_completed, agg["mine_total"] or 0),
            "total_certifications_approved": max(profile.total_certifications_approved, agg["mine_approved"] or 0),
            "total_violations_confirmed": max(profile.total_violations_confirmed, agg["mine_rejected"] or 0),
            "pending_queue_count": agg["queue_total"] or 0,
            "flagged_count": agg["queue_flagged"] or 0,
            "student_attempts": student_total,
            "student_pass_rate": round((agg["student_passed"] or 0) * 100 / student_total, 1) if student_total else 0.0,
            "public_attempts": public_total,
            "public_pass_rate": round((agg["public_passed"] or 0) * 100 / public_total, 1) if public_total else 0.0,
            "avg_integrity_score": round(agg["avg_integrity"] or 100, 1),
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
