"""
apps/accounts/views/admin_views.py
=====================================
Admin user management views (System Admin & Training Admin).

Endpoints:
  GET  /auth/users/                      → UserListView
  POST /auth/users/create/               → AdminUserCreateView
  GET  /auth/users/<user_id>/            → AdminUserDetailView
  POST /auth/users/<user_id>/role/       → AdminUserRoleUpdateView
  POST /auth/users/<user_id>/status/     → AdminUserStatusUpdateView
  POST /auth/users/<user_id>/tutor/      → AdminUserTutorAssignView
  GET  /auth/admin/stats/                → AdminDashboardStatsView
"""

import logging

from django.contrib.auth import get_user_model
from django.db import models
from rest_framework import generics, permissions, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.views import APIView

from apps.accounts.constants import AccountStatus, UserRole
from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import IsSystemAdmin, IsTrainingAdminOrAbove

from apps.accounts.serializers import (
    AdminCreateUserSerializer,
    AdminUserDetailSerializer,
    AdminUserListSerializer,
    AdminUserRoleUpdateSerializer,
    AdminUserStatusUpdateSerializer,
)
from apps.accounts.services import UserService

User = get_user_model()
logger = logging.getLogger(__name__)


class UserListView(SuccessResponseMixin, generics.ListAPIView):
    """
    GET /api/v1/auth/users/
    System Admin & Training Admin — paginated list of users.
    Supports filtering by role / status and searching by phone / name / student_id.
    """
    permission_classes = [IsTrainingAdminOrAbove]
    serializer_class = AdminUserListSerializer
    filterset_fields = ["role", "status"]
    search_fields = ["phone_number", "first_name", "last_name", "email", "student_id"]
    ordering_fields = ["created_at", "last_name", "role", "status"]
    ordering = ["-created_at"]

    def get_queryset(self):
        qs = (
            User.objects.all()
            .select_related("assigned_tutor", "student_profile", "student_profile__reserved_cohort")
            .prefetch_related("enrolled_cohorts")
        )
        if self.request.user.role == UserRole.TRAINING_ADMIN:
            qs = qs.exclude(role=UserRole.SYSTEM_ADMIN)

        params = self.request.query_params
        tuition_status = (params.get("tuition_status") or "").strip().upper()
        if tuition_status in ("UNPAID", "CONDITIONAL", "PAID"):
            if tuition_status == "UNPAID":
                qs = qs.filter(
                    models.Q(student_profile__tuition_payment_status="UNPAID")
                    | models.Q(student_profile__tuition_payment_status__isnull=True)
                    | models.Q(student_profile__isnull=True)
                )
            else:
                qs = qs.filter(student_profile__tuition_payment_status=tuition_status)

        tuition_method = (params.get("tuition_method") or "").strip().upper()
        if tuition_method in ("MOMO", "BANK_TRANSFER", "SPONSORED"):
            qs = qs.filter(student_profile__tuition_payment_method=tuition_method)

        cohort_id = (params.get("cohort_id") or "").strip()
        if cohort_id == "UNASSIGNED":
            qs = qs.filter(enrolled_cohorts__isnull=True, student_profile__reserved_cohort__isnull=True)
        elif cohort_id:
            qs = qs.filter(
                models.Q(enrolled_cohorts__id=cohort_id)
                | models.Q(student_profile__reserved_cohort_id=cohort_id)
            ).distinct()

        return qs

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        if (request.query_params.get("role") or "").upper() == UserRole.STUDENT and isinstance(response.data, dict):
            base_students = User.objects.filter(role=UserRole.STUDENT)
            counts = base_students.aggregate(
                total=models.Count("id"),
                paid=models.Count("id", filter=models.Q(student_profile__tuition_payment_status="PAID")),
                conditional=models.Count("id", filter=models.Q(student_profile__tuition_payment_status="CONDITIONAL")),
            )
            total = counts["total"] or 0
            paid = counts["paid"] or 0
            conditional = counts["conditional"] or 0
            summary = {
                "total": total,
                "paid": paid,
                "conditional": conditional,
                "unpaid": max(0, total - paid - conditional),
            }
            if isinstance(response.data.get("data"), dict):
                response.data["data"]["summary_counts"] = summary
            else:
                response.data["summary_counts"] = summary
        return response


class AdminDashboardStatsView(SuccessResponseMixin, APIView):
    """
    GET /api/v1/auth/admin/stats/
    Command Center platform metrics for System Admin & Training Admin.
    """
    permission_classes = [IsTrainingAdminOrAbove]

    def get(self, request, *args, **kwargs):
        from django.db.models import Count, Q
        from apps.accounts.models import User
        from apps.booking.models import BookingApplication, BookingState
        from apps.examinations.models import ExamSession
        from apps.lms.models import Course

        user_stats = User.objects.aggregate(
            total=Count("id"),
            students=Count("id", filter=Q(role=UserRole.STUDENT)),
        )
        booking_stats = BookingApplication.objects.aggregate(
            total=Count("id"),
            completed_applicants=Count(
                "applicant",
                filter=Q(state=BookingState.COMPLETED),
                distinct=True,
            ),
        )
        lms_courses = Course.objects.filter(is_deleted=False).count()
        graduated_from_exams = ExamSession.objects.filter(passed=True).values("student").distinct().count()
        total_graduated_students = max(graduated_from_exams, booking_stats["completed_applicants"] or 0)

        return self.success_response(data={
            "total_registered_users": user_stats["total"] or 0,
            "total_booking_orders": booking_stats["total"] or 0,
            "enrolled_students": user_stats["students"] or 0,
            "total_graduated_students": total_graduated_students,
            "lms_courses": lms_courses,
        })


class AdminUserCreateView(SuccessResponseMixin, generics.CreateAPIView):
    """
    POST /api/v1/auth/users/create/
    System Admin & Training Admin: Creates accounts for other roles.
    STRICT PRIVILEGE BOUNDARY: Cannot create another SYSTEM_ADMIN.
    """
    permission_classes = [IsTrainingAdminOrAbove]
    serializer_class = AdminCreateUserSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return self.success_response(
            data=AdminUserDetailSerializer(user).data,
            message=f"Account created successfully for {user.full_name} ({user.role}).",
            status_code=status.HTTP_201_CREATED,
        )


class AdminUserDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """GET /api/v1/auth/users/<uuid:user_id>/ — Inspect full user profile."""
    permission_classes = [IsTrainingAdminOrAbove]
    serializer_class = AdminUserDetailSerializer
    lookup_field = "id"
    lookup_url_kwarg = "user_id"

    def get_queryset(self):
        qs = User.objects.all().select_related("assigned_tutor")
        if self.request.user.role == UserRole.TRAINING_ADMIN:
            qs = qs.exclude(role=UserRole.SYSTEM_ADMIN)
        return qs

    def retrieve(self, request, *args, **kwargs):
        return self.success_response(data=self.get_serializer(self.get_object()).data)


class AdminUserRoleUpdateView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/users/<uuid:user_id>/role/
    System Admin & Training Admin — updates user's role.
    STRICT PRIVILEGE BOUNDARY: Cannot promote to SYSTEM_ADMIN.
    """
    permission_classes = [IsTrainingAdminOrAbove]

    def post(self, request, user_id, *args, **kwargs):
        try:
            target_user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            raise NotFound("User not found.")

        if target_user.role == UserRole.SYSTEM_ADMIN:
            raise ValidationError("Role of SYSTEM_ADMIN accounts cannot be modified via portal.")

        serializer = AdminUserRoleUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_role = serializer.validated_data["role"]

        if request.user.role == UserRole.TRAINING_ADMIN:
            if (
                target_user.role not in [UserRole.STUDENT, UserRole.GUEST]
                or new_role not in [UserRole.STUDENT, UserRole.GUEST]
            ):
                raise ValidationError(
                    "Training administrators may only modify roles between Student and Guest."
                )

        user = UserService.promote_to_role(
            user=target_user, new_role=new_role, promoted_by=request.user
        )
        return self.success_response(
            data=AdminUserDetailSerializer(user).data,
            message=f"User role updated to {user.role}.",
        )


class AdminUserStatusUpdateView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/users/<uuid:user_id>/status/
    System Admin & Training Admin — activate, deactivate, suspend, or blacklist user.
    """
    permission_classes = [IsTrainingAdminOrAbove]

    def post(self, request, user_id, *args, **kwargs):
        try:
            target_user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            raise NotFound("User not found.")

        if target_user.role == UserRole.SYSTEM_ADMIN and target_user != request.user:
            raise ValidationError("Status of other SYSTEM_ADMIN accounts cannot be altered.")

        if request.user.role == UserRole.TRAINING_ADMIN:
            if target_user.role not in [UserRole.STUDENT, UserRole.GUEST, UserRole.TUTOR]:
                raise ValidationError(
                    "Training administrators can only modify the status of students, guests, or tutors."
                )

        serializer = AdminUserStatusUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data["status"]
        reason = serializer.validated_data.get("reason", "")

        status_actions = {
            AccountStatus.ACTIVE: target_user.activate,
            AccountStatus.DEACTIVATED: target_user.deactivate,
            AccountStatus.SUSPENDED: target_user.suspend,
            AccountStatus.BLACKLISTED: target_user.blacklist,
        }
        action = status_actions.get(new_status)
        if action:
            action()

        logger.info(
            "User status changed | target=%s status=%s reason=%s by=%s",
            str(target_user.id)[:8], new_status, reason, str(request.user.id)[:8],
        )

        return self.success_response(
            data=AdminUserDetailSerializer(target_user).data,
            message=f"User account status changed to {target_user.status}.",
        )


class AdminUserTutorAssignView(SuccessResponseMixin, APIView):
    """
    POST /api/v1/auth/users/<uuid:user_id>/tutor/
    Assign or unassign an individual tutor for a student.
    """
    permission_classes = [IsTrainingAdminOrAbove]

    def post(self, request, user_id, *args, **kwargs):
        try:
            target_user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            raise NotFound("Student not found.")

        if target_user.role not in [UserRole.STUDENT, UserRole.GUEST]:
            raise ValidationError("Tutors can only be assigned to students or guests.")

        tutor_id = request.data.get("tutor_id")
        if tutor_id:
            try:
                tutor = User.objects.get(id=tutor_id, role=UserRole.TUTOR)
            except User.DoesNotExist:
                raise ValidationError("Selected tutor was not found or is not a registered tutor.")
            target_user.assigned_tutor = tutor
            message = f"Assigned tutor {tutor.full_name or tutor.phone_number} to {target_user.full_name or target_user.phone_number}."
        else:
            target_user.assigned_tutor = None
            message = f"Removed assigned tutor from {target_user.full_name or target_user.phone_number}."

        target_user.save(update_fields=["assigned_tutor", "updated_at"])
        return self.success_response(data=AdminUserListSerializer(target_user).data, message=message)


class AdminUserTuitionUpdateView(SuccessResponseMixin, APIView):
    """
    PATCH /api/v1/auth/users/<uuid:user_id>/tuition/
    Update a student's financial payment status (PAID / CONDITIONAL / UNPAID),
    separate payment method (MOMO / BANK_TRANSFER / SPONSORED), and reference.
    When updated to PAID or CONDITIONAL, confirms cohort seat & Student ID automatically.
    """
    permission_classes = [IsTrainingAdminOrAbove]

    def patch(self, request, user_id, *args, **kwargs):
        from django.db import transaction
        from django.utils import timezone
        from apps.accounts.models.student import (
            StudentProfile,
            TuitionPaymentMethod,
            TuitionPaymentStatus,
        )
        from apps.live_classes.services import CohortService
        from apps.accounts.services.student_service import StudentService

        try:
            target_user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            raise NotFound("Student not found.")

        if target_user.role != UserRole.STUDENT:
            raise ValidationError("Tuition payment status can only be managed for STUDENT accounts.")

        new_status = (request.data.get("tuition_payment_status") or "").strip().upper()
        new_method = (request.data.get("tuition_payment_method") or "").strip().upper() or None
        new_reference = (request.data.get("tuition_payment_reference") or "").strip()

        valid_statuses = {c[0] for c in TuitionPaymentStatus.choices}
        valid_methods = {c[0] for c in TuitionPaymentMethod.choices}

        if new_status not in valid_statuses:
            raise ValidationError(f"Invalid payment status. Must be one of: {', '.join(sorted(valid_statuses))}.")

        if new_method is not None and new_method not in valid_methods:
            raise ValidationError(f"Invalid payment method. Must be one of: {', '.join(sorted(valid_methods))}.")

        if new_status in (TuitionPaymentStatus.PAID, TuitionPaymentStatus.CONDITIONAL) and not new_method:
            raise ValidationError("A payment method (MOMO, BANK_TRANSFER, or SPONSORED) is required when status is PAID or CONDITIONAL.")

        if new_status == TuitionPaymentStatus.UNPAID:
            new_method = None

        with transaction.atomic():
            profile, _ = StudentProfile.objects.select_for_update().get_or_create(user=target_user)
            profile.tuition_payment_status = new_status
            profile.tuition_payment_method = new_method
            profile.tuition_payment_reference = new_reference
            profile.tuition_updated_at = timezone.now()
            profile.tuition_updated_by = request.user
            profile.save(
                update_fields=[
                    "tuition_payment_status",
                    "tuition_payment_method",
                    "tuition_payment_reference",
                    "tuition_updated_at",
                    "tuition_updated_by",
                    "updated_at",
                ]
            )

            if new_status in (TuitionPaymentStatus.PAID, TuitionPaymentStatus.CONDITIONAL):
                CohortService.confirm_reserved_or_enroll_student(target_user)
                if not target_user.student_id:
                    StudentService.assign_student_id(target_user)

        target_user.refresh_from_db()
        logger.info(
            "Admin updated student tuition | student=%s status=%s method=%s ref=%s by=%s",
            str(target_user.id)[:8],
            new_status,
            new_method,
            new_reference[:24],
            str(request.user.id)[:8],
        )
        return self.success_response(
            data=AdminUserListSerializer(target_user).data,
            message=f"Student payment status updated to {new_status}.",
        )
