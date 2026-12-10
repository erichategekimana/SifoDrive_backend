import base64

from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient
import tempfile

from apps.accounts.constants import UserRole
from apps.accounts.models import User
from apps.examinations.models import ExamSession, ExamSessionStatus, ProctoringEvent
from apps.examinations.services import ExamEngineService

MEDIA = tempfile.mkdtemp()
JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 200).decode()


def _answer_all(session_id, correct: int):
    """Answers the first `correct` questions correctly and the rest wrongly."""
    session = ExamEngineService.get_session(session_id)
    for idx, q in enumerate(session["session_questions"]):
        right = q["frozen_data"]["correct_option"]
        wrong = "A" if right != "A" else "B"
        ExamEngineService.record_answer(session_id, q["sequence_number"], right if idx < correct else wrong)


@override_settings(MEDIA_ROOT=MEDIA)
class ExamDatabaseEngineTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.student = User.objects.create_user(
            phone_number="+250788111222", password="StrongPassword123!",
            first_name="Jean", last_name="Paul", role=UserRole.STUDENT,
        )
        self.reviewer = User.objects.create_user(
            phone_number="+250788333444", password="StrongPassword123!",
            first_name="Officer", last_name="Reviewer", role=UserRole.BOARD_REVIEWER,
        )
        self.admin = User.objects.create_user(
            phone_number="+250788777888", password="StrongPassword123!",
            first_name="System", last_name="Admin", role=UserRole.SYSTEM_ADMIN,
        )

    # ── Persistence ──────────────────────────────────────────────────────────

    def test_public_candidate_is_stored_in_database_and_published_instantly(self):
        data = ExamEngineService.start_exam_session("0788 000 111", track="PUBLIC", student_name="Alice")
        session = ExamSession.objects.get(id=data["id"])
        self.assertIsNone(session.student)
        self.assertEqual(session.candidate_phone, "0788000111")
        self.assertEqual(session.session_questions.count(), 20)

        _answer_all(data["id"], 15)
        graded = ExamEngineService.grade_session(data["id"])
        self.assertEqual(graded["score"], 15)
        self.assertTrue(graded["passed"])
        self.assertEqual(graded["status"], ExamSessionStatus.PUBLISHED)

    def test_grading_is_idempotent_and_immutable(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        _answer_all(data["id"], 10)
        first = ExamEngineService.grade_session(data["id"])
        second = ExamEngineService.grade_session(data["id"])
        self.assertEqual(first["score"], second["score"])
        self.assertEqual(first["status"], ExamSessionStatus.BOARD_REVIEW)
        with self.assertRaises(ValueError):
            ExamEngineService.record_answer(data["id"], 1, "A")

    # ── Proctoring ───────────────────────────────────────────────────────────

    def test_violation_flag_is_derived_server_side(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        url = f"/api/v1/examinations/sessions/{data['id']}/proctor-event/"
        self.client.force_authenticate(self.student)

        res = self.client.post(url, {"event_type": "TAB_SWITCH", "is_violation": False}, format="json")
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertTrue(res.data["data"]["is_violation"])
        self.assertEqual(res.data["data"]["integrity_score"], 95)

        # Informational events never count.
        res = self.client.post(url, {"event_type": "SNAPSHOT", "is_violation": True}, format="json")
        self.assertFalse(res.data["data"]["is_violation"])

        # Unknown event types are rejected.
        res = self.client.post(url, {"event_type": "I_AM_HACKING"}, format="json")
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

        session = ExamSession.objects.get(id=data["id"])
        self.assertEqual(session.violation_count, 1)
        self.assertEqual(session.integrity_score, 95)

    def test_snapshot_must_be_a_real_image_and_is_stored_as_file(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        ok = ExamEngineService.record_proctoring_event(data["id"], "SNAPSHOT", snapshot_image=JPEG)
        bad = ExamEngineService.record_proctoring_event(
            data["id"], "SNAPSHOT", snapshot_image="data:image/jpeg;base64," + base64.b64encode(b"<script>").decode()
        )
        self.assertTrue(ok["snapshot_image"].endswith(".jpg"))
        self.assertIsNone(bad["snapshot_image"])
        self.assertEqual(ProctoringEvent.objects.filter(session_id=data["id"]).exclude(snapshot_image="").count(), 1)

    def test_public_sessions_never_store_evidence_images_or_violations(self):
        data = ExamEngineService.start_exam_session("0788000222", track="PUBLIC")
        ev = ExamEngineService.record_proctoring_event(data["id"], "TAB_SWITCH", snapshot_image=JPEG)
        self.assertFalse(ev["is_violation"])
        self.assertIsNone(ev["snapshot_image"])

    def test_ip_change_is_recorded_as_violation(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT", request_meta={"ip": "10.0.0.1"})
        ExamEngineService.record_proctoring_event(data["id"], "SNAPSHOT", request_meta={"ip": "10.0.0.9"})
        self.assertTrue(ProctoringEvent.objects.filter(session_id=data["id"], event_type="IP_CHANGE").exists())

    def test_three_violations_flag_the_session_for_review(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        for _ in range(3):
            ExamEngineService.record_proctoring_event(data["id"], "TAB_SWITCH")
        graded = ExamEngineService.grade_session(data["id"])
        self.assertEqual(graded["status"], ExamSessionStatus.FLAGGED)

    def test_events_rejected_after_submission(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        ExamEngineService.grade_session(data["id"])
        with self.assertRaises(ValueError):
            ExamEngineService.record_proctoring_event(data["id"], "TAB_SWITCH")

    # ── Result gating ────────────────────────────────────────────────────────

    def test_active_session_never_leaks_answer_key(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        self.client.force_authenticate(self.student)
        res = self.client.get(f"/api/v1/examinations/sessions/{data['id']}/results/")
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        res = self.client.get(f"/api/v1/examinations/sessions/{data['id']}/?review=true")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        for q in res.data["data"]["questions"]:
            self.assertNotIn("correct_option", q)

    def test_student_result_hidden_until_published(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        _answer_all(data["id"], 20)
        self.client.force_authenticate(self.student)
        res = self.client.post(f"/api/v1/examinations/sessions/{data['id']}/submit/")
        body = res.data["data"]
        self.assertFalse(body["results_available"])
        self.assertIsNone(body["score"])
        self.assertEqual(body["questions"], [])

        res = self.client.get(f"/api/v1/examinations/sessions/{data['id']}/results/")
        self.assertIsNone(res.data["data"]["score"])

        ExamSession.objects.filter(id=data["id"]).update(status=ExamSessionStatus.PUBLISHED, is_published=True)
        res = self.client.get(f"/api/v1/examinations/sessions/{data['id']}/results/")
        self.assertEqual(res.data["data"]["score"], 20)
        self.assertEqual(len(res.data["data"]["questions"]), 20)

    def test_public_result_is_visible_immediately(self):
        data = ExamEngineService.start_exam_session("0788000333", track="PUBLIC")
        _answer_all(data["id"], 20)
        token = ExamEngineService.generate_session_token(data["id"], "0788000333")
        res = self.client.post(f"/api/v1/examinations/sessions/{data['id']}/submit/", HTTP_X_EXAM_TOKEN=token)
        self.assertEqual(res.data["data"]["score"], 20)

    # ── Board reviewer scope ─────────────────────────────────────────────────

    def test_board_reviewer_sees_public_and_student_sessions(self):
        ExamEngineService.start_exam_session("0788000444", track="PUBLIC")
        ExamEngineService.start_exam_session(self.student, track="STUDENT")
        self.client.force_authenticate(self.reviewer)
        res = self.client.get("/api/v1/examinations/admin/sessions/")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        tracks = {r["track"] for r in res.data["data"]["results"]} if "data" in res.data else {r["track"] for r in res.data["results"]}
        self.assertEqual(tracks, {"PUBLIC", "STUDENT"})

    def test_public_sessions_cannot_enter_board_review(self):
        data = ExamEngineService.start_exam_session("0788000555", track="PUBLIC")
        ExamEngineService.grade_session(data["id"])
        self.client.force_authenticate(self.reviewer)
        res = self.client.post(
            f"/api/v1/examinations/admin/sessions/{data['id']}/action/",
            {"action": "BOARD_DECISION", "decision": "APPROVE", "notes": "x"},
        )
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_board_reviewer_can_adjudicate_flagged_session(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        for _ in range(3):
            ExamEngineService.record_proctoring_event(data["id"], "TAB_SWITCH")
        ExamEngineService.grade_session(data["id"])
        self.client.force_authenticate(self.reviewer)
        url = f"/api/v1/examinations/admin/sessions/{data['id']}/action/"
        res = self.client.post(url, {"action": "BOARD_DECISION", "decision": "REJECT", "notes": ""})
        self.assertEqual(res.data.get("error", {}).get("code"), "COMMENT_REQUIRED")
        res = self.client.post(url, {"action": "BOARD_DECISION", "decision": "REJECT", "notes": "Confirmed misconduct."})
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(ExamSession.objects.get(id=data["id"]).status, ExamSessionStatus.REJECTED)

    def test_only_system_admin_can_reject_via_reject_action(self):
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        ExamEngineService.grade_session(data["id"])
        url = f"/api/v1/examinations/admin/sessions/{data['id']}/action/"
        self.client.force_authenticate(self.reviewer)
        res = self.client.post(url, {"action": "REJECT", "notes": "no"})
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(self.admin)
        res = self.client.post(url, {"action": "REJECT", "notes": "Confirmed fraud."})
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_failed_exam_gets_no_certificate(self):
        from apps.examinations.services import ExamWorkflowService
        data = ExamEngineService.start_exam_session(self.student, track="STUDENT")
        _answer_all(data["id"], 3)
        ExamEngineService.grade_session(data["id"])
        ExamWorkflowService.board_review_decision(data["id"], self.reviewer, "APPROVE", "ok")
        ExamWorkflowService.training_admin_review_decision(data["id"], self.admin, "APPROVE", "ok")
        session = ExamWorkflowService.system_admin_approve(data["id"], self.admin, "")
        self.assertEqual(session.status, ExamSessionStatus.APPROVED)
        self.assertFalse(hasattr(ExamSession.objects.get(id=data["id"]), "certificate"))

    # ── Permissions ──────────────────────────────────────────────────────────

    def test_package_pricing_cannot_be_changed_anonymously(self):
        res = self.client.post("/api/v1/examinations/public/packages/", {"packages": {}}, format="json")
        self.assertIn(res.status_code, (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))

    def test_reviewer_profile_get_does_not_write(self):
        self.client.force_authenticate(self.reviewer)
        res = self.client.get("/api/v1/auth/reviewer/stats/")
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        from apps.accounts.models import ReviewerProfile
        self.assertFalse(ReviewerProfile.objects.filter(user=self.reviewer).exists())
