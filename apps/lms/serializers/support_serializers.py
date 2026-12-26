import os
from rest_framework import serializers
from apps.lms.models import (
    HelpTicket,
    PublicInquiry,
    TicketCategory,
    TicketFeedbackRating,
    TicketFeedbackResolution,
    TicketPriority,
    TicketRecipientRole,
    TicketStatus,
)


class HelpTicketSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.full_name", read_only=True)
    user_phone = serializers.CharField(source="user.phone_number", read_only=True)
    user_role = serializers.CharField(source="user.role", read_only=True)
    user_email = serializers.CharField(source="user.email", read_only=True)
    assigned_to_name = serializers.CharField(source="assigned_to.full_name", read_only=True, allow_null=True)
    forwarded_by_name = serializers.CharField(source="forwarded_by.full_name", read_only=True, allow_null=True)
    attachment_name = serializers.SerializerMethodField()

    def get_attachment_name(self, obj):
        if obj.attachment and obj.attachment.name:
            return os.path.basename(obj.attachment.name)
        return None

    class Meta:
        model = HelpTicket
        fields = [
            "id",
            "user",
            "user_name",
            "user_phone",
            "user_role",
            "user_email",
            "recipient_role",
            "category",
            "subject",
            "message",
            "attachment",
            "attachment_name",
            "priority",
            "status",
            "assigned_to",
            "assigned_to_name",
            "forwarded_by",
            "forwarded_by_name",
            "forwarded_at",
            "internal_notes",
            "response",
            "resolved_at",
            "feedback_rating",
            "feedback_resolution",
            "feedback_notes",
            "feedback_submitted_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "user",
            "user_name",
            "user_phone",
            "user_role",
            "status",
            "assigned_to",
            "assigned_to_name",
            "forwarded_by",
            "forwarded_by_name",
            "forwarded_at",
            "internal_notes",
            "response",
            "resolved_at",
            "feedback_rating",
            "feedback_resolution",
            "feedback_notes",
            "feedback_submitted_at",
            "created_at",
            "updated_at",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            data["internal_notes"] = ""
            return data
        is_admin = (
            user.is_staff
            or user.is_superuser
            or getattr(user, "is_training_admin", False)
            or getattr(user, "is_system_admin", False)
            or getattr(user, "role", "") in ("TRAINING_ADMIN", "SYSTEM_ADMIN")
        )
        is_assignee = instance.assigned_to_id == user.id
        if not is_admin and not is_assignee:
            data["internal_notes"] = ""
        return data


class HelpTicketCreateSerializer(serializers.ModelSerializer):
    ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
    MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB

    class Meta:
        model = HelpTicket
        fields = [
            "id",
            "recipient_role",
            "category",
            "subject",
            "message",
            "priority",
            "attachment",
        ]
        read_only_fields = ["id"]

    def validate_attachment(self, file_obj):
        if not file_obj:
            return file_obj
        from apps.core.validators import validate_uploaded_file
        return validate_uploaded_file(
            file_obj,
            allowed_extensions=self.ALLOWED_EXTENSIONS,
            max_size_bytes=self.MAX_FILE_BYTES,
        )


class HelpTicketResolveSerializer(serializers.Serializer):
    response = serializers.CharField(required=True)
    status = serializers.ChoiceField(
        choices=[TicketStatus.RESOLVED, TicketStatus.CLOSED],
        default=TicketStatus.RESOLVED,
    )


class HelpTicketForwardSerializer(serializers.Serializer):
    assigned_to = serializers.UUIDField(required=True)
    internal_notes = serializers.CharField(required=False, allow_blank=True, default="")


class HelpTicketStatusUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=TicketStatus.choices, required=True)
    response = serializers.CharField(required=False, allow_blank=True, default="")
    internal_notes = serializers.CharField(required=False, allow_blank=True, default="")
    assigned_to = serializers.UUIDField(required=False, allow_null=True)


class HelpTicketFeedbackSerializer(serializers.Serializer):
    rating = serializers.ChoiceField(choices=TicketFeedbackRating.choices, required=True)
    resolution = serializers.ChoiceField(choices=TicketFeedbackResolution.choices, required=True)
    notes = serializers.CharField(required=False, allow_blank=True, default="")


class SupportAssignableUserSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    full_name = serializers.CharField()
    phone_number = serializers.CharField()
    role = serializers.CharField()
    email = serializers.CharField(allow_blank=True, default="")


def is_system_admin_user(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and (
            getattr(user, "is_superuser", False)
            or getattr(user, "is_system_admin", False)
            or getattr(user, "role", "") == "SYSTEM_ADMIN"
        )
    )


def is_training_admin_user(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and (
            getattr(user, "is_training_admin", False)
            or getattr(user, "role", "") == "TRAINING_ADMIN"
        )
    )


def is_tutor_user(user) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and (
            getattr(user, "is_tutor", False)
            or getattr(user, "role", "") == "TUTOR"
        )
    )


def can_manage_announcement(user, announcement) -> bool:
    """
    Permissions for editing, pinning, or deleting an announcement:
    - System Admin: any announcement.
    - Training Admin: own announcements or any non-System-Admin announcement.
    - Tutor: only announcements authored by themselves.
    - All other roles: read-only.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if is_system_admin_user(user):
        return True
    if is_training_admin_user(user):
        if announcement.author_id == user.id:
            return True
        author = getattr(announcement, "author", None)
        return not is_system_admin_user(author)
    if is_tutor_user(user):
        return announcement.author_id == user.id
    return False


class AnnouncementSerializer(serializers.ModelSerializer):
    author_name = serializers.SerializerMethodField()
    author_role = serializers.CharField(source="author.role", read_only=True)
    date = serializers.SerializerMethodField()
    course_id = serializers.UUIDField(source="course.id", read_only=True, allow_null=True)
    course_name = serializers.CharField(source="course.title", read_only=True, allow_null=True)
    course_title = serializers.CharField(source="course.title", read_only=True, allow_null=True)
    cohort_id = serializers.UUIDField(source="cohort.id", read_only=True, allow_null=True)
    cohort_name = serializers.CharField(source="cohort.name", read_only=True, allow_null=True)
    cohort_names = serializers.SerializerMethodField()
    target_url = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()

    class Meta:
        from apps.lms.models import Announcement
        model = Announcement
        fields = [
            "id",
            "title",
            "content",
            "author",
            "author_name",
            "author_role",
            "date",
            "created_at",
            "updated_at",
            "category",
            "is_pinned",
            "course",
            "course_id",
            "course_name",
            "course_title",
            "target_type",
            "cohort",
            "cohort_id",
            "cohort_name",
            "cohort_names",
            "target_url",
            "can_edit",
            "can_delete",
        ]

    def get_author_name(self, obj) -> str:
        if not obj.author:
            return "Instructor"
        full = f"{obj.author.first_name} {obj.author.last_name}".strip()
        return full or obj.author.phone_number or "Instructor"

    def get_date(self, obj) -> str:
        return obj.created_at.strftime("%Y-%m-%d") if obj.created_at else ""

    def get_cohort_names(self, obj) -> list:
        return [c.name for c in obj.cohorts.all()]

    def get_target_url(self, obj) -> str:
        if obj.course_id:
            return f"/courses/{obj.course_id}?tab=announcements&announcement={obj.id}"
        return f"/announcements?id={obj.id}"

    def get_can_edit(self, obj) -> bool:
        request = self.context.get("request")
        user = getattr(request, "user", None) if request else None
        return can_manage_announcement(user, obj)

    def get_can_delete(self, obj) -> bool:
        request = self.context.get("request")
        user = getattr(request, "user", None) if request else None
        return can_manage_announcement(user, obj)


def _validate_announcement_targeting(
    *,
    user,
    target_type: str,
    cohort_id,
    course_id,
    instance=None,
):
    """Shared validation for creating and updating announcements."""
    from apps.lms.models import AnnouncementTargetType, Course
    from apps.lms.services import ContentGateService
    from apps.live_classes.models import Cohort

    is_admin = is_system_admin_user(user) or is_training_admin_user(user)
    is_tutor = is_tutor_user(user) and not is_admin

    # Role guard on target_type
    if is_tutor and target_type in (
        AnnouncementTargetType.PLATFORM_WIDE,
        AnnouncementTargetType.COURSE_WIDE,
    ):
        raise serializers.ValidationError(
            {"target_type": "Tutors can only post announcements to their assigned cohorts."}
        )

    # Validate course_id if provided or required
    course_obj = None
    if course_id is not None:
        course_obj = Course.objects.filter(id=course_id, is_deleted=False).first()
        if not course_obj:
            raise serializers.ValidationError({"course_id": "Specified course does not exist."})
        if is_tutor:
            allowed_course = ContentGateService.get_visible_courses(user).filter(id=course_obj.id).exists()
            if not allowed_course:
                raise serializers.ValidationError(
                    {"course_id": "You can only link announcements to courses assigned to you."}
                )

    cohort_obj = None
    cohorts_objs = None  # None means "preserve existing M2M on partial update"

    if target_type == AnnouncementTargetType.SINGLE_COHORT:
        if not cohort_id:
            raise serializers.ValidationError(
                {"cohort_id": "Please select a target cohort."}
            )
        cohort_qs = Cohort.objects.filter(id=cohort_id, is_deleted=False)
        cohort_obj = cohort_qs.first()
        if not cohort_obj:
            raise serializers.ValidationError({"cohort_id": "Specified cohort does not exist."})
        if is_tutor:
            if not cohort_obj.is_active or cohort_obj.status == "ended":
                raise serializers.ValidationError(
                    {"cohort_id": "Cannot post announcements to an inactive or ended cohort."}
                )
            if not cohort_obj.assigned_tutors.filter(id=user.id).exists():
                raise serializers.ValidationError(
                    {"cohort_id": "You can only post announcements to cohorts assigned to you."}
                )
        cohorts_objs = [cohort_obj]

    elif target_type == AnnouncementTargetType.ALL_ASSIGNED_COHORTS:
        # Preserve existing M2M if updating an announcement that already targets ALL_ASSIGNED_COHORTS
        if instance is not None and instance.target_type == AnnouncementTargetType.ALL_ASSIGNED_COHORTS:
            cohorts_objs = None
        else:
            assigned_qs = (
                user.assigned_cohorts.filter(is_deleted=False, is_active=True)
                .exclude(status="ended")
            )
            assigned_list = list(assigned_qs)
            if not assigned_list:
                raise serializers.ValidationError(
                    {
                        "target_type": (
                            "You do not have any active assigned cohorts to broadcast to."
                            if is_tutor
                            else "No active cohorts are assigned to your account. Select a specific cohort or Platform-wide."
                        )
                    }
                )
            cohorts_objs = assigned_list

    elif target_type == AnnouncementTargetType.COURSE_WIDE:
        if not course_obj:
            raise serializers.ValidationError(
                {"course_id": "Please select a course for a course-wide announcement."}
            )
        cohort_obj = None
        cohorts_objs = []

    elif target_type == AnnouncementTargetType.PLATFORM_WIDE:
        cohort_obj = None
        cohorts_objs = []

    return course_obj, cohort_obj, cohorts_objs


class AnnouncementCreateSerializer(serializers.Serializer):
    course_id = serializers.UUIDField(required=False, allow_null=True)
    title = serializers.CharField(max_length=255, required=True)
    content = serializers.CharField(required=True)
    category = serializers.CharField(max_length=50, default="COURSE", required=False)
    is_pinned = serializers.BooleanField(default=False, required=False)
    target_type = serializers.ChoiceField(
        choices=[
            ("SINGLE_COHORT", "Single Cohort"),
            ("ALL_ASSIGNED_COHORTS", "All Assigned Cohorts"),
            ("COURSE_WIDE", "Course-wide"),
            ("PLATFORM_WIDE", "Platform-wide"),
        ],
        required=False,
    )
    cohort_id = serializers.UUIDField(required=False, allow_null=True)

    def validate_title(self, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("Announcement title cannot be empty.")
        return cleaned

    def validate_content(self, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("Announcement content cannot be empty.")
        return cleaned

    def validate_category(self, value: str) -> str:
        cleaned = (value or "COURSE").strip().upper()
        return cleaned or "COURSE"

    def validate(self, attrs):
        from apps.lms.models import AnnouncementTargetType

        request = self.context.get("request")
        user = request.user if request else None

        cohort_id = attrs.get("cohort_id")
        course_id = attrs.get("course_id")

        if "target_type" not in attrs or not attrs.get("target_type"):
            if cohort_id:
                attrs["target_type"] = AnnouncementTargetType.SINGLE_COHORT
            elif is_system_admin_user(user) or is_training_admin_user(user):
                attrs["target_type"] = (
                    AnnouncementTargetType.COURSE_WIDE
                    if course_id
                    else AnnouncementTargetType.PLATFORM_WIDE
                )
            else:
                attrs["target_type"] = AnnouncementTargetType.ALL_ASSIGNED_COHORTS

        course_obj, cohort_obj, cohorts_objs = _validate_announcement_targeting(
            user=user,
            target_type=attrs["target_type"],
            cohort_id=cohort_id,
            course_id=course_id,
            instance=None,
        )
        attrs["course_obj"] = course_obj
        attrs["cohort_obj"] = cohort_obj
        attrs["cohorts_objs"] = cohorts_objs
        return attrs

    def create(self, validated_data):
        from apps.lms.models import Announcement

        course_obj = validated_data.pop("course_obj", None)
        cohort_obj = validated_data.pop("cohort_obj", None)
        cohorts_objs = validated_data.pop("cohorts_objs", None)
        validated_data.pop("course_id", None)
        validated_data.pop("cohort_id", None)

        request = self.context.get("request")
        author = request.user

        announcement = Announcement.objects.create(
            author=author,
            course=course_obj,
            cohort=cohort_obj,
            **validated_data,
        )

        if cohorts_objs is not None:
            announcement.cohorts.set(cohorts_objs)

        return announcement


class AnnouncementUpdateSerializer(serializers.Serializer):
    course_id = serializers.UUIDField(required=False, allow_null=True)
    title = serializers.CharField(max_length=255, required=False)
    content = serializers.CharField(required=False)
    category = serializers.CharField(max_length=50, required=False)
    is_pinned = serializers.BooleanField(required=False)
    target_type = serializers.ChoiceField(
        choices=[
            ("SINGLE_COHORT", "Single Cohort"),
            ("ALL_ASSIGNED_COHORTS", "All Assigned Cohorts"),
            ("COURSE_WIDE", "Course-wide"),
            ("PLATFORM_WIDE", "Platform-wide"),
        ],
        required=False,
    )
    cohort_id = serializers.UUIDField(required=False, allow_null=True)

    def validate_title(self, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("Announcement title cannot be empty.")
        return cleaned

    def validate_content(self, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("Announcement content cannot be empty.")
        return cleaned

    def validate_category(self, value: str) -> str:
        cleaned = (value or "").strip().upper()
        if not cleaned:
            raise serializers.ValidationError("Category cannot be empty.")
        return cleaned

    def validate(self, attrs):
        request = self.context.get("request")
        user = request.user if request else None
        instance = self.instance

        targeting_changed = any(
            key in attrs for key in ("target_type", "cohort_id", "course_id")
        )
        if targeting_changed:
            effective_target_type = attrs.get("target_type", instance.target_type)
            effective_cohort_id = (
                attrs["cohort_id"] if "cohort_id" in attrs else instance.cohort_id
            )
            effective_course_id = (
                attrs["course_id"] if "course_id" in attrs else instance.course_id
            )
            course_obj, cohort_obj, cohorts_objs = _validate_announcement_targeting(
                user=user,
                target_type=effective_target_type,
                cohort_id=effective_cohort_id,
                course_id=effective_course_id,
                instance=instance,
            )
            attrs["_targeting_changed"] = True
            attrs["course_obj"] = course_obj
            attrs["cohort_obj"] = cohort_obj
            attrs["cohorts_objs"] = cohorts_objs
        return attrs

    def update(self, instance, validated_data):
        targeting_changed = validated_data.pop("_targeting_changed", False)
        course_obj = validated_data.pop("course_obj", None)
        cohort_obj = validated_data.pop("cohort_obj", None)
        cohorts_objs = validated_data.pop("cohorts_objs", None)
        validated_data.pop("course_id", None)
        validated_data.pop("cohort_id", None)

        update_fields = ["updated_at"]
        for field in ("title", "content", "category", "is_pinned", "target_type"):
            if field in validated_data:
                setattr(instance, field, validated_data[field])
                update_fields.append(field)

        if targeting_changed:
            instance.course = course_obj
            instance.cohort = cohort_obj
            update_fields.extend(["course", "cohort"])

        instance.save(update_fields=list(dict.fromkeys(update_fields)))

        if targeting_changed and cohorts_objs is not None:
            instance.cohorts.set(cohorts_objs)

        return instance


class PublicInquirySerializer(serializers.ModelSerializer):
    """Serializer for public contact-us inquiries."""

    class Meta:
        model = PublicInquiry
        fields = ["id", "name", "phone", "email", "subject", "message", "status", "admin_notes", "created_at", "updated_at"]
        read_only_fields = ["id", "status", "admin_notes", "created_at", "updated_at"]
