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
import datetime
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
from users.models import StudentProfile, User

from . import fk_commands
from .models import (
    ClassGateWindow,
    FaceGateCommand,
    FaceGateDevice,
    FaceGateEnrollment,
    FaceGatePartner,
    FaceGatePunch,
)
from .services import (
    _school_tzinfo,
    connect_partner_to_device,
    disconnect_partner_from_device,
    enroll_user_on_device,
    unenroll_user_from_device,
)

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
        'terminal_users_at': device.terminal_users_at,
        'clock_skew_seconds': device.clock_skew_seconds,
        'clock_reported_at': device.clock_reported_at,
        'school_time': now.astimezone(_school_tzinfo(device.tenant)).strftime('%Y-%m-%d %H:%M:%S'),
        'school_timezone': getattr(device.tenant, 'timezone', '') or str(timezone.get_default_timezone()),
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


STAFF_ROLES = ('teacher', 'staff', 'school_admin', 'principal', 'school_superadmin', 'accountant')
STAFF_ROLE_LABELS = {
    'teacher': 'Teacher', 'staff': 'Staff', 'school_admin': 'Admin', 'principal': 'Principal',
    'school_superadmin': 'School superadmin', 'accountant': 'Accountant',
}


SCANNER_ACCOUNT_DOMAIN = '@scanner.schooldom.internal'


def _staff_queryset(school):
    """The school's people - not the service accounts behind the scanner kiosks
    (device_fleet signs each kiosk in as a 'staff' user at this address)."""
    return (
        User.objects.filter(tenant=school, is_active=True, role__in=STAFF_ROLES)
        .exclude(email__iendswith=SCANNER_ACCOUNT_DOMAIN)
    )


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

    enrollments = {e.user_id: e for e in device.enrollments.all()}
    only = str(request.query_params.get('only') or '').strip()
    if str(request.query_params.get('people') or '').strip() == 'staff':
        staff = _staff_queryset(device.tenant)
        role = str(request.query_params.get('class') or '').strip()
        roles = [{'name': r, 'count': staff.filter(role=r).count()} for r in STAFF_ROLES if staff.filter(role=r).exists()]
        if role:
            staff = staff.filter(role=role)
        if only == 'enrolled':
            staff = staff.filter(id__in=list(enrollments))
        rows = []
        for person in staff.order_by('role', 'last_name', 'first_name')[:2000]:
            enrollment = enrollments.get(person.id)
            rows.append({
                'id': str(person.id), 'kind': 'staff',
                'name': person.get_full_name() or person.email,
                'student_id': person.email, 'admission_number': '',
                'class_name': STAFF_ROLE_LABELS.get(person.role, person.role),
                'device_number': enrollment.device_employee_number if enrollment else None,
                'status': enrollment.status if enrollment else None,
                'biometrics': [k for k in (enrollment.biometrics or '').split(',') if k] if enrollment else [],
                'error': enrollment.error_message if enrollment else '',
            })
        return Response({
            'success': True,
            'device': _device_row(device, timezone.now(), _enrollment_counts([device.id]).get(device.id)),
            'classes': [{'name': r['name'], 'label': STAFF_ROLE_LABELS.get(r['name'], r['name']), 'count': r['count']} for r in roles],
            'students': rows,
        })

    students = _student_queryset(device.tenant)
    classes = (
        students.values('current_class__name').annotate(total=Count('id')).order_by('current_class__name')
    )
    class_name = str(request.query_params.get('class') or '').strip()
    if class_name:
        students = students.filter(current_class__name=class_name)
    if only == 'enrolled':
        students = students.filter(user_id__in=list(enrollments))

    rows = []
    for student in students.order_by('current_class__name', 'user__last_name', 'user__first_name')[:2000]:
        enrollment = enrollments.get(student.user_id)
        rows.append({
            'id': str(student.id), 'kind': 'student',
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


def _selected_staff(device, data):
    staff = _staff_queryset(device.tenant)
    if data.get('all_staff'):
        return staff
    if data.get('staff_role'):
        return staff.filter(role=str(data['staff_role']).strip())
    ids = data.get('staff_ids') or []
    if not isinstance(ids, list) or not ids:
        return None
    return staff.filter(id__in=_uuids(ids[:MAX_BATCH]))


def _selected_students(device, data):
    if not (data.get('all') or data.get('class_name') or data.get('student_ids')):
        return None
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
    staff = _selected_staff(device, request.data)
    if students is None and staff is None:
        return _bad('Pick a class or at least one person.')

    people = []
    if students is not None:
        people += [s.user for s in students.order_by('current_class__name', 'user__last_name', 'user__first_name')[:MAX_BATCH]]
    if staff is not None:
        people += list(staff.order_by('role', 'last_name', 'first_name')[:MAX_BATCH])

    already = set(device.enrollments.values_list('user_id', flat=True))
    added = skipped = 0
    with transaction.atomic():
        for person in people:
            if person.id in already:
                skipped += 1
                continue
            enroll_user_on_device(device, person)
            added += 1
    if not added and not skipped:
        return _bad('No matching people found.')
    return Response({
        'success': True,
        'added': added,
        'already_enrolled': skipped,
        'message': f'{added} person(s) queued for the terminal'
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
    student_ids = request.data.get('student_ids') or []
    staff_ids = request.data.get('staff_ids') or []
    if not (isinstance(student_ids, list) and isinstance(staff_ids, list)) or not (student_ids or staff_ids):
        return _bad('Pick at least one person.')
    people = [s.user for s in _student_queryset(device.tenant).filter(id__in=_uuids(student_ids[:MAX_BATCH]))]
    people += list(_staff_queryset(device.tenant).filter(id__in=_uuids(staff_ids[:MAX_BATCH])))
    removed = 0
    with transaction.atomic():
        for person in people:
            if device.enrollments.filter(user_id=person.id).exists():
                unenroll_user_from_device(device, person)
                removed += 1
    return Response({'success': True, 'removed': removed, 'message': f'{removed} person(s) removed from the terminal.'})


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


PUNCH_LABELS = {'clock_in': 'Clock in', 'clock_out': 'Clock out', 'none': 'Ignored'}


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def fleet_punches(request, device_pk):
    """The most recent taps this terminal reported and what came of each."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    tz = _school_tzinfo(device.tenant)
    rows = []
    for punch in device.punches.select_related('user')[:40]:
        rows.append({
            'id': punch.pk,
            'name': punch.user.get_full_name() or punch.user.email,
            'person_type': punch.person_type,
            'time': punch.occurred_at.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S'),
            'window': punch.window,
            'action': punch.action,
            'action_label': PUNCH_LABELS.get(punch.action, punch.action),
            'outcome': punch.outcome,
        })
    return Response({'success': True, 'punches': rows})


# ---------------------------------------------------------------- Gate times

def _time_str(value):
    return value.strftime('%H:%M')


def _parse_time(value):
    try:
        return datetime.datetime.strptime(str(value).strip(), '%H:%M').time()
    except (TypeError, ValueError):
        return None


def _school_classes(school):
    from academic.models import Class
    from rfid_attendance.services import _legacy_tenant_for_attendance

    return Class.objects.filter(tenant=_legacy_tenant_for_attendance(school)).order_by('name', 'section')


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def fleet_gate_times(request, school_id):
    """A school's face-gate times: its default windows (the same gate
    settings the RFID gates use) and each class's own times, if any."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    school = _school(school_id)
    if school is None:
        return _bad('School not found.', status.HTTP_404_NOT_FOUND)
    from rfid_attendance.views import get_or_create_gate_settings

    settings_row = get_or_create_gate_settings(school)
    overrides = {w.class_ref_id: w for w in ClassGateWindow.objects.filter(tenant=school)}
    classes = []
    for klass in _school_classes(school):
        window = overrides.get(klass.id)
        classes.append({
            'id': klass.id,
            'name': f'{klass.name} {klass.section}'.strip() if klass.section else klass.name,
            'custom': None if window is None else {
                'early_start': _time_str(window.early_start), 'early_end': _time_str(window.early_end),
                'clockout_start': _time_str(window.clockout_start), 'clockout_end': _time_str(window.clockout_end),
            },
        })
    return Response({
        'success': True,
        'school': {
            'id': str(school.id), 'name': school.name,
            'early_start': _time_str(settings_row.early_start), 'early_end': _time_str(settings_row.early_end),
            'clockout_start': _time_str(settings_row.clockout_start), 'clockout_end': _time_str(settings_row.clockout_end),
        },
        'classes': classes,
    })


def _validated_times(data):
    """(times dict, error message). Four HH:MM values in strictly increasing order."""
    fields = ('early_start', 'early_end', 'clockout_start', 'clockout_end')
    times = {f: _parse_time(data.get(f)) for f in fields}
    if any(t is None for t in times.values()):
        return None, 'Enter all four times as HH:MM, for example 07:30.'
    ordered = [times[f] for f in fields]
    if any(a >= b for a, b in zip(ordered, ordered[1:])):
        return None, 'Times must run in order: clock-in opens, late starts, clock-out opens, clock-out closes.'
    return times, None


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_gate_times_school(request, school_id):
    """Set the whole school's clock-in / late / clock-out times. These are the
    school's gate settings, the same ones the RFID gates read, so a change here
    applies to them too, to staff on face gates, and to every class without its
    own times."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    school = _school(school_id)
    if school is None:
        return _bad('School not found.', status.HTTP_404_NOT_FOUND)
    times, error = _validated_times(request.data)
    if error:
        return _bad(error)
    from rfid_attendance.views import get_or_create_gate_settings

    settings_row = get_or_create_gate_settings(school)
    for field, value in times.items():
        setattr(settings_row, field, value)
    settings_row.save(update_fields=[*times, 'updated_at'])
    return Response({'success': True, 'message': f'School times saved for {school.name}.'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_gate_times_set(request, school_id):
    """Set (or, with reset=true, clear) a class's own clock-in / late /
    clock-out times. Times are HH:MM and must run in order: clock-in opens <
    late starts < clock-out opens < clock-out closes."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    school = _school(school_id)
    if school is None:
        return _bad('School not found.', status.HTTP_404_NOT_FOUND)
    klass = _school_classes(school).filter(pk=request.data.get('class_id') or 0).first() \
        if str(request.data.get('class_id') or '').isdigit() else None
    if klass is None:
        return _bad('Pick one of this school\'s classes.')

    if request.data.get('reset'):
        ClassGateWindow.objects.filter(tenant=school, class_ref=klass).delete()
        return Response({'success': True, 'message': f'{klass.name} now uses the school times.'})

    times, error = _validated_times(request.data)
    if error:
        return _bad(error)
    ClassGateWindow.objects.update_or_create(tenant=school, class_ref=klass, defaults=times)
    return Response({'success': True, 'message': f'Times saved for {klass.name}.'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_cancel_pending(request, device_pk):
    """Cancel pushes that have not reached the terminal yet (people still on
    "Sending to terminal"): the waiting command is dropped and the person is
    taken off the list, which frees their number. Anyone whose name is already
    on the terminal, or being delivered right now, is left alone - remove them
    with Remove selected instead. With no ids given, every waiting push is
    cancelled."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)

    student_ids = request.data.get('student_ids') or []
    staff_ids = request.data.get('staff_ids') or []
    if not (isinstance(student_ids, list) and isinstance(staff_ids, list)):
        return _bad('Pick people from the list.')

    waiting = device.enrollments.filter(status=FaceGateEnrollment.STATUS_PENDING_ADD)
    if student_ids or staff_ids:
        user_ids = list(
            _student_queryset(device.tenant).filter(id__in=_uuids(student_ids[:MAX_BATCH])).values_list('user_id', flat=True)
        ) + list(
            _staff_queryset(device.tenant).filter(id__in=_uuids(staff_ids[:MAX_BATCH])).values_list('id', flat=True)
        )
        waiting = waiting.filter(user_id__in=user_ids)

    cancelled = in_flight = 0
    with transaction.atomic():
        for enrollment in waiting:
            if enrollment.commands.filter(status=FaceGateCommand.STATUS_SENT).exists():
                in_flight += 1  # the terminal may already have it
                continue
            enrollment.commands.filter(status=FaceGateCommand.STATUS_QUEUED).update(
                status=FaceGateCommand.STATUS_ERROR, return_code='CANCELLED', completed_at=timezone.now(),
            )
            enrollment.delete()
            cancelled += 1
    message = f'{cancelled} push(es) cancelled.'
    if in_flight:
        message += f' {in_flight} already being delivered - remove them after they arrive.'
    return Response({'success': True, 'cancelled': cancelled, 'in_flight': in_flight, 'message': message})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_scan_users(request, device_pk):
    """Ask the terminal which user IDs it holds; the answer arrives with its
    next poll and shows up in fleet_terminal_users."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if device.protocol != FaceGateDevice.PROTOCOL_FK:
        return _bad('Checking users is only available on FK terminals.')
    queued = fk_commands.queue_user_scan(device)
    return Response({
        'success': True,
        'message': 'Asking the terminal for its user list - it answers within a few seconds.' if queued
        else 'A check is already waiting for this terminal.',
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def fleet_terminal_users(request, device_pk):
    """What the terminal said it holds, set against who SchoolDom enrolled.
    The terminal only lists people with a captured biometric. "Unknown" IDs
    are held by the terminal but not by SchoolDom - typically leftovers from
    people removed by hand or enrolled before, and the usual reason a new
    capture is refused as a duplicate face. "Missing" are people SchoolDom
    marks captured whose ID the terminal no longer holds."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if device.terminal_users_at is None:
        return Response({'success': True, 'scanned_at': None, 'unknown': [], 'known': [], 'missing': []})

    held = set(device.terminal_user_ids or [])
    enrollments = {
        e.device_employee_number: e for e in device.enrollments.select_related('user')
    }
    known = [
        {'id': n, 'name': enrollments[n].user.get_full_name() or enrollments[n].user.email}
        for n in sorted(held) if n in enrollments
    ]
    unknown = [{'id': n} for n in sorted(held) if n not in enrollments]
    missing = [
        {'id': n, 'name': e.user.get_full_name() or e.user.email}
        for n, e in sorted(enrollments.items())
        if e.status == FaceGateEnrollment.STATUS_SYNCED and n not in held
    ]
    return Response({
        'success': True, 'scanned_at': device.terminal_users_at,
        'unknown': unknown, 'known': known, 'missing': missing,
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_delete_ids(request, device_pk):
    """Delete IDs from the terminal that SchoolDom does not know. An ID held
    by an enrolled person is refused - remove them with Remove selected."""
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    if device.protocol != FaceGateDevice.PROTOCOL_FK:
        return _bad('Deleting IDs is only available on FK terminals.')
    raw = request.data.get('ids') or []
    if not isinstance(raw, list) or not raw:
        return _bad('Pick at least one ID.')
    ids = []
    for value in raw[:MAX_BATCH]:
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            return _bad(f'"{value}" is not a valid ID.')
        if number <= 0 or number > 4_294_967_295:
            return _bad(f'"{value}" is not a valid ID.')
        ids.append(number)
    held_by_people = set(device.enrollments.filter(device_employee_number__in=ids).values_list('device_employee_number', flat=True))
    if held_by_people:
        return _bad(
            'ID ' + ', '.join(str(n) for n in sorted(held_by_people))
            + ' belongs to someone enrolled in SchoolDom. Remove them with Remove selected instead.'
        )
    open_deletes = {
        (c.params or {}).get('user_id')
        for c in device.commands.filter(cmd_code=FaceGateCommand.DELETE_USER, status__in=fk_commands.OPEN_STATUSES)
    }
    queued = 0
    for number in sorted(set(ids)):
        if str(number) not in open_deletes:
            fk_commands.queue_user_delete(device, number)
            queued += 1
    # Take them off the remembered list now; a fresh check confirms.
    remaining = [n for n in (device.terminal_user_ids or []) if n not in set(ids)]
    FaceGateDevice.objects.filter(pk=device.pk).update(terminal_user_ids=remaining)
    return Response({'success': True, 'queued': queued, 'message': f'{queued} ID(s) will be deleted from the terminal.'})


# ── Outside-platform partners (superadmin) ──────────────────────────────
# Partners (FaceGatePartner) are SchoolDom's own curated list of outside
# platforms - only superadmin creates them. Connecting/disconnecting a
# device to one of them is also available to the device's own school admin
# (see views.admin_partner_connect/_disconnect) - this fleet version works
# across any school, the same split registration already has
# (admin_register_device vs fleet_register).

def _partner_connection_payload(connection):
    if connection is None:
        return None
    return {
        'partner_id': str(connection.partner_id),
        'partner_name': connection.partner.name,
        'auth_token': connection.auth_token,
        'connected_at': connection.connected_at,
    }


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def fleet_partners(request):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    partners = FaceGatePartner.objects.all().order_by('name')
    return Response({
        'success': True,
        'partners': [
            {'id': str(p.id), 'name': p.name, 'contact_email': p.contact_email, 'is_active': p.is_active}
            for p in partners
        ],
    })


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_partner_create(request):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    name = str(request.data.get('name') or '').strip()
    if not name:
        return _bad('name is required.')
    partner = FaceGatePartner.objects.create(
        name=name, contact_email=str(request.data.get('contact_email') or '').strip(),
    )
    return Response(
        {'success': True, 'partner': {'id': str(partner.id), 'name': partner.name}},
        status=status.HTTP_201_CREATED,
    )


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_partner_connect(request, device_pk):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    partner_ids = _uuids([request.data.get('partner_id')]) if request.data.get('partner_id') else []
    partner = FaceGatePartner.objects.filter(pk=partner_ids[0], is_active=True).first() if partner_ids else None
    if partner is None:
        return _bad('Unknown or inactive partner.')
    connection = connect_partner_to_device(device, partner, actor=request.user)
    return Response(
        {'success': True, 'connection': _partner_connection_payload(connection)}, status=status.HTTP_201_CREATED,
    )


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def fleet_partner_disconnect(request, device_pk):
    forbidden = _require_superadmin(request.user)
    if forbidden:
        return forbidden
    device = _get_device(device_pk)
    if device is None:
        return _bad('Device not found.', status.HTTP_404_NOT_FOUND)
    disconnected = disconnect_partner_from_device(device, actor=request.user)
    if not disconnected:
        return _bad('This device has no active partner connection.')
    return Response({'success': True})
