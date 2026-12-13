"""The API an outside platform's own backend calls day to day, bearer-
token authenticated by a DeveloperApiKey (see authentication.py) - not a
SchoolDom login, so these views disable the project's global JWT
authenticator the same way facegate's old partner_api.py (and
users.views.create_school) already did, replacing it with
DeveloperApiKeyAuthentication instead.

Every view resolves devices/people through request.user.tenant (the
DeveloperApiKey's own account's school) - a key issued to one school can
never see or touch another school's device, attendance, students, or
staff.
"""
import datetime

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from facegate.models import FaceGateDevice, FaceGatePunch

from .authentication import DeveloperApiKeyAuthentication
from .services import push_person, remove_person

# FK terminals poll every few seconds; two minutes of silence means offline -
# same window facegate.fleet_views._is_online uses for the superadmin panel.
ONLINE_WINDOW = datetime.timedelta(minutes=2)
MAX_ATTENDANCE_ROWS = 1000
DEFAULT_LOOKBACK = datetime.timedelta(hours=24)


def _device_payload(device):
    now = timezone.now()
    return {
        'device_id': device.device_id,
        'label': device.label,
        'protocol': device.protocol,
        'device_type': device.device_type,
        'firmware_version': device.firmware_version,
        'is_active': device.is_active,
        'is_online': bool(device.last_seen_at and now - device.last_seen_at <= ONLINE_WINDOW),
        'last_seen_at': device.last_seen_at,
    }


@api_view(['GET'])
@authentication_classes([DeveloperApiKeyAuthentication])
@permission_classes([IsAuthenticated])
def partner_device_status(request, device_id):
    """GET /api/dev-portal/partner/device/<device_id>/ - the device's
    status and the school it is assigned to."""
    device = FaceGateDevice.objects.select_related('tenant').filter(
        tenant=request.user.tenant, device_id=device_id,
    ).first()
    if device is None:
        return Response({'success': False, 'message': 'Device not found.'}, status=status.HTTP_404_NOT_FOUND)

    return Response({
        'success': True,
        'device': _device_payload(device),
        'school': {'id': str(device.tenant_id), 'name': device.tenant.name},
    })


@api_view(['POST'])
@authentication_classes([DeveloperApiKeyAuthentication])
@permission_classes([IsAuthenticated])
def partner_register_device(request):
    """POST /api/dev-portal/partner/devices/register/ - body: device_id,
    label (optional). Same get_or_create logic as facegate's own
    admin_register_device, just authenticated by API key instead of a
    school-admin JWT session."""
    device_id = str(request.data.get('device_id') or '').strip()
    label = str(request.data.get('label') or '').strip()
    if not device_id:
        return Response(
            {'success': False, 'message': 'device_id is required - it is printed on the terminal itself.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant = request.user.tenant
    if FaceGateDevice.objects.filter(device_id=device_id).exclude(tenant=tenant).exists():
        return Response(
            {'success': False, 'message': 'That device id is already registered to a different school.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    device, created = FaceGateDevice.objects.get_or_create(
        tenant=tenant, device_id=device_id, defaults={'label': label},
    )
    if not created and label:
        FaceGateDevice.objects.filter(pk=device.pk).update(label=label)
        device.label = label
    return Response({'success': True, 'device': _device_payload(device)}, status=status.HTTP_201_CREATED)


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
@authentication_classes([DeveloperApiKeyAuthentication])
@permission_classes([IsAuthenticated])
def partner_attendance(request):
    """GET /api/dev-portal/partner/attendance/ - attendance across every
    device this account's school owns (or just one, with ?device_id=...),
    newest filters first:
      - since_id: only rows with id greater than this (the preferred way
        to poll incrementally - no timezone ambiguity).
      - since / until: ISO 8601 datetimes, inclusive/exclusive respectively.
      - include_rejected=true: also return taps that were NOT recorded as
        a clock event (too_early/too_soon/already_out/wallet_empty/
        rejected - see FaceGatePunch.outcome). Omitted by default since
        most partners only want real attendance, not the full tap trail.
    Defaults to the last 24 hours when neither since_id nor since is given.
    Capped at MAX_ATTENDANCE_ROWS rows per call, oldest first."""
    rows = FaceGatePunch.objects.filter(device__tenant=request.user.tenant).select_related(
        'user', 'user__student_profile',
    )

    device_id = str(request.query_params.get('device_id') or '').strip()
    if device_id:
        rows = rows.filter(device__device_id=device_id)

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


@api_view(['POST'])
@authentication_classes([DeveloperApiKeyAuthentication])
@permission_classes([IsAuthenticated])
def partner_push_person(request):
    """POST /api/dev-portal/partner/people/ - body: person_type
    ('student'|'staff'), email, first_name, last_name, middle_name
    (optional), guardian_name/guardian_phone (students only),
    class_name (optional). Creates/updates the real User + profile and
    enrolls them on every active device this school owns - this is the
    "when the school adds a student in its portal... add the student to
    the device remotely" endpoint."""
    try:
        user, enrollments = push_person(
            request.user.tenant,
            person_type=str(request.data.get('person_type') or '').strip().lower(),
            email=request.data.get('email'),
            first_name=request.data.get('first_name') or '',
            last_name=request.data.get('last_name') or '',
            middle_name=request.data.get('middle_name') or '',
            guardian_name=request.data.get('guardian_name') or '',
            guardian_phone=request.data.get('guardian_phone') or '',
            class_name=request.data.get('class_name') or '',
        )
    except ValueError as exc:
        return Response({'success': False, 'message': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    return Response({
        'success': True,
        'email': user.email,
        'name': user.get_full_name() or user.email,
        'enrolled_on_devices': len(enrollments),
    }, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@authentication_classes([DeveloperApiKeyAuthentication])
@permission_classes([IsAuthenticated])
def partner_remove_person(request):
    """POST /api/dev-portal/partner/people/remove/ - body: email."""
    removed = remove_person(request.user.tenant, request.data.get('email'))
    if not removed:
        return Response({'success': False, 'message': 'No such person on this school.'}, status=status.HTTP_404_NOT_FOUND)
    return Response({'success': True})
