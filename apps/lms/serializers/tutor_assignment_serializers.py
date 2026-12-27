"""
apps/lms/serializers/tutor_assignment_serializers.py
====================================================
Serializers for Training Admin assigning Curricula and Courses to Tutors.
"""

from rest_framework import serializers

from apps.accounts.models import User
from apps.lms.models import (
    Curriculum,
    Course,
    TutorCurriculumAssignment,
    TutorCourseAssignment,
)


class TutorCurriculumAssignmentSerializer(serializers.ModelSerializer):
    curriculum_title = serializers.CharField(source="curriculum.title", read_only=True)
    curriculum_code = serializers.CharField(source="curriculum.code", read_only=True)

    class Meta:
        model = TutorCurriculumAssignment
        fields = [
            "id",
            "curriculum",
            "curriculum_title",
            "curriculum_code",
            "is_active",
            "created_at",
        ]


class TutorCourseAssignmentSerializer(serializers.ModelSerializer):
    course_title = serializers.CharField(source="course.title", read_only=True)
    course_code = serializers.CharField(source="course.code", read_only=True)
    curriculum_id = serializers.UUIDField(source="course.curriculum.id", read_only=True)
    curriculum_title = serializers.CharField(source="course.curriculum.title", read_only=True)

    class Meta:
        model = TutorCourseAssignment
        fields = [
            "id",
            "course",
            "course_title",
            "course_code",
            "curriculum_id",
            "curriculum_title",
            "is_active",
            "created_at",
        ]


class AssignCurriculaSerializer(serializers.Serializer):
    curriculum_ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=True,
        help_text="List of curriculum UUIDs assigned to this tutor.",
    )


class AssignCoursesSerializer(serializers.Serializer):
    course_ids = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=True,
        help_text="List of course UUIDs assigned to this tutor.",
    )


class TutorAccreditationSummarySerializer(serializers.ModelSerializer):
    """Summarizes a tutor's active assignments for the Training Admin console."""
    full_name = serializers.CharField(read_only=True)
    assigned_curricula = serializers.SerializerMethodField()
    assigned_courses = serializers.SerializerMethodField()
    assigned_cohorts = serializers.SerializerMethodField()
    assigned_curricula_count = serializers.SerializerMethodField()
    assigned_courses_count = serializers.SerializerMethodField()
    assigned_cohorts_count = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "full_name",
            "first_name",
            "last_name",
            "phone_number",
            "email",
            "status",
            "role",
            "is_active",
            "assigned_curricula",
            "assigned_courses",
            "assigned_cohorts",
            "assigned_curricula_count",
            "assigned_courses_count",
            "assigned_cohorts_count",
        ]

    def _get_curricula_assignments(self, obj):
        if hasattr(obj, "_active_curriculum_assignments"):
            return obj._active_curriculum_assignments
        return list(
            TutorCurriculumAssignment.objects.filter(
                tutor=obj, is_active=True, is_deleted=False
            ).select_related("curriculum")
        )

    def _get_course_assignments(self, obj):
        if hasattr(obj, "_active_course_assignments"):
            return obj._active_course_assignments
        return list(
            TutorCourseAssignment.objects.filter(
                tutor=obj, is_active=True, is_deleted=False
            ).select_related("course", "course__curriculum")
        )

    def _get_active_cohorts(self, obj):
        if hasattr(obj, "_active_assigned_cohorts"):
            return obj._active_assigned_cohorts
        return list(obj.assigned_cohorts.filter(is_active=True))

    def get_assigned_curricula(self, obj):
        assignments = self._get_curricula_assignments(obj)
        return [
            {
                "id": str(a.curriculum.id),
                "title": a.curriculum.title,
                "name": a.curriculum.title,
                "code": a.curriculum.code,
            }
            for a in assignments
        ]

    def get_assigned_courses(self, obj):
        assignments = self._get_course_assignments(obj)
        return [
            {
                "id": str(a.course.id),
                "title": a.course.title,
                "name": a.course.title,
                "code": a.course.code,
                "curriculum_id": str(a.course.curriculum_id) if a.course.curriculum_id else None,
                "curriculum_title": a.course.curriculum.title if a.course.curriculum else "",
            }
            for a in assignments
        ]

    def get_assigned_cohorts(self, obj):
        cohorts = self._get_active_cohorts(obj)
        return [
            {
                "id": str(c.id),
                "name": c.name,
                "code": c.code,
                "student_count": getattr(c, "_student_count", None)
                if hasattr(c, "_student_count")
                else c.students.count(),
            }
            for c in cohorts
        ]

    def get_assigned_curricula_count(self, obj):
        if hasattr(obj, "_active_curriculum_assignments"):
            return len(obj._active_curriculum_assignments)
        return TutorCurriculumAssignment.objects.filter(
            tutor=obj, is_active=True, is_deleted=False
        ).count()

    def get_assigned_courses_count(self, obj):
        if hasattr(obj, "_active_course_assignments"):
            return len(obj._active_course_assignments)
        return TutorCourseAssignment.objects.filter(
            tutor=obj, is_active=True, is_deleted=False
        ).count()

    def get_assigned_cohorts_count(self, obj):
        if hasattr(obj, "_active_assigned_cohorts"):
            return len(obj._active_assigned_cohorts)
        return obj.assigned_cohorts.filter(is_active=True).count()
