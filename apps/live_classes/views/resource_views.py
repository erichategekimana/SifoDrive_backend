from rest_framework import generics
from rest_framework.exceptions import ValidationError

from apps.core.mixins import SuccessResponseMixin
from apps.core.permissions import (
    IsStudentOrStaff,
    IsTutorOrTrainingAdmin,
)
from apps.live_classes.models import ClassResource, LiveClass
from apps.live_classes.serializers import (
    ClassResourceCreateSerializer,
    ClassResourceSerializer,
)
from apps.live_classes.services import LiveClassService
from apps.live_classes.views.class_views import _assert_tutor_can_access_live_class


class ClassResourceListCreateView(SuccessResponseMixin, generics.ListCreateAPIView):
    """
    GET: List supplementary materials for a live class.
    POST: Upload slide deck / add link (Tutor, Training Admin, System Admin).
    """

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsTutorOrTrainingAdmin()]
        return [IsStudentOrStaff()]

    def get_serializer_class(self):
        if self.request.method == "POST":
            return ClassResourceCreateSerializer
        return ClassResourceSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from apps.accounts.constants import UserRole
        from apps.payments.services.payment_service import PaymentService

        live_class = LiveClass.objects.select_related("cohort").filter(pk=self.kwargs["pk"]).first()
        if not live_class:
            return ClassResource.objects.none()

        user = self.request.user
        if user.role == UserRole.TUTOR:
            _assert_tutor_can_access_live_class(user, live_class)
        elif user.role == UserRole.STUDENT:
            if not PaymentService.has_active_tuition(user):
                raise PermissionDenied("Please complete tuition payment to access class resources.")
            if not live_class.is_published:
                raise PermissionDenied("This class is not published.")
            if live_class.cohort_id and not user.enrolled_cohorts.filter(id=live_class.cohort_id).exists():
                raise PermissionDenied("You are not enrolled in this class cohort.")
        elif not (user.is_superuser or user.role in (UserRole.SYSTEM_ADMIN, UserRole.TRAINING_ADMIN, UserRole.BOARD_REVIEWER)):
            raise PermissionDenied("You do not have permission to view class resources.")

        return ClassResource.objects.filter(live_class_id=self.kwargs["pk"]).select_related("uploaded_by")

    def perform_create(self, serializer):
        try:
            live_class = LiveClass.objects.get(pk=self.kwargs["pk"])
        except LiveClass.DoesNotExist:
            raise ValidationError("Live class not found.")

        _assert_tutor_can_access_live_class(self.request.user, live_class)

        resource = LiveClassService.add_resource(
            live_class=live_class,
            title=serializer.validated_data["title"],
            file=serializer.validated_data.get("file"),
            external_link=serializer.validated_data.get("external_link", ""),
            description=serializer.validated_data.get("description", ""),
            uploaded_by=self.request.user,
        )
        serializer.instance = resource


class ClassResourceDetailView(SuccessResponseMixin, generics.DestroyAPIView):
    """DELETE: Remove an uploaded class resource (Tutor, Training Admin, Admin)."""

    permission_classes = [IsTutorOrTrainingAdmin]
    queryset = ClassResource.objects.select_related("live_class", "live_class__cohort")

    def get_object(self):
        obj = super().get_object()
        _assert_tutor_can_access_live_class(self.request.user, obj.live_class)
        return obj
