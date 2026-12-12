"""
apps/examinations/serializers/exam_serializers.py
=================================================
Serializers for official Exam management.
"""

from rest_framework import serializers
from apps.examinations.models import Exam


class AdminExamSerializer(serializers.Serializer):
    """
    Serializer for Training Admin and System Admin exam scheduling.
    Questions cannot be manually chosen or assigned.
    """
    id = serializers.CharField(read_only=True)
    title = serializers.CharField(max_length=255, required=True)
    title_kinyarwanda = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    title_french = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    exam_type = serializers.ChoiceField(choices=["STUDENT", "PUBLIC_PRACTICE"], default="STUDENT")
    status = serializers.ChoiceField(choices=["DRAFT", "PUBLISHED", "CLOSED"], default="DRAFT")

    cohort_id = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    cohort_name = serializers.CharField(required=False, allow_blank=True, default="")

    open_date = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    due_date = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    closing_date = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    instructions = serializers.CharField(required=False, allow_blank=True, default="")
    instructions_kinyarwanda = serializers.CharField(required=False, allow_blank=True, default="")
    instructions_french = serializers.CharField(required=False, allow_blank=True, default="")

    rubric = serializers.CharField(required=False, allow_blank=True, default="")
    rubric_kinyarwanda = serializers.CharField(required=False, allow_blank=True, default="")
    rubric_french = serializers.CharField(required=False, allow_blank=True, default="")

    is_published = serializers.BooleanField(default=False)

    # Immutable engine parameters (read-only)
    total_questions = serializers.IntegerField(default=20, read_only=True)
    duration_minutes = serializers.IntegerField(default=20, read_only=True)
    points_per_question = serializers.IntegerField(default=1, read_only=True)
    passing_score = serializers.IntegerField(default=12, read_only=True)

    created_at = serializers.CharField(read_only=True)
    updated_at = serializers.CharField(read_only=True)
    created_by_name = serializers.CharField(read_only=True)
    active_sessions_count = serializers.IntegerField(default=0, read_only=True)
    completed_sessions_count = serializers.IntegerField(default=0, read_only=True)

    def validate(self, attrs):
        if not self.partial or "title" in attrs:
            title = (attrs.get("title") or "").strip()
            if not title:
                raise serializers.ValidationError({"title": "Exam title is required."})

        cohort_id = attrs.get("cohort_id")
        if cohort_id:
            import uuid
            from apps.live_classes.models import Cohort
            try:
                uuid.UUID(str(cohort_id))
            except (ValueError, TypeError):
                raise serializers.ValidationError({"cohort_id": "Invalid cohort ID."})
            cohort = Cohort.objects.filter(id=cohort_id).first()
            if not cohort:
                raise serializers.ValidationError({"cohort_id": "Cohort not found."})
            if not cohort.is_active or cohort.status == "ended":
                raise serializers.ValidationError({"cohort_id": "Cannot assign an examination to an ended or inactive cohort."})

        # Validate open_date < closing_date when both are present
        open_raw = attrs.get("open_date")
        close_raw = attrs.get("closing_date")
        if open_raw and close_raw:
            from datetime import datetime
            try:
                open_dt = datetime.fromisoformat(str(open_raw).replace("Z", "+00:00"))
                close_dt = datetime.fromisoformat(str(close_raw).replace("Z", "+00:00"))
                if open_dt >= close_dt:
                    raise serializers.ValidationError({"closing_date": "Closing date must be after the open date."})
            except ValueError:
                raise serializers.ValidationError({"open_date": "Invalid date format."})

        # Explicitly disallow any attempt to attach questions
        if "questions" in self.initial_data or "question_ids" in self.initial_data:
            raise serializers.ValidationError(
                {"questions": "Exam questions are generated automatically by the random 20-question domain engine and cannot be manually selected."}
            )

        return attrs
