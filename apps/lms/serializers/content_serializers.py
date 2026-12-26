"""
apps/lms/serializers/content_serializers.py
============================================
Serializers for road signs, lessons, lesson bookmarks, and lesson questions.
"""

from rest_framework import serializers

from apps.core.validators import validate_lesson_media_upload, validate_safe_http_url
from apps.lms.models import Lesson, LessonBookmark, LessonContent, LessonQuestion
from .road_sign_serializers import RoadSignSerializer
from .quiz_serializers import QuizQuestionDetailSerializer


# ===========================================================================
# Lesson Content
# ===========================================================================

class LessonContentSerializer(serializers.ModelSerializer):
    """Full serializer for individual lesson content blocks."""

    class Meta:
        model = LessonContent
        fields = [
            "id", "lesson", "title", "content_type", "document_type",
            "sort_order", "duration_minutes", "content_text",
            "media_file", "media_url", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


class LessonContentWriteSerializer(serializers.ModelSerializer):
    """Write serializer for creating and updating lesson content items."""

    class Meta:
        model = LessonContent
        fields = [
            "lesson", "title", "content_type", "document_type",
            "sort_order", "duration_minutes", "content_text",
            "media_file", "media_url",
        ]

    def validate_media_file(self, file_obj):
        return validate_lesson_media_upload(file_obj, max_size_mb=50)

    def validate_media_url(self, value):
        return validate_safe_http_url(value)


# ===========================================================================
# Lesson
# ===========================================================================

class LessonListSerializer(serializers.ModelSerializer):
    """Minimal lesson info for module detail page with contents info."""

    question_count = serializers.IntegerField(read_only=True)
    content_count  = serializers.IntegerField(read_only=True)
    content_types  = serializers.SerializerMethodField()
    is_completed   = serializers.SerializerMethodField()

    class Meta:
        model = Lesson
        fields = [
            "id", "title", "lesson_type", "sort_order",
            "duration_minutes", "is_free_preview", "is_student_only", "is_outside_resource",
            "question_count", "content_count", "content_types", "is_completed",
        ]
        read_only_fields = ["id", "question_count", "content_count", "content_types", "is_completed"]

    def get_content_types(self, obj):
        if "contents" in getattr(obj, "_prefetched_objects_cache", {}):
            return list(dict.fromkeys(c.content_type for c in obj._prefetched_objects_cache["contents"]))
        return list(obj.contents.values_list("content_type", flat=True).distinct())

    def get_is_completed(self, obj):
        return _is_lesson_completed(self.context, obj)


class LessonDetailSerializer(serializers.ModelSerializer):
    """Full lesson payload including all attached modular contents."""

    road_sign_detail = RoadSignSerializer(source="road_sign", read_only=True)
    question_count   = serializers.IntegerField(read_only=True)
    contents         = LessonContentSerializer(many=True, read_only=True)
    content_count    = serializers.IntegerField(read_only=True)
    is_completed     = serializers.SerializerMethodField()

    class Meta:
        model = Lesson
        fields = [
            "id", "module", "title", "lesson_type", "sort_order",
            "content_text", "media_file", "media_url",
            "road_sign", "road_sign_detail",
            "duration_minutes",
            "is_free_preview", "is_student_only", "is_outside_resource",
            "question_count", "contents", "content_count", "is_completed",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at", "question_count", "content_count", "is_completed"]

    def get_is_completed(self, obj):
        return _is_lesson_completed(self.context, obj)


def _is_lesson_completed(context, obj) -> bool:
    """Return True if the authenticated student has completed `obj`."""
    request = context.get("request") if context else None
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return False
    completed_ids = context.get("_completed_lesson_ids")
    if completed_ids is None:
        from apps.lms.models import StudentProgress
        completed_ids = set(
            StudentProgress.objects.filter(student=user, is_completed=True).values_list("lesson_id", flat=True)
        )
        context["_completed_lesson_ids"] = completed_ids
    return obj.id in completed_ids


class LessonWriteSerializer(serializers.ModelSerializer):
    """Write serializer used by tutors and admins to create/edit lessons."""

    contents_payload = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        write_only=True,
        help_text="Optional list of content dicts to create with lesson.",
    )

    class Meta:
        model = Lesson
        fields = [
            "module", "title", "lesson_type", "sort_order",
            "content_text", "media_file", "media_url",
            "road_sign", "duration_minutes",
            "is_free_preview", "is_student_only", "is_outside_resource",
            "contents_payload",
        ]

    def validate(self, data):
        lesson_type = data.get("lesson_type", getattr(self.instance, "lesson_type", None))
        contents_payload = data.get("contents_payload", [])

        # If MULTI or if contents_payload is provided, single-field validation is relaxed
        if lesson_type in ("MULTI",) or contents_payload:
            return data

        if lesson_type == "TEXT" and not data.get("content_text") and not getattr(self.instance, "content_text", None):
            # Check if lesson has attached contents
            if not (self.instance and self.instance.contents.exists()):
                raise serializers.ValidationError(
                    {"content_text": "Text content or attached contents are required for TEXT lessons."}
                )
        if lesson_type == "VIDEO" and not (data.get("media_file") or data.get("media_url")):
            if not (self.instance and self.instance.contents.filter(content_type="VIDEO").exists()):
                raise serializers.ValidationError(
                    {"media_url": "A media file or URL is required for VIDEO lessons."}
                )
        if lesson_type == "AUDIO" and not (data.get("media_file") or data.get("media_url")):
            if not (self.instance and self.instance.contents.filter(content_type="AUDIO").exists()):
                raise serializers.ValidationError(
                    {"media_file": "An audio file or audio URL is required for AUDIO lessons."}
                )
        return data

    def create(self, validated_data):
        contents_payload = validated_data.pop("contents_payload", [])
        lesson = super().create(validated_data)
        for idx, item in enumerate(contents_payload):
            LessonContent.objects.create(
                lesson=lesson,
                title=item.get("title", ""),
                content_type=item.get("content_type", "TEXT"),
                document_type=item.get("document_type", "OTHER"),
                sort_order=item.get("sort_order", idx + 1),
                duration_minutes=item.get("duration_minutes", 0),
                content_text=item.get("content_text", ""),
                media_url=item.get("media_url", ""),
            )
        return lesson

    def update(self, instance, validated_data):
        contents_payload = validated_data.pop("contents_payload", None)
        lesson = super().update(instance, validated_data)
        if contents_payload is not None and len(contents_payload) > 0:
            # Upsert or replace contents
            for idx, item in enumerate(contents_payload):
                cid = item.get("id")
                if cid:
                    LessonContent.objects.filter(id=cid, lesson=lesson).update(
                        title=item.get("title", ""),
                        content_type=item.get("content_type", "TEXT"),
                        document_type=item.get("document_type", "OTHER"),
                        sort_order=item.get("sort_order", idx + 1),
                        duration_minutes=item.get("duration_minutes", 0),
                        content_text=item.get("content_text", ""),
                        media_url=item.get("media_url", ""),
                    )
                else:
                    LessonContent.objects.create(
                        lesson=lesson,
                        title=item.get("title", ""),
                        content_type=item.get("content_type", "TEXT"),
                        document_type=item.get("document_type", "OTHER"),
                        sort_order=item.get("sort_order", idx + 1),
                        duration_minutes=item.get("duration_minutes", 0),
                        content_text=item.get("content_text", ""),
                        media_url=item.get("media_url", ""),
                    )
        return lesson


# ===========================================================================
# Lesson Bookmark
# ===========================================================================

class LessonBookmarkSerializer(serializers.ModelSerializer):
    lesson_title = serializers.CharField(source="lesson.title", read_only=True)
    module_title = serializers.CharField(source="lesson.module.title", read_only=True)
    course_title = serializers.CharField(source="lesson.module.course.title", read_only=True)

    class Meta:
        model = LessonBookmark
        fields = [
            "id", "lesson", "lesson_title", "module_title", "course_title",
            "note", "created_at",
        ]
        read_only_fields = ["id", "lesson_title", "module_title", "course_title", "created_at"]

    def create(self, validated_data):
        validated_data["student"] = self.context["request"].user
        return super().create(validated_data)


# ===========================================================================
# Lesson Question (quiz ordering)
# ===========================================================================

class LessonQuestionSerializer(serializers.ModelSerializer):
    question_detail = serializers.SerializerMethodField()

    class Meta:
        model = LessonQuestion
        fields = ["id", "lesson", "question", "sort_order", "question_detail"]
        read_only_fields = ["id"]

    def get_question_detail(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None) if request else None
        is_content_staff = bool(
            user
            and user.is_authenticated
            and (
                user.is_superuser
                or getattr(user, "role", None) in ("TUTOR", "TRAINING_ADMIN", "SYSTEM_ADMIN")
            )
        )
        data = QuizQuestionDetailSerializer(obj.question, context=self.context).data
        if not is_content_staff:
            for secret_field in ("correct_option", "correct_text", "explanation", "explanation_kinyarwanda"):
                data.pop(secret_field, None)
        return data
