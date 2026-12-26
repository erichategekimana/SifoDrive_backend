from .feed_views import (
    NotificationListView,
    NotificationUnreadCountView,
    NotificationMarkReadView,
    NotificationMarkAllReadView,
    NotificationDetailView,
    NotificationPreferenceView,
)
from .admin_views import (
    AdminSMSLogListView,
    AdminSMSLogDetailView,
    AdminTemplateListCreateView,
    AdminTemplateDetailView,
    AdminTemplateSeedDefaultsView,
    AdminBroadcastView,
    AdminTestSMSView,
    AdminGatewayStatusView,
    AdminSMSRetryView,
    AdminSMSApiClientListCreateView,
    AdminSMSApiClientDetailView,
    AdminSMSApiClientRotateKeyView,
)
from .external_views import (
    ExternalSMSSendView,
    ExternalSMSTemplateSendView,
    ExternalSMSStatusDetailView,
    ExternalSMSLogListView,
)

__all__ = [
    # In-App Feed & Preferences
    "NotificationListView",
    "NotificationUnreadCountView",
    "NotificationMarkReadView",
    "NotificationMarkAllReadView",
    "NotificationDetailView",
    "NotificationPreferenceView",
    # Admin Views
    "AdminSMSLogListView",
    "AdminSMSLogDetailView",
    "AdminTemplateListCreateView",
    "AdminTemplateDetailView",
    "AdminTemplateSeedDefaultsView",
    "AdminBroadcastView",
    "AdminTestSMSView",
    "AdminGatewayStatusView",
    "AdminSMSRetryView",
    "AdminSMSApiClientListCreateView",
    "AdminSMSApiClientDetailView",
    "AdminSMSApiClientRotateKeyView",
    # External Sister-App Gateway API
    "ExternalSMSSendView",
    "ExternalSMSTemplateSendView",
    "ExternalSMSStatusDetailView",
    "ExternalSMSLogListView",
]
