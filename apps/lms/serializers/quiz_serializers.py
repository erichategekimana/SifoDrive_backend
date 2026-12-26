"""
apps/lms/serializers/quiz_serializers.py
=========================================
Serializers for quiz questions, quiz question items, and quizzes.
"""

from django.db import models, transaction
from rest_framework import serializers

from apps.accounts.constants import UserRole
from apps.lms.models.quiz import Quiz, QuizQuestion, QuizQuestionItem, QuizSubmission
from .road_sign_serializers import RoadSignSerializer


# ===========================================================================
# Quiz Question
# ===========================================================================

class QuizQuestionListSerializer(serializers.ModelSerializer):
    """Question bank list serializer with localized aliases and staff-aware answer exposure."""

    question_text_rw = serializers.CharField(source="question_text_kinyarwanda", read_only=True)
    option_a_rw = serializers.CharField(source="option_a_kinyarwanda", read_only=True)
    option_b_rw = serializers.CharField(source="option_b_kinyarwanda", read_only=True)
    option_c_rw = serializers.CharField(source="option_c_kinyarwanda", read_only=True)
    option_d_rw = serializers.CharField(source="option_d_kinyarwanda", read_only=True)
    explanation_rw = serializers.CharField(source="explanation_kinyarwanda", read_only=True)

    question_text_fr = serializers.CharField(source="question_text_french", read_only=True)
    option_a_fr = serializers.CharField(source="option_a_french", read_only=True)
    option_b_fr = serializers.CharField(source="option_b_french", read_only=True)
    option_c_fr = serializers.CharField(source="option_c_french", read_only=True)
    option_d_fr = serializers.CharField(source="option_d_french", read_only=True)
    explanation_fr = serializers.CharField(source="explanation_french", read_only=True)

    class Meta:
        model = QuizQuestion
        fields = [
            "id", "question_number", "domain",
            "question_text", "question_text_kinyarwanda", "question_text_rw", "question_text_french", "question_text_fr",
            "option_a", "option_b", "option_c", "option_d",
            "option_a_kinyarwanda", "option_b_kinyarwanda", "option_c_kinyarwanda", "option_d_kinyarwanda",
            "option_a_rw", "option_b_rw", "option_c_rw", "option_d_rw",
            "option_a_french", "option_b_french", "option_c_french", "option_d_french",
            "option_a_fr", "option_b_fr", "option_c_fr", "option_d_fr",
            "correct_option", "explanation", "explanation_kinyarwanda", "explanation_rw", "explanation_french", "explanation_fr",
            "image",
            "option_a_image", "option_b_image", "option_c_image", "option_d_image",
            "road_sign",
        ]
        read_only_fields = ["id"]

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        # Protect answer keys if accessed by regular students
        if user and getattr(user, "role", None) == UserRole.STUDENT:
            ret.pop("correct_option", None)
            ret.pop("explanation", None)
            ret.pop("explanation_kinyarwanda", None)
            ret.pop("explanation_rw", None)
            ret.pop("explanation_french", None)
            ret.pop("explanation_fr", None)
        return ret


class QuizQuestionDetailSerializer(serializers.ModelSerializer):
    """Full serializer including correct answer — for tutors, admins, and post-quiz reveal."""

    correct_text = serializers.CharField(read_only=True)
    road_sign_detail = RoadSignSerializer(source="road_sign", read_only=True)

    class Meta:
        model = QuizQuestion
        fields = [
            "id", "question_number", "domain",
            "question_text", "question_text_kinyarwanda", "question_text_french",
            "option_a", "option_b", "option_c", "option_d",
            "option_a_kinyarwanda", "option_b_kinyarwanda", "option_c_kinyarwanda", "option_d_kinyarwanda",
            "option_a_french", "option_b_french", "option_c_french", "option_d_french",
            "correct_option", "correct_text",
            "explanation", "explanation_kinyarwanda", "explanation_french",
            "image",
            "option_a_image", "option_b_image", "option_c_image", "option_d_image",
            "road_sign", "road_sign_detail",
            "is_active", "created_by",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at", "correct_text"]


class QuizQuestionWriteSerializer(serializers.ModelSerializer):
    """Write serializer — used by tutors and admins to create/update questions."""

    class Meta:
        model = QuizQuestion
        fields = [
            "question_number", "domain",
            "question_text", "question_text_kinyarwanda", "question_text_french",
            "option_a", "option_b", "option_c", "option_d",
            "option_a_kinyarwanda", "option_b_kinyarwanda", "option_c_kinyarwanda", "option_d_kinyarwanda",
            "option_a_french", "option_b_french", "option_c_french", "option_d_french",
            "correct_option", "explanation", "explanation_kinyarwanda", "explanation_french",
            "image",
            "option_a_image", "option_b_image", "option_c_image", "option_d_image",
            "road_sign", "is_active",
        ]

    def validate_correct_option(self, value):
        if value.upper() not in ("A", "B", "C", "D"):
            raise serializers.ValidationError("Correct option must be A, B, C, or D.")
        return value.upper()


# ===========================================================================
# Quiz & QuizQuestionItem (Quiz Bank / Course Assessment Engine)
# ===========================================================================

class QuizQuestionItemSerializer(serializers.ModelSerializer):
    original_question = serializers.PrimaryKeyRelatedField(
        queryset=QuizQuestion.objects.all(),
        required=False,
        allow_null=True,
    )

    class Meta:
        model = QuizQuestionItem
        fields = [
            "id", "sort_order", "original_question",
            "points", "question_text", "question_text_kinyarwanda", "question_text_french",
            "option_a", "option_b", "option_c", "option_d",
            "option_a_kinyarwanda", "option_b_kinyarwanda", "option_c_kinyarwanda", "option_d_kinyarwanda",
            "option_a_french", "option_b_french", "option_c_french", "option_d_french",
            "correct_option", "explanation", "explanation_kinyarwanda", "explanation_french",
            "domain",
        ]
        read_only_fields = ["id"]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        is_content_staff = bool(
            user
            and user.is_authenticated
            and (
                user.is_superuser
                or user.role in (UserRole.TUTOR, UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN)
            )
        )
        if not is_content_staff:
            data.pop("correct_option", None)
            data.pop("explanation", None)
            data.pop("explanation_kinyarwanda", None)
            data.pop("explanation_french", None)
        return data


class QuizCreatorSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    phone_number = serializers.CharField(read_only=True)
    first_name = serializers.CharField(read_only=True)
    last_name = serializers.CharField(read_only=True)
    full_name = serializers.SerializerMethodField()
    username = serializers.SerializerMethodField()
    role = serializers.CharField(read_only=True)

    def get_full_name(self, obj):
        name = f"{getattr(obj, 'first_name', '')} {getattr(obj, 'last_name', '')}".strip()
        return name or getattr(obj, "phone_number", "") or "Admin"

    def get_username(self, obj):
        name = f"{getattr(obj, 'first_name', '')} {getattr(obj, 'last_name', '')}".strip()
        return name or getattr(obj, "phone_number", "") or "admin"


class QuizListSerializer(serializers.ModelSerializer):
    course_title = serializers.CharField(source="course.title", read_only=True)
    module_title = serializers.CharField(source="module.title", read_only=True, default=None)
    created_by_detail = QuizCreatorSerializer(source="created_by", read_only=True)
    created_by_name = serializers.SerializerMethodField()
    question_count = serializers.IntegerField(read_only=True)
    status = serializers.CharField(read_only=True)
    calculated_total_points = serializers.IntegerField(read_only=True)

    is_locked = serializers.SerializerMethodField()
    grades_published = serializers.SerializerMethodField()
    my_submission = serializers.SerializerMethodField()
    my_score = serializers.SerializerMethodField()

    def _is_submission_disclosed(self, sub) -> bool:
        if hasattr(sub, "_cached_disclosed"):
            return sub._cached_disclosed
        from django.utils import timezone
        quiz = sub.quiz
        cohort = sub.cohort
        sched = None
        if quiz and cohort:
            by_pair = self.context.get("cohort_schedules_by_pair")
            if by_pair is not None:
                sched = by_pair.get((quiz.id, cohort.id))
            else:
                from apps.lms.models import CohortQuizSchedule
                sched = CohortQuizSchedule.objects.filter(cohort=cohort, quiz=quiz).first()
        if (quiz and getattr(quiz, "release_grades_immediately", False)) or (
            sched and getattr(sched, "release_grades_immediately", False)
        ):
            sub._cached_disclosed = True
            return True
        now = timezone.now()
        effective_open = (sched and sched.open_date) or (quiz and quiz.open_date)
        effective_deadline = (sched and (sched.extended_deadline or sched.deadline)) or (quiz and quiz.deadline)
        if effective_open and effective_open > now:
            sub._cached_disclosed = False
            return False
        if effective_deadline and effective_deadline > now:
            sub._cached_disclosed = False
            return False
        res = bool(getattr(sched, "grades_published", False)) if sched else False
        sub._cached_disclosed = res
        return res

    def get_grades_published(self, obj):
        if getattr(obj, "release_grades_immediately", False):
            return True
        request = self.context.get("request")
        user = getattr(request, "user", None)
        cohort_param = request.query_params.get("cohort") or request.query_params.get("cohort_id") if request else None
        by_quiz = self.context.get("cohort_schedules_by_quiz")
        user_cohort_ids = self.context.get("user_cohort_ids")

        if by_quiz is not None:
            scheds = by_quiz.get(obj.id, [])
            if cohort_param and str(cohort_param) not in ("undefined", "null", "all", ""):
                sched = next((s for s in scheds if str(s.cohort_id) == str(cohort_param)), None)
                return bool(sched and (sched.grades_published or getattr(sched, "release_grades_immediately", False)))
            if user and user.is_authenticated and user.role in (UserRole.STUDENT, UserRole.TUTOR):
                return any(s.cohort_id in user_cohort_ids and s.grades_published for s in scheds)
            return any(s.grades_published for s in scheds)

        if cohort_param and str(cohort_param) not in ("undefined", "null", "all", ""):
            sched = obj.cohort_schedules.filter(cohort_id=cohort_param).first()
            return bool(sched and (sched.grades_published or getattr(sched, "release_grades_immediately", False)))
        if user and user.is_authenticated:
            if user.role == UserRole.STUDENT:
                enrolled = user.enrolled_cohorts.all()
                return obj.cohort_schedules.filter(cohort__in=enrolled, grades_published=True).exists()
            if user.role == UserRole.TUTOR:
                assigned = user.assigned_cohorts.filter(is_active=True)
                return obj.cohort_schedules.filter(cohort__in=assigned, grades_published=True).exists()
        return obj.cohort_schedules.filter(grades_published=True).exists()

    def get_my_submission(self, obj):
        submissions_map = self.context.get("my_submissions_by_quiz")
        if submissions_map is None:
            return None
        sub = submissions_map.get(obj.id)
        if not sub:
            return None
        disclosed = self._is_submission_disclosed(sub)
        sub_status = "GRADED" if (sub.graded_at or sub.is_auto_graded) else "SUBMITTED"
        return {
            "id": str(sub.id),
            "score": sub.score if disclosed else None,
            "feedback": sub.feedback if disclosed else "",
            "status": sub_status if disclosed else "SUBMITTED",
            "submitted_at": sub.created_at.isoformat() if sub.created_at else None,
            "is_passed": sub.is_passed if disclosed else None,
            "is_grades_published": disclosed,
        }

    def get_my_score(self, obj):
        submissions_map = self.context.get("my_submissions_by_quiz")
        if submissions_map is None:
            return None
        sub = submissions_map.get(obj.id)
        if not sub or not self._is_submission_disclosed(sub):
            return None
        return sub.score

    def get_is_locked(self, obj):
        unlocked_quiz_ids = self.context.get("unlocked_quiz_ids")
        if unlocked_quiz_ids is not None:
            return obj.id not in unlocked_quiz_ids
        request = self.context.get("request")
        user = getattr(request, "user", None)
        by_quiz = self.context.get("cohort_schedules_by_quiz")
        user_cohort_ids = self.context.get("user_cohort_ids")

        if user and user.is_authenticated:
            if by_quiz is not None and user_cohort_ids is not None:
                if user.role == UserRole.TUTOR:
                    target_ids = user_cohort_ids
                    cohort_param = request.query_params.get("cohort") if request else None
                    if cohort_param:
                        target_ids = {cid for cid in target_ids if str(cid) == str(cohort_param)}
                    if not target_ids:
                        return True
                    sch = next((s for s in by_quiz.get(obj.id, []) if s.cohort_id in target_ids), None)
                    return (sch.is_locked or (not sch.is_published)) if sch else True
                elif user.role in (UserRole.STUDENT, UserRole.GUEST):
                    if not user_cohort_ids:
                        return True
                    sch = next((s for s in by_quiz.get(obj.id, []) if s.cohort_id in user_cohort_ids), None)
                    return (sch.is_locked or (not sch.is_published)) if sch else True
                return False

            if user.role == UserRole.TUTOR:
                tutor_cohorts = user.assigned_cohorts.filter(is_active=True)
                cohort_param = request.query_params.get("cohort") if request else None
                if cohort_param:
                    tutor_cohorts = tutor_cohorts.filter(id=cohort_param)
                if tutor_cohorts.exists():
                    sch = obj.cohort_schedules.filter(cohort__in=tutor_cohorts).first()
                    if sch:
                        return sch.is_locked or (not sch.is_published)
                    # By default, quiz is locked for tutor's cohort until tutor unlocks/publishes it
                    return True
                return True
            elif user.role in (UserRole.STUDENT, UserRole.GUEST):
                enrolled_cohorts = user.enrolled_cohorts.all()
                if not enrolled_cohorts.exists():
                    return True
                sch = obj.cohort_schedules.filter(cohort__in=enrolled_cohorts).first()
                if sch:
                    return sch.is_locked or (not sch.is_published)
                return True
        return False

    def get_created_by_name(self, obj):
        if obj.created_by:
            name = f"{obj.created_by.first_name} {obj.created_by.last_name}".strip()
            return name or obj.created_by.phone_number or "Admin"
        return "Training Admin"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not data.get("created_by_detail"):
            creator = instance.created_by
            if creator:
                full_name = f"{creator.first_name} {creator.last_name}".strip() or creator.phone_number or "Admin"
                data["created_by_detail"] = {
                    "id": str(creator.id),
                    "phone_number": creator.phone_number,
                    "first_name": creator.first_name,
                    "last_name": creator.last_name,
                    "full_name": full_name,
                    "username": full_name,
                    "role": creator.role,
                }
            else:
                data["created_by_detail"] = None
        return data

    class Meta:
        model = Quiz
        fields = [
            "id", "course", "course_title", "module", "module_title",
            "quiz_type", "enable_proctoring", "max_tab_switches_allowed",
            "title", "title_kinyarwanda", "title_french", "description", "description_kinyarwanda", "description_french",
            "open_date", "deadline", "closing_date", "allow_late_submission", "is_final_exam",
            "time_limit_minutes", "total_score",
            "calculated_total_points", "passing_score", "max_attempts",
            "shuffle_questions", "is_published", "release_grades_immediately", "grades_published", "is_locked", "status", "question_count",
            "rubric", "rubric_kinyarwanda", "rubric_french",
            "allow_tutor_scheduling", "allow_tutor_edit_instructions",
            "allow_tutor_edit_duration", "allow_tutor_edit_attempts",
            "created_by", "created_by_name", "created_by_detail", "created_at", "updated_at",
            "my_submission", "my_score",
        ]
        read_only_fields = ["id", "status", "question_count", "calculated_total_points", "grades_published", "is_locked", "my_submission", "my_score", "created_at", "updated_at"]


class QuizDetailSerializer(QuizListSerializer):
    items = QuizQuestionItemSerializer(many=True, read_only=True)

    class Meta(QuizListSerializer.Meta):
        fields = QuizListSerializer.Meta.fields + [
            "items",
        ]


class QuizWriteSerializer(serializers.ModelSerializer):
    items = QuizQuestionItemSerializer(many=True, required=False)

    class Meta:
        model = Quiz
        fields = [
            "id", "course", "module", "quiz_type", "enable_proctoring", "max_tab_switches_allowed",
            "title", "title_kinyarwanda", "title_french",
            "description", "description_kinyarwanda", "description_french",
            "open_date", "deadline", "closing_date", "allow_late_submission", "is_final_exam",
            "time_limit_minutes", "total_score", "passing_score",
            "rubric", "rubric_kinyarwanda", "rubric_french",
            "max_attempts", "shuffle_questions", "is_published", "release_grades_immediately",
            "allow_tutor_scheduling", "allow_tutor_edit_instructions",
            "allow_tutor_edit_duration", "allow_tutor_edit_attempts",
            "items",
        ]
        read_only_fields = ["id"]

    def validate(self, attrs):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        items = attrs.get("items", [])

        is_final = attrs.get("is_final_exam", getattr(self.instance, "is_final_exam", False))
        allow_late = attrs.get("allow_late_submission", getattr(self.instance, "allow_late_submission", False))

        # Final exam rule: late submission is strictly disallowed
        if is_final and allow_late:
            raise serializers.ValidationError({
                "allow_late_submission": "Final exams enforce strict deadline cutoff. Late submissions are not permitted."
            })

        # Closing date validation: cannot be before deadline
        deadline = attrs.get("deadline", getattr(self.instance, "deadline", None))
        closing_date = attrs.get("closing_date", getattr(self.instance, "closing_date", None))
        if deadline and closing_date and closing_date < deadline:
            raise serializers.ValidationError({
                "closing_date": "Closing date cannot be earlier than the standard deadline."
            })

        # System Admin restriction: cannot author from scratch
        if user and getattr(user, "role", None) == UserRole.SYSTEM_ADMIN:
            for idx, item in enumerate(items):
                if not item.get("original_question"):
                    raise serializers.ValidationError({
                        "items": (
                            f"System Admin may only build quizzes using items pulled from the Question Bank. "
                            f"Question #{idx + 1} ('{item.get('question_text', '')[:30]}...') is authored from scratch. "
                            f"Scratch authoring is reserved for Training Admin."
                        )
                    })

        # Calculate total_score from sum of question item points
        if items:
            attrs["total_score"] = sum(max(1, int(item.get("points", 1))) for item in items)
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        if items_data:
            validated_data["total_score"] = sum(max(1, int(item.get("points", 1))) for item in items_data)
        request = self.context.get("request")
        if "created_by" not in validated_data and request and request.user and request.user.is_authenticated:
            validated_data["created_by"] = request.user
        quiz = Quiz.objects.create(**validated_data)
        for idx, item_data in enumerate(items_data):
            sort_order = item_data.pop("sort_order", idx + 1)
            QuizQuestionItem.objects.create(quiz=quiz, sort_order=sort_order, **item_data)
        if items_data:
            total = quiz.items.aggregate(total=models.Sum("points"))["total"]
            if total is not None and total > 0:
                quiz.total_score = total
                quiz.save(update_fields=["total_score"])
        return quiz

    @transaction.atomic
    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        if items_data is not None and len(items_data) > 0:
            validated_data["total_score"] = sum(max(1, int(item.get("points", 1))) for item in items_data)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()

        if items_data is not None:
            instance.items.all().delete()
            for idx, item_data in enumerate(items_data):
                sort_order = item_data.pop("sort_order", idx + 1)
                QuizQuestionItem.objects.create(quiz=instance, sort_order=sort_order, **item_data)
            total = instance.items.aggregate(total=models.Sum("points"))["total"]
            if total is not None and total > 0:
                instance.total_score = total
                instance.save(update_fields=["total_score"])
        return instance


# ===========================================================================
# QuizSubmission (Student Live Attempt & Work Submission Lifecycle)
# ===========================================================================

class QuizSubmissionSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    student_phone = serializers.CharField(source="student.phone_number", read_only=True)
    cohort_name = serializers.CharField(source="cohort.name", read_only=True, default=None)
    quiz_title = serializers.CharField(source="quiz.title", read_only=True)
    work_submission_file_url = serializers.SerializerMethodField()
    question_breakdown = serializers.SerializerMethodField()
    graded_by_name = serializers.SerializerMethodField()
    grade_overridden_by_name = serializers.SerializerMethodField()
    is_grades_published = serializers.SerializerMethodField()

    def get_is_grades_published(self, obj):
        from django.utils import timezone
        now = timezone.now()
        quiz = getattr(obj, "quiz", None)
        cohort = getattr(obj, "cohort", None)
        sched = None
        if quiz and cohort:
            schedules_by_cohort = self.context.get("quiz_schedules_by_cohort")
            if schedules_by_cohort is not None:
                sched = schedules_by_cohort.get(cohort.id)
            else:
                from apps.lms.models import CohortQuizSchedule
                sched = CohortQuizSchedule.objects.filter(cohort=cohort, quiz=quiz).first()

        # Immediate release takes precedence when explicitly configured
        if (quiz and getattr(quiz, "release_grades_immediately", False)) or (
            sched and getattr(sched, "release_grades_immediately", False)
        ):
            return True

        effective_open = (sched and sched.open_date) or (quiz and quiz.open_date)
        effective_deadline = (sched and (sched.extended_deadline or sched.deadline)) or (quiz and quiz.deadline)

        # Cannot disclose manual-release grades before open date or effective deadline (including extensions)
        if effective_open and effective_open > now:
            return False
        if effective_deadline and effective_deadline > now:
            return False

        # Strictly scoped to this submission's cohort — never leak across cohorts
        if sched:
            return bool(getattr(sched, "grades_published", False))
        return False

    def get_graded_by_name(self, obj):
        if not obj.graded_by:
            return None
        name = obj.graded_by.get_full_name() if hasattr(obj.graded_by, "get_full_name") else ""
        return name or getattr(obj.graded_by, "phone_number", "") or "Staff"

    def get_grade_overridden_by_name(self, obj):
        user = obj.grade_overridden_by or (obj.graded_by if obj.is_grade_overridden else None)
        if not user:
            return None
        name = user.get_full_name() if hasattr(user, "get_full_name") else ""
        return name or getattr(user, "phone_number", "") or "Staff"

    def get_student_name(self, obj):
        name = f"{getattr(obj.student, 'first_name', '')} {getattr(obj.student, 'last_name', '')}".strip()
        return name or getattr(obj.student, "phone_number", "") or "Student"

    def get_work_submission_file_url(self, obj):
        if not obj.work_submission_file:
            return None
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(obj.work_submission_file.url)
        return getattr(obj.work_submission_file, "url", None)

    def get_question_breakdown(self, obj):
        """
        Provides detailed breakdown of questions, options, student's selected answer,
        and correctness for staff/tutors to review submitted contents.
        """
        student_answers = obj.student_answers or {}
        items = self.context.get("quiz_items_cache")
        if items is None:
            items = obj.quiz.items.all().order_by("sort_order")
        flagged_list = [str(x) for x in (getattr(obj, "flagged_questions", None) or [])]
        breakdown = []
        for it in items:
            it_key = str(it.id)
            selected = student_answers.get(it_key)
            if selected is None:
                selected = student_answers.get(str(it.sort_order))
            is_correct = False
            if selected is not None and it.correct_option:
                is_correct = str(selected).strip().upper() == str(it.correct_option).strip().upper()

            is_flagged_for_review = it_key in flagged_list or str(it.sort_order) in flagged_list

            options_dict = {}
            if it.option_a:
                options_dict["A"] = it.option_a
            if it.option_b:
                options_dict["B"] = it.option_b
            if it.option_c:
                options_dict["C"] = it.option_c
            if it.option_d:
                options_dict["D"] = it.option_d

            options_kinyarwanda_dict = {}
            if it.option_a_kinyarwanda:
                options_kinyarwanda_dict["A"] = it.option_a_kinyarwanda
            if it.option_b_kinyarwanda:
                options_kinyarwanda_dict["B"] = it.option_b_kinyarwanda
            if it.option_c_kinyarwanda:
                options_kinyarwanda_dict["C"] = it.option_c_kinyarwanda
            if it.option_d_kinyarwanda:
                options_kinyarwanda_dict["D"] = it.option_d_kinyarwanda

            options_french_dict = {}
            if it.option_a_french:
                options_french_dict["A"] = it.option_a_french
            if it.option_b_french:
                options_french_dict["B"] = it.option_b_french
            if it.option_c_french:
                options_french_dict["C"] = it.option_c_french
            if it.option_d_french:
                options_french_dict["D"] = it.option_d_french

            breakdown.append({
                "item_id": it_key,
                "order": it.sort_order,
                "question_text": it.question_text,
                "question_text_kinyarwanda": it.question_text_kinyarwanda,
                "question_text_french": it.question_text_french,
                "points": it.points,
                "options": options_dict,
                "options_kinyarwanda": options_kinyarwanda_dict,
                "options_french": options_french_dict,
                "correct_option": it.correct_option,
                "explanation": it.explanation,
                "explanation_kinyarwanda": it.explanation_kinyarwanda,
                "explanation_french": it.explanation_french,
                "student_answer": selected,
                "is_correct": is_correct,
                "is_flagged_for_review": is_flagged_for_review,
            })
        return breakdown

    class Meta:
        model = QuizSubmission
        fields = [
            "id", "quiz", "quiz_title", "student", "student_name", "student_phone",
            "cohort", "cohort_name", "attempt_number", "quiz_type",
            "score", "total_score", "percentage", "is_passed",
            "is_auto_graded", "auto_score", "is_grade_overridden",
            "grade_overridden_by", "grade_overridden_by_name", "grade_overridden_at", "grade_override_reason",
            "student_answers", "work_submission_text", "work_submission_file", "work_submission_file_url",
            "question_breakdown", "flagged_questions",
            "time_spent_seconds", "tab_switch_count", "proctoring_violations", "is_flagged",
            "is_grades_published",
            "feedback", "graded_by", "graded_by_name", "graded_at", "created_at",
        ]
        read_only_fields = [
            "id", "score", "total_score", "percentage", "is_passed",
            "is_flagged", "is_auto_graded", "auto_score", "is_grade_overridden",
            "grade_overridden_by", "grade_overridden_by_name", "grade_overridden_at",
            "is_grades_published",
            "graded_by", "graded_by_name", "graded_at", "created_at",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        # Redact results for students/guests if grades are not published or set to immediate release
        if user and getattr(user, "role", None) in (UserRole.STUDENT, UserRole.GUEST):
            is_published = data.get("is_grades_published", False)
            if not is_published:
                data["score"] = None
                data["percentage"] = None
                data["is_passed"] = None
                data["auto_score"] = None
                data["is_grade_overridden"] = False
                data["graded_by"] = None
                data["graded_by_name"] = None
                data["graded_at"] = None
                data["question_breakdown"] = []
                data["feedback"] = ""
        return data

