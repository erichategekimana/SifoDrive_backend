"""
apps/lms/views/quiz_views.py
==============================
Quiz bank (QuizQuestion) and Quiz management views.

Endpoints:
  GET       /lms/questions/           → QuizQuestionListView
  GET       /lms/questions/<id>/      → QuizQuestionDetailView
  POST      /lms/questions/           → QuizQuestionCreateView
  PATCH     /lms/questions/<id>/      → QuizQuestionUpdateView
  GET/POST  /lms/quizzes/             → QuizListCreateView
  GET/PATCH/DELETE /lms/quizzes/<id>/ → QuizDetailUpdateDeleteView
  POST      /lms/quizzes/<id>/publish/ → QuizPublishToggleView
"""

import logging
from django.db import models
from django.utils import timezone
from rest_framework import generics, permissions
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.views import APIView

logger = logging.getLogger(__name__)

from apps.core.mixins import SuccessResponseMixin, SoftDeleteMixin
from apps.core.pagination import LargeBatchPagination
from apps.accounts.constants import UserRole
from apps.live_classes.models import Cohort
from apps.lms.models import Quiz, QuizQuestion, QuizQuestionItem, CohortQuizSchedule, QuizSubmission, QuizType
from apps.lms.serializers import (
    QuizDetailSerializer,
    QuizListSerializer,
    QuizQuestionDetailSerializer,
    QuizQuestionListSerializer,
    QuizQuestionWriteSerializer,
    QuizWriteSerializer,
    QuizSubmissionSerializer,
)


def _is_content_staff(user) -> bool:
    return user.is_authenticated and user.role in (
        UserRole.TUTOR, UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN
    )


def _is_admin(user) -> bool:
    return user.is_authenticated and user.role in (
        UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN
    )


# ===========================================================================
# QUIZ QUESTION BANK VIEWS
# ===========================================================================

class QuizQuestionListView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /lms/questions/
    Question bank browser — Students, Tutors, Admins only.
    Correct answers are NOT exposed in this list view.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = QuizQuestionListSerializer
    pagination_class   = LargeBatchPagination
    filterset_fields   = ["domain", "is_active"]
    search_fields      = ["question_text", "question_text_kinyarwanda", "question_text_french"]
    ordering_fields    = ["domain", "question_number", "created_at"]
    ordering           = ["domain", "question_number"]

    def get_queryset(self):
        if not _is_content_staff(self.request.user):
            raise PermissionDenied("The central question bank is restricted to instructors and administrators.")
        return QuizQuestion.objects.filter(is_active=True)


class QuizQuestionDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """
    GET /lms/questions/<id>/
    Full question detail including correct answer.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = QuizQuestionDetailSerializer
    queryset           = QuizQuestion.objects.all()

    def get_object(self):
        if self.request.user.role not in (
            UserRole.TUTOR, UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN
        ):
            raise PermissionDenied("Full question details are only accessible to staff.")
        return super().get_object()


class QuizQuestionCreateView(SuccessResponseMixin, generics.CreateAPIView):
    """POST /lms/questions/ — System Admin (or Training Admin when question bank edit access is unlocked)."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = QuizQuestionWriteSerializer

    def create(self, request, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("Only administrators can add questions to the central question bank.")
        if not (request.user.is_superuser or request.user.role == UserRole.SYSTEM_ADMIN):
            from apps.examinations.models import QuestionBankConfig
            if not QuestionBankConfig.get_active().edit_access_enabled:
                raise PermissionDenied("Central question bank editing is currently locked by System Admin.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        question = serializer.save(created_by=request.user)
        return self.created_response(
            data=QuizQuestionDetailSerializer(question).data,
            message="Question added to the question bank.",
        )


class QuizQuestionUpdateView(SuccessResponseMixin, generics.UpdateAPIView):
    """PATCH /lms/questions/<id>/ — System Admin (or Training Admin when unlocked)."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = QuizQuestionWriteSerializer
    queryset           = QuizQuestion.objects.all()
    http_method_names  = ["patch"]

    def update(self, request, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("Only administrators can edit central question bank items.")
        if not (request.user.is_superuser or request.user.role == UserRole.SYSTEM_ADMIN):
            from apps.examinations.models import QuestionBankConfig
            if not QuestionBankConfig.get_active().edit_access_enabled:
                raise PermissionDenied("Central question bank editing is currently locked by System Admin.")
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(
            data=QuizQuestionDetailSerializer(serializer.instance).data,
            message="Question updated.",
        )


# ===========================================================================
# QUIZ MANAGEMENT VIEWS
# ===========================================================================

class QuizListCreateView(SuccessResponseMixin, generics.ListCreateAPIView):
    """
    GET  /lms/quizzes/ — List quizzes (filterable by course, module, status).
    POST /lms/quizzes/ — Create a new quiz (Training Admin or System Admin).
    """
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        return QuizWriteSerializer if self.request.method == "POST" else QuizListSerializer

    def get_queryset(self):
        from django.db.models import Count, Sum
        user = self.request.user
        qs = (
            Quiz.objects.select_related("course", "module", "created_by")
            .annotate(
                _question_count=Count("items", distinct=True),
                _calculated_total_points=Sum("items__points"),
            )
            .all()
        )

        if not _is_admin(user):
            # Tutors, Students, and Guests cannot see drafts.
            # Drafts are strictly training admin and system admin drafts.
            qs = qs.filter(is_published=True)

        course_id = self.request.query_params.get("course")
        if course_id:
            qs = qs.filter(course_id=course_id)

        module_id = self.request.query_params.get("module")
        if module_id:
            qs = qs.filter(module_id=module_id)

        search = self.request.query_params.get("search")
        if search:
            qs = qs.filter(title__icontains=search)

        return qs

    @staticmethod
    def _preload_schedules_context(quiz_ids, user, request) -> dict:
        """Batch-load CohortQuizSchedule rows and user cohort IDs once for QuizListSerializer."""
        from collections import defaultdict
        ctx = {"request": request}
        if not quiz_ids:
            ctx["cohort_schedules_by_quiz"] = {}
            ctx["cohort_schedules_by_pair"] = {}
            ctx["user_cohort_ids"] = set()
            return ctx

        user_cohort_ids = set()
        if user and user.is_authenticated:
            if user.role == UserRole.TUTOR:
                user_cohort_ids = set(user.assigned_cohorts.filter(is_active=True).values_list("id", flat=True))
            elif user.role in (UserRole.STUDENT, UserRole.GUEST):
                user_cohort_ids = set(user.enrolled_cohorts.values_list("id", flat=True))

        by_quiz = defaultdict(list)
        by_pair = {}
        for sched in CohortQuizSchedule.objects.filter(quiz_id__in=quiz_ids):
            by_quiz[sched.quiz_id].append(sched)
            by_pair[(sched.quiz_id, sched.cohort_id)] = sched

        ctx["cohort_schedules_by_quiz"] = by_quiz
        ctx["cohort_schedules_by_pair"] = by_pair
        ctx["user_cohort_ids"] = user_cohort_ids
        return ctx

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())

        # Students and guests: strictly only get quizzes that their tutor has unlocked & published for their cohort.
        # A quiz being published by admins does not mean students get it; it is controlled by tutors per cohort.
        if request.user.is_authenticated and request.user.role in (UserRole.STUDENT, UserRole.GUEST):
            user = request.user
            if user.role == UserRole.STUDENT:
                from apps.payments.services.payment_service import PaymentService
                if not PaymentService.has_active_tuition(user):
                    return self.success_response(data=[])
            from django.db.models import Q
            from django.utils import timezone
            today = timezone.now().date()
            enrolled_cohorts = (
                user.enrolled_cohorts.filter(is_active=True)
                .filter(Q(start_date__isnull=True) | Q(start_date__lte=today))
            )

            enrolled_cohort_ids = list(enrolled_cohorts.values_list("id", flat=True))
            if not enrolled_cohort_ids:
                return self.success_response(data=[])

            # A student ONLY gets quizzes that their tutor has unlocked (is_locked=False) and published (is_published=True) for their cohort.
            unlocked_quiz_ids = set(
                CohortQuizSchedule.objects.filter(
                    cohort_id__in=enrolled_cohort_ids,
                    is_published=True,
                    is_locked=False,
                ).values_list("quiz_id", flat=True)
            )
            if not unlocked_quiz_ids:
                return self.success_response(data=[])

            allowed_quizzes = [q for q in queryset.filter(id__in=unlocked_quiz_ids) if q.status != "DRAFT"]

            status_filter = request.query_params.get("status")
            if status_filter:
                allowed_quizzes = [q for q in allowed_quizzes if q.status.lower() == status_filter.lower()]

            # Batch-load the student's latest submission per quiz in 1 query (eliminates N+1 HTTP calls)
            quiz_ids = [q.id for q in allowed_quizzes]
            my_submissions_by_quiz = {}
            if quiz_ids:
                for sub in (
                    QuizSubmission.objects.filter(student=user, quiz_id__in=quiz_ids)
                    .select_related("cohort", "quiz")
                    .order_by("created_at")
                ):
                    my_submissions_by_quiz[sub.quiz_id] = sub

            ctx = self._preload_schedules_context(quiz_ids, user, request)
            ctx["unlocked_quiz_ids"] = unlocked_quiz_ids
            ctx["my_submissions_by_quiz"] = my_submissions_by_quiz
            return self.success_response(
                data=QuizListSerializer(allowed_quizzes, many=True, context=ctx).data
            )

        # Tutors see all non-draft quizzes that admins published, so they can manage/lock/unlock for their cohorts
        if request.user.is_authenticated and request.user.role == UserRole.TUTOR:
            non_drafts = [q for q in queryset if q.status != "DRAFT"]
            status_filter = request.query_params.get("status")
            if status_filter:
                non_drafts = [q for q in non_drafts if q.status.lower() == status_filter.lower()]
            ctx = self._preload_schedules_context([q.id for q in non_drafts], request.user, request)
            return self.success_response(data=QuizListSerializer(non_drafts, many=True, context=ctx).data)

        items = list(queryset)
        status_filter = request.query_params.get("status")
        if status_filter:
            items = [q for q in items if q.status.lower() == status_filter.lower()]
        ctx = self._preload_schedules_context([q.id for q in items], request.user, request)
        return self.success_response(data=QuizListSerializer(items, many=True, context=ctx).data)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    def create(self, request, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("Only administrators can create quizzes.")
        serializer = QuizWriteSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        quiz = serializer.save(created_by=request.user)
        return self.created_response(
            data=QuizDetailSerializer(quiz).data,
            message="Quiz created successfully.",
        )


class QuizDetailUpdateDeleteView(SoftDeleteMixin, SuccessResponseMixin, generics.RetrieveUpdateDestroyAPIView):
    """
    GET    /lms/quizzes/<id>/ — Retrieve quiz with questions and rubric.
    PATCH  /lms/quizzes/<id>/ — Update quiz and questions.
    DELETE /lms/quizzes/<id>/ — Delete quiz.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Quiz.objects.select_related(
            "course", "module", "created_by"
        ).prefetch_related("items", "items__original_question").all()

    def get_object(self):
        try:
            quiz = self.get_queryset().get(pk=self.kwargs["pk"])
            user = self.request.user
            if not _is_admin(user):
                if not quiz.is_published or quiz.status == "DRAFT":
                    raise NotFound("Quiz not found.")
                if user.role == UserRole.TUTOR:
                    from apps.lms.models import TutorCourseAssignment
                    if quiz.course_id and not TutorCourseAssignment.objects.filter(
                        tutor=user, course_id=quiz.course_id, is_active=True
                    ).exists():
                        raise PermissionDenied("You are not assigned to this course.")
                else:
                    if user.role != UserRole.STUDENT:
                        raise PermissionDenied("Only enrolled students and course staff can access quizzes.")
                    from apps.payments.services.payment_service import PaymentService
                    if not PaymentService.has_active_tuition(user):
                        raise PermissionDenied("Please complete tuition payment to access quizzes.")
                    enrolled_cohorts = user.enrolled_cohorts.filter(is_active=True)
                    if not enrolled_cohorts.exists():
                        enrolled_cohorts = user.enrolled_cohorts.all()
                    enrolled_cohort_ids = list(enrolled_cohorts.values_list("id", flat=True))
                    if not enrolled_cohort_ids:
                        raise PermissionDenied("You are not enrolled in an active cohort.")
                    is_unlocked = CohortQuizSchedule.objects.filter(
                        cohort_id__in=enrolled_cohort_ids,
                        quiz=quiz,
                        is_published=True,
                        is_locked=False,
                    ).exists()
                    if not is_unlocked:
                        raise PermissionDenied("This quiz is currently locked by your instructor.")
            return quiz
        except Quiz.DoesNotExist:
            raise NotFound("Quiz not found.")

    def retrieve(self, request, *args, **kwargs):
        return self.success_response(data=QuizDetailSerializer(self.get_object(), context={"request": request}).data)

    def patch(self, request, *args, **kwargs):
        quiz = self.get_object()
        user = request.user

        if _is_admin(user):
            serializer = QuizWriteSerializer(
                quiz, data=request.data, partial=True, context={"request": request}
            )
            serializer.is_valid(raise_exception=True)
            quiz = serializer.save()
            return self.success_response(
                data=QuizDetailSerializer(quiz).data,
                message="Quiz updated successfully.",
            )

        if user.is_authenticated and user.role == UserRole.TUTOR:
            # Check what fields this tutor is permitted to update for this quiz
            allowed_fields = set()
            if quiz.allow_tutor_edit_instructions:
                allowed_fields.update({"description", "description_kinyarwanda", "rubric", "rubric_kinyarwanda"})
            if quiz.allow_tutor_scheduling:
                allowed_fields.update({"open_date", "deadline", "closing_date", "allow_late_submission"})
            if quiz.allow_tutor_edit_duration:
                allowed_fields.update({"time_limit_minutes"})
            if quiz.allow_tutor_edit_attempts:
                allowed_fields.update({"max_attempts"})

            # Tutors can configure grade release policy (Manual vs Immediate)
            allowed_fields.add("release_grades_immediately")

            attempted_fields = set(request.data.keys())
            disallowed_fields = attempted_fields - allowed_fields
            if disallowed_fields:
                raise PermissionDenied(
                    f"Permission denied: you are not granted access to modify {', '.join(sorted(disallowed_fields))}."
                )

            if not allowed_fields:
                raise PermissionDenied("The administrator has not granted tutor update permissions for this quiz.")

            filtered_data = {k: v for k, v in request.data.items() if k in allowed_fields}
            serializer = QuizWriteSerializer(
                quiz, data=filtered_data, partial=True, context={"request": request}
            )
            serializer.is_valid(raise_exception=True)
            quiz = serializer.save()
            return self.success_response(
                data=QuizDetailSerializer(quiz).data,
                message="Quiz rules updated successfully.",
            )

        raise PermissionDenied("Only tutors and administrators can update quizzes.")

    def perform_destroy(self, instance):
        if not _is_admin(self.request.user):
            raise PermissionDenied("Only administrators can delete quizzes.")
        instance.delete()


class QuizPublishToggleView(SuccessResponseMixin, APIView):
    """POST /lms/quizzes/<id>/publish/ — Toggle published state of a quiz."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("Only administrators can publish quizzes.")
        try:
            quiz = Quiz.objects.get(pk=pk)
        except Quiz.DoesNotExist:
            raise NotFound("Quiz not found.")
        quiz.is_published = not quiz.is_published
        quiz.save(update_fields=["is_published", "updated_at"])
        msg = "Quiz published successfully." if quiz.is_published else "Quiz unpublished."
        return self.success_response(data=QuizDetailSerializer(quiz).data, message=msg)


class QuizPublishGradesView(SuccessResponseMixin, APIView):
    """
    POST /lms/quizzes/<id>/publish-grades/
    Tutor or admin manually publishes grades for this quiz so students can view results.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can publish quiz grades.")
        try:
            quiz = Quiz.objects.get(id=pk)
        except Quiz.DoesNotExist:
            raise NotFound("Quiz not found.")

        now = timezone.now()

        def _validate_quiz_dates(target_open, target_deadline, label=None):
            prefix = f"for {label} " if label else ""
            if target_open and target_open > now:
                formatted_open = target_open.strftime("%Y-%m-%d %H:%M")
                raise ValidationError(
                    f"Cannot publish quiz grades {prefix}before the open date ({formatted_open}). "
                    "The quiz has not opened yet."
                )
            if target_deadline and target_deadline > now:
                formatted_deadline = target_deadline.strftime("%Y-%m-%d %H:%M")
                raise ValidationError(
                    f"Cannot publish quiz grades {prefix}before the quiz deadline ({formatted_deadline}). "
                    "Students may still be taking the quiz."
                )

        cohort_id = request.data.get("cohort_id")
        if cohort_id:
            try:
                cohort = Cohort.objects.get(id=cohort_id)
                if request.user.role == UserRole.TUTOR and not _is_admin(request.user):
                    if not cohort.assigned_tutors.filter(id=request.user.id).exists():
                        raise PermissionDenied("You are not assigned to this cohort.")
                sched, _ = CohortQuizSchedule.objects.get_or_create(cohort=cohort, quiz=quiz)
                effective_open = sched.open_date or quiz.open_date
                effective_deadline = sched.extended_deadline or sched.deadline or quiz.deadline
                _validate_quiz_dates(effective_open, effective_deadline, f"cohort '{cohort.name}'")
                sched.grades_published = True
                sched.save(update_fields=["grades_published", "updated_at"])
            except Cohort.DoesNotExist:
                raise NotFound("Cohort not found.")
        else:
            if request.user.role == UserRole.TUTOR:
                tutor_cohorts = request.user.assigned_cohorts.filter(is_active=True)
                for c in tutor_cohorts:
                    sched, _ = CohortQuizSchedule.objects.get_or_create(cohort=c, quiz=quiz)
                    effective_open = sched.open_date or quiz.open_date
                    effective_deadline = sched.extended_deadline or sched.deadline or quiz.deadline
                    _validate_quiz_dates(effective_open, effective_deadline, f"cohort '{c.name}'")
                for c in tutor_cohorts:
                    sched, _ = CohortQuizSchedule.objects.get_or_create(cohort=c, quiz=quiz)
                    sched.grades_published = True
                    sched.save(update_fields=["grades_published", "updated_at"])
            else:
                _validate_quiz_dates(quiz.open_date, quiz.deadline)
                for sched in CohortQuizSchedule.objects.filter(quiz=quiz):
                    effective_open = sched.open_date or quiz.open_date
                    effective_deadline = sched.extended_deadline or sched.deadline or quiz.deadline
                    _validate_quiz_dates(effective_open, effective_deadline, f"cohort '{sched.cohort.name}'")
                CohortQuizSchedule.objects.filter(quiz=quiz).update(grades_published=True)

        return self.success_response(
            message=f"Grades for quiz '{quiz.title}' published successfully to students."
        )


# ===========================================================================
# QUIZ SUBMISSION & PROCTORING VIEWS
# ===========================================================================

class QuizSubmitView(SuccessResponseMixin, APIView):
    """
    POST /lms/quizzes/<id>/submit/
    Submits a quiz attempt (LIVE_TIMED or WORK_SUBMISSION).
    Enforces time limits, maximum attempts, and tab-switching proctoring violation logs.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, *args, **kwargs):
        try:
            quiz = Quiz.objects.prefetch_related("items").get(pk=pk)
        except Quiz.DoesNotExist:
            raise NotFound("Quiz not found.")

        user = request.user
        if not _is_admin(user):
            if user.role != UserRole.STUDENT:
                raise PermissionDenied("Only enrolled students can submit course quizzes.")
            if not quiz.is_published:
                raise PermissionDenied("This quiz is not published.")
            from django.db.models import Q
            from django.utils import timezone
            now = timezone.now()
            today = now.date()
            effective_open = quiz.open_date
            effective_close = quiz.closing_date

            from apps.payments.services.payment_service import PaymentService
            if not PaymentService.has_active_tuition(user):
                raise PermissionDenied("Please complete tuition payment before submitting quizzes.")
            started_cohorts = user.enrolled_cohorts.filter(is_active=True).filter(
                Q(start_date__isnull=True) | Q(start_date__lte=today)
            )
            if not started_cohorts.exists():
                raise PermissionDenied("You must be enrolled in a started cohort to submit quizzes.")

            active_cohorts = started_cohorts.filter(
                Q(end_date__isnull=True) | Q(end_date__gte=today)
            )
            if not active_cohorts.exists():
                raise PermissionDenied("Cannot submit: your cohort has ended.")

            enrolled_cohort_ids = list(active_cohorts.values_list("id", flat=True))
            schedules = CohortQuizSchedule.objects.filter(
                cohort_id__in=enrolled_cohort_ids,
                quiz=quiz,
            )
            sch = schedules.filter(is_published=True, is_locked=False).first()
            if not sch and quiz.allow_tutor_scheduling:
                raise PermissionDenied("Cannot submit: This quiz is currently locked by your instructor.")
            if sch:
                effective_open = sch.open_date
                effective_close = sch.extended_deadline or sch.closing_date or (
                    None if sch.allow_late_submission else sch.deadline
                )

            if effective_open and effective_open > now:
                formatted_date = effective_open.strftime("%Y-%m-%d %H:%M")
                raise PermissionDenied(
                    f"This quiz is scheduled to open on {formatted_date}. You cannot take or submit this quiz before its open date."
                )

            if effective_close and effective_close < now:
                raise PermissionDenied(
                    "This quiz is closed and no longer accepts submissions."
                )

        # Extract submitted payload
        student_answers = request.data.get("student_answers", {})
        if isinstance(student_answers, str):
            import json
            try:
                student_answers = json.loads(student_answers)
            except Exception:
                student_answers = {}

        work_submission_text = request.data.get("work_submission_text", "")
        work_submission_file = request.FILES.get("work_submission_file")
        if work_submission_file is not None:
            from apps.core.validators import validate_document_or_image_upload
            work_submission_file = validate_document_or_image_upload(work_submission_file, max_size_mb=15)

        time_spent_seconds = max(0, int(request.data.get("time_spent_seconds", 0) or 0))
        tab_switch_count = max(0, int(request.data.get("tab_switch_count", 0) or 0))
        proctoring_violations = request.data.get("proctoring_violations", [])
        if isinstance(proctoring_violations, str):
            import json
            try:
                proctoring_violations = json.loads(proctoring_violations)
            except Exception:
                proctoring_violations = []

        flagged_questions = request.data.get("flagged_questions") or request.data.get("flagged_for_review_questions", [])
        if isinstance(flagged_questions, str):
            import json
            try:
                flagged_questions = json.loads(flagged_questions)
            except Exception:
                flagged_questions = []

        is_flagged = False
        if quiz.quiz_type == QuizType.LIVE_TIMED and quiz.enable_proctoring:
            if tab_switch_count > quiz.max_tab_switches_allowed:
                is_flagged = True
        if quiz.time_limit_minutes and quiz.time_limit_minutes > 0:
            if time_spent_seconds > (quiz.time_limit_minutes * 60 + 60):
                is_flagged = True

        # Calculate scores if quiz has items
        items = list(quiz.items.all())
        earned_points = 0
        total_possible = quiz.calculated_total_points or quiz.total_score or 100

        if items:
            for item in items:
                student_choice = (
                    student_answers.get(str(item.id))
                    or student_answers.get(item.id)
                    or student_answers.get(str(item.sort_order))
                )
                if student_choice and str(student_choice).upper() == item.correct_option.upper():
                    earned_points += item.points

        percentage = round((earned_points / total_possible * 100), 1) if total_possible > 0 else 0.0
        is_passed = percentage >= quiz.passing_score

        # Cohort linkage — enforce enrollment for students; never allow attaching an arbitrary unenrolled cohort
        cohort = None
        cohort_id = request.data.get("cohort_id") or request.data.get("cohort")
        if user.role == UserRole.STUDENT:
            if cohort_id and str(cohort_id) not in ("undefined", "null", ""):
                cohort = user.enrolled_cohorts.filter(id=cohort_id).first()
            if not cohort:
                matched_sch = CohortQuizSchedule.objects.filter(
                    cohort__in=user.enrolled_cohorts.filter(is_active=True),
                    quiz=quiz,
                    is_published=True,
                    is_locked=False,
                ).select_related("cohort").first()
                if matched_sch:
                    cohort = matched_sch.cohort
            if not cohort:
                cohort = user.enrolled_cohorts.filter(is_active=True).first() or user.enrolled_cohorts.first()
        elif cohort_id and str(cohort_id) not in ("undefined", "null", ""):
            cohort = Cohort.objects.filter(id=cohort_id, is_active=True).first() or Cohort.objects.filter(id=cohort_id).first()

        is_auto_graded = bool(items or quiz.quiz_type == QuizType.LIVE_TIMED)
        auto_score = earned_points if is_auto_graded else None

        # Atomic lock on User row to prevent concurrent submissions bypassing max_attempts
        from django.db import transaction as db_tx
        from django.contrib.auth import get_user_model
        with db_tx.atomic():
            get_user_model().objects.select_for_update().filter(pk=user.pk).first()
            prior_attempts = QuizSubmission.objects.filter(quiz=quiz, student=user).count()
            if quiz.max_attempts > 0 and prior_attempts >= quiz.max_attempts:
                raise PermissionDenied(
                    f"You have already reached the maximum attempts ({quiz.max_attempts}) for this quiz."
                )
            attempt_number = prior_attempts + 1

            submission = QuizSubmission.objects.create(
                quiz=quiz,
                student=user,
                cohort=cohort,
                attempt_number=attempt_number,
                quiz_type=quiz.quiz_type,
                score=earned_points,
                total_score=total_possible,
                percentage=percentage,
                is_passed=is_passed,
                is_auto_graded=is_auto_graded,
                auto_score=auto_score,
                student_answers=student_answers,
                work_submission_text=work_submission_text,
                work_submission_file=work_submission_file,
                time_spent_seconds=time_spent_seconds,
                tab_switch_count=tab_switch_count,
                proctoring_violations=proctoring_violations,
                is_flagged=is_flagged,
                flagged_questions=flagged_questions,
            )

        return self.created_response(
            data=QuizSubmissionSerializer(submission, context={"request": request}).data,
            message="Quiz submitted successfully.",
        )


class QuizSubmissionListView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /lms/quizzes/<id>/submissions/
    Lists submissions for a quiz.
    - Staff (Tutors/Admins): see student submissions, filtered by cohort or assigned cohorts.
    - Students: see their own past attempts.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = QuizSubmissionSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        quiz_id = self.kwargs["pk"]
        ctx["quiz_items_cache"] = list(QuizQuestionItem.objects.filter(quiz_id=quiz_id).order_by("sort_order"))
        ctx["quiz_schedules_by_cohort"] = {
            s.cohort_id: s for s in CohortQuizSchedule.objects.filter(quiz_id=quiz_id)
        }
        return ctx

    def get_queryset(self):
        quiz_id = self.kwargs["pk"]
        user = self.request.user
        qs = QuizSubmission.objects.filter(quiz_id=quiz_id).select_related(
            "student", "quiz", "cohort", "graded_by", "grade_overridden_by"
        )

        if user.role in (UserRole.STUDENT, UserRole.GUEST):
            qs = qs.filter(student=user)
        elif _is_admin(user):
            cohort_id = self.request.query_params.get("cohort_id")
            if cohort_id and str(cohort_id) not in ("undefined", "null", "all", ""):
                try:
                    import uuid
                    uuid.UUID(str(cohort_id))
                    qs = qs.filter(
                        models.Q(cohort_id=cohort_id) | models.Q(student__enrolled_cohorts__id=cohort_id)
                    ).distinct()
                except ValueError:
                    pass
        elif user.role == UserRole.TUTOR:
            assigned_cohorts = user.assigned_cohorts.all()
            if not assigned_cohorts.exists():
                qs = qs.filter(models.Q(student__assigned_tutor=user) | models.Q(quiz__created_by=user)).distinct()
            else:
                cohort_id = self.request.query_params.get("cohort_id")
                if cohort_id and str(cohort_id) not in ("undefined", "null", "all", ""):
                    try:
                        import uuid
                        uuid.UUID(str(cohort_id))
                    except ValueError:
                        return qs.none()
                    if not assigned_cohorts.filter(id=cohort_id).exists():
                        return qs.none()
                    qs = qs.filter(
                        models.Q(cohort_id=cohort_id) | models.Q(student__enrolled_cohorts__id=cohort_id)
                    ).distinct()
                else:
                    qs = qs.filter(
                        models.Q(cohort__in=assigned_cohorts)
                        | models.Q(student__enrolled_cohorts__in=assigned_cohorts)
                        | models.Q(student__assigned_tutor=user)
                        | models.Q(quiz__created_by=user)
                    ).distinct()
        else:
            return qs.none()

        if user.role not in (UserRole.STUDENT, UserRole.GUEST):
            flagged = self.request.query_params.get("is_flagged")
            if flagged is not None:
                qs = qs.filter(is_flagged=(flagged.lower() in ("true", "1")))

        return qs.order_by("-created_at")


class QuizSubmissionGradeView(SuccessResponseMixin, APIView):
    """
    POST /lms/quizzes/<id>/submissions/<submission_id>/grade/
    Tutor or Admin manually grades a QuizSubmission and records updated score and feedback.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, submission_id):
        user = request.user
        if not _is_content_staff(user):
            raise PermissionDenied("Only tutors and administrators can grade quiz submissions.")

        try:
            submission = QuizSubmission.objects.select_related("quiz", "student", "cohort").get(id=submission_id, quiz_id=pk)
        except QuizSubmission.DoesNotExist:
            raise NotFound("Quiz submission not found.")

        # Ensure tutor is in charge of this student's cohort
        if user.role == UserRole.TUTOR and not (user.is_superuser or user.role in (UserRole.SYSTEM_ADMIN, UserRole.TRAINING_ADMIN)):
            assigned_cohort_ids = set(user.assigned_cohorts.values_list("id", flat=True))
            student_cohort_ids = set(submission.student.enrolled_cohorts.values_list("id", flat=True))
            is_in_charge = bool(
                (submission.cohort_id and submission.cohort_id in assigned_cohort_ids)
                or (assigned_cohort_ids & student_cohort_ids)
                or (submission.student.assigned_tutor_id == user.id)
                or (submission.quiz.created_by_id == user.id)
            )
            if not is_in_charge:
                raise PermissionDenied("You can only grade submissions for students in your assigned cohorts.")

        score = request.data.get("score")
        feedback = request.data.get("feedback", "")
        reason = request.data.get("reason", "")

        old_score = submission.score
        was_auto_graded = bool(submission.is_auto_graded or submission.quiz.quiz_type == QuizType.LIVE_TIMED)

        if score is not None:
            try:
                new_score = int(round(float(score)))
            except (TypeError, ValueError):
                raise ValidationError("Score must be a valid number.")
            effective_total = submission.total_score or submission.quiz.calculated_total_points or submission.quiz.total_score or 100
            if submission.total_score <= 0:
                submission.total_score = effective_total
            if new_score < 0 or new_score > effective_total:
                raise ValidationError(
                    f"Score must be between 0 and {effective_total}."
                )
            if was_auto_graded or submission.auto_score is not None or old_score != new_score:
                submission.is_grade_overridden = True
                submission.grade_overridden_by = user
                submission.grade_overridden_at = timezone.now()
                if reason:
                    submission.grade_override_reason = reason
                if submission.auto_score is None:
                    submission.auto_score = old_score

            submission.score = new_score
            if submission.total_score > 0:
                submission.percentage = round((submission.score / submission.total_score) * 100, 1)
                submission.is_passed = submission.percentage >= submission.quiz.passing_score

        submission.feedback = feedback
        submission.graded_by = user
        submission.graded_at = timezone.now()
        submission.save()

        # Audit logging for manual grade changes
        if was_auto_graded or submission.is_grade_overridden:
            try:
                from apps.audit.services.audit_service import AuditService
                AuditService.log_quiz_grade_overridden(
                    tutor=user,
                    student=submission.student,
                    submission=submission,
                    old_score=old_score,
                    new_score=submission.score,
                    request=request,
                )
            except Exception as audit_err:
                logger.warning("Failed to record audit log for quiz grade override: %s", audit_err)

        return self.success_response(
            data=QuizSubmissionSerializer(submission, context={"request": request}).data,
            message="Quiz submission graded successfully.",
        )

