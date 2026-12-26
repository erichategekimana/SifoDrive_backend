import os
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from apps.core.models import BaseModel
from apps.examinations.models.choices import ExamSessionStatus


class ExamSession(BaseModel):
    """A single exam attempt by a student, guest, or enterprise examinee."""
    TRACKS = [
        ('STUDENT', 'Student (Proctored)'),
        ('GUEST', 'Guest (Account)'),
        ('PUBLIC', 'Public (Phone)'),
        ('B2B', 'Enterprise Lab'),
        ('B2C', 'Personal (Legacy)'),
    ]
    #: Tracks that go through the Board → Training → System review pipeline.
    REVIEWED_TRACKS = ('STUDENT', 'B2B', 'B2C')

    # Public candidates may sit exams with only a verified phone number (no account).
    student = models.ForeignKey(
        'accounts.User',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='exam_sessions',
    )
    candidate_phone = models.CharField(_('Candidate Phone'), max_length=32, blank=True, default='', db_index=True)
    candidate_name = models.CharField(_('Candidate Name'), max_length=255, blank=True, default='')
    exam = models.ForeignKey(
        'examinations.Exam',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sessions',
        verbose_name=_('Scheduled Exam Window'),
    )
    cohort = models.ForeignKey(
        'live_classes.Cohort',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='exam_sessions',
        verbose_name=_('Enrolled Cohort'),
    )
    track = models.CharField(_('Track'), max_length=10, choices=TRACKS, default='STUDENT', db_index=True)
    status = models.CharField(
        _('Status'),
        max_length=25,
        choices=ExamSessionStatus.choices,
        default=ExamSessionStatus.PENDING,
        db_index=True,
    )
    started_at = models.DateTimeField(_('Started At'), null=True, blank=True)
    submitted_at = models.DateTimeField(_('Submitted At'), null=True, blank=True)
    expires_at = models.DateTimeField(_('Expires At'), null=True, blank=True)
    score = models.PositiveSmallIntegerField(_('Score'), null=True, blank=True)
    total_questions = models.PositiveSmallIntegerField(_('Total Questions'), default=20)
    passed = models.BooleanField(_('Passed'), null=True, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(_('Duration (min)'), default=20)
    launch_token_claimed = models.BooleanField(_('Launch Token Claimed'), default=False)

    # ── Proctoring ──────────────────────────────────────────────────────────────
    device_fingerprint = models.CharField(_('Device Fingerprint'), max_length=200, blank=True)
    ip_address = models.GenericIPAddressField(_('IP Address'), null=True, blank=True)
    user_agent = models.CharField(_('User Agent'), max_length=300, blank=True, default='')
    identity_image = models.ImageField(_('Identity Selfie'), upload_to='proctoring/identity/%Y/%m/', null=True, blank=True)
    preflight_checks = models.JSONField(_('Pre-flight Checks'), default=dict, blank=True)
    violation_count = models.PositiveSmallIntegerField(_('Violation Count'), default=0)
    integrity_score = models.PositiveSmallIntegerField(_('Integrity Score'), default=100)
    last_heartbeat_at = models.DateTimeField(_('Last Heartbeat'), null=True, blank=True)

    # ── Review Pipeline Stage Tracking ──────────────────────────────────────────
    # Stage 1: Board Reviewer
    board_reviewer = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='board_reviewed_sessions',
        verbose_name=_('Board Reviewer'),
    )
    board_reviewed_at = models.DateTimeField(_('Board Reviewed At'), null=True, blank=True)
    board_decision = models.CharField(_('Board Decision'), max_length=20, blank=True, default='')
    board_notes = models.TextField(_('Board Review Notes'), blank=True, default='')

    # Stage 2: Training Administrator
    training_admin = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='training_reviewed_sessions',
        verbose_name=_('Training Administrator'),
    )
    training_reviewed_at = models.DateTimeField(_('Training Reviewed At'), null=True, blank=True)
    training_decision = models.CharField(_('Training Decision'), max_length=20, blank=True, default='')
    training_notes = models.TextField(_('Training Review Notes'), blank=True, default='')

    # Stage 3: System Administrator (Final Approval & Certificate Generation)
    approved_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='system_approved_sessions',
        verbose_name=_('Approved By'),
    )
    approved_at = models.DateTimeField(_('Approved At'), null=True, blank=True)
    approval_notes = models.TextField(_('System Approval Notes'), blank=True, default='')

    # Stage 4: Result Publishing
    published_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='published_sessions',
        verbose_name=_('Published By'),
    )
    published_at = models.DateTimeField(_('Published At'), null=True, blank=True)
    is_published = models.BooleanField(_('Is Published'), default=False, db_index=True)

    class Meta(BaseModel.Meta):
        app_label = 'examinations'
        verbose_name = _('Exam Session')
        indexes = [
            models.Index(fields=['track', 'status']),
            models.Index(fields=['exam', 'student']),
            models.Index(fields=['student', 'status'], name='ex_sess_stud_stat_idx'),
            models.Index(fields=['student', 'is_published', '-created_at'], name='ex_sess_stud_pub_idx'),
            models.Index(fields=['cohort', 'status'], name='ex_sess_cohort_stat_idx'),
            models.Index(fields=['candidate_phone', 'track', '-created_at'], name='ex_sess_phone_trk_idx'),
            models.Index(fields=['status', 'expires_at'], name='ex_sess_stat_exp_idx'),
        ]

    def __str__(self):
        who = self.candidate_phone or (self.student.phone_number if self.student_id else '—')
        return f'Exam [{self.track}] — {who} — {self.status}'

    @property
    def requires_review(self) -> bool:
        return self.track in self.REVIEWED_TRACKS

    @property
    def passing_score(self) -> int:
        return 12  # 60% of 20 questions

    @property
    def is_passed(self) -> bool:
        return self.score is not None and self.score >= self.passing_score


class SessionQuestion(BaseModel):
    """One question as it appears in an exam session (immutable snapshot)."""
    session = models.ForeignKey(ExamSession, on_delete=models.CASCADE, related_name='session_questions')
    question = models.ForeignKey(
        'lms.QuizQuestion',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='session_appearances',
    )
    frozen_data = models.JSONField(_('Frozen Question Payload'), default=dict, blank=True)
    selected_option = models.CharField(_('Selected Option'), max_length=1, blank=True, default='')
    is_correct = models.BooleanField(_('Correct'), null=True, blank=True)
    answered_at = models.DateTimeField(_('Answered At'), null=True, blank=True)
    sequence_number = models.PositiveSmallIntegerField(_('Sequence'), default=0)

    class Meta(BaseModel.Meta):
        app_label = 'examinations'
        ordering = ['sequence_number']
        unique_together = [['session', 'sequence_number']]


def proctoring_upload_path(instance, filename: str) -> str:
    """
    Deterministic, session-scoped path preserving severity, sequence, and elapsed time:
    proctoring/<track>/<session_id>/<media_kind>/<SEVERITY>_<count>_<EVENT_TYPE>_t+<MMmSSs>_<YYYYMMDDTHHMMSSZ>.<ext>
    """
    session = getattr(instance, 'session', None)
    track = (getattr(session, 'track', None) or 'student').lower()
    session_id = str(getattr(instance, 'session_id', None) or getattr(session, 'id', 'unknown'))
    event_type = (getattr(instance, 'event_type', None) or 'EVENT').upper()
    severity_raw = (getattr(instance, 'severity', None) or 'INFO').upper()
    sev_tag = 'ATTN' if severity_raw == 'ATTENTION' else severity_raw
    count = int(getattr(instance, 'sequence_number', 0) or 0)

    ext = os.path.splitext(filename or '')[1].lower().lstrip('.')
    if not ext:
        ext = 'webm' if event_type in ('IDLE_VIDEO', 'INITIAL_AUDIO', 'TAB_SWITCH_AUDIO') else 'jpg'

    if event_type == 'IDLE_VIDEO' or ext in ('mp4', 'mov'):
        media_kind = 'videos'
    elif event_type in ('INITIAL_AUDIO', 'TAB_SWITCH_AUDIO') or ext in ('ogg', 'mp3', 'wav'):
        media_kind = 'audio'
    else:
        media_kind = 'snapshots'

    now = timezone.now()
    started_at = getattr(session, 'started_at', None) if session else None
    elapsed_secs = max(0, int((now - started_at).total_seconds())) if started_at else 0
    mins, secs = divmod(elapsed_secs, 60)
    utc_stamp = now.strftime('%Y%m%dT%H%M%SZ')

    return (
        f"proctoring/{track}/{session_id}/{media_kind}/"
        f"{sev_tag}_{count:03d}_{event_type}_t+{mins:02d}m{secs:02d}s_{utc_stamp}.{ext}"
    )


class ProctoringEvent(BaseModel):
    """Records a proctoring event (snapshot, violation, blur, etc.) during an exam."""
    EVENT_TYPES = [
        ('SNAPSHOT', 'Webcam Snapshot'),
        ('SCREEN_CAPTURE', 'Screen Capture'),
        ('ANOMALY_SNAPSHOT', 'Anomaly Snapshot'),
        ('IDENTITY_CHECK', 'Identity Check'),
        ('HEARTBEAT', 'Heartbeat'),
        ('SESSION_START', 'Session Started'),
        ('SESSION_END', 'Session Ended'),
        ('WINDOW_BLUR', 'Window Lost Focus'),
        ('TAB_SWITCH', 'Tab Switch'),
        ('FULLSCREEN_EXIT', 'Fullscreen Exited'),
        ('COPY_PASTE', 'Copy / Paste Attempt'),
        ('DEVTOOLS_OPEN', 'Developer Tools'),
        ('CAMERA_DISCONNECTED', 'Camera Disconnected'),
        ('MIC_MUTED', 'Microphone Lost'),
        ('AUDIO_ANOMALY', 'Audio Anomaly'),
        ('SCREEN_SHARE_STOPPED', 'Screen Share Stopped'),
        ('FACE_MISSING', 'Face Not Visible'),
        ('MULTIPLE_FACES', 'Multiple Faces'),
        ('IP_CHANGE', 'IP Address Changed'),
        ('DEVICE_CHANGE', 'Device Changed'),
        ('MOBILE_BLOCKED', 'Mobile Device Blocked'),
        ('IDLE_ACTIVITY', 'Idle Activity'),
        ('IDLE_VIDEO', 'Idle Webcam Video'),
        ('IDLE_SNAPSHOT', 'Idle Screen Capture'),
        ('INITIAL_AUDIO', 'Opening Audio'),
        ('TAB_SWITCH_AUDIO', 'Tab Switch Audio'),
    ]

    SEVERITY_CHOICES = [
        ('INFO', 'Info'),
        ('ATTENTION', 'Attention'),
        ('FLAG', 'Flag'),
    ]

    ATTENTION_TYPES = ('IDLE_ACTIVITY', 'IDLE_VIDEO', 'IDLE_SNAPSHOT')
    FLAG_MEDIA_TYPES = ('TAB_SWITCH_AUDIO',)

    #: Server-side violation weights (points deducted from the 100-point integrity score).
    #: Anything not listed here is informational or attention and never deducts points.
    VIOLATION_WEIGHTS = {
        'TAB_SWITCH': 5,
        'WINDOW_BLUR': 3,
        'FULLSCREEN_EXIT': 5,
        'COPY_PASTE': 4,
        'DEVTOOLS_OPEN': 8,
        'CAMERA_DISCONNECTED': 10,
        'MIC_MUTED': 6,
        'AUDIO_ANOMALY': 3,
        'SCREEN_SHARE_STOPPED': 10,
        'FACE_MISSING': 6,
        'MULTIPLE_FACES': 10,
        'IP_CHANGE': 8,
        'DEVICE_CHANGE': 8,
        'MOBILE_BLOCKED': 10,
    }
    #: Event types that may legitimately carry an image or media clip.
    EVIDENCE_TYPES = (
        'SNAPSHOT',
        'SCREEN_CAPTURE',
        'ANOMALY_SNAPSHOT',
        'IDENTITY_CHECK',
        'IDLE_SNAPSHOT',
        'IDLE_VIDEO',
        'INITIAL_AUDIO',
        'TAB_SWITCH_AUDIO',
    )
    session = models.ForeignKey(ExamSession, on_delete=models.CASCADE, related_name='proctoring_events')
    event_type = models.CharField(_('Event Type'), max_length=30, choices=EVENT_TYPES, db_index=True)
    severity = models.CharField(_('Severity'), max_length=16, choices=SEVERITY_CHOICES, default='INFO', db_index=True)
    sequence_number = models.PositiveIntegerField(_('Sequence Number'), default=0)
    snapshot_image = models.ImageField(_('Snapshot'), upload_to=proctoring_upload_path, null=True, blank=True)
    media_file = models.FileField(_('Media Clip'), upload_to=proctoring_upload_path, null=True, blank=True)
    metadata = models.JSONField(_('Metadata'), default=dict, blank=True)
    is_violation = models.BooleanField(_('Is Violation'), default=False, db_index=True)

    class Meta(BaseModel.Meta):
        app_label = 'examinations'
        verbose_name = _('Proctoring Event')
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['session', 'created_at'], name='ex_proc_sess_crt_idx'),
            models.Index(fields=['session', 'is_violation'], name='ex_proc_sess_viol_idx'),
            models.Index(fields=['session', 'event_type'], name='ex_proc_sess_type_idx'),
        ]
