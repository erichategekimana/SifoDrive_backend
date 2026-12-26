"""
apps/lms/serializers/curriculum_serializers.py
===============================================
Serializers for Curricula, Courses, and Modules.
"""

from rest_framework import serializers

from apps.lms.models import Curriculum, Course, Module
from .content_serializers import LessonListSerializer


# ===========================================================================
# Module
# ===========================================================================

def _is_module_locked_for_context(context, obj) -> bool:
    """
    Determine whether a module is locked for the requesting student, caching
    cohort IDs and unlocked module IDs in serializer context (1 query per request
    instead of 2 queries per module).
    """
    request = context.get("request") if context else None
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return False
    from apps.accounts.constants import UserRole
    if user.role != UserRole.STUDENT:
        return False

    unlocked_ids = context.get("_unlocked_module_ids")
    if unlocked_ids is not None:
        return obj.id not in unlocked_ids

    cohort_ids = context.get("_student_cohort_ids")
    if cohort_ids is None:
        cohort_ids = list(user.enrolled_cohorts.filter(is_active=True).values_list("id", flat=True))
        if not cohort_ids:
            cohort_ids = list(user.enrolled_cohorts.all().values_list("id", flat=True))
        context["_student_cohort_ids"] = cohort_ids

    if not cohort_ids:
        return True

    from apps.lms.models import CohortModuleRelease
    unlocked_ids = set(
        CohortModuleRelease.objects.filter(
            cohort_id__in=cohort_ids,
            module__course_id=obj.course_id,
            is_published=True,
            is_locked=False,
        ).values_list("module_id", flat=True)
    )
    context["_unlocked_module_ids"] = unlocked_ids
    return obj.id not in unlocked_ids


class ModuleListSerializer(serializers.ModelSerializer):
    """Compact module info for course detail page."""

    lesson_count = serializers.IntegerField(read_only=True)
    is_locked = serializers.SerializerMethodField()

    class Meta:
        model = Module
        fields = [
            "id", "title", "description", "sort_order",
            "is_foundational", "is_student_only", "is_outside_resource", "is_published", "is_locked",
            "lesson_count",
        ]
        read_only_fields = ["id", "lesson_count", "is_locked"]

    def get_is_locked(self, obj):
        return _is_module_locked_for_context(self.context, obj)


class ModuleDetailSerializer(serializers.ModelSerializer):
    """Module with dynamically filtered lesson list based on requesting user."""

    lessons = serializers.SerializerMethodField()
    lesson_count = serializers.IntegerField(read_only=True)
    is_locked = serializers.SerializerMethodField()

    class Meta:
        model = Module
        fields = [
            "id", "course", "title", "description", "sort_order",
            "is_foundational", "is_student_only", "is_outside_resource", "is_published", "is_locked", "published_at",
            "lesson_count", "lessons",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "published_at", "lesson_count", "is_locked", "created_at", "updated_at"]

    def get_is_locked(self, obj):
        return _is_module_locked_for_context(self.context, obj)

    def get_lessons(self, obj):
        lessons_by_module = self.context.get("_lessons_by_module")
        if lessons_by_module is not None:
            visible_lessons = lessons_by_module.get(obj.id, [])
            return LessonListSerializer(visible_lessons, many=True, context=self.context).data

        from django.db.models import Count, Q
        request = self.context.get("request")
        user = getattr(request, "user", None)
        from apps.lms.services import ContentGateService
        visible_lessons = (
            ContentGateService.get_visible_lessons(obj, user)
            .annotate(
                _question_count=Count("lesson_questions", filter=Q(lesson_questions__question__is_active=True), distinct=True),
                _content_count=Count("contents", distinct=True),
            )
            .prefetch_related("contents")
        )
        return LessonListSerializer(visible_lessons, many=True, context=self.context).data


class ModuleWriteSerializer(serializers.ModelSerializer):
    """Write serializer for tutors/admins to create and update modules."""

    class Meta:
        model = Module
        fields = [
            "course", "title", "description",
            "sort_order", "is_foundational", "is_student_only", "is_outside_resource",
        ]


# ===========================================================================
# Course
# ===========================================================================

class CourseListSerializer(serializers.ModelSerializer):
    """Compact course card serializer for the catalogue listing."""

    module_count = serializers.IntegerField(read_only=True)
    lesson_count = serializers.IntegerField(read_only=True)
    curriculum_title = serializers.CharField(source="curriculum.title", read_only=True, default=None)
    curriculum_code = serializers.CharField(source="curriculum.code", read_only=True, default=None)
    progress_percentage = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = [
            "id", "curriculum", "curriculum_title", "curriculum_code",
            "code", "title", "title_kinyarwanda",
            "description", "description_kinyarwanda", "thumbnail",
            "estimated_hours", "sort_order",
            "is_published", "published_at",
            "module_count", "lesson_count", "progress_percentage",
            "homepage_data",
        ]
        read_only_fields = ["id", "published_at", "module_count", "lesson_count", "progress_percentage"]

    def get_progress_percentage(self, obj):
        return _get_course_progress_pct(self.context, obj)


class CourseDetailSerializer(serializers.ModelSerializer):
    """Full course with dynamically filtered nested modules and lessons."""

    modules = serializers.SerializerMethodField()
    module_count = serializers.IntegerField(read_only=True)
    lesson_count = serializers.IntegerField(read_only=True)
    curriculum_title = serializers.CharField(source="curriculum.title", read_only=True, default=None)
    curriculum_code = serializers.CharField(source="curriculum.code", read_only=True, default=None)
    progress_percentage = serializers.SerializerMethodField()

    class Meta:
        model = Course
        fields = [
            "id", "curriculum", "curriculum_title", "curriculum_code",
            "code", "title", "title_kinyarwanda",
            "description", "description_kinyarwanda", "thumbnail",
            "estimated_hours", "sort_order",
            "is_published", "published_at", "published_by",
            "created_by", "updated_by",
            "module_count", "lesson_count", "progress_percentage",
            "modules", "homepage_data",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "published_at", "published_by",
            "created_by", "updated_by",
            "module_count", "lesson_count", "progress_percentage",
            "created_at", "updated_at",
        ]

    def get_progress_percentage(self, obj):
        return _get_course_progress_pct(self.context, obj)

    def get_modules(self, obj):
        from collections import defaultdict
        from django.db.models import Count, Prefetch, Q
        from apps.accounts.constants import UserRole
        from apps.lms.models import Lesson, LessonContent
        from apps.lms.services import ContentGateService

        request = self.context.get("request")
        user = getattr(request, "user", None)
        visible_modules = list(
            ContentGateService.get_visible_modules(obj, user)
            .annotate(_lesson_count=Count("lessons", filter=Q(lessons__is_deleted=False), distinct=True))
        )
        if not visible_modules:
            return []

        module_ids = [m.id for m in visible_modules]
        ctx = dict(self.context)
        if user and user.is_authenticated and user.role == UserRole.STUDENT:
            # get_visible_modules already restricted students strictly to unlocked cohort modules
            ctx["_unlocked_module_ids"] = set(module_ids)

        lessons_qs = (
            Lesson.objects.filter(module_id__in=module_ids, is_deleted=False)
            .annotate(
                _question_count=Count("lesson_questions", filter=Q(lesson_questions__question__is_active=True), distinct=True),
                _content_count=Count("contents", distinct=True),
            )
            .prefetch_related(
                Prefetch("contents", queryset=LessonContent.objects.only("id", "lesson_id", "content_type"))
            )
            .order_by("sort_order", "-created_at")
        )
        if not user or not user.is_authenticated:
            lessons_qs = lessons_qs.filter(is_free_preview=True)
        elif user.role == UserRole.GUEST:
            lessons_qs = lessons_qs.filter(is_student_only=False)

        lessons_by_module = defaultdict(list)
        for lesson in lessons_qs:
            lessons_by_module[lesson.module_id].append(lesson)
        ctx["_lessons_by_module"] = lessons_by_module

        return ModuleDetailSerializer(visible_modules, many=True, context=ctx).data


class CourseWriteSerializer(serializers.ModelSerializer):
    """Write serializer for tutors/admins to create and update courses."""

    class Meta:
        model = Course
        fields = [
            "curriculum", "code", "title", "title_kinyarwanda",
            "description", "description_kinyarwanda",
            "thumbnail", "estimated_hours", "sort_order", "homepage_data",
        ]


class CourseHomepageSerializer(serializers.ModelSerializer):
    """Dedicated serializer for reading and updating course home page builder data."""

    class Meta:
        model = Course
        fields = ["id", "title", "homepage_data", "updated_at"]
        read_only_fields = ["id", "title", "updated_at"]


class CourseStatsSerializer(serializers.Serializer):
    """Response schema for CourseService.get_course_stats()."""

    total_modules     = serializers.IntegerField()
    published_modules = serializers.IntegerField()
    total_lessons     = serializers.IntegerField()
    lesson_breakdown  = serializers.DictField(child=serializers.IntegerField())
    total_questions   = serializers.IntegerField()
    active_students   = serializers.IntegerField()


# ===========================================================================
# Curriculum
# ===========================================================================

class CurriculumListSerializer(serializers.ModelSerializer):
    """List serializer for curricula with course counters."""

    course_count = serializers.IntegerField(read_only=True)
    published_course_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Curriculum
        fields = [
            "id", "title", "title_kinyarwanda", "code", "description",
            "description_kinyarwanda", "thumbnail", "sort_order",
            "is_published", "published_at", "course_count", "published_course_count",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "published_at", "course_count", "published_course_count", "created_at", "updated_at"]


class CurriculumDetailSerializer(serializers.ModelSerializer):
    """Detailed curriculum serializer with nested courses."""

    course_count = serializers.IntegerField(read_only=True)
    published_course_count = serializers.IntegerField(read_only=True)
    courses = serializers.SerializerMethodField()

    def get_courses(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user and user.is_authenticated:
            from apps.accounts.constants import UserRole
            if getattr(user, "role", None) in (UserRole.SYSTEM_ADMIN, UserRole.TRAINING_ADMIN, UserRole.TUTOR):
                qs = obj.courses.filter(is_deleted=False).order_by("sort_order", "title")
                return CourseListSerializer(qs, many=True, context=self.context).data
        from apps.lms.services import ContentGateService
        qs = ContentGateService.get_visible_courses(user).filter(curriculum=obj).order_by("sort_order", "title")
        return CourseListSerializer(qs, many=True, context=self.context).data

    class Meta:
        model = Curriculum
        fields = [
            "id", "title", "title_kinyarwanda", "code", "description",
            "description_kinyarwanda", "thumbnail", "sort_order",
            "is_published", "published_at", "published_by", "created_by", "updated_by",
            "course_count", "published_course_count", "courses",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "published_at", "published_by", "created_by", "updated_by",
            "course_count", "published_course_count", "created_at", "updated_at",
        ]


class CurriculumWriteSerializer(serializers.ModelSerializer):
    """Write serializer for System Admin to create and update curricula."""

    class Meta:
        model = Curriculum
        fields = [
            "title", "title_kinyarwanda", "code", "description",
            "description_kinyarwanda", "thumbnail", "sort_order",
        ]


def _get_course_progress_pct(context, obj) -> float:
    """
    Return completion percentage for an authenticated student on `obj`.
    Batch-computes all course progress percentages once per serializer context
    in 2 grouped queries instead of 2 queries per course.
    """
    request = context.get("request") if context else None
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return 0.0
    from apps.accounts.constants import UserRole
    if getattr(user, "role", None) != UserRole.STUDENT:
        return 0.0

    progress_map = context.get("_course_progress_map")
    if progress_map is None:
        from django.db.models import Count
        from apps.lms.models import Lesson, StudentProgress

        totals = dict(
            Lesson.objects.filter(
                is_deleted=False,
                module__is_deleted=False,
                module__is_published=True,
                module__course__is_published=True,
            )
            .values_list("module__course_id")
            .annotate(cnt=Count("id"))
        )
        completed = dict(
            StudentProgress.objects.filter(
                student=user,
                is_completed=True,
                lesson__is_deleted=False,
                lesson__module__is_deleted=False,
                lesson__module__is_published=True,
                lesson__module__course__is_published=True,
            )
            .values_list("lesson__module__course_id")
            .annotate(cnt=Count("id"))
        )
        progress_map = {
            cid: round((completed.get(cid, 0) / total) * 100, 1) if total else 0.0
            for cid, total in totals.items()
        }
        context["_course_progress_map"] = progress_map

    return progress_map.get(obj.id, 0.0)
