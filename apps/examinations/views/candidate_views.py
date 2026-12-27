"""
apps/examinations/views/candidate_views.py
==========================================
Candidate-facing API Views for:
  1. Enrolled Students taking scheduled proctored exams (single-attempt, 20-min countdown, proctoring telemetry).
  2. Guest & Public candidates purchasing mock exams via MoMo, consuming credits, and getting instant auto-graded results.
  3. Post-submission answer and explanation review for all candidates.
"""

import hmac as _hmac
import logging
from datetime import datetime, timedelta
from typing import Any, Dict
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils.decorators import method_decorator
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView

from apps.core.permissions import HasAcceptedPrivacyPolicy, IsStudent, IsSystemAdmin
from apps.examinations.models import ExamSession, ExamSessionStatus

from apps.accounts.models.otp import OTPVerification
from apps.core.utils import OTPUtils, normalize_phone_number
from apps.notifications.tasks import send_otp_sms_task

from apps.core.mixins import SuccessResponseMixin
from apps.examinations.serializers import (
    BuyExamPackageSerializer,
    CandidateSessionResultSerializer,
    CandidateSessionStateSerializer,
    ProctorEventInputSerializer,
    RecordAnswerSerializer,
    StartStudentExamSerializer,
)
from apps.examinations.services import (
    ExamCreditService,
    ExamEngineService,
    ExamService,
)

logger = logging.getLogger(__name__)

STAFF_ROLES = ("SYSTEM_ADMIN", "ADMIN", "SUPERADMIN", "BOARD_REVIEWER", "HEAD_OF_TRAINING", "TRAINING_ADMIN")


def _request_meta(request) -> Dict[str, str]:
    """Client network/device context captured server-side for proctoring."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = (forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")) or ""
    return {
        "ip": ip,
        "user_agent": request.META.get("HTTP_USER_AGENT", ""),
        "device_fingerprint": request.META.get("HTTP_X_DEVICE_FINGERPRINT", ""),
    }


def _results_visible(session: Dict[str, Any], request=None) -> bool:
    """
    Score, pass/fail and the answer key are only revealed once the result is PUBLISHED
    (public/guest exams publish instantly; student exams only after the full review pipeline).
    Platform staff may always view them.
    """
    user = getattr(request, "user", None)
    if user and user.is_authenticated and (
        user.is_staff or getattr(user, "is_superuser", False) or getattr(user, "role", "") in STAFF_ROLES
    ):
        return True
    return session.get("status") == ExamSessionStatus.PUBLISHED


def _format_active_session(session: Dict[str, Any]) -> Dict[str, Any]:
    """Formats active exam session for the runner interface without leaking answer keys."""
    now = timezone.now()
    expires_at_str = session.get("expires_at", "")
    time_remaining = 0
    if expires_at_str:
        try:
            expires_at = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
            time_remaining = max(0, int((expires_at - now).total_seconds()))
        except Exception:
            time_remaining = 0

    session_questions = session.get("session_questions", [])
    formatted_questions = []
    answered_count = 0

    for q in session_questions:
        frozen = q.get("frozen_data", {})
        selected = q.get("selected_option", "")
        if selected:
            answered_count += 1

        formatted_questions.append({
            "sequence_number": q.get("sequence_number"),
            "selected_option": selected,
            "answered_at": q.get("answered_at"),
            "id": str(frozen.get("id", q.get("sequence_number"))),
            "question_number": frozen.get("question_number", q.get("sequence_number")),
            "domain": frozen.get("domain", "GENERAL"),
            "question_text": frozen.get("question_text", ""),
            "question_text_kinyarwanda": frozen.get("question_text_kinyarwanda", ""),
            "question_text_french": frozen.get("question_text_french", ""),
            "option_a": frozen.get("option_a", ""),
            "option_b": frozen.get("option_b", ""),
            "option_c": frozen.get("option_c", ""),
            "option_d": frozen.get("option_d", ""),
            "option_a_kinyarwanda": frozen.get("option_a_kinyarwanda", ""),
            "option_b_kinyarwanda": frozen.get("option_b_kinyarwanda", ""),
            "option_c_kinyarwanda": frozen.get("option_c_kinyarwanda", ""),
            "option_d_kinyarwanda": frozen.get("option_d_kinyarwanda", ""),
            "option_a_french": frozen.get("option_a_french", ""),
            "option_b_french": frozen.get("option_b_french", ""),
            "option_c_french": frozen.get("option_c_french", ""),
            "option_d_french": frozen.get("option_d_french", ""),
            "image": frozen.get("image"),
        })

    # Retrieve exam title if available
    exam_title = "Traffic Examination"
    exam_id = session.get("exam_id")
    if exam_id:
        exam = ExamService.get_exam(str(exam_id))
        if exam:
            exam_title = exam.get("title", exam_title)

    session_token = session.get("session_token")
    if not session_token:
        session_token = ExamEngineService.generate_session_token(
            session.get("id"), str(session.get("student_id") or "")
        )

    return {
        "id": session.get("id"),
        "session_token": session_token,
        "exam_id": exam_id,
        "exam_title": exam_title,
        "track": session.get("track", "STUDENT"),
        "status": session.get("status", "ACTIVE"),
        "started_at": session.get("started_at"),
        "expires_at": session.get("expires_at"),
        "duration_minutes": session.get("duration_minutes", 20),
        "time_remaining_seconds": time_remaining,
        "total_questions": len(formatted_questions),
        "answered_count": answered_count,
        "violation_count": session.get("violation_count", 0),
        "questions": formatted_questions,
    }


def _format_results_session(session: Dict[str, Any], reveal: bool = True) -> Dict[str, Any]:
    """
    Formats a completed exam session. With ``reveal=False`` (result not yet published) the score,
    pass/fail, answer key and explanations are withheld and only the review status is returned.
    """
    session_questions = session.get("session_questions", []) if reveal else []
    formatted_questions = []

    for q in session_questions:
        frozen = q.get("frozen_data", {})
        formatted_questions.append({
            "sequence_number": q.get("sequence_number"),
            "selected_option": q.get("selected_option", ""),
            "answered_at": q.get("answered_at"),
            "id": str(frozen.get("id", q.get("sequence_number"))),
            "question_number": frozen.get("question_number", q.get("sequence_number")),
            "domain": frozen.get("domain", "GENERAL"),
            "question_text": frozen.get("question_text", ""),
            "question_text_kinyarwanda": frozen.get("question_text_kinyarwanda", ""),
            "question_text_french": frozen.get("question_text_french", ""),
            "option_a": frozen.get("option_a", ""),
            "option_b": frozen.get("option_b", ""),
            "option_c": frozen.get("option_c", ""),
            "option_d": frozen.get("option_d", ""),
            "option_a_kinyarwanda": frozen.get("option_a_kinyarwanda", ""),
            "option_b_kinyarwanda": frozen.get("option_b_kinyarwanda", ""),
            "option_c_kinyarwanda": frozen.get("option_c_kinyarwanda", ""),
            "option_d_kinyarwanda": frozen.get("option_d_kinyarwanda", ""),
            "option_a_french": frozen.get("option_a_french", ""),
            "option_b_french": frozen.get("option_b_french", ""),
            "option_c_french": frozen.get("option_c_french", ""),
            "option_d_french": frozen.get("option_d_french", ""),
            "image": frozen.get("image"),
            "correct_option": (frozen.get("correct_option") or "A").strip().upper(),
            "is_correct": q.get("is_correct"),
            "explanation": frozen.get("explanation", ""),
            "explanation_kinyarwanda": frozen.get("explanation_kinyarwanda", ""),
            "explanation_french": frozen.get("explanation_french", ""),
        })

    exam_title = "Traffic Examination"
    exam_id = session.get("exam_id")
    if exam_id:
        exam = ExamService.get_exam(str(exam_id))
        if exam:
            exam_title = exam.get("title", exam_title)

    cand_phone = str(session.get("candidate_phone") or session.get("student_id") or "")
    cand_name = session.get("student_name")
    if not cand_name or cand_name == "Candidate" or cand_name == cand_phone:
        cand_name = ExamCreditService.get_candidate_name(cand_phone) or "Candidate"

    session_token = session.get("session_token")
    if not session_token:
        session_token = ExamEngineService.generate_session_token(
            session.get("id"), str(session.get("student_id") or "")
        )

    return {
        "id": session.get("id"),
        "session_token": session_token,
        "candidate_name": cand_name,
        "candidate_phone": cand_phone,
        "exam_id": exam_id,
        "exam_title": exam_title,
        "track": session.get("track", "STUDENT"),
        "status": session.get("status"),
        "started_at": session.get("started_at"),
        "submitted_at": session.get("submitted_at"),
        "duration_minutes": session.get("duration_minutes", 20),
        "score": session.get("score") if reveal else None,
        "total_questions": session.get("total_questions", 20),
        "passing_score": session.get("passing_score", 12),
        "passed": session.get("passed") if reveal else None,
        "violation_count": session.get("violation_count", 0),
        "results_available": reveal,
        "questions": formatted_questions,
    }


def _is_session_authorized(request, session: Dict[str, Any]) -> bool:
    """
    Validates whether the incoming request is authorized to interact with the given exam session.
    Allowed principals:
      1. Platform Staff, Superuser, Admin, Board Reviewer, or Head of Training.
      2. Authenticated student whose user.id or phone_number matches session.student_id.
      3. Possessor of a valid cryptographic session_token (via X-Exam-Token header, Bearer token, or query param).
    """
    if not session:
        return False

    user = request.user
    if user and user.is_authenticated:
        if user.is_staff or getattr(user, "is_superuser", False) or getattr(user, "role", "") in (
            "SYSTEM_ADMIN", "ADMIN", "SUPERADMIN", "BOARD_REVIEWER", "HEAD_OF_TRAINING", "TRAINING_ADMIN"
        ):
            return True
        student_id = str(session.get("student_id") or "")
        if str(user.id) == student_id or getattr(user, "phone_number", None) == student_id:
            return True
        if session.get("user_id") and str(user.id) == str(session.get("user_id")):
            return True

    # Check for session token in headers, query params, or body
    token = request.META.get("HTTP_X_EXAM_TOKEN")
    if not token:
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if not token:
        token = request.query_params.get("token") or request.query_params.get("session_token")
    if not token and hasattr(request, "data") and isinstance(request.data, dict):
        token = request.data.get("token") or request.data.get("session_token")

    if token and ExamEngineService.verify_session_token(token, str(session.get("id"))):
        return True

    # 4. Check candidate access token matching the session
    session_student = str(session.get("student_id") or "")
    cand_token = request.META.get("HTTP_X_CANDIDATE_TOKEN")
    if cand_token and session_student and ExamCreditService.verify_candidate_access_token(cand_token, session_student):
        return True

    return False


def _extract_candidate_token(request):
    token = request.META.get("HTTP_X_CANDIDATE_TOKEN")
    if not token:
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if not token:
        token = request.query_params.get("token") or request.query_params.get("access_token")
    if not token and hasattr(request, "data") and isinstance(request.data, dict):
        token = request.data.get("access_token") or request.data.get("token")
    return token


def _is_candidate_authorized(request, phone: str) -> bool:
    """
    Validates whether the incoming request is authorized to manage or spend credits for a candidate phone.
    Allowed principals:
      1. Platform Staff, Superuser, or Admin.
      2. Authenticated user matching the phone number.
      3. Possessor of a valid cryptographic candidate access_token (issued upon OTP verification or MoMo payment).
    """
    clean_phone = ExamCreditService.normalize_identifier(phone)
    if not clean_phone:
        return False

    user = request.user
    if user and user.is_authenticated:
        user_phone = ExamCreditService.normalize_identifier(getattr(user, "phone_number", "") or str(user.id))
        if clean_phone == user_phone or clean_phone[-9:] == user_phone[-9:]:
            return True
        if user.is_staff or getattr(user, "is_superuser", False) or getattr(user, "role", "") in (
            "SYSTEM_ADMIN", "ADMIN", "SUPERADMIN"
        ):
            return True

    token = _extract_candidate_token(request)

    if token and ExamCreditService.verify_candidate_access_token(token, clean_phone):
        return True

    return False


# ──────────────────────────────────────────────────────────────────────────────
# Student Scheduled Examination Endpoints
# ──────────────────────────────────────────────────────────────────────────────

class StudentIdentityVerifyView(SuccessResponseMixin, APIView):
    """Validates candidate identity / ID card snapshot clarity, lighting, and structure."""
    permission_classes = [IsAuthenticated, IsStudent]

    def post(self, request):
        img = (request.data.get("selfie_image") or "").strip()
        ok, err_msg, metrics = _validate_identity_photo(img)
        if not ok:
            return self.error_response(
                code="INVALID_IDENTITY_PHOTO",
                message=err_msg,
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return self.success_response(
            data={"valid": True, "metrics": metrics},
            message="Identity photo verified.",
        )


def _validate_identity_photo(raw_data: str):
    """Validate identity / ID photo for resolution, lighting, sharpness, and structured regions."""
    import base64
    from io import BytesIO
    from PIL import Image, ImageFilter, ImageStat

    if not raw_data:
        return False, "Identity photo is required.", {}
    b64 = raw_data.split(",", 1)[1] if "," in raw_data else raw_data
    # Reject oversized payloads (> ~3 MB decoded) before base64 decoding to protect worker RAM
    if len(b64) > 4 * 1024 * 1024:
        return False, "Image file is too large. Please capture a smaller photo.", {}
    try:
        decoded = base64.b64decode(b64, validate=True)
        with Image.open(BytesIO(decoded)) as img:
            img = img.convert("RGB")
            w, h = img.size
            if w < 320 or h < 240:
                return False, "Image resolution is too low. Move closer to the camera.", {}
            # Downscale large captures before edge detection to keep CPU latency low
            if w > 640 or h > 480:
                img.thumbnail((640, 480))
                w, h = img.size
            gray = img.convert("L")
            stat = ImageStat.Stat(gray)
            mean_luma = stat.mean[0]
            luma_std = stat.stddev[0]
            if mean_luma < 25:
                return False, "Image is too dark or camera is covered. Improve lighting and uncover your camera.", {}
            if mean_luma > 245:
                return False, "Image is overexposed. Reduce glare and try again.", {}
            if luma_std < 12:
                return False, "Image lacks detail or is blank. Hold your face/ID clearly in the frame.", {}

            edges = gray.filter(ImageFilter.FIND_EDGES)
            edge_stat = ImageStat.Stat(edges)
            edge_mean = edge_stat.mean[0]
            edge_std = edge_stat.stddev[0]
            if edge_mean < 3.5 or edge_std < 6.0:
                return False, "Image is blurry or out of focus. Hold steady so photo, names, and numbers are clear.", {}

            # Check 3x2 grid edge distribution for basic document/subject structure
            active_cells = 0
            cw, ch = w // 3, h // 2
            for row in range(2):
                for col in range(3):
                    cell = edges.crop((col * cw, row * ch, (col + 1) * cw, (row + 1) * ch))
                    if ImageStat.Stat(cell).mean[0] >= 2.5:
                        active_cells += 1
            if active_cells < 2:
                return False, "ID card or face is not clearly visible. Center it in the frame and try again.", {}

            return True, "", {"brightness": round(mean_luma, 1), "sharpness": round(edge_mean, 1), "cells": active_cells}
    except Exception:
        return False, "Invalid image data. Please capture a clear photo.", {}


class StudentExamListView(SuccessResponseMixin, APIView):
    """Lists official scheduled exams available to the authenticated student."""
    permission_classes = [IsAuthenticated, IsStudent]

    def get(self, request):
        exams = ExamEngineService.list_student_available_exams(request.user)
        return self.success_response(
            data=exams,
            message="Available examinations retrieved successfully.",
        )


class StudentExamStartView(SuccessResponseMixin, APIView):
    """
    Initiates or resumes a student's scheduled examination attempt.
    Enforces exactly 1 attempt per window policy.
    """
    permission_classes = [IsAuthenticated, IsStudent, HasAcceptedPrivacyPolicy]

    def post(self, request, exam_id):
        serializer = StartStudentExamSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        exam = ExamService.get_exam(str(exam_id))
        if not exam:
            return self.error_response(
                code="EXAM_NOT_FOUND",
                message="Scheduled examination window not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        if exam.get("exam_type") != "STUDENT" or not exam.get("is_published") or exam.get("status") != "PUBLISHED":
            return self.error_response(
                code="EXAM_NOT_AVAILABLE",
                message="This examination is not available.",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        today = timezone.now().date()
        active_cohorts = (
            request.user.enrolled_cohorts.filter(is_active=True)
            .exclude(status="ended")
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        )
        enrolled = {str(c.id) for c in active_cohorts}
        if not enrolled or (exam.get("cohort_id") and str(exam["cohort_id"]) not in enrolled):
            return self.error_response(
                code="NOT_ENROLLED",
                message="You are not enrolled in an active cohort for this examination.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        from apps.accounts.services.student_service import StudentService
        elig = StudentService.check_exam_eligibility(request.user)
        if not elig.get("eligible"):
            return self.error_response(
                code="EXAM_INELIGIBLE",
                message="You do not meet the requirements to sit this official examination.",
                details={"reasons": elig.get("reasons", [])},
                status_code=status.HTTP_403_FORBIDDEN,
            )

        student_id = str(request.user.id)
        existing_attempt = ExamEngineService.get_student_attempt_for_exam(student_id, str(exam_id))

        if existing_attempt:
            # Check if active and not expired
            if existing_attempt.get("status") == "ACTIVE":
                now = timezone.now()
                expires_at_str = existing_attempt.get("expires_at", "")
                if expires_at_str:
                    try:
                        exp = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
                        if now <= exp:
                            # Resume active session
                            formatted = _format_active_session(existing_attempt)
                            return self.success_response(
                                data=formatted,
                                message="Resumed active examination session.",
                            )
                        else:
                            # Expired -> Auto grade
                            ExamEngineService.grade_session(existing_attempt["id"])
                    except Exception:
                        pass

            # If already completed or expired
            return self.error_response(
                code="ATTEMPT_LIMIT_REACHED",
                message="You have already completed your 1 permitted attempt for this examination window.",
                details={"attempt_id": existing_attempt.get("id"), "status": existing_attempt.get("status")},
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # Check window dates
        now = timezone.now()
        open_date_str = exam.get("open_date")
        closing_date_str = exam.get("closing_date")

        if open_date_str:
            try:
                open_dt = datetime.fromisoformat(open_date_str.replace("Z", "+00:00"))
            except ValueError:
                return self.error_response(
                    code="EXAM_INVALID_WINDOW",
                    message="Examination schedule window is invalid.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            if now < open_dt:
                return self.error_response(
                    code="EXAM_NOT_OPEN",
                    message="This examination window has not opened yet.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        if closing_date_str or exam.get("due_date"):
            close_candidates = []
            for raw_dt in (closing_date_str, exam.get("due_date")):
                if not raw_dt:
                    continue
                try:
                    close_candidates.append(datetime.fromisoformat(raw_dt.replace("Z", "+00:00")))
                except ValueError:
                    return self.error_response(
                        code="EXAM_INVALID_WINDOW",
                        message="Examination schedule window is invalid.",
                        status_code=status.HTTP_400_BAD_REQUEST,
                    )
            if close_candidates and now > min(close_candidates):
                return self.error_response(
                    code="EXAM_CLOSED",
                    message="This examination window is closed.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        from django.db import transaction
        from apps.accounts.models import User
        if not (data.get("selfie_image") or "").strip():
            return self.error_response(
                code="SELFIE_REQUIRED",
                message="An identity verification selfie is required to start a proctored examination.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        ok_id, err_id, _ = _validate_identity_photo(data.get("selfie_image", ""))
        if not ok_id:
            return self.error_response(
                code="INVALID_IDENTITY_PHOTO",
                message=err_id,
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        with transaction.atomic():
            list(User.objects.select_for_update().filter(pk=request.user.pk).values_list("pk", flat=True))
            locked_attempt = ExamEngineService.get_student_attempt_for_exam(student_id, str(exam_id))
            if locked_attempt:
                return self.error_response(
                    code="ATTEMPT_LIMIT_REACHED",
                    message="You have already completed your 1 permitted attempt for this examination window.",
                    details={"attempt_id": locked_attempt.get("id"), "status": locked_attempt.get("status")},
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            # Create new 20-min session with 20 randomly pulled domain questions
            session = ExamEngineService.start_exam_session(
                student=request.user,
                exam_id=str(exam_id),
                track="STUDENT",
                duration_minutes=20,
                request_meta=_request_meta(request),
            )

        # Record pre-flight selfie and diagnostics
        selfie = data.get("selfie_image")
        checks = data.get("preflight_checks")
        if selfie or checks:
            ExamEngineService.record_preflight_identity(
                session_id=session["id"],
                selfie_image=selfie,
                preflight_checks=checks,
            )

        formatted = _format_active_session(session)
        formatted["launch_token"] = ExamEngineService.generate_launch_token(str(session.get("id")))
        return self.success_response(
            data=formatted,
            message="Official examination started. Timer has begun (20 minutes).",
            status_code=status.HTTP_201_CREATED,
        )


# ──────────────────────────────────────────────────────────────────────────────
# Candidate Session Execution Endpoints (Student, Guest & Public)
# ──────────────────────────────────────────────────────────────────────────────

class CandidateSessionDetailView(SuccessResponseMixin, APIView):
    """Fetches candidate session state (active runner or graded results)."""
    permission_classes = [AllowAny]

    def get(self, request, session_id):
        session = ExamEngineService.get_session(str(session_id))
        if not session:
            return self.error_response(
                code="SESSION_NOT_FOUND",
                message="Examination session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        claimed_token = None
        if not _is_session_authorized(request, session):
            raw_token = (
                request.META.get("HTTP_X_EXAM_TOKEN")
                or request.query_params.get("token")
                or request.query_params.get("session_token")
            )
            claimed_token = ExamEngineService.claim_launch_token(raw_token, str(session_id)) if raw_token else None
            if not claimed_token:
                return self.error_response(
                    code="SESSION_UNAUTHORIZED",
                    message="Unauthorized access to this examination session. Session verification token is required.",
                    status_code=status.HTTP_401_UNAUTHORIZED,
                )
            session = ExamEngineService.get_session(str(session_id)) or session

        # Check if active session expired (never mutate DB inside GET)
        is_expired = False
        if session.get("status") == "ACTIVE":
            now = timezone.now()
            expires_at_str = session.get("expires_at", "")
            if expires_at_str:
                try:
                    exp = datetime.fromisoformat(expires_at_str.replace("Z", "+00:00"))
                    if now > exp:
                        is_expired = True
                except Exception:
                    pass

        # An ACTIVE session never exposes results or the answer key, whatever the query string says.
        if is_expired:
            formatted = _format_results_session(session, reveal=False)
            formatted["status"] = "EXPIRED"
        elif session.get("status") != ExamSessionStatus.ACTIVE:
            formatted = _format_results_session(session, reveal=_results_visible(session, request))
        else:
            formatted = _format_active_session(session)
            if claimed_token:
                formatted["session_token"] = claimed_token

        return self.success_response(
            data=formatted,
            message="Examination session retrieved.",
        )


class CandidateSessionAnswerView(SuccessResponseMixin, APIView):
    """Records an answer during an active exam attempt."""
    permission_classes = [AllowAny]

    def post(self, request, session_id):
        session = ExamEngineService.get_session(str(session_id))
        if not session:
            return self.error_response(
                code="SESSION_NOT_FOUND",
                message="Examination session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        if not _is_session_authorized(request, session):
            return self.error_response(
                code="SESSION_UNAUTHORIZED",
                message="Unauthorized to submit answers for this examination session.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        serializer = RecordAnswerSerializer(data=request.data)
        if not serializer.is_valid():
            return self.error_response(
                code="VALIDATION_ERROR",
                message="Invalid answer submission.",
                details=serializer.errors,
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        seq = serializer.validated_data["sequence_number"]
        opt = serializer.validated_data["selected_option"]

        try:
            target_q = ExamEngineService.record_answer(
                session_id=str(session_id),
                sequence_number=seq,
                selected_option=opt,
            )
            return self.success_response(
                data={
                    "sequence_number": target_q.get("sequence_number"),
                    "selected_option": target_q.get("selected_option"),
                    "answered_at": target_q.get("answered_at"),
                },
                message=f"Answer recorded for question #{seq}.",
            )
        except ValueError as err:
            return self.error_response(
                code="ANSWER_ERROR",
                message=str(err),
                status_code=status.HTTP_400_BAD_REQUEST,
            )


class CandidateSessionProctorEventView(SuccessResponseMixin, APIView):
    """Logs proctoring telemetry (tab switches, webcam snapshots, mic anomalies)."""
    permission_classes = [AllowAny]

    def post(self, request, session_id):
        session = ExamEngineService.get_session(str(session_id))
        if not session:
            return self.error_response(
                code="SESSION_NOT_FOUND",
                message="Examination session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        if not _is_session_authorized(request, session):
            return self.error_response(
                code="SESSION_UNAUTHORIZED",
                message="Unauthorized to log proctoring telemetry for this examination session.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        serializer = ProctorEventInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        raw_meta = data.get("metadata", {})
        if isinstance(raw_meta, str):
            import json
            try:
                raw_meta = json.loads(raw_meta)
            except Exception:
                raw_meta = {}

        try:
            event = ExamEngineService.record_proctoring_event(
                session_id=str(session_id),
                event_type=data["event_type"],
                snapshot_image=data.get("snapshot_image", ""),
                media_file=data.get("media_file"),
                metadata=raw_meta if isinstance(raw_meta, dict) else {},
                request_meta=_request_meta(request),
            )
            return self.success_response(
                data=event,
                message="Proctoring event logged.",
                status_code=status.HTTP_201_CREATED,
            )
        except ValueError as err:
            return self.error_response(
                code="PROCTOR_ERROR",
                message=str(err),
                status_code=status.HTTP_400_BAD_REQUEST,
            )


class CandidateSessionSubmitView(SuccessResponseMixin, APIView):
    """Submits the exam, calculates auto-grade, and transitions status."""
    permission_classes = [AllowAny]

    def post(self, request, session_id):
        session = ExamEngineService.get_session(str(session_id))
        if not session:
            return self.error_response(
                code="SESSION_NOT_FOUND",
                message="Examination session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        if not _is_session_authorized(request, session):
            return self.error_response(
                code="SESSION_UNAUTHORIZED",
                message="Unauthorized to submit this examination session.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            graded = ExamEngineService.grade_session(str(session_id))
            formatted = _format_results_session(graded, reveal=_results_visible(graded, request))
            return self.success_response(
                data=formatted,
                message="Examination successfully submitted." if not formatted["results_available"]
                else "Examination successfully submitted and graded.",
            )
        except ValueError as err:
            return self.error_response(
                code="SUBMISSION_ERROR",
                message=str(err),
                status_code=status.HTTP_400_BAD_REQUEST,
            )


class CandidateSessionResultsView(SuccessResponseMixin, APIView):
    """Post-submission answer and theory explanation review."""
    permission_classes = [AllowAny]

    def get(self, request, session_id):
        session = ExamEngineService.get_session(str(session_id))
        if not session:
            return self.error_response(
                code="SESSION_NOT_FOUND",
                message="Examination session not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        if not _is_session_authorized(request, session):
            return self.error_response(
                code="SESSION_UNAUTHORIZED",
                message="Unauthorized to view results for this examination session.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        if session.get("status") in (ExamSessionStatus.ACTIVE, ExamSessionStatus.PENDING):
            return self.error_response(
                code="EXAM_IN_PROGRESS",
                message="Results are not available while the examination is in progress.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        formatted = _format_results_session(session, reveal=_results_visible(session, request))
        return self.success_response(
            data=formatted,
            message="Examination results and answer review retrieved.",
        )


# ──────────────────────────────────────────────────────────────────────────────
# Guest & Public Paid Examination Endpoints
# ──────────────────────────────────────────────────────────────────────────────

@method_decorator(transaction.non_atomic_requests, name="dispatch")
class PublicExamPackagesView(SuccessResponseMixin, APIView):
    """Lists or updates available practice exam packages and pricing."""
    permission_classes = [AllowAny]

    def get_permissions(self):
        # Reading prices is public; changing them is System Admin only.
        if self.request.method in ("POST", "PUT", "PATCH", "DELETE"):
            return [IsAuthenticated(), IsSystemAdmin()]
        return super().get_permissions()

    def get(self, request):
        from apps.examinations.services.exam_service import ExamService
        is_published = ExamService.is_public_exam_published()

        include_all = request.query_params.get("include_all", "").lower() in ("true", "1")
        is_agent_or_admin = bool(
            request.user
            and request.user.is_authenticated
            and getattr(request.user, "role", None) in ("AGENT", "SYSTEM_ADMIN")
        )
        if include_all:
            all_pkgs = ExamCreditService._load_packages_config()
            packages = list(all_pkgs.values())
        else:
            packages = ExamCreditService.list_packages()
            if not is_agent_or_admin:
                packages = [p for p in packages if str(p.get("key", "")).upper() != "ENTERPRISE"]

        return self.success_response(
            data={
                "packages": packages,
                "is_public_exam_published": is_published,
            } if request.query_params.get("with_meta") == "1" else packages,
            message="Practice exam packages retrieved.",
        )

    def post(self, request):
        packages_data = request.data.get("packages") if isinstance(request.data, dict) and "packages" in request.data else request.data
        updated = ExamCreditService.save_packages_config(packages_data)
        return self.success_response(
            data=list(updated.values()),
            message="Practice exam packages updated successfully.",
        )

    def put(self, request):
        return self.post(request)


class PublicExamCreditsView(SuccessResponseMixin, APIView):
    """Retrieves practice exam credits for a guest user or phone number."""
    permission_classes = [AllowAny]
    throttle_scope = "public_form"

    def get(self, request):
        phone = (request.query_params.get("phone_number") or "").strip()
        if not phone and request.user and request.user.is_authenticated:
            phone = getattr(request.user, "phone_number", None) or str(request.user.id)

        if not phone:
            return self.error_response(
                code="PHONE_REQUIRED",
                message="Phone number is required to look up exam credits.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if "@" in phone:
            lookup_id = phone.lower()
        else:
            clean_digits = "".join(ch for ch in phone if ch.isdigit())
            if clean_digits.startswith("250") and len(clean_digits) == 12:
                clean_digits = "0" + clean_digits[3:]

            if len(clean_digits) != 10:
                return self.error_response(
                    code="INVALID_PHONE_LENGTH",
                    message="Phone number must be exactly 10 digits.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            lookup_id = clean_digits

        balance = dict(ExamCreditService.get_credit_balance(lookup_id))
        is_auth = _is_candidate_authorized(request, lookup_id)
        if not is_auth:
            return self.success_response(
                data={
                    "identifier": lookup_id,
                    "is_registered": bool(balance.get("is_registered")),
                    "full_name": None,
                    "candidate_name": None,
                    "credits": 0,
                    "has_credits": bool(balance.get("credits", 0) > 0),
                    "is_enterprise": bool(balance.get("is_enterprise")),
                    "is_unlimited": bool(balance.get("is_unlimited")),
                    "is_authorized": False,
                },
                message="OTP verification required to view credit balance and start exams.",
            )

        token_payload = ExamCreditService.decode_candidate_access_token(_extract_candidate_token(request), lookup_id)
        issued_by_agent = bool(token_payload and token_payload.get("by_agent"))
        balance["is_authorized"] = True
        balance["issued_by_agent"] = issued_by_agent
        balance["session_ttl_seconds"] = (
            ExamCreditService.AGENT_CANDIDATE_ACCESS_MAX_AGE
            if issued_by_agent
            else ExamCreditService.CANDIDATE_ACCESS_MAX_AGE
        )

        return self.success_response(
            data=balance,
            message="Exam credit balance retrieved.",
        )


class PublicExamHistoryView(SuccessResponseMixin, APIView):
    """Retrieves past completed exam attempts for a candidate phone number or user."""
    permission_classes = [AllowAny]

    def get(self, request):
        phone = request.query_params.get("phone_number")
        if not phone and request.user and request.user.is_authenticated:
            phone = getattr(request.user, "phone_number", None) or str(request.user.id)

        if not phone:
            return self.error_response(
                code="PHONE_REQUIRED",
                message="Phone number is required to look up exam history.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        clean_phone = ExamCreditService.normalize_identifier(phone)

        # Enforce candidate authorization before disclosing exam history
        if not _is_candidate_authorized(request, clean_phone):
            return self.error_response(
                code="CANDIDATE_AUTH_REQUIRED",
                message="Candidate verification required to view exam attempt history.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        query = Q(candidate_phone=clean_phone)
        if request.user and request.user.is_authenticated:
            query |= Q(student=request.user)
        sessions = ExamSession.objects.filter(query, track__in=("PUBLIC", "GUEST")).order_by("-created_at")[:100]
        candidate_sessions = [
            {
                "id": str(x.id),
                "track": x.track,
                "status": x.status,
                "score": x.score if x.status == ExamSessionStatus.PUBLISHED else None,
                "total_questions": x.total_questions,
                "passing_score": x.passing_score,
                "passed": x.passed if x.status == ExamSessionStatus.PUBLISHED else None,
                "started_at": x.started_at.isoformat() if x.started_at else None,
                "submitted_at": x.submitted_at.isoformat() if x.submitted_at else None,
                "duration_minutes": x.duration_minutes,
            }
            for x in sessions
        ]

        return self.success_response(
            data=candidate_sessions,
            message="Candidate exam history retrieved successfully.",
        )


class PublicExamBuyView(SuccessResponseMixin, APIView):
    """Purchases practice exam credits via MoMo."""
    permission_classes = [AllowAny]
    throttle_scope = "payment"

    def post(self, request):
        from apps.payments.services.momo_client import MTNMomoException

        serializer = BuyExamPackageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = request.user if request.user and request.user.is_authenticated else None
        phone = data.get("phone_number")
        if not phone and user:
            phone = getattr(user, "phone_number", None)

        if not phone:
            return self.error_response(
                code="PHONE_REQUIRED",
                message="Phone number is required to receive exam credits.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # Do not overwrite candidate full_name before payment/OTP verification;
        # full_name is persisted inside fulfill_successful_momo_payment once paid.

        try:
            result = ExamCreditService.initiate_momo_purchase(
                phone_number=phone,
                paying_number=data["paying_number"],
                package_key=data["package_key"],
                exam_count=data.get("exam_count"),
                full_name=data.get("full_name", ""),
                user=user,
                enterprise_duration=data.get("enterprise_duration"),
            )
            return self.success_response(
                data=result,
                message=result["message"],
                status_code=status.HTTP_200_OK,
            )
        except (ValueError, MTNMomoException) as err:
            logger.error("MoMo exam purchase initiation failed: %s", err)
            return self.error_response(
                code="PURCHASE_FAILED",
                message=str(err),
                status_code=status.HTTP_400_BAD_REQUEST,
            )


class PublicExamPaymentStatusView(SuccessResponseMixin, APIView):
    """Checks and polls the status of an ongoing MoMo exam purchase."""
    permission_classes = [AllowAny]

    def get(self, request, reference_id):
        ref = str(reference_id)
        result = ExamCreditService.check_payment_status(ref)
        if not result:
            return self.error_response(
                code="PAYMENT_NOT_FOUND",
                message="Payment reference not found.",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        return self.success_response(
            data=result,
            message=result.get("message", "Payment status retrieved."),
            status_code=status.HTTP_200_OK,
        )


class PublicExamStartView(SuccessResponseMixin, APIView):
    """
    Consumes 1 exam credit and initiates a 20-min practice exam session
    for Guest / Public candidates (auto-graded immediately upon submission).
    """
    permission_classes = [AllowAny]

    def post(self, request):
        user = request.user if request.user and request.user.is_authenticated else None
        phone = request.data.get("phone_number")
        if not phone and user:
            phone = getattr(user, "phone_number", None) or str(user.id)

        if not phone:
            return self.error_response(
                code="PHONE_REQUIRED",
                message="Phone number is required to start a practice exam.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # Enforce candidate identity authorization before consuming credit
        if not _is_candidate_authorized(request, phone):
            return self.error_response(
                code="CANDIDATE_AUTH_REQUIRED",
                message="Candidate identity verification required. Please verify your phone number via SMS OTP before starting an exam attempt.",
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        from apps.examinations.models.enterprise_membership import EnterpriseExamMembership
        ent_membership = EnterpriseExamMembership.get_active_for_identifier(phone)
        if ent_membership:
            cand_name = ent_membership.enterprise.institution_name
        else:
            # Attempt to consume 1 credit
            consumed = ExamCreditService.consume_credit(phone)
            if not consumed:
                # If guest user has an account, check by user ID as well
                if user:
                    consumed = ExamCreditService.consume_credit(str(user.id))

            if not consumed:
                return self.error_response(
                    code="INSUFFICIENT_CREDITS",
                    message="You have no remaining exam credits. Please purchase an exam package with MoMo.",
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                )
            cand_name = ExamCreditService.get_candidate_name(phone)

        track = "GUEST" if user else "PUBLIC"
        student_obj = user or phone
        session = ExamEngineService.start_exam_session(
            student=student_obj,
            exam_id=None,
            track=track,
            duration_minutes=20,
            student_name=cand_name,
            request_meta=_request_meta(request),
        )

        formatted = _format_active_session(session)
        formatted["launch_token"] = ExamEngineService.generate_launch_token(str(session.get("id")))
        return self.success_response(
            data=formatted,
            message="Practice exam started. Timer has begun (20 minutes). Fullscreen recommended.",
            status_code=status.HTTP_201_CREATED,
        )


class PublicExamOTPRequestView(SuccessResponseMixin, APIView):
    """
    Sends a 6-digit verification OTP code via SMS to a candidate's phone number
    before purchasing exam packages.
    The code is strictly valid for 5 minutes (300 seconds).
    """
    permission_classes = [AllowAny]
    throttle_scope = "otp"

    def post(self, request):
        phone = (request.data.get("phone_number") or "").strip()
        full_name = (request.data.get("full_name") or "").strip()

        if not phone:
            return self.error_response(
                code="PHONE_REQUIRED",
                message="Phone number is required for OTP verification.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if "@" in phone:
            from apps.accounts.models.enterprise import EnterpriseRegistration
            ent_reg = EnterpriseRegistration.find_by_identifier(phone)
            if not ent_reg:
                return self.error_response(
                    code="ENTERPRISE_NOT_REGISTERED",
                    message="No approved institution found for this email. Please complete 'Register Your Institution or School' first.",
                    status_code=status.HTTP_404_NOT_FOUND,
                )
            normalized_phone = normalize_phone_number(ent_reg.phone_number, "RW") or ent_reg.phone_number
        else:
            normalized_phone = normalize_phone_number(phone, "RW") or phone.replace(" ", "").replace("-", "")

        # Per-phone hourly OTP rate limit (prevents SMS bombing across rotating IPs)
        otp_limit = getattr(settings, "COMPLIANCE", {}).get("OTP_ATTEMPT_LIMIT", 5)
        one_hour_ago = timezone.now() - timedelta(hours=1)
        recent_count = OTPVerification.objects.filter(
            phone_number=normalized_phone,
            purpose="PUBLIC_EXAM_PURCHASE",
            created_at__gte=one_hour_ago,
        ).count()
        if recent_count >= otp_limit:
            return self.error_response(
                code="OTP_RATE_LIMITED",
                message="Too many verification codes requested for this number. Please try again later.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        # Invalidate any pending OTPs for this phone number and purpose
        OTPVerification.objects.filter(
            phone_number=normalized_phone,
            purpose="PUBLIC_EXAM_PURCHASE",
            is_used=False,
        ).update(is_used=True)

        # 6-digit numeric OTP code
        raw_otp = OTPUtils.generate_numeric(6)
        expires_at = timezone.now() + timedelta(minutes=5)

        OTPVerification.objects.create(
            phone_number=normalized_phone,
            otp_hash=OTPVerification.hash_otp(
                raw_otp,
                phone_number=normalized_phone,
                purpose="PUBLIC_EXAM_PURCHASE",
            ),
            purpose="PUBLIC_EXAM_PURCHASE",
            expires_at=expires_at,
        )

        try:
            send_otp_sms_task.delay(normalized_phone, raw_otp, "PUBLIC_EXAM_PURCHASE")
        except Exception as exc:
            logger.error("Failed to queue OTP SMS: %s", exc)

        response_data = {
            "phone_number": normalized_phone,
            "full_name": full_name,
            "expires_in_seconds": 300,
        }

        return self.success_response(
            data=response_data,
            message=f"A 6-digit verification code has been sent to {normalized_phone}. It is valid for 5 minutes.",
            status_code=status.HTTP_200_OK,
        )


class PublicExamOTPVerifyView(SuccessResponseMixin, APIView):
    """
    Verifies the 6-digit OTP code sent to the candidate's phone number.
    Ensures OTP is valid for 5 minutes and marks it as consumed upon success.
    """
    permission_classes = [AllowAny]
    throttle_scope = "otp"

    def post(self, request):
        phone = (request.data.get("phone_number") or "").strip()
        code = (request.data.get("otp_code") or "").strip()
        full_name = (request.data.get("full_name") or "").strip()

        if not phone or not code:
            return self.error_response(
                code="FIELDS_REQUIRED",
                message="Both phone number and OTP code are required.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if "@" in phone:
            from apps.accounts.models.enterprise import EnterpriseRegistration
            ent_reg = EnterpriseRegistration.find_by_identifier(phone)
            if not ent_reg:
                return self.error_response(
                    code="ENTERPRISE_NOT_REGISTERED",
                    message="No approved institution found for this email.",
                    status_code=status.HTTP_404_NOT_FOUND,
                )
            normalized_phone = normalize_phone_number(ent_reg.phone_number, "RW") or ent_reg.phone_number
            token_subject = phone.strip().lower()
        else:
            normalized_phone = normalize_phone_number(phone, "RW") or phone.replace(" ", "").replace("-", "")
            token_subject = normalized_phone

        from django.db import transaction as db_tx
        with db_tx.atomic():
            try:
                otp = (
                    OTPVerification.objects.select_for_update()
                    .filter(
                        phone_number=normalized_phone,
                        purpose="PUBLIC_EXAM_PURCHASE",
                        is_used=False,
                    )
                    .latest("created_at")
                )
            except OTPVerification.DoesNotExist:
                return self.error_response(
                    code="OTP_NOT_FOUND",
                    message="No active verification code found for this phone number. Please request a new code.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

            if otp.attempt_count >= 5:
                return self.error_response(
                    code="OTP_TOO_MANY_ATTEMPTS",
                    message="Too many incorrect attempts. Please request a new verification code.",
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                )

            if otp.is_expired:
                return self.error_response(
                    code="OTP_EXPIRED",
                    message="This verification code has expired (valid for 5 minutes). Please request a new code.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

            submitted_hash = OTPVerification.hash_otp(
                code,
                phone_number=normalized_phone,
                purpose="PUBLIC_EXAM_PURCHASE",
            )
            legacy_hash = OTPVerification.legacy_hash_otp(code)
            matched = _hmac.compare_digest(submitted_hash, otp.otp_hash) or _hmac.compare_digest(
                legacy_hash, otp.otp_hash
            )
            if not matched:
                otp.increment_attempts()
                remaining = 5 - otp.attempt_count
                return self.error_response(
                    code="OTP_INVALID",
                    message=f"Incorrect verification code. {max(0, remaining)} attempt(s) remaining.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

            otp.mark_used()

        if full_name and "@" not in phone:
            ExamCreditService.record_candidate_identity(normalized_phone, full_name)
        issued_by_agent = bool(
            request.user
            and request.user.is_authenticated
            and getattr(request.user, "role", None) == "AGENT"
        )
        access_token = ExamCreditService.generate_candidate_access_token(
            token_subject,
            issued_by_agent=issued_by_agent,
        )

        return self.success_response(
            data={
                "phone_number": token_subject,
                "access_token": access_token,
                "issued_by_agent": issued_by_agent,
                "session_ttl_seconds": (
                    ExamCreditService.AGENT_CANDIDATE_ACCESS_MAX_AGE
                    if issued_by_agent
                    else ExamCreditService.CANDIDATE_ACCESS_MAX_AGE
                ),
                "verified": True,
            },
            message="Phone number verified successfully.",
            status_code=status.HTTP_200_OK,
        )

