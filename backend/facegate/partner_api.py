"""The facegate API for outside, non-SchoolDom school platforms - read-only
access to one device's status and attendance, scoped to whichever device a
FaceGatePartnerConnection links that outside platform to (see
facegate.services.connect_partner_to_device/disconnect_partner_from_device,
and the admin/fleet endpoints that call them).

Trust model: like views.device_api, there is no SchoolDom JWT session here -
the caller is another company's backend, not a signed-in user - so these
views stay AllowAny and do their own manual bearer-token lookup, the same
style device_fleet.views.device_heartbeat already uses for its own
token-authenticated work-calls. A missing/unknown/revoked token is a plain
401, never a crash or a silent empty result.

Deliberately no disconnect endpoint here: only SchoolDom's own side (school
admin or superadmin) can cut a connection - see the module docstrings on
views.py's and fleet_views.py's partner-connect/-disconnect endpoints.
"""
import datetime

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .models import FaceGatePartnerConnection, FaceGatePunch

# FK terminals poll every few seconds; two minutes of silence means offline -
# same window fleet_views._is_online uses for the superadmin panel.
ONLINE_WINDOW = datetime.timedelta(minutes=2)
MAX_ATTENDANCE_ROWS = 1000
DEFAULT_LOOKBACK = datetime.timedelta(hours=24)


def _connection_from_token(request):
    auth_header = str(request.headers.get('Authorization') or '').strip()
    token = auth_header[len('Bearer '):].strip() if auth_header.startswith('Bearer ') else ''
    if not token:
        return None
    return (
        FaceGatePartnerConnection.objects
        .select_related('device__tenant', 'partner')
        .filter(auth_token=token, is_active=True)
        .first()
    )


def _unauthorized():
    return Response(
        {'success': False, 'message': 'Missing, unknown, or revoked partner token.'},
        status=status.HTTP_401_UNAUTHORIZED,
    )


@api_view(['GET'])
# The project's DEFAULT_AUTHENTICATION_CLASSES includes a JWT authenticator
# that also reads the Authorization header - left in place, it would reject
# a partner's bearer token as an invalid JWT before AllowAny is even
# consulted. Disabling it here is what actually makes this endpoint
# token-authenticated on its own terms instead of a SchoolDom login.
@authentication_classes([])
@permission_classes([AllowAny])
def partner_device_status(request):
    """GET /api/facegate/partner/device/ - the device's status and the
    school it is assigned to."""
    connection = _connection_from_token(request)
    if connection is None:
        return _unauthorized()

    device = connection.device
    now = timezone.now()
    return Response({
        'success': True,
        'device': {
            'device_id': device.device_id,
            'label': device.label,
            'protocol': device.protocol,
            'device_type': device.device_type,
            'firmware_version': device.firmware_version,
            'is_active': device.is_active,
            'is_online': bool(device.last_seen_at and now - device.last_seen_at <= ONLINE_WINDOW),
            'last_seen_at': device.last_seen_at,
        },
        'school': {
            'id': str(device.tenant_id),
            'name': device.tenant.name,
        },
        'partner': {
            'id': str(connection.partner_id),
            'name': connection.partner.name,
        },
        'connected_at': connection.connected_at,
    })


def _person_payload(punch):
    payload = {
        'id': punch.pk,
        'person_type': punch.person_type,
        'name': punch.user.get_full_name() or punch.user.email,
        'action': punch.action,
        'outcome': punch.outcome,
        'occurred_at': punch.occurred_at,
    }
    profile = getattr(punch.user, 'student_profile', None)
    if profile is not None:
        payload['student_id'] = profile.student_id
        payload['admission_number'] = profile.admission_number
    return payload


@api_view(['GET'])
@authentication_classes([])
@permission_classes([AllowAny])
def partner_attendance(request):
    """GET /api/facegate/partner/attendance/ - this device's attendance
    records, newest filters first:
      - since_id: only rows with id greater than this (the preferred way to
        poll incrementally - no timezone ambiguity).
      - since / until: ISO 8601 datetimes, inclusive/exclusive respectively.
      - include_rejected=true: also return taps that were NOT recorded as a
        clock event (too_early/too_soon/already_out/wallet_empty/rejected -
        see FaceGatePunch.outcome). Omitted by default since most partners
        only want real attendance, not the full tap audit trail.
    Defaults to the last 24 hours when neither since_id nor since is given.
    Capped at MAX_ATTENDANCE_ROWS rows per call, oldest first."""
    connection = _connection_from_token(request)
    if connection is None:
        return _unauthorized()

    rows = FaceGatePunch.objects.filter(device=connection.device).select_related('user', 'user__student_profile')
    if str(request.query_params.get('include_rejected') or '').strip().lower() not in ('1', 'true', 'yes'):
        rows = rows.filter(outcome='recorded')

    since_id = request.query_params.get('since_id')
    if since_id is not None:
        try:
            rows = rows.filter(pk__gt=int(since_id))
        except (TypeError, ValueError):
            return Response({'success': False, 'message': 'since_id must be an integer.'}, status=status.HTTP_400_BAD_REQUEST)
    else:
        since = parse_datetime(str(request.query_params.get('since') or '').strip())
        if since is None:
            since = timezone.now() - DEFAULT_LOOKBACK
        rows = rows.filter(occurred_at__gte=since)

    until = parse_datetime(str(request.query_params.get('until') or '').strip())
    if until is not None:
        rows = rows.filter(occurred_at__lt=until)

    rows = rows.order_by('occurred_at')[:MAX_ATTENDANCE_ROWS]
    return Response({'success': True, 'attendance': [_person_payload(p) for p in rows]})
