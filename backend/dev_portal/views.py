"""The developer's own dashboard: sign up, sign in, password reset, API
key management, SMS wallet recharge. Bearer-token authenticated with this
app's own DeveloperSessionAuthentication, not the project's JWT - a
DeveloperAccount isn't a users.User (see models.py's docstring for why).

Like every other public, non-SchoolDom-session endpoint in this codebase
(users.views.create_school, facegate's old partner_api), the project's
DEFAULT_AUTHENTICATION_CLASSES would otherwise reject these bearer tokens
as an invalid JWT before AllowAny/the view's own auth is even consulted -
@authentication_classes([...]) below replaces that list entirely rather
than appending to it.
"""
from django.conf import settings
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from finance.services import (
    SMS_UNIT_BLOCK_PRICE,
    SMS_UNIT_BLOCK_SIZE,
    SMS_UNIT_CURRENCY,
    credit_sms_wallet_from_purchase,
    get_or_create_sms_wallet,
    initialize_sms_credit_purchase,
)
from finance.models import SmsWalletTransaction
from users.views import AuthRateThrottle

from .authentication import DeveloperSessionAuthentication, issue_dev_session_token
from .models import DeveloperAccount
from .services import confirm_password_reset, create_api_key, revoke_api_key, send_password_reset_otp, signup


def _account_payload(account):
    return {
        'id': str(account.id),
        'email': account.email,
        'contact_name': account.contact_name,
        'school_name': account.tenant.name,
        'school_code': account.tenant.schema_name,
    }


def _api_key_payload(key):
    return {
        'id': str(key.id),
        'label': key.label,
        'token': key.token,
        'is_active': key.is_active,
        'created_at': key.created_at,
        'revoked_at': key.revoked_at,
    }


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def dev_signup(request):
    """POST /api/dev-portal/signup/ - body: school_name, email, password,
    contact_name (optional). Fully self-serve: provisions a new SchoolGate
    tenant and this account in one step."""
    try:
        account, api_key = signup(
            school_name=request.data.get('school_name'),
            email=request.data.get('email'),
            password=request.data.get('password'),
            contact_name=request.data.get('contact_name') or '',
        )
    except ValueError as exc:
        return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    return Response({
        'success': True,
        'session_token': issue_dev_session_token(account),
        'account': _account_payload(account),
        'api_key': _api_key_payload(api_key),
    }, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def dev_signin(request):
    """POST /api/dev-portal/signin/ - body: email, password."""
    email = str(request.data.get('email') or '').strip().lower()
    password = request.data.get('password') or ''
    account = DeveloperAccount.objects.select_related('tenant').filter(email__iexact=email, is_active=True).first()
    if account is None or not account.check_password(password):
        return Response({'success': False, 'message': 'Incorrect email or password.'}, status=status.HTTP_401_UNAUTHORIZED)

    return Response({
        'success': True,
        'session_token': issue_dev_session_token(account),
        'account': _account_payload(account),
    })


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def dev_password_reset_request(request):
    """POST /api/dev-portal/password-reset/request/ - body: email. Always
    returns success (even for an unknown email) so this can never be used
    to probe which emails have an account."""
    email = str(request.data.get('email') or '').strip().lower()
    account = DeveloperAccount.objects.filter(email__iexact=email, is_active=True).first()
    challenge = send_password_reset_otp(account) if account else ''
    return Response({'success': True, 'challenge': challenge})


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def dev_password_reset_confirm(request):
    """POST /api/dev-portal/password-reset/confirm/ - body: email,
    challenge, code, new_password."""
    email = str(request.data.get('email') or '').strip().lower()
    account = DeveloperAccount.objects.filter(email__iexact=email, is_active=True).first()
    if account is None:
        return Response({'success': False, 'message': 'Reset code not found or already used.'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        confirm_password_reset(
            account,
            challenge=request.data.get('challenge') or '',
            code=request.data.get('code') or '',
            new_password=request.data.get('new_password') or '',
        )
    except ValueError as exc:
        return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({'success': True})


@api_view(['GET', 'POST'])
@authentication_classes([DeveloperSessionAuthentication])
@permission_classes([IsAuthenticated])
def dev_api_keys(request):
    """GET /api/dev-portal/api-keys/ - list this account's keys (plain
    tokens included - same "show it again on GET" tradeoff device_fleet's
    own token already makes, flagged in the phase-1 plan and carried over
    unchanged).
    POST - body: label (optional). Creates and returns a new key."""
    account = request.user
    if request.method == 'GET':
        keys = account.api_keys.order_by('-created_at')
        return Response({'success': True, 'api_keys': [_api_key_payload(k) for k in keys]})

    key = create_api_key(account, label=request.data.get('label') or '')
    return Response({'success': True, 'api_key': _api_key_payload(key)}, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@authentication_classes([DeveloperSessionAuthentication])
@permission_classes([IsAuthenticated])
def dev_api_key_revoke(request, key_id):
    """POST /api/dev-portal/api-keys/<key_id>/revoke/"""
    if not revoke_api_key(request.user, key_id):
        return Response({'success': False, 'message': 'Unknown or already-revoked API key.'}, status=status.HTTP_404_NOT_FOUND)
    return Response({'success': True})


@api_view(['POST'])
@authentication_classes([DeveloperSessionAuthentication])
@permission_classes([IsAuthenticated])
def dev_sms_wallet_purchase(request):
    """POST /api/dev-portal/sms-wallet/purchase/ - body: units. Thin
    wrapper around finance.services.initialize_sms_credit_purchase,
    mirroring finance.views.sms_wallet_purchase exactly but scoped to this
    account's own tenant instead of a JWT-authenticated school_admin."""
    try:
        result = initialize_sms_credit_purchase(request.user.tenant, request.data.get('units'), actor=None)
    except ValueError as exc:
        return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    except Exception as exc:
        return Response({'success': False, 'message': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

    return Response({
        'success': True,
        'reference': result['reference'],
        'authorization_url': result['authorization_url'],
        'access_code': result['access_code'],
        'amount': str(result['amount']),
        'credits': result['credits'],
    })


@api_view(['GET'])
@authentication_classes([DeveloperSessionAuthentication])
@permission_classes([IsAuthenticated])
def dev_sms_wallet_balance(request):
    """GET /api/dev-portal/sms-wallet/ - the balance card on the dashboard,
    plus the (public, non-sensitive) unit pricing and Paystack public key the
    dashboard's own recharge widget needs to open the checkout popup - same
    values finance.views.sms_wallet_overview already returns to the admin
    dashboard's equivalent screen."""
    wallet = get_or_create_sms_wallet(request.user.tenant)
    return Response({
        'success': True,
        'balance': wallet.balance,
        'unit_pricing': {
            'block_size': SMS_UNIT_BLOCK_SIZE,
            'block_price': str(SMS_UNIT_BLOCK_PRICE),
            'minimum_units': SMS_UNIT_BLOCK_SIZE,
            'currency': SMS_UNIT_CURRENCY,
        },
        'paystack_public_key': getattr(settings, 'PAYSTACK_PUBLIC_KEY', ''),
    })


@api_view(['POST'])
@authentication_classes([DeveloperSessionAuthentication])
@permission_classes([IsAuthenticated])
def dev_sms_wallet_verify(request, reference):
    """POST /api/dev-portal/sms-wallet/verify/<reference>/ - mirrors
    finance.views.sms_wallet_verify's tenant-ownership check exactly."""
    try:
        tx_lookup = SmsWalletTransaction.objects.select_related('wallet').get(reference=reference)
    except SmsWalletTransaction.DoesNotExist:
        return Response({'success': False, 'message': 'Purchase reference not found.'}, status=status.HTTP_404_NOT_FOUND)
    if tx_lookup.wallet.tenant_id != request.user.tenant_id:
        return Response({'success': False, 'message': 'Purchase reference not found.'}, status=status.HTTP_404_NOT_FOUND)

    try:
        tx = credit_sms_wallet_from_purchase(reference)
    except ValueError as exc:
        return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({'success': True, 'status': tx.status, 'credits': tx.credits})
