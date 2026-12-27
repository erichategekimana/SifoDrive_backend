"""
apps/examinations/views/session_views.py
========================================
Administrative examination sessions, review pipeline, and publishing endpoints.
PostgreSQL only: there is no file-backed fallback.

Review pipeline (strictly sequential, enforced in ExamWorkflowService):
    Board Reviewer -> Training Admin -> System Admin (certificate) -> Publish
Board Reviewers can browse every exam (student AND public) for statistics and analytics,
but only student/B2B sessions ever enter the review pipeline.
"""

import logging

from django.db.models import Avg, Count, Q
from django.db.models.functions import TruncDate
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.core.mixins import SuccessResponseMixin
from apps.core.pagination import StandardResultsPagination
from apps.core.permissions import IsAdminLevel, IsSystemAdmin
from apps.examinations.models import ExamSession, ProctoringEvent
from apps.examinations.serializers import (
    AdminExamPublishSerializer,
    AdminExamSessionDetailSerializer,
    AdminExamSessionListSerializer,
    AdminExamStageActionSerializer,
)
from apps.examinations.services import ExamWorkflowService

logger = logging.getLogger(__name__)

TRACK_GROUPS = {
    "STUDENT_GROUP": ("STUDENT", "B2B", "B2C"),
    "PUBLIC_GROUP": ("PUBLIC", "GUEST"),
}


class AdminExamSessionListView(SuccessResponseMixin, APIView):
    """
    Lists exam sessions for administrator / board oversight.
    Filters: cohort_id, stage|status, track (or STUDENT_GROUP / PUBLIC_GROUP),
    exam_type (STUDENT | PUBLIC_PRACTICE), flagged=true, search.
    """
    permission_classes = [IsAuthenticated, IsAdminLevel]

    def get(self, request):
        params = request.query_params
        cohort_id = params.get("cohort_id") or params.get("cohort")
        stage = params.get("stage") or params.get("status")
        track = params.get("track")
        exam_type = params.get("exam_type")
        search = params.get("search")
        flagged_param = (params.get("flagged") or "").lower()
        passed_param = (params.get("passed") or "").lower()
        date_from = (params.get("date_from") or "").strip()
        date_to = (params.get("date_to") or "").strip()

        qs = ExamSession.objects.select_related(
            "student", "cohort", "exam", "certificate", "board_reviewer", "training_admin"
        ).order_by("-created_at")
        if cohort_id and cohort_id != "ALL":
            qs = qs.filter(cohort_id=cohort_id)
        if stage and stage.upper() != "ALL":
            st = stage.upper()
            if st == "BOARD_REVIEW":
                qs = qs.filter(status__in=("BOARD_REVIEW", "SUBMITTED", "FLAGGED"))
            elif st == "PUBLISHED":
                qs = qs.filter(Q(status="PUBLISHED") | Q(is_published=True))
            else:
                qs = qs.filter(status=st)
        if track and track.upper() != "ALL":
            t = track.upper()
            if t in TRACK_GROUPS:
                qs = qs.filter(track__in=TRACK_GROUPS[t])
            elif t == "STUDENT":
                qs = qs.filter(track__in=("STUDENT", "B2C"))
            else:
                qs = qs.filter(track=t)
        if exam_type and exam_type.upper() != "ALL":
            qs = qs.filter(track__in=TRACK_GROUPS["STUDENT_GROUP" if exam_type.upper() == "STUDENT" else "PUBLIC_GROUP"])
        if flagged_param in ("1", "true"):
            qs = qs.filter(Q(status="FLAGGED") | Q(violation_count__gt=0))
        elif flagged_param in ("0", "false"):
            qs = qs.filter(violation_count=0).exclude(status="FLAGGED")
        if passed_param in ("1", "true"):
            qs = qs.filter(passed=True)
        elif passed_param in ("0", "false"):
            qs = qs.filter(passed=False)
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        if search and search.strip():
            s = search.strip()
            qs = qs.filter(
                Q(candidate_phone__icontains=s)
                | Q(candidate_name__icontains=s)
                | Q(student__phone_number__icontains=s)
                | Q(student__first_name__icontains=s)
                | Q(student__last_name__icontains=s)
                | Q(student__student_id__icontains=s)
            )

        paginator = StandardResultsPagination()
        page = paginator.paginate_queryset(qs, request)
        if page is not None:
            serializer = AdminExamSessionListSerializer(page, many=True, context={"request": request})
            return paginator.get_paginated_response(serializer.data)

        serializer = AdminExamSessionListSerializer(qs, many=True, context={"request": request})
        return self.success_response(data={"count": qs.count(), "results": serializer.data})


class AdminExamSessionDetailView(SuccessResponseMixin, APIView):
    """
    Detailed inspection of a single exam session: questions (student answer vs key),
    proctoring evidence timeline, identity selfie and stage review notes.
    """
    permission_classes = [IsAuthenticated, IsAdminLevel]

    def get(self, request, pk):
        try:
            session = ExamSession.objects.select_related(
                "student", "cohort", "exam", "certificate",
                "board_reviewer", "training_admin", "approved_by", "published_by",
            ).prefetch_related("session_questions", "proctoring_events").get(id=pk)
        except ExamSession.DoesNotExist:
            return self.error_response(
                code="NOT_FOUND",
                message="Exam session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        data = AdminExamSessionDetailSerializer(session, context={"request": request}).data
        return self.success_response(data=data, message="Session details retrieved.")


class AdminExamStageActionView(SuccessResponseMixin, APIView):
    """
    Handles stage progression actions with strict sequential governance:
      - BOARD_DECISION    (Board Reviewer)  -> TRAINING_REVIEW or REJECTED
      - TRAINING_DECISION (Training Admin)  -> SYSTEM_REVIEW or REJECTED
      - SYSTEM_APPROVE    (System Admin)    -> APPROVED (+ certificate if passed)
      - REJECT            (System Admin)    -> REJECTED (never after publication)
    A written comment is mandatory for every decision.
    """
    permission_classes = [IsAuthenticated, IsAdminLevel]

    ROLE_FOR_ACTION = {
        "BOARD_DECISION": "BOARD_REVIEWER",
        "TRAINING_DECISION": "TRAINING_ADMIN",
        "SYSTEM_APPROVE": "SYSTEM_ADMIN",
        "REJECT": "SYSTEM_ADMIN",
    }

    def post(self, request, session_id, *args, **kwargs):
        serializer = AdminExamStageActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data["action"]
        decision = serializer.validated_data.get("decision", "APPROVE")
        notes = (serializer.validated_data.get("notes") or "").strip()

        required_role = self.ROLE_FOR_ACTION[action]
        user_role = getattr(request.user, "role", "")
        if not (user_role == required_role or getattr(request.user, "is_superuser", False)):
            return self.error_response(
                code="PERMISSION_DENIED",
                message=f"Only {required_role.replace('_', ' ').title()} can perform this action.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        # Every decision except the final certificate approval needs a written reason.
        if not notes and action != "SYSTEM_APPROVE":
            return self.error_response(
                code="COMMENT_REQUIRED",
                message="A written comment is required for every decision.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        try:
            if action == "BOARD_DECISION":
                session = ExamWorkflowService.board_review_decision(str(session_id), request.user, decision, notes)
                msg = f"Board review recorded: {decision}."
            elif action == "TRAINING_DECISION":
                session = ExamWorkflowService.training_admin_review_decision(str(session_id), request.user, decision, notes)
                msg = f"Training Administrator audit recorded: {decision}."
            elif action == "SYSTEM_APPROVE":
                session = ExamWorkflowService.system_admin_approve(str(session_id), request.user, notes)
                msg = "Approved. Certificate issued for passed exams."
            else:
                session = ExamWorkflowService.reject_session(str(session_id), request.user, notes)
                msg = "Exam session rejected."
        except ExamSession.DoesNotExist:
            return self.error_response(
                code="NOT_FOUND",
                message="Exam session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as err:
            return self.error_response(
                code="GOVERNANCE_LOCK",
                message=str(err),
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        fresh = ExamSession.objects.select_related(
            "student", "cohort", "exam", "certificate", "board_reviewer", "training_admin", "approved_by", "published_by",
        ).prefetch_related("session_questions", "proctoring_events").get(id=session.id)
        return self.success_response(
            data=AdminExamSessionDetailSerializer(fresh, context={"request": request}).data,
            message=msg,
        )


class AdminExamPublishView(SuccessResponseMixin, APIView):
    """
    Publishes approved results:
      - single: 'session_id'   - multi-select: 'session_ids'   - whole cohort: 'cohort_id'
    Requires System Admin privileges.
    """
    permission_classes = [IsAuthenticated, IsSystemAdmin]

    def post(self, request, *args, **kwargs):
        serializer = AdminExamPublishSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        session_id = data.get("session_id")
        session_ids = data.get("session_ids")
        cohort_id = data.get("cohort_id")

        try:
            if cohort_id:
                result = ExamWorkflowService.publish_cohort(str(cohort_id), request.user)
                pub_count = result["published_count"]
                skipped_count = result.get("skipped_in_review_count", 0)
                if pub_count == 0 and skipped_count > 0:
                    msg = (
                        f"No candidates are ready to publish. "
                        f"{skipped_count} candidate(s) are still under review."
                    )
                elif skipped_count > 0:
                    msg = (
                        f"Published {pub_count} approved exam session(s). "
                        f"Skipped {skipped_count} still under review."
                    )
                else:
                    msg = f"Published {pub_count} approved exam session(s) for the cohort."
                return self.success_response(data=result, message=msg)
            if session_ids:
                result = ExamWorkflowService.publish_batch([str(sid) for sid in session_ids], request.user)
                return self.success_response(
                    data=result,
                    message=f"Published {result['published_count']} approved exam sessions.",
                )
            if session_id:
                session = ExamWorkflowService.publish_exam(str(session_id), request.user)
                return self.success_response(
                    data=AdminExamSessionDetailSerializer(session, context={"request": request}).data,
                    message="Exam session published.",
                )
        except ExamSession.DoesNotExist:
            return self.error_response(
                code="NOT_FOUND",
                message="Exam session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )
        except ValueError as err:
            return self.error_response(
                code="PUBLISH_ERROR",
                message=str(err),
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        return self.error_response(
            code="INVALID_PAYLOAD",
            message="Provide session_id, session_ids or cohort_id.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )


class AdminExamAnalyticsView(SuccessResponseMixin, APIView):
    """Aggregate student and public exam statistics for Board Reviewer & Admin oversight."""
    permission_classes = [IsAuthenticated, IsAdminLevel]

    @staticmethod
    def _summarize_group(qs):
        agg = qs.aggregate(
            total_count=Count("id"),
            submitted_count=Count("id", filter=Q(score__isnull=False)),
            passed_count=Count("id", filter=Q(score__isnull=False, passed=True)),
            failed_count=Count("id", filter=Q(score__isnull=False, passed=False)),
            avg_score=Avg("score", filter=Q(score__isnull=False)),
            flagged_count=Count("id", filter=Q(status="FLAGGED") | Q(violation_count__gt=0)),
        )
        total_count = agg["total_count"] or 0
        sub_count = agg["submitted_count"] or 0
        passed_count = agg["passed_count"] or 0
        flagged_count = agg["flagged_count"] or 0
        return {
            "total": total_count,
            "submitted": sub_count,
            "passed": passed_count,
            "failed": agg["failed_count"] or 0,
            "pass_rate": round((passed_count / sub_count) * 100, 1) if sub_count else 0.0,
            "avg_score": round(float(agg["avg_score"]), 1) if agg["avg_score"] is not None else 0.0,
            "flagged": flagged_count,
            "flagged_rate": round((flagged_count / total_count) * 100, 1) if total_count else 0.0,
        }

    def get(self, request):
        date_from = (request.query_params.get("date_from") or "").strip()
        date_to = (request.query_params.get("date_to") or "").strip()

        base_qs = ExamSession.objects.all()
        if date_from:
            base_qs = base_qs.filter(created_at__date__gte=date_from)
        if date_to:
            base_qs = base_qs.filter(created_at__date__lte=date_to)

        student_qs = base_qs.filter(track__in=TRACK_GROUPS["STUDENT_GROUP"])
        public_qs = base_qs.filter(track__in=TRACK_GROUPS["PUBLIC_GROUP"])

        stage_counts = student_qs.aggregate(
            board_review=Count("id", filter=Q(status__in=("BOARD_REVIEW", "SUBMITTED"))),
            flagged=Count("id", filter=Q(status="FLAGGED")),
            training_review=Count("id", filter=Q(status="TRAINING_REVIEW")),
            system_review=Count("id", filter=Q(status="SYSTEM_REVIEW")),
            approved=Count("id", filter=Q(status="APPROVED")),
            published=Count("id", filter=Q(status="PUBLISHED") | Q(is_published=True)),
            rejected=Count("id", filter=Q(status="REJECTED")),
        )

        violation_qs = ProctoringEvent.objects.filter(is_violation=True)
        if date_from:
            violation_qs = violation_qs.filter(session__created_at__date__gte=date_from)
        if date_to:
            violation_qs = violation_qs.filter(session__created_at__date__lte=date_to)

        top_violations = [
            {"event_type": row["event_type"], "count": row["count"]}
            for row in violation_qs.values("event_type").annotate(count=Count("id")).order_by("-count")[:8]
        ]

        cohorts = []
        cohort_rows = (
            student_qs.filter(cohort__isnull=False)
            .values("cohort_id", "cohort__name")
            .annotate(
                total_count=Count("id"),
                submitted_count=Count("id", filter=Q(score__isnull=False)),
                passed_count=Count("id", filter=Q(passed=True)),
                flagged_count=Count("id", filter=Q(violation_count__gt=0)),
                avg_score=Avg("score"),
            )
            .order_by("-total_count")[:10]
        )
        for row in cohort_rows:
            sub = row["submitted_count"] or 0
            pas = row["passed_count"] or 0
            cohorts.append({
                "cohort_id": str(row["cohort_id"]),
                "cohort_name": row["cohort__name"],
                "total": row["total_count"],
                "passed": pas,
                "pass_rate": round((pas / sub) * 100, 1) if sub else 0.0,
                "flagged": row["flagged_count"] or 0,
                "avg_score": round(float(row["avg_score"]), 1) if row["avg_score"] is not None else 0.0,
            })

        return self.success_response(
            data={
                "overall": self._summarize_group(base_qs),
                "student": self._summarize_group(student_qs),
                "public": self._summarize_group(public_qs),
                "stage_counts": stage_counts,
                "top_violations": top_violations,
                "cohorts": cohorts,
                "daily_trend": [
                    {
                        "date": row["day"].isoformat(),
                        "total": row["total_count"],
                        "passed": row["passed_count"],
                        "student": row["student_count"],
                        "public": row["public_count"],
                    }
                    for row in (
                        base_qs.annotate(day=TruncDate("created_at"))
                        .values("day")
                        .annotate(
                            total_count=Count("id"),
                            passed_count=Count("id", filter=Q(passed=True)),
                            student_count=Count("id", filter=Q(track__in=TRACK_GROUPS["STUDENT_GROUP"])),
                            public_count=Count("id", filter=Q(track__in=TRACK_GROUPS["PUBLIC_GROUP"])),
                        )
                        .order_by("day")
                    )[:30]
                ],
            }
        )
