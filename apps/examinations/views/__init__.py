"""
apps/examinations/views/__init__.py
===================================
Facade exposing all examination views.
"""

from apps.examinations.views.candidate_views import (
    CandidateSessionAnswerView,
    CandidateSessionDetailView,
    CandidateSessionProctorEventView,
    CandidateSessionResultsView,
    CandidateSessionSubmitView,
    PublicExamBuyView,
    PublicExamCreditsView,
    PublicExamHistoryView,
    PublicExamOTPRequestView,
    PublicExamOTPVerifyView,
    PublicExamPackagesView,
    PublicExamPaymentStatusView,
    PublicExamStartView,
    StudentExamListView,
    StudentExamStartView,
    StudentIdentityVerifyView,
)
from apps.examinations.views.certificate_views import (
    AdminCertificateDetailView,
    AdminCertificateListView,
    AdminCertificateTemplateDetailView,
    AdminCertificateTemplateListView,
    PublicCertificateVerifyView,
    StudentCertificateListView,
)
from apps.examinations.views.exam_views import (
    AdminExamAuditView,
    AdminExamDetailView,
    AdminExamListView,
    AdminExamTogglePublishView,
)
from apps.examinations.views.question_views import (
    AdminQuestionBankDetailView,
    AdminQuestionBankEditAccessView,
    AdminQuestionBankListView,
)
from apps.examinations.views.session_views import (
    AdminExamAnalyticsView,
    AdminExamPublishView,
    AdminExamSessionDetailView,
    AdminExamSessionListView,
    AdminExamStageActionView,
)

__all__ = [
    "AdminExamListView",
    "AdminExamAnalyticsView",
    "AdminExamDetailView",
    "AdminExamAuditView",
    "AdminExamTogglePublishView",
    "AdminExamSessionListView",
    "AdminExamSessionDetailView",
    "AdminExamStageActionView",
    "AdminExamPublishView",
    "AdminCertificateListView",
    "AdminCertificateDetailView",
    "AdminCertificateTemplateListView",
    "AdminCertificateTemplateDetailView",
    "PublicCertificateVerifyView",
    "StudentCertificateListView",
    "AdminQuestionBankListView",
    "AdminQuestionBankEditAccessView",
    "AdminQuestionBankDetailView",
    "StudentExamListView",
    "StudentExamStartView",
    "StudentIdentityVerifyView",
    "CandidateSessionDetailView",
    "CandidateSessionAnswerView",
    "CandidateSessionProctorEventView",
    "CandidateSessionSubmitView",
    "CandidateSessionResultsView",
    "PublicExamPackagesView",
    "PublicExamCreditsView",
    "PublicExamHistoryView",
    "PublicExamBuyView",
    "PublicExamPaymentStatusView",
    "PublicExamOTPRequestView",
    "PublicExamOTPVerifyView",
    "PublicExamStartView",
]

