"""
apps/lms/views/content_views.py
=================================
Module, Lesson, LessonQuestion, and RoadSign API views.

Endpoints:
  GET       /lms/courses/<id>/modules/          → ModuleListView
  POST      /lms/modules/                        → ModuleCreateView
  GET/PATCH /lms/modules/<id>/                   → ModuleDetailView, ModuleUpdateView
  DELETE    /lms/modules/<id>/                   → ModuleDeleteView
  POST      /lms/modules/<id>/publish/           → ModulePublishView
  POST      /lms/modules/<id>/unpublish/         → ModuleUnpublishView
  GET       /lms/modules/<id>/lessons/           → LessonListView
  POST      /lms/lessons/                        → LessonCreateView
  GET/PATCH /lms/lessons/<id>/                   → LessonDetailView, LessonUpdateView
  DELETE    /lms/lessons/<id>/                   → LessonDeleteView
  GET       /lms/lessons/<id>/questions/         → LessonQuestionListView
  POST      /lms/lessons/<id>/questions/         → LessonQuestionAddView
  DELETE    /lms/lessons/<id>/questions/<qid>/   → LessonQuestionRemoveView
  GET/POST  /lms/road-signs/                     → RoadSignListView, RoadSignCreateView
  GET       /lms/road-signs/<id>/                → RoadSignDetailView
  PATCH     /lms/road-signs/<id>/                → RoadSignUpdateView
"""

from rest_framework import generics, permissions
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.views import APIView

from apps.core.mixins import SuccessResponseMixin, SoftDeleteMixin
from apps.accounts.constants import UserRole
from apps.lms.models import (
    Course, Lesson, LessonBookmark, LessonContent, LessonQuestion, Module, QuizQuestion, RoadSign
)
from apps.lms.serializers import (
    LessonContentSerializer,
    LessonContentWriteSerializer,
    LessonDetailSerializer,
    LessonListSerializer,
    LessonQuestionSerializer,
    LessonWriteSerializer,
    ModuleDetailSerializer,
    ModuleListSerializer,
    ModuleWriteSerializer,
    RoadSignSerializer,
)
from apps.lms.services import ContentGateService, CourseService


def _is_content_staff(user) -> bool:
    return user.is_authenticated and user.role in (
        UserRole.TUTOR, UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN
    )


def _is_admin(user) -> bool:
    return user.is_authenticated and (
        user.is_superuser or user.role in (UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN)
    )


def _assert_tutor_can_edit_course(user, course_id) -> None:
    """Admins can edit any course; tutors can only edit courses actively assigned to them."""
    if _is_admin(user):
        return
    if not _is_content_staff(user):
        raise PermissionDenied("Only tutors and administrators can edit course content.")
    from apps.lms.models import TutorCourseAssignment
    if not TutorCourseAssignment.objects.filter(
        tutor=user, course_id=course_id, is_active=True
    ).exists():
        raise PermissionDenied("You are not assigned to edit this course.")


# ===========================================================================
# MODULE VIEWS
# ===========================================================================

class ModuleListView(SuccessResponseMixin, generics.ListAPIView):
    """GET /lms/courses/<course_id>/modules/ — Modules of a course."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = ModuleListSerializer
    ordering           = ["sort_order"]

    def get_queryset(self):
        from django.db.models import Count, Q
        try:
            course = Course.objects.get(pk=self.kwargs["course_id"])
        except Course.DoesNotExist:
            raise NotFound("Course not found.")
        if not course.is_published and not _is_content_staff(self.request.user):
            raise NotFound("Course not found.")
        return (
            ContentGateService.get_visible_modules(course, self.request.user)
            .annotate(_lesson_count=Count("lessons", filter=Q(lessons__is_deleted=False), distinct=True))
        )


class ModuleCreateView(SuccessResponseMixin, generics.CreateAPIView):
    """POST /lms/modules/ — Create a module (Tutor+Admin)."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = ModuleWriteSerializer

    def create(self, request, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can create modules.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        course = serializer.validated_data.get("course")
        if course:
            _assert_tutor_can_edit_course(request.user, course.id)
        module = serializer.save()
        return self.created_response(
            data=ModuleDetailSerializer(module).data,
            message="Module created as draft.",
        )


class ModuleDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """GET /lms/modules/<id>/ — Module with its lessons."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = ModuleDetailSerializer

    def get_object(self):
        try:
            module = Module.objects.select_related("course").get(pk=self.kwargs["pk"])
        except Module.DoesNotExist:
            raise NotFound("Module not found.")
        if not module.is_published and not _is_content_staff(self.request.user):
            raise NotFound("Module not found.")
        user = self.request.user
        if user.is_authenticated and user.role == UserRole.STUDENT:
            from apps.payments.services.payment_service import PaymentService
            if not PaymentService.has_active_tuition(user):
                raise NotFound("Module not found.")
            from apps.lms.models import CohortModuleRelease
            cohort_ids = list(user.enrolled_cohorts.filter(is_active=True).values_list("id", flat=True))
            if not cohort_ids:
                cohort_ids = list(user.enrolled_cohorts.all().values_list("id", flat=True))
            if not cohort_ids:
                raise NotFound("Module not found.")
            is_unlocked = CohortModuleRelease.objects.filter(
                cohort_id__in=cohort_ids,
                module=module,
                is_published=True,
                is_locked=False,
            ).exists()
            if not is_unlocked:
                raise NotFound("Module not found.")
        return module

    def retrieve(self, request, *args, **kwargs):
        return self.success_response(data=self.get_serializer(self.get_object()).data)


class ModuleUpdateView(SuccessResponseMixin, generics.UpdateAPIView):
    """PATCH /lms/modules/<id>/ — Update module (Tutor+Admin)."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = ModuleWriteSerializer
    queryset           = Module.objects.all()
    http_method_names  = ["patch"]

    def update(self, request, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can edit modules.")
        instance = self.get_object()
        _assert_tutor_can_edit_course(request.user, instance.course_id)
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(
            data=ModuleDetailSerializer(serializer.instance).data,
            message="Module updated.",
        )


class ModuleDeleteView(SoftDeleteMixin, SuccessResponseMixin, generics.DestroyAPIView):
    """DELETE /lms/modules/<id>/ — Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    queryset           = Module.objects.all()

    def get_object(self):
        if not _is_admin(self.request.user):
            raise PermissionDenied("Only system administrators can delete modules.")
        return super().get_object()


class ModulePublishView(SuccessResponseMixin, APIView):
    """POST /lms/modules/<id>/publish/ — Admin only."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("Only system administrators can publish modules.")
        try:
            module = Module.objects.get(pk=pk)
        except Module.DoesNotExist:
            raise NotFound("Module not found.")
        try:
            module = CourseService.publish_module(module, published_by=request.user)
        except ValueError as exc:
            raise ValidationError(str(exc))
        return self.success_response(
            data=ModuleDetailSerializer(module).data,
            message=f"Module '{module.title}' is now published.",
        )


class ModuleUnpublishView(SuccessResponseMixin, APIView):
    """POST /lms/modules/<id>/unpublish/ — Admin only."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("Only system administrators can unpublish modules.")
        try:
            module = Module.objects.get(pk=pk)
        except Module.DoesNotExist:
            raise NotFound("Module not found.")
        module.unpublish()
        return self.success_response(
            data={"id": str(module.id), "is_published": False},
            message=f"Module '{module.title}' moved to draft.",
        )


# ===========================================================================
# LESSON VIEWS
# ===========================================================================

class LessonListView(SuccessResponseMixin, generics.ListAPIView):
    """GET /lms/modules/<module_id>/lessons/ — Lessons within a module."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = LessonListSerializer
    ordering           = ["sort_order"]

    def get_queryset(self):
        from django.db.models import Count, Prefetch, Q
        from apps.lms.models import LessonContent
        try:
            module = Module.objects.select_related("course").get(pk=self.kwargs["module_id"])
        except Module.DoesNotExist:
            raise NotFound("Module not found.")
        if not module.is_published and not _is_content_staff(self.request.user):
            raise NotFound("Module not found.")
        return (
            ContentGateService.get_visible_lessons(module, self.request.user)
            .annotate(
                _question_count=Count("lesson_questions", filter=Q(lesson_questions__question__is_active=True), distinct=True),
                _content_count=Count("contents", distinct=True),
            )
            .prefetch_related(
                Prefetch("contents", queryset=LessonContent.objects.only("id", "lesson_id", "content_type"))
            )
        )


class LessonCreateView(SuccessResponseMixin, generics.CreateAPIView):
    """POST /lms/lessons/ — Tutor+Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = LessonWriteSerializer

    def create(self, request, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can create lessons.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        module = serializer.validated_data.get("module")
        if module:
            _assert_tutor_can_edit_course(request.user, module.course_id)
        lesson = serializer.save()
        return self.created_response(
            data=LessonDetailSerializer(lesson).data,
            message="Lesson created.",
        )


class LessonDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """GET /lms/lessons/<id>/ — Retrieve a lesson with access gate."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = LessonDetailSerializer

    def get_object(self):
        try:
            lesson = Lesson.objects.select_related(
                "module__course", "road_sign"
            ).get(pk=self.kwargs["pk"])
        except Lesson.DoesNotExist:
            raise NotFound("Lesson not found.")
        if not ContentGateService.can_access_lesson(self.request.user, lesson):
            raise PermissionDenied("You do not have access to this lesson.")
        return lesson

    def retrieve(self, request, *args, **kwargs):
        return self.success_response(data=self.get_serializer(self.get_object()).data)


class LessonUpdateView(SuccessResponseMixin, generics.UpdateAPIView):
    """PATCH /lms/lessons/<id>/ — Tutor+Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = LessonWriteSerializer
    queryset           = Lesson.objects.all()
    http_method_names  = ["patch"]

    def update(self, request, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can edit lessons.")
        instance = self.get_object()
        _assert_tutor_can_edit_course(request.user, instance.module.course_id)
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(
            data=LessonDetailSerializer(serializer.instance).data,
            message="Lesson updated.",
        )


class LessonDeleteView(SoftDeleteMixin, SuccessResponseMixin, generics.DestroyAPIView):
    """DELETE /lms/lessons/<id>/ — Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    queryset           = Lesson.objects.all()

    def get_object(self):
        if not _is_admin(self.request.user):
            raise PermissionDenied("Only system administrators can delete lessons.")
        return super().get_object()


# ===========================================================================
# LESSON CONTENT VIEWS (Multi-content per lesson)
# ===========================================================================

class LessonContentListCreateView(SuccessResponseMixin, generics.ListCreateAPIView):
    """
    GET  /lms/lessons/<lesson_id>/contents/ — List all contents for a lesson
    POST /lms/lessons/<lesson_id>/contents/ — Create a new content item for a lesson
    """
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        if self.request.method == "POST":
            return LessonContentWriteSerializer
        return LessonContentSerializer

    def get_queryset(self):
        lesson_id = self.kwargs["lesson_id"]
        try:
            lesson = Lesson.objects.get(pk=lesson_id)
        except Lesson.DoesNotExist:
            raise NotFound("Lesson not found.")
        if not ContentGateService.can_access_lesson(self.request.user, lesson):
            raise PermissionDenied("You do not have access to this lesson's content.")
        return LessonContent.objects.filter(lesson=lesson).order_by("sort_order")

    def create(self, request, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can add lesson contents.")
        lesson_id = self.kwargs["lesson_id"]
        try:
            lesson = Lesson.objects.select_related("module").get(pk=lesson_id)
        except Lesson.DoesNotExist:
            raise NotFound("Lesson not found.")
        _assert_tutor_can_edit_course(request.user, lesson.module.course_id)

        data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
        data["lesson"] = lesson.id
        if "sort_order" not in data or not data["sort_order"]:
            last_order = LessonContent.objects.filter(lesson=lesson).count()
            data["sort_order"] = last_order + 1

        serializer = LessonContentWriteSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        content_item = serializer.save()
        return self.created_response(
            data=LessonContentSerializer(content_item).data,
            message="Content added to lesson.",
        )


class LessonContentDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """GET /lms/contents/<pk>/ — Retrieve single content item."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = LessonContentSerializer
    queryset           = LessonContent.objects.select_related("lesson")

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        if not ContentGateService.can_access_lesson(request.user, instance.lesson):
            raise PermissionDenied("You do not have access to this content.")
        return self.success_response(data=self.get_serializer(instance).data)


class LessonContentUpdateView(SuccessResponseMixin, generics.UpdateAPIView):
    """PATCH/PUT /lms/contents/<pk>/edit/ — Tutor+Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = LessonContentWriteSerializer
    queryset           = LessonContent.objects.select_related("lesson")
    http_method_names  = ["patch", "put"]

    def update(self, request, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can edit lesson contents.")
        instance = self.get_object()
        _assert_tutor_can_edit_course(request.user, instance.lesson.module.course_id)
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(
            data=LessonContentSerializer(serializer.instance).data,
            message="Lesson content updated.",
        )


class LessonContentDeleteView(SoftDeleteMixin, SuccessResponseMixin, generics.DestroyAPIView):
    """DELETE /lms/contents/<pk>/delete/ — Tutor+Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    queryset           = LessonContent.objects.all()

    def get_object(self):
        if not _is_content_staff(self.request.user):
            raise PermissionDenied("Only tutors and administrators can remove lesson contents.")
        obj = super().get_object()
        _assert_tutor_can_edit_course(self.request.user, obj.lesson.module.course_id)
        return obj


class LessonContentReorderView(SuccessResponseMixin, APIView):
    """
    POST /lms/lessons/<lesson_id>/contents/reorder/
    Payload: { "content_ids": ["uuid1", "uuid2", ...] }
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, lesson_id):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can reorder lesson contents.")
        try:
            lesson = Lesson.objects.select_related("module").get(pk=lesson_id)
        except Lesson.DoesNotExist:
            raise NotFound("Lesson not found.")
        _assert_tutor_can_edit_course(request.user, lesson.module.course_id)

        content_ids = request.data.get("content_ids", [])
        if not isinstance(content_ids, list):
            raise ValidationError({"content_ids": "Must be a list of content IDs."})

        for order, cid in enumerate(content_ids, start=1):
            LessonContent.objects.filter(id=cid, lesson=lesson).update(sort_order=order)

        updated_contents = LessonContent.objects.filter(lesson=lesson).order_by("sort_order")
        return self.success_response(
            data=LessonContentSerializer(updated_contents, many=True).data,
            message="Lesson contents reordered.",
        )



# ===========================================================================
# LESSON QUESTION VIEWS (quiz management)
# ===========================================================================

class LessonQuestionListView(SuccessResponseMixin, generics.ListAPIView):
    """GET /lms/lessons/<lesson_id>/questions/ — Questions in a quiz lesson."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = LessonQuestionSerializer
    ordering           = ["sort_order"]

    def get_queryset(self):
        user = self.request.user
        if user.role not in (
            UserRole.STUDENT, UserRole.TUTOR, UserRole.TRAINING_ADMIN, UserRole.SYSTEM_ADMIN
        ) and not user.is_superuser:
            raise PermissionDenied("Quiz questions require a student or staff account.")
        try:
            lesson = Lesson.objects.select_related("module__course").get(pk=self.kwargs["lesson_id"])
        except Lesson.DoesNotExist:
            raise NotFound("Lesson not found.")
        if not ContentGateService.can_access_lesson(user, lesson):
            raise PermissionDenied("You do not have access to this lesson's questions.")
        return LessonQuestion.objects.filter(
            lesson=lesson,
            question__is_active=True,
        ).select_related("question__road_sign").order_by("sort_order")


class LessonQuestionAddView(SuccessResponseMixin, APIView):
    """POST /lms/lessons/<lesson_id>/questions/ — Add question to quiz (Tutor+Admin)."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, lesson_id, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can manage quiz questions.")
        try:
            lesson = Lesson.objects.select_related("module").get(pk=lesson_id, lesson_type="QUIZ")
        except Lesson.DoesNotExist:
            raise NotFound("Quiz lesson not found.")
        _assert_tutor_can_edit_course(request.user, lesson.module.course_id)
        question_id = request.data.get("question_id")
        if not question_id:
            raise ValidationError({"question_id": "This field is required."})
        try:
            question = QuizQuestion.objects.get(pk=question_id)
        except QuizQuestion.DoesNotExist:
            raise NotFound("Question not found.")
        lq, created = LessonQuestion.objects.get_or_create(
            lesson=lesson,
            question=question,
            defaults={"sort_order": lesson.lesson_questions.count() + 1},
        )
        if not created:
            raise ValidationError("This question is already in the lesson.")
        return self.created_response(
            data=LessonQuestionSerializer(lq, context={"request": request}).data,
            message="Question added to lesson.",
        )


class LessonQuestionRemoveView(SuccessResponseMixin, APIView):
    """DELETE /lms/lessons/<lesson_id>/questions/<question_id>/ — Tutor+Admin."""
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request, lesson_id, question_id, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can remove quiz questions.")
        try:
            lq = LessonQuestion.objects.select_related("lesson__module").get(
                lesson_id=lesson_id, question_id=question_id
            )
        except LessonQuestion.DoesNotExist:
            raise NotFound("Question not found in this lesson.")
        _assert_tutor_can_edit_course(request.user, lq.lesson.module.course_id)
        lq.hard_delete()
        return self.no_content_response()


# ===========================================================================
# ROAD SIGN VIEWS
# ===========================================================================

class RoadSignListView(SuccessResponseMixin, generics.ListAPIView):
    """GET /lms/road-signs/ — Reference browser for all active road signs."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = RoadSignSerializer
    filterset_fields   = ["category", "is_active"]
    search_fields      = ["name", "sign_code", "description"]
    ordering_fields    = ["category", "name"]
    ordering           = ["category", "name"]

    def get_queryset(self):
        return RoadSign.objects.filter(is_active=True)


class RoadSignDetailView(SuccessResponseMixin, generics.RetrieveAPIView):
    """GET /lms/road-signs/<id>/ — Single road sign detail."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = RoadSignSerializer
    queryset           = RoadSign.objects.filter(is_active=True)


class RoadSignCreateView(SuccessResponseMixin, generics.CreateAPIView):
    """POST /lms/road-signs/ — Tutor+Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = RoadSignSerializer

    def create(self, request, *args, **kwargs):
        if not _is_content_staff(request.user):
            raise PermissionDenied("Only tutors and administrators can add road signs.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.created_response(data=serializer.data, message="Road sign added.")


class RoadSignUpdateView(SuccessResponseMixin, generics.UpdateAPIView):
    """PATCH /lms/road-signs/<id>/ — Admin only."""
    permission_classes = [permissions.IsAuthenticated]
    serializer_class   = RoadSignSerializer
    queryset           = RoadSign.objects.all()
    http_method_names  = ["patch"]

    def update(self, request, *args, **kwargs):
        if not _is_admin(request.user):
            raise PermissionDenied("Only system administrators can edit road signs.")
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.success_response(data=serializer.data, message="Road sign updated.")
