"""
apps/lms/views/group_views.py
=============================
API views for Course Roster (Classmates & Instructors), Study Groups, and Group Chat.
"""

from django.db.models import Q, Max
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.core.mixins import SuccessResponseMixin
from apps.lms.models import Course, CourseGroup, CourseGroupMessage
from apps.lms.serializers.group_serializers import (
    CourseGroupCreateSerializer,
    CourseGroupDetailSerializer,
    CourseGroupListSerializer,
    CourseGroupMemberAddSerializer,
    CourseGroupMessageCreateSerializer,
    CourseGroupMessageSerializer,
    CourseGroupUpdateSerializer,
    CourseRosterUserSerializer,
)


def _is_group_staff(user, course_id=None) -> bool:
    if not (user and user.is_authenticated):
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "role", None) in (
        "SYSTEM_ADMIN", "TRAINING_ADMIN"
    ):
        return True
    if getattr(user, "role", None) == "TUTOR":
        if course_id is None:
            return True
        from apps.lms.models import TutorCourseAssignment
        return TutorCourseAssignment.objects.filter(
            tutor=user, course_id=course_id, is_active=True
        ).exists()
    return False


class CourseRosterView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/lms/courses/<course_id>/roster/
         Retrieve real classmates and instructors for the course.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, course_id, *args, **kwargs):
        from django.utils import timezone
        from apps.accounts.constants import UserRole

        course = get_object_or_404(Course, id=course_id, is_deleted=False)
        user = request.user

        if user.role == UserRole.STUDENT:
            from apps.payments.services.payment_service import PaymentService
            if not PaymentService.has_active_tuition(user):
                return self.success_response(data=[])
            today = timezone.now().date()
            my_cohorts = user.enrolled_cohorts.filter(is_active=True).filter(
                Q(start_date__isnull=True) | Q(start_date__lte=today)
            )
            if not my_cohorts.exists():
                return self.success_response(data=[])
            instructor_qs = User.objects.filter(
                role="TUTOR",
                is_active=True,
                assigned_cohorts__in=my_cohorts,
            ).distinct().order_by("first_name", "last_name")
            student_qs = User.objects.filter(
                role="STUDENT",
                is_active=True,
                enrolled_cohorts__in=my_cohorts,
            ).distinct().order_by("first_name", "last_name")
        elif request.user.role == UserRole.TUTOR and not (
            request.user.is_superuser
            or request.user.role in (UserRole.SYSTEM_ADMIN, UserRole.TRAINING_ADMIN)
        ):
            tutor_cohorts = request.user.assigned_cohorts.filter(is_active=True)
            if not tutor_cohorts.exists():
                return self.success_response(data=[])
            instructor_qs = User.objects.filter(
                role="TUTOR",
                is_active=True,
                assigned_cohorts__in=tutor_cohorts,
            ).distinct().order_by("first_name", "last_name")
            student_qs = User.objects.filter(
                role="STUDENT",
                is_active=True,
                enrolled_cohorts__in=tutor_cohorts,
            ).distinct().order_by("first_name", "last_name")
        elif request.user.is_superuser or request.user.role in (UserRole.SYSTEM_ADMIN, UserRole.TRAINING_ADMIN):
            instructor_qs = User.objects.filter(
                role="TUTOR",
                is_active=True,
            ).order_by("first_name", "last_name")
            student_qs = User.objects.filter(
                role="STUDENT",
                is_active=True,
            ).order_by("first_name", "last_name")
        else:
            return self.success_response(data=[])

        # Combine instructors first, then students
        users = list(instructor_qs[:50]) + list(student_qs[:200])

        serializer = CourseRosterUserSerializer(users, many=True, context={"request": request})
        return self.success_response(data=serializer.data)


class CourseGroupListCreateView(SuccessResponseMixin, APIView):
    """
    GET  /api/v1/lms/courses/<course_id>/groups/
         List study groups for this course.
    POST /api/v1/lms/courses/<course_id>/groups/
         Create a new study group. Both tutors and students can create groups.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, course_id, *args, **kwargs):
        from apps.lms.services import ContentGateService

        course = get_object_or_404(Course, id=course_id, is_deleted=False)
        if not _is_group_staff(request.user, course_id=course.id):
            if not ContentGateService.get_visible_courses(request.user).filter(pk=course.pk).exists():
                return self.success_response(data=[])

        groups = (
            CourseGroup.objects.filter(course=course, is_deleted=False)
            .select_related("created_by", "course")
            .prefetch_related("members")
            .annotate(
                latest_activity=Coalesce(
                    Max("messages__created_at", filter=Q(messages__is_deleted=False)),
                    "updated_at",
                    "created_at",
                )
            )
            .order_by("-latest_activity")
        )

        # Learners only see groups they are a member of (or created)
        if not _is_group_staff(request.user, course_id=course.id):
            groups = groups.filter(Q(members=request.user) | Q(created_by=request.user)).distinct()

        serializer = CourseGroupListSerializer(groups, many=True, context={"request": request})
        return self.success_response(data=serializer.data)

    def post(self, request, course_id, *args, **kwargs):
        from rest_framework.exceptions import PermissionDenied
        from apps.lms.services import ContentGateService

        course = get_object_or_404(Course, id=course_id, is_deleted=False)
        if not _is_group_staff(request.user, course_id=course.id):
            if not ContentGateService.get_visible_courses(request.user).filter(pk=course.pk).exists():
                raise PermissionDenied("You must be enrolled in an active cohort to create study groups.")

        serializer = CourseGroupCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        validated = serializer.validated_data
        group = CourseGroup.objects.create(
            course=course,
            created_by=request.user,
            name=validated["name"].strip(),
            description=validated.get("description", "").strip(),
            category=validated.get("category", "General").strip() or "General",
            allow_students_to_add_members=validated.get("allow_students_to_add_members", False),
        )
        group.members.add(request.user)

        # Add initial greeting message
        CourseGroupMessage.objects.create(
            group=group,
            sender=request.user,
            content=f"Created the group '{group.name}'. Welcome all classmates!",
        )

        output = CourseGroupDetailSerializer(group, context={"request": request})
        return self.success_response(
            data=output.data,
            message="Study group created successfully.",
            status_code=status.HTTP_201_CREATED,
        )


class CourseGroupDetailView(SuccessResponseMixin, APIView):
    """
    GET   /api/v1/lms/groups/<group_id>/
          Retrieve group details, member roster, and full chat message history.
    PATCH /api/v1/lms/groups/<group_id>/
          Update group settings (name, description, category, allow_students_to_add_members).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, group_id, *args, **kwargs):
        group = get_object_or_404(
            CourseGroup.objects.select_related("created_by", "course").prefetch_related("members"),
            id=group_id,
            is_deleted=False,
        )

        if not _is_group_staff(request.user, course_id=group.course_id):
            is_member = group.members.filter(id=request.user.id).exists() or group.created_by_id == request.user.id
            if not is_member:
                return self.error_response(
                    code="PERMISSION_DENIED",
                    message="You can only view study groups you are a member of.",
                    status_code=status.HTTP_403_FORBIDDEN,
                )

        serializer = CourseGroupDetailSerializer(group, context={"request": request})
        return self.success_response(data=serializer.data)

    def patch(self, request, group_id, *args, **kwargs):
        group = get_object_or_404(
            CourseGroup.objects.select_related("created_by", "course").prefetch_related("members"),
            id=group_id,
            is_deleted=False,
        )
        user = request.user
        is_tutor_or_admin = _is_group_staff(user, course_id=group.course_id)
        is_creator = group.created_by_id == user.id

        if not (is_tutor_or_admin or is_creator):
            return self.error_response(
                code="PERMISSION_DENIED",
                message="You do not have permission to modify settings for this study group.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        serializer = CourseGroupUpdateSerializer(group, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        serializer.save()
        output = CourseGroupDetailSerializer(group, context={"request": request})
        return self.success_response(
            data=output.data,
            message="Study group updated successfully.",
        )


class CourseGroupMemberManageView(SuccessResponseMixin, APIView):
    """
    POST   /api/v1/lms/groups/<group_id>/members/
           Add one or more members to the study group.
           Authorized if user is a Tutor/Admin, group creator, or if the group
           has allow_students_to_add_members=True and caller is already a member.
    DELETE /api/v1/lms/groups/<group_id>/members/<user_id>/
           Remove a member from the study group.
           Authorized for Tutors/Admins, group creator, or the user removing themselves.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, group_id, *args, **kwargs):
        group = get_object_or_404(
            CourseGroup.objects.select_related("course", "created_by").prefetch_related("members"),
            id=group_id,
            is_deleted=False,
        )
        user = request.user
        is_tutor_or_admin = _is_group_staff(user, course_id=group.course_id)
        is_creator = group.created_by_id == user.id
        is_member = group.members.filter(id=user.id).exists()

        creator = group.created_by
        creator_is_student = (
            creator
            and getattr(creator, "role", None) not in [
                "TUTOR", "SYSTEM_ADMIN", "TRAINING_ADMIN"
            ]
        )
        # If group was created by student, any other member can add another member
        is_student_group_member = creator_is_student and is_member
        # If tutor provided that access to others
        is_authorized_by_tutor = group.allow_students_to_add_members and is_member

        if not (is_tutor_or_admin or is_creator or is_student_group_member or is_authorized_by_tutor):
            return self.error_response(
                code="PERMISSION_DENIED",
                message="You do not have permission to add members to this study group. Only instructors or authorized group members can add peers.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        serializer = CourseGroupMemberAddSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_ids = serializer.validated_data.get("user_ids") or []
        single_user_id = serializer.validated_data.get("user_id")
        if single_user_id:
            user_ids.append(single_user_id)

        target_qs = User.objects.filter(id__in=user_ids, is_active=True)
        # Students can only add classmates (or tutors) from their own cohort(s)
        if not is_tutor_or_admin:
            my_cohorts = user.enrolled_cohorts.filter(is_active=True)
            target_qs = target_qs.filter(
                Q(enrolled_cohorts__in=my_cohorts) | Q(assigned_cohorts__in=my_cohorts)
            ).distinct()

        target_users = list(target_qs)
        if not target_users:
            return self.error_response(
                code="NOT_FOUND",
                message="No eligible cohort members found to add.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        newly_added = []
        for target in target_users:
            if not group.members.filter(id=target.id).exists():
                group.members.add(target)
                newly_added.append(target)

        if newly_added:
            names = ", ".join([f"{u.first_name} {u.last_name}".strip() or u.email for u in newly_added])
            actor_name = f"{user.first_name} {user.last_name}".strip() or user.email
            CourseGroupMessage.objects.create(
                group=group,
                sender=user,
                content=f"👋 {actor_name} added {names} to the study group.",
            )

        detail_serializer = CourseGroupDetailSerializer(group, context={"request": request})
        return self.success_response(
            data=detail_serializer.data,
            message=f"Added {len(newly_added)} member(s) to the group successfully.",
            status_code=status.HTTP_200_OK,
        )

    def delete(self, request, group_id, user_id=None, *args, **kwargs):
        group = get_object_or_404(
            CourseGroup.objects.prefetch_related("members"),
            id=group_id,
            is_deleted=False,
        )
        user = request.user
        target_user = get_object_or_404(User, id=user_id, is_active=True)

        is_self = str(user.id) == str(user_id)
        is_tutor_or_admin = _is_group_staff(user, course_id=group.course_id)
        is_creator = group.created_by_id == user.id

        if not (is_self or is_tutor_or_admin or is_creator):
            return self.error_response(
                code="PERMISSION_DENIED",
                message="You do not have permission to remove this member.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        if group.members.filter(id=target_user.id).exists():
            group.members.remove(target_user)
            actor_name = f"{user.first_name} {user.last_name}".strip() or user.email
            target_name = f"{target_user.first_name} {target_user.last_name}".strip() or target_user.email
            action_desc = "left the group." if is_self else f"was removed from the group by {actor_name}."
            CourseGroupMessage.objects.create(
                group=group,
                sender=user,
                content=f"ℹ️ {target_name} {action_desc}",
            )

        detail_serializer = CourseGroupDetailSerializer(group, context={"request": request})
        return self.success_response(
            data=detail_serializer.data,
            message="Member removed successfully.",
        )


class CourseGroupJoinToggleView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/lms/groups/<group_id>/toggle-join/
         Join or leave a course study group.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, group_id, *args, **kwargs):
        group = get_object_or_404(CourseGroup, id=group_id, is_deleted=False)
        user = request.user

        if group.members.filter(id=user.id).exists():
            group.members.remove(user)
            is_member = False
            msg = "You have left the group."
        else:
            if not _is_group_staff(user, course_id=group.course_id):
                return self.error_response(
                    code="PERMISSION_DENIED",
                    message="You can only join a study group when added by an instructor or group member.",
                    status_code=status.HTTP_403_FORBIDDEN,
                )
            group.members.add(user)
            is_member = True
            msg = "You have joined the group."

        return self.success_response(
            data={
                "is_member": is_member,
                "members_count": group.members.count(),
            },
            message=msg,
        )


class CourseGroupMessageCreateView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/lms/groups/<group_id>/messages/
         Send a chat message within a study group.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, group_id, *args, **kwargs):
        group = get_object_or_404(CourseGroup, id=group_id, is_deleted=False)

        serializer = CourseGroupMessageCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        content = serializer.validated_data["content"].strip()
        if not content:
            return self.error_response(
                code="EMPTY_MESSAGE",
                message="Message content cannot be blank.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # Only group members or assigned course staff/tutors can post messages
        is_member = group.members.filter(id=request.user.id).exists() or group.created_by_id == request.user.id
        if not is_member and not _is_group_staff(request.user, course_id=group.course_id):
            return self.error_response(
                code="PERMISSION_DENIED",
                message="You must be a member of this study group to send messages.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        message = CourseGroupMessage.objects.create(
            group=group,
            sender=request.user,
            content=content,
        )

        output = CourseGroupMessageSerializer(message)
        return self.success_response(
            data=output.data,
            message="Message sent successfully.",
            status_code=status.HTTP_201_CREATED,
        )


class AllCourseGroupsListView(SuccessResponseMixin, APIView):
    """
    GET  /api/v1/lms/groups/
         Returns all study groups across all courses accessible/enrolled to the student.
         Query params:
           - course_id: filter to a specific course
           - my_groups: if 'true', returns only groups where the user is a member
           - search: search query
    POST /api/v1/lms/groups/
         Create a new study group for any enrolled/accessible course.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        from apps.lms.services import ContentGateService

        user = request.user
        visible_courses = ContentGateService.get_visible_courses(user)

        groups = (
            CourseGroup.objects.filter(course__in=visible_courses, is_deleted=False)
            .select_related("created_by", "course")
            .prefetch_related("members")
            .annotate(
                latest_activity=Coalesce(
                    Max("messages__created_at", filter=Q(messages__is_deleted=False)),
                    "updated_at",
                    "created_at",
                )
            )
            .order_by("-latest_activity")
        )

        # Students only see groups they are a member of (or created)
        if not _is_group_staff(user):
            groups = groups.filter(Q(members=user) | Q(created_by=user))

        course_id = request.query_params.get("course_id")
        if course_id:
            groups = groups.filter(course_id=course_id)

        my_groups = request.query_params.get("my_groups")
        if my_groups in ["true", "1", "True"]:
            groups = groups.filter(members=user)

        search = request.query_params.get("search")
        if search:
            groups = groups.filter(
                Q(name__icontains=search)
                | Q(description__icontains=search)
                | Q(category__icontains=search)
                | Q(course__title__icontains=search)
            )

        serializer = CourseGroupListSerializer(groups.distinct(), many=True, context={"request": request})
        return self.success_response(data=serializer.data)

    def post(self, request, *args, **kwargs):
        from rest_framework.exceptions import PermissionDenied
        from apps.lms.services import ContentGateService

        serializer = CourseGroupCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        validated = serializer.validated_data
        course_id = validated.get("course_id")
        if not course_id:
            visible_courses = ContentGateService.get_visible_courses(request.user)
            course = visible_courses.first()
            if not course:
                return self.error_response(
                    code="NO_COURSE_AVAILABLE",
                    message="No enrolled course available to create a group.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
        else:
            course = get_object_or_404(Course, id=course_id, is_deleted=False)
            if not _is_group_staff(request.user, course_id=course.id):
                if not ContentGateService.get_visible_courses(request.user).filter(pk=course.pk).exists():
                    raise PermissionDenied("You do not have access to create a study group in this course.")

        group = CourseGroup.objects.create(
            course=course,
            created_by=request.user,
            name=validated["name"].strip(),
            description=validated.get("description", "").strip(),
            category=validated.get("category", "General").strip() or "General",
            allow_students_to_add_members=validated.get("allow_students_to_add_members", False),
        )
        group.members.add(request.user)

        CourseGroupMessage.objects.create(
            group=group,
            sender=request.user,
            content=f"Created the group '{group.name}'. Welcome all classmates!",
        )

        output = CourseGroupDetailSerializer(group, context={"request": request})
        return self.success_response(
            data=output.data,
            message="Study group created successfully.",
            status_code=status.HTTP_201_CREATED,
        )
