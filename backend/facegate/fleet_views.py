"""Superadmin fleet management for face-gate terminals - the face-gate
counterpart of device_fleet (POS / scanner kiosks), driven from the
SchoolDom Superadmin Panel's "Face Gates" view.

Registration works like the POS fleet: the unit's serial (FK `dev_id`,
shown in the terminal's system info) is registered to a school, and from
then on the terminal is accepted on the device port. Enrolment works like
the Assign Card wizard: pick a device, pick a class or students, and their
names and device numbers are pushed to the terminal (FK SET_USER_INFO, see
fk_commands.py). The operator then captures each face / palm / finger on
the terminal, and the roster turns green as `realtime_enroll_data` arrives.
"""
import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core.models import SchoolTenant
from users.models import StudentProfile

from . import fk_commands
from .models import FaceGateCommand, FaceGateDevice, FaceGateEnrollment
from .services import enroll_user_on_device, unenroll_user_from_device

# FK terminals poll every few seconds; two minutes of silence means offline.
ONLINE_WINDOW = timedelta(minutes=2)
MAX_BATCH = 500


def _require_superadmin(user):
    if user.role != 'super_admin' and not user.is_superuser:
        return Response(
            {'success': False, 'message': 'Only SchoolDom super administrators can manage face gates.'},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


def _bad(message, code=status.HTTP_400_BAD_REQUEST):
    return Response({'success': False, 'message': message}, status=code)


def _is_online(device, now):
    return bool(device.last_seen_at and now - device.last_seen_at <= ONLINE_WINDOW)


def _device_row(device, now, counts=None, pending_commands=0):
    counts = counts or {}
    return {
        'id': str(device.id),
        'device_id': device.device_id,
        'label': device.label,
        'protocol': device.protocol,
        'school_id': str(device.tenant_id),
        'school_name': device.tenant.name,
        'device_type': device.device_type,
        'firmware_version': device.firmware_version,
        'is_active': device.is_active,
        'is_online': _is_online(device, now),
        'last_seen_at': device.last_seen_at,
        'last_ip': device.last_ip,
        'previous_ip': device.previous_ip,
        'ip_changed_at': device.ip_changed_at,
        'created_at': device.created_at,
        'enrolled': sum(counts.values()),
        'synced': counts.get(FaceGateEnrollment.STATUS_SYNCED, 0),
        'awaiting_capture': counts.get(FaceGateEnrollment.STATUS_ON_DEVICE, 0),
        'pending_push': counts.get(FaceGateEnrollment.STATUS_PENDING_ADD, 0),
        'failed': counts.get(FaceGateEnrollment.STATUS_FAILED, 0),
        'pending_commands': pending_commands,
    }


def _enrollment_counts(device_ids):
    counts = {}
    rows = (
        FaceGateEnrollment.objects.filter(device_id__in=device_ids)
        .values('device_id', 'status').annotate(total=Count('id'))
    )
    for row in rows:
        counts.setdefault(row['device_id'], {})[row['status']] = row['total']
    return counts


def _pending_command_counts(device_ids):
    rows = (
        FaceGateCommand.objects.filter(device_id__in=device_ids, status__in=fk_commands.OPEN_STATUSES)
        .values('device_id').annotate(total=Count('id'))
    )
    return {row['device_id']: row['total'] for row in rows}


def _uuids(values):
    out = []
    for value in values:
        try:
            out.append(uuid.UUID(str(value)))
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def _school(pk):
    try:
        number = int(str(pk).strip())
    except (TypeError, ValueError):
        return None
    return SchoolTenant.objects.filter(pk=number, is_active=True).first()


def _get_device(device_pk):
    return FaceGateDevice.objects.select_related('tenant').filter(pk=device_pk).first()


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def fleet_devices(request):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    now = timezone.now()
    devices = list(FaceGateDevice.objects.select_related('tenant').order_by('tenant__name', 'label', 'device_id'))
    ids = [d.id for d in devices]
    counts = _enrollment_counts(ids)
    pending = _pending_command_counts(ids)
    rows = [_device_row(d, now, counts.get(d.id), pending.get(d.id, 0)) for d in devices]

    filter_key = str(request.query_params.get('filter') or 'all').strip()
    filters = {
        'online': lambda r: r['is_active'] and r['is_online'],
        'offline': lambda r: r['is_active'] and not r['is_online'],
        'inactive': lambda r: not r['is_active'],
        'needs_attention': lambda r: r['failed'] > 0 or (r['is_active'] and not r['is_online']),
    }
    stats = {
        'total': len(rows),
        'online': sum(1 for r in rows if filters['online'](r)),
        'offline': sum(1 for r in rows if filters['offline'](r)),
        'inactive': sum(1 for r in rows if filters['inactive'](r)),
        'enrolled': sum(r['enrolled'] for r in rows),
        'awaiting_capture': sum(r['awaiting_capture'] for r in rows),
        'failed': sum(r['failed'] for r in rows),
    }
    if filter_key in filters:
        rows = [r for r in rows if filters[filter_key](r)]
    return Response({'success': True, 'stats': stats, 'data': rows})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_register(request):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device_id = str(request.data.get('device_id') or '').strip()
    label = str(request.data.get('label') or '').strip()[:100]
    school = _school(request.data.get('school_id'))
    if not device_id:
        return _bad('Enter the terminal serial number (Device ID in the terminal\'s system info).')
    if len(device_id) > 63:
        return _bad('That serial number is too long.')
    if school is None:
        return _bad('Pick the school this terminal belongs to.')

    existing = FaceGateDevice.objects.select_related('tenant').filter(device_id=device_id).first()
    if existing and existing.tenant_id != school.id:
        return _bad(f'That terminal is already registered to {existing.tenant.name}.')
    if existing:
        updates = {'is_active': True}
        if label:
            updates['label'] = label
        FaceGateDevice.objects.filter(pk=existing.pk).update(**updates)
        device, created = _get_device(existing.pk), False
    else:
        device = FaceGateDevice.objects.create(tenant=school, device_id=device_id, label=label)
        device, created = _get_device(device.pk), True
    # A fresh terminal's clock is usually wrong - correct it on its first poll.
    fk_commands.queue_set_time(device, force=True)
    return Response(
        {'success': True, 'created': created, 'device': _device_row(device, timezone.now())},
        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
    )


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def fleet_device_detail(request, device_pk):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    counts = _enrollment_counts([device.id]).get(device.id)
    pending = _pending_command_counts([device.id]).get(device.id, 0)
    commands = [
        {
            'id': c.pk,
            'cmd_code': c.cmd_code,
            'user_id': (c.params or {}).get('user_id', ''),
            'user_name': (c.params or {}).get('user_name', ''),
            'status': c.status,
            'return_code': c.return_code,
            'attempts': c.attempts,
            'created_at': c.created_at,
            'completed_at': c.completed_at,
        }
        for c in device.commands.order_by('-id')[:30]
    ]
    return Response({'success': True, 'device': _device_row(device, timezone.now(), counts, pending), 'commands': commands})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_update(request, device_pk):
    """Rename, move to another school, or (de)activate. Moving is refused
    while students are enrolled - they belong to the old school."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)

    updates = {}
    if 'label' in request.data:
        updates['label'] = str(request.data.get('label') or '').strip()[:100]
    if 'is_active' in request.data:
        updates['is_active'] = bool(request.data.get('is_active'))
    school_id = request.data.get('school_id')
    if school_id and str(school_id) != str(device.tenant_id):
        school = _school(school_id)
        if school is None:
            return _bad('School not found.')
        if device.enrollments.exists():
            return _bad(
                f'{device.enrollments.count()} student(s) from {device.tenant.name} are still enrolled on this '
                'terminal. Remove them first, then move it.'
            )
        updates['tenant'] = school
    if updates:
        FaceGateDevice.objects.filter(pk=device.pk).update(updated_at=timezone.now(), **updates)
    device = _get_device(device.pk)
    return Response({'success': True, 'device': _device_row(device, timezone.now())})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_sync_time(request, device_pk):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if device.protocol != FaceGateDevice.PROTOCOL_FK:
        return _bad('Clock sync is only available on FK terminals.')
    queued = fk_commands.queue_set_time(device, force=True)
    message = 'Clock sync queued - the terminal applies it within a few seconds.' if queued else 'A clock sync is already waiting for this terminal.'
    return Response({'success': True, 'message': message})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_delete(request, device_pk):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if device.is_active:
        return _bad('Deactivate the terminal before deleting it.')
    device.delete()
    return Response({'success': True})


def _student_queryset(school):
    return StudentProfile.objects.filter(user__tenant=school, user__is_active=True).select_related('user', 'current_class')


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def fleet_roster(request, device_pk):
    """The school's students with their enrolment state on this terminal -
    the Enrol Students wizard's live checklist (polled while it is open)."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)

    students = _student_queryset(device.tenant)
    classes = (
        students.values('current_class__name').annotate(total=Count('id')).order_by('current_class__name')
    )
    class_name = str(request.query_params.get('class') or '').strip()
    if class_name:
        students = students.filter(current_class__name=class_name)
    only = str(request.query_params.get('only') or '').strip()
    enrollments = {e.user_id: e for e in device.enrollments.all()}
    if only == 'enrolled':
        students = students.filter(user_id__in=list(enrollments))

    rows = []
    for student in students.order_by('current_class__name', 'user__last_name', 'user__first_name')[:2000]:
        enrollment = enrollments.get(student.user_id)
        rows.append({
            'id': str(student.id),
            'name': student.user.get_full_name() or student.user.email,
            'student_id': student.student_id,
            'admission_number': student.admission_number,
            'class_name': getattr(student.current_class, 'name', '') or '',
            'device_number': enrollment.device_employee_number if enrollment else None,
            'status': enrollment.status if enrollment else None,
            'biometrics': [k for k in (enrollment.biometrics or '').split(',') if k] if enrollment else [],
            'error': enrollment.error_message if enrollment else '',
        })
    return Response({
        'success': True,
        'device': _device_row(device, timezone.now(), _enrollment_counts([device.id]).get(device.id)),
        'classes': [{'name': c['current_class__name'] or '', 'count': c['total']} for c in classes],
        'students': rows,
    })


def _selected_students(device, data):
    students = _student_queryset(device.tenant)
    if data.get('all'):
        return students
    if data.get('class_name'):
        return students.filter(current_class__name=str(data['class_name']).strip())
    ids = data.get('student_ids') or []
    if not isinstance(ids, list) or not ids:
        return None
    return students.filter(id__in=_uuids(ids[:MAX_BATCH]))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_enroll(request, device_pk):
    """Enrol students on the terminal. On an FK terminal each new enrolment
    queues a push of the name + device number; already-enrolled students
    are left as they are (safe to re-run for a whole class)."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if not device.is_active:
        return _bad('This terminal is deactivated. Reactivate it first.')
    students = _selected_students(device, request.data)
    if students is None:
        return _bad('Pick a class or at least one student.')

    with_photo = bool(request.data.get('with_photo'))
    already = set(device.enrollments.values_list('user_id', flat=True))
    added = skipped = 0
    with transaction.atomic():
        for student in students.order_by('current_class__name', 'user__last_name', 'user__first_name')[:MAX_BATCH]:
            if student.user_id in already:
                skipped += 1
                continue
            enrollment = enroll_user_on_device(device, student.user)
            if with_photo:
                # enroll_user_on_device already queued a name-only push; swap
                # it for one that carries the picture.
                enrollment.commands.filter(status=FaceGateCommand.STATUS_QUEUED).update(
                    status=FaceGateCommand.STATUS_ERROR, return_code='SUPERSEDED',
                )
                fk_commands.queue_photo_push(enrollment)
            added += 1
    if not added and not skipped:
        return _bad('No matching students found.')
    return Response({
        'success': True,
        'added': added,
        'already_enrolled': skipped,
        'message': f'{added} student(s) queued for the terminal'
                   + (f', {skipped} already on it' if skipped else '') + '.',
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_unenroll(request, device_pk):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    ids = request.data.get('student_ids') or []
    if not isinstance(ids, list) or not ids:
        return _bad('Pick at least one student.')
    removed = 0
    with transaction.atomic():
        for student in _student_queryset(device.tenant).filter(id__in=_uuids(ids[:MAX_BATCH])):
            if device.enrollments.filter(user_id=student.user_id).exists():
                unenroll_user_from_device(device, student.user)
                removed += 1
    return Response({'success': True, 'removed': removed, 'message': f'{removed} student(s) removed from the terminal.'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_push_pending(request, device_pk):
    """Re-send names that never made it: FAILED pushes are retried, and
    PENDING_ADD rows with no push queued (enrolled before pushing existed)
    get one. Never touches students already on the device."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if device.protocol != FaceGateDevice.PROTOCOL_FK:
        return _bad('Pushing names is only available on FK terminals.')
    queued = 0
    rows = device.enrollments.filter(
        Q(status=FaceGateEnrollment.STATUS_FAILED) | Q(status=FaceGateEnrollment.STATUS_PENDING_ADD),
    ).select_related('user', 'device')
    for enrollment in rows:
        if enrollment.status == FaceGateEnrollment.STATUS_FAILED:
            command = fk_commands.retry_user_push(enrollment)
        else:
            command = fk_commands.queue_user_push(enrollment)
        if command:
            queued += 1
    return Response({'success': True, 'queued': queued, 'message': f'{queued} name(s) queued for the terminal.'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_push_photos(request, device_pk):
    """Send name + SchoolDom profile picture for students on this terminal who
    have not been captured yet, so the terminal can build their face from the
    photo without the student standing in front of it. EXPERIMENTAL: whether
    the firmware turns a pushed photo into a face template is unverified, so
    try it on one student first. Anyone already captured is left alone."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if device.protocol != FaceGateDevice.PROTOCOL_FK:
        return _bad('Photo push is only available on FK terminals.')
    students = _selected_students(device, request.data)
    if students is None:
        return _bad('Pick a class or at least one student.')

    user_ids = list(students.values_list('user_id', flat=True)[:MAX_BATCH])
    queued = no_photo = already_captured = waiting = not_enrolled = 0
    enrollments = {
        e.user_id: e
        for e in device.enrollments.filter(user_id__in=user_ids).select_related('user', 'device')
    }
    for user_id in user_ids:
        enrollment = enrollments.get(user_id)
        if enrollment is None:
            not_enrolled += 1
            continue
        result = fk_commands.queue_photo_push(enrollment)
        if result == 'synced':
            already_captured += 1
        elif result == 'no_photo':
            no_photo += 1
        elif result == 'waiting':
            waiting += 1
        else:
            queued += 1
    parts = [f'{queued} photo(s) queued']
    if no_photo:
        parts.append(f'{no_photo} have no profile picture')
    if already_captured:
        parts.append(f'{already_captured} already captured')
    if not_enrolled:
        parts.append(f'{not_enrolled} not on this terminal yet')
    if waiting:
        parts.append(f'{waiting} already waiting')
    return Response({
        'success': True, 'queued': queued, 'no_photo': no_photo, 'already_captured': already_captured,
        'not_enrolled': not_enrolled, 'waiting': waiting, 'message': ', '.join(parts) + '.',
    })
