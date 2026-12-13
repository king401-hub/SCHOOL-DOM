"""Two unrelated bearer-token schemes, never both accepted on the same
view - each dev_portal view's own @authentication_classes([...]) picks
exactly one, same as the project's existing convention of disabling the
global JWT authenticator (it also reads Authorization: Bearer ... and
would otherwise reject either of these tokens as an invalid JWT first):

- DeveloperSessionAuthentication: the developer's own sign-in, for their
  dashboard calls (API key management, SMS wallet recharge).
- DeveloperApiKeyAuthentication: a DeveloperApiKey, for the outside
  platform's own backend calling dev_portal.partner_api day to day.
"""
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed

from .models import DeveloperAccount, DeveloperApiKey

# Mirrors users/views.py's issue_device_trust_token - a signed, stateless
# token (no session table of its own) scoped to this one purpose by salt.
DEV_SESSION_SALT = 'dev_portal.session'
DEV_SESSION_MAX_AGE = 60 * 60 * 24 * 14  # 14 days


def issue_dev_session_token(account):
    return signing.dumps({'account_id': str(account.id)}, salt=DEV_SESSION_SALT, compress=True)


def _bearer_token(request):
    auth_header = str(request.headers.get('Authorization') or '').strip()
    return auth_header[len('Bearer '):].strip() if auth_header.startswith('Bearer ') else ''


class DeveloperSessionAuthentication(BaseAuthentication):
    def authenticate(self, request):
        token = _bearer_token(request)
        if not token:
            return None
        try:
            data = signing.loads(token, salt=DEV_SESSION_SALT, max_age=DEV_SESSION_MAX_AGE)
        except (BadSignature, SignatureExpired):
            raise AuthenticationFailed('Your session has expired or is invalid. Please sign in again.')
        account = DeveloperAccount.objects.select_related('tenant').filter(
            pk=data.get('account_id'), is_active=True,
        ).first()
        if account is None:
            raise AuthenticationFailed('Unknown or deactivated developer account.')
        return (account, token)

    def authenticate_header(self, request):
        # Without this, DRF answers a missing/absent token with 403
        # (PermissionDenied) instead of 401 (NotAuthenticated) - a client
        # only knows to re-authenticate on 401, same reasoning as
        # device_fleet.authentication.DeviceTokenAuthentication's own
        # authenticate_header.
        return 'Bearer realm="dev-portal"'


class DeveloperApiKeyAuthentication(BaseAuthentication):
    def authenticate(self, request):
        token = _bearer_token(request)
        if not token:
            return None
        api_key = DeveloperApiKey.objects.select_related('account__tenant').filter(
            token=token, is_active=True, account__is_active=True,
        ).first()
        if api_key is None:
            raise AuthenticationFailed('Missing, unknown, or revoked API key.')
        return (api_key.account, api_key)

    def authenticate_header(self, request):
        return 'Bearer realm="dev-portal-partner-api"'
