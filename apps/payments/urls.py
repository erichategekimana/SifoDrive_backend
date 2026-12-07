"""apps/payments/urls.py
Mobile Money Payments URL routes."""
from django.urls import path
from apps.payments.views import (
    MTNMomoWebhookView,
    TransactionListView,
    InitiateTuitionPaymentView,
    CheckTuitionPaymentStatusView,
    TuitionConfigView,
)

app_name = "payments"

urlpatterns = [
    # Production MTN MoMo Webhook Callback Endpoint
    path("momo/callback/", MTNMomoWebhookView.as_view(), name="momo_webhook"),

    # Student Tuition Configuration, MoMo Payment & Status Polling
    path("tuition/config/", TuitionConfigView.as_view(), name="tuition_config"),
    path("tuition/initiate/", InitiateTuitionPaymentView.as_view(), name="tuition_initiate"),
    path("tuition/status/<str:reference_id>/", CheckTuitionPaymentStatusView.as_view(), name="tuition_status"),

    # Authenticated User Transactions History
    path("transactions/", TransactionListView.as_view(), name="transactions_list"),
]
