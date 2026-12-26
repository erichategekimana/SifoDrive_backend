from django.contrib.auth.models import AnonymousUser
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from apps.core.utils import get_client_ip
from apps.notifications.models import SMSApiClient


class SMSApiKeyAuthentication(BaseAuthentication):
    """
    Authenticates external Sifo Group apps via:
      - `X-API-Key: sifo_sms_live_...`
      - OR `Authorization: Bearer sifo_sms_live_...`
    """

    keyword = "Bearer"

    def authenticate(self, request):
        raw_key = (request.META.get("HTTP_X_API_KEY") or "").strip()
        if not raw_key:
            auth_header = (request.META.get("HTTP_AUTHORIZATION") or "").strip()
            if auth_header.lower().startswith("bearer "):
                candidate = auth_header[7:].strip()
                if candidate.startswith(SMSApiClient.KEY_PREFIX_TAG):
                    raw_key = candidate
            elif auth_header.lower().startswith("apikey "):
                raw_key = auth_header[7:].strip()

        if not raw_key:
            return None

        key_hash = SMSApiClient.hash_key(raw_key)
        client = SMSApiClient.objects.filter(key_hash=key_hash, is_deleted=False).first()
        if not client:
            raise AuthenticationFailed("Invalid SMS API key.")
        if not client.is_active:
            raise AuthenticationFailed("This SMS API key is paused or revoked.")

        client_ip = get_client_ip(request)
        if not client.is_ip_allowed(client_ip):
            raise AuthenticationFailed("Request IP is not whitelisted for this API key.")

        return (AnonymousUser(), client)

    def authenticate_header(self, request) -> str:
        return 'Bearer realm="sifo-sms-api"'


class HasValidSMSApiClient(BasePermission):
    """Permits access only when authenticated by an active SMSApiClient key."""

    message = "Valid X-API-Key authentication is required."

    def has_permission(self, request, view) -> bool:
        return isinstance(request.auth, SMSApiClient) and bool(request.auth.is_active)
