"""Business logic for the face-gate HTTP integration (the "cloud solution"
cmd/sn protocol) - kept out of views.py so the device-facing endpoints
there stay thin request/response plumbing. Deliberately reuses the SAME
attendance-clocking and gate-SMS primitives every other SchoolGate
terminal type (RFID desktop app, QR self-scan) already goes through,
rather than forking a parallel copy:

- users.app_views._record_attendance_clock - the shared clock-in/out
  engine every tap/scan endpoint in the platform calls.
- rfid_attendance.views.get_or_create_gate_settings /
  ._send_gate_sms / ._send_gate_sms_from_wallet - the shared
  early/late/clockout window classification and parent-SMS billing
  policy ("only a premium SchoolGate school gets it free") that already
  applies to every other gate terminal type.
- rfid_attendance.services._legacy_tenant_for_attendance - the same
  SchoolTenant -> legacy tenants.Tenant resolution every other
  attendance writer uses.

That keeps this new hardware vendor's check-ins behaving identically to
every other SchoolGate terminal a school might run side by side with it.
"""
import base64
import copy
import logging
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone

from finance.services import sms_wallet_is_dry
from rfid_attendance.services import _legacy_tenant_for_attendance
from users.app_views import AttendanceClockError, _record_attendance_clock

from .models import (
    ClassGateWindow,
    FaceGateDevice,
    FaceGateEnrollment,
    FaceGatePartnerConnection,
    FaceGatePunch,
)

logger = logging.getLogger(__name__)


def _photo_base64(user_obj):
    """Raw bytes of the user's uploaded profile photo, base64-encoded for
    this protocol's `record` field when `backupnum=50` ("photo(format is
    base64)") - this protocol pushes the actual image bytes down for the
    device's own firmware to extract a face feature from, unlike the old
    vendor's design (a URL the device fetched on its own). Returns None if
    no photo has been uploaded yet - there's nothing to push."""
    picture = getattr(user_obj, 'profile_picture', None)
    if not picture:
        return None
    try:
        picture.open('rb')
        try:
            return base64.b64encode(picture.read()).decode('ascii')
        finally:
            picture.close()
    except Exception:
        return None


def senduser_payload(enrollment):
    """The `senduser`/`setuserinfo` command body that enrolls one person's
    face on the device - see FaceGateDevice.allocate_employee_number for
    why `enrollid` can't just be the real UUID. This protocol's user-push
    commands are one-person-at-a-time (unlike the old vendor's batched
    `passinfo` array), so a device with several pending enrollments gets
    them one per heartbeat - fine for a pilot's volume.

    Returns None when the person has no photo yet, so the caller can skip
    to the next pending enrollment instead of pushing an empty command -
    the row stays PENDING_ADD until a photo is uploaded.
    """
    user_obj = enrollment.user
    photo = _photo_base64(user_obj)
    if not photo:
        return None
    return {
        'cmd': 'setuserinfo',
        'enrollid': enrollment.device_employee_number,
        'name': (user_obj.get_full_name() or user_obj.email or str(enrollment.device_employee_number))[:31],
        'backupnum': 50,
        'admin': 0,
        'record': photo,
    }


def enroll_user_on_device(device, user):
    """Queue `user` to be pushed to `device` on its next selectPassInfo
    poll. Idempotent - re-enrolling someone already pending/synced on this
    device just returns the existing row, so a bulk "enable face gate for
    this class" admin action is safe to re-run."""
    existing = FaceGateEnrollment.objects.filter(device=device, user=user).first()
    if existing:
        return existing
    with transaction.atomic():
        device_locked = FaceGateDevice.objects.select_for_update().get(pk=device.pk)
        from .fk_commands import queue_clean_slate, queue_user_push

        reused = False
        if device_locked.protocol == FaceGateDevice.PROTOCOL_FK:
            number, reused = device_locked.allocate_lowest_free_number()
        else:
            number = device_locked.allocate_employee_number()
        enrollment = FaceGateEnrollment.objects.create(
            device=device_locked, user=user, device_employee_number=number,
        )
        # A number SchoolDom used before may still hold the previous person's
        # data on the terminal; wipe it first so the new student never inherits
        # their face. If a check of the terminal says it holds nothing under
        # this number, there is nothing to wipe and nothing is sent.
        if reused and (device_locked.terminal_users_at is None or number in (device_locked.terminal_user_ids or [])):
            queue_clean_slate(device_locked, number)
        # FK terminals: send the name + number down so the operator can pick
        # the person on the device instead of typing them in.
        queue_user_push(enrollment)
        return enrollment


def unenroll_user_from_device(device, user):
    """Remove `user` from `device`'s roster. The vendor protocol has no
    delete-result feedback endpoint (unlike add, which has setPassResult),
    so there is nothing to wait for - the row is deleted the moment it is
    handed back by selectDeleteInfo (see views.device_select_delete_info),
    matching the lack of an ack step in the spec."""
    from .fk_commands import queue_user_delete
    for enrollment in FaceGateEnrollment.objects.filter(device=device, user=user):
        # A push still waiting in the queue would re-create the person
        # right after the delete - cancel it first.
        enrollment.commands.filter(status='queued').update(status='error', return_code='CANCELLED')
        queue_user_delete(device, enrollment.device_employee_number)
        enrollment.delete()


def _school_tzinfo(school):
    """Same blank/'UTC' -> platform-default fallback as
    rfid_attendance.services._school_localtime, so a device's wall-clock
    reading is interpreted in the exact same timezone every other gate
    scan's "what time is it for this school" logic already uses."""
    tz_name = str(getattr(school, 'timezone', '') or '').strip()
    if tz_name and tz_name != 'UTC':
        try:
            return ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return timezone.get_default_timezone()


def parse_device_note_time(school, note_time_str):
    """The device's own local wall-clock reading ("2025-07-22 15:43:20",
    always naive per the protocol) -> an aware datetime, on the assumption
    that the terminal is physically on-site and so reads that school's
    local time, not UTC."""
    naive = datetime.strptime(str(note_time_str).strip(), '%Y-%m-%d %H:%M:%S')
    return naive.replace(tzinfo=_school_tzinfo(school))


STAFF_TEACHER_ATTENDANCE_ROLES = {'teacher', 'school_admin', 'principal', 'school_superadmin', 'super_admin', 'accountant'}


def windows_for_student(school, gate_settings, student_profile):
    """The clock-in / late / clock-out windows that apply to this student on a
    face gate: their class's own times if the school set any, otherwise the
    school's gate settings (the same ones the RFID gates use). Returns an
    object with classify_event(time)."""
    class_id = getattr(student_profile, 'current_class_id', None)
    override = ClassGateWindow.objects.filter(tenant=school, class_ref_id=class_id).first() if class_id else None
    if override is None:
        return gate_settings
    windows = copy.copy(gate_settings)  # never saved - only borrows classify_event
    windows.early_start = override.early_start
    windows.early_end = override.early_end
    windows.clockout_start = override.clockout_start
    windows.clockout_end = override.clockout_end
    return windows


def _log_punch(device, enrollment, user, person_type, occurred_at, window, action, outcome):
    FaceGatePunch.objects.update_or_create(
        device=device, user=user, occurred_at=occurred_at,
        defaults={
            'enrollment': enrollment, 'person_type': person_type, 'window': window or '',
            'action': action, 'outcome': outcome,
        },
    )


def record_checkin(device, enrollment, occurred_at):
    """Turn one face-gate tap into attendance and a FaceGatePunch row.

    Students follow the RFID gates' rules (clock-in / late / clock-out
    windows, parent SMS), using their class's own times when set. Staff and
    admins are clocked in and out on the same school windows, on the same
    records the RFID gates write (TeacherAttendance, or hr.StaffAttendance for
    non-teaching staff), with no SMS.

    Returns True if a new attendance event was actually recorded, False if
    this was a replay, the tap was ignored, or the school's SMS wallet is dry
    (students, see finance.services.sms_wallet_is_dry). Never raises - a
    clock-ordering conflict (e.g. "already clocked out today") is swallowed
    rather than surfaced, since the device has no use for an error and the
    protocol has no per-record failure reply anyway.
    """
    if enrollment.last_note_time == occurred_at:
        return False  # exact replay of the last tap we processed
    if FaceGatePunch.objects.filter(device=device, user=enrollment.user, occurred_at=occurred_at).exists():
        return False  # an older replay of a tap already logged

    if getattr(enrollment.user, 'student_profile', None) is None:
        return _record_staff_checkin(device, enrollment, occurred_at)
    return _record_student_checkin(device, enrollment, occurred_at)


def _record_student_checkin(device, enrollment, occurred_at):
    # rfid_attendance.views import is deferred to avoid a import-time
    # circular import (that module imports academic/users models at
    # module scope the same way this one does).
    from rfid_attendance.views import get_or_create_gate_settings, _send_gate_sms, _send_gate_sms_from_wallet

    user = enrollment.user
    student_profile = user.student_profile
    school = device.tenant
    windows = windows_for_student(school, get_or_create_gate_settings(school), student_profile)
    event = windows.classify_event(occurred_at.time())
    punch = (device, enrollment, user, FaceGatePunch.PERSON_STUDENT, occurred_at, event)
    if event == 'too_early':
        _log_punch(*punch, 'none', 'too_early')
        return False

    # Same deliberate exception to "billing never blocks the thing itself"
    # that rfid_attendance._record_student_scan makes (see
    # finance.services.sms_wallet_is_dry) - a premium SchoolGate school
    # never draws from this wallet for gate texts at all, so it's exempt.
    if not (school.is_schoolgate and school.subscription_tier == 'premium') and sms_wallet_is_dry(school):
        _log_punch(*punch, 'none', 'wallet_empty')
        return False

    # Same accidental-re-tap rule as the RFID gates: a second tap shortly after
    # clocking in is not a clock-out, unless the clock-out window has opened.
    if event != 'clockout':
        from academic.models import AttendanceRecord
        from rfid_attendance.views import MIN_SECONDS_BETWEEN_CLOCK_IN_AND_OUT

        today_record = AttendanceRecord.objects.filter(student=user, date=occurred_at.date()).first()
        if (
            today_record is not None and today_record.clock_in_at and not today_record.clock_out_at
            and (occurred_at - today_record.clock_in_at).total_seconds() < MIN_SECONDS_BETWEEN_CLOCK_IN_AND_OUT
        ):
            FaceGateEnrollment.objects.filter(pk=enrollment.pk).update(last_note_time=occurred_at)
            _log_punch(*punch, 'none', 'too_soon')
            return False

    tenant_obj = _legacy_tenant_for_attendance(school)
    no_location = {
        'latitude': None, 'longitude': None, 'accuracy': None,
        'address': '', 'device_info': f'FaceGate terminal {device.device_id}'[:2000],
    }
    requested_action = 'clock_out' if event == 'clockout' else ''

    try:
        attendance, action, _message = _record_attendance_clock(
            student_user=user,
            student_profile=student_profile,
            tenant_obj=tenant_obj,
            actor=user,  # self-identification via biometric, like a QR self-scan
            location=no_location,
            attendance_date=occurred_at.date(),
            school_name=school.name,
            occurred_at=occurred_at,
            requested_action=requested_action,
            allow_clock_out_without_clock_in=(event == 'clockout'),
        )
    except AttendanceClockError:
        FaceGateEnrollment.objects.filter(pk=enrollment.pk).update(last_note_time=occurred_at)
        _log_punch(*punch, 'none', 'rejected')
        return False

    # No AttendanceRecord.idempotency_key here - that field is unique=True
    # and keyed per-scan for the RFID desktop app's own retry mechanism;
    # this app's replay protection is last_note_time + FaceGatePunch instead.
    FaceGateEnrollment.objects.filter(pk=enrollment.pk).update(last_note_time=occurred_at)
    _log_punch(*punch, action, 'recorded')

    if school.is_schoolgate and school.subscription_tier == 'premium':
        _send_gate_sms(school, user, student_profile, action, event, occurred_at=occurred_at)
    else:
        _send_gate_sms_from_wallet(school, user, student_profile, action, event, occurred_at=occurred_at)

    return True


def _record_staff_checkin(device, enrollment, occurred_at):
    """Teachers/admins -> attendance.TeacherAttendance (what the RFID gates
    use); role 'staff' with an HR profile -> hr.StaffAttendance. First tap of
    the day clocks in (late if after the clock-in window), a later one clocks
    out. No SMS."""
    from rfid_attendance.views import MIN_SECONDS_BETWEEN_CLOCK_IN_AND_OUT, get_or_create_gate_settings

    user = enrollment.user
    school = device.tenant
    event = get_or_create_gate_settings(school).classify_event(occurred_at.time())
    punch = (device, enrollment, user, FaceGatePunch.PERSON_STAFF, occurred_at, event)
    FaceGateEnrollment.objects.filter(pk=enrollment.pk).update(last_note_time=occurred_at)
    if event == 'too_early':
        _log_punch(*punch, 'none', 'too_early')
        return False

    hr_profile = getattr(user, 'hr_staff_profile', None)
    if user.role == 'staff' and hr_profile is not None:
        action, outcome = _staff_clock_hr(hr_profile, occurred_at, event, MIN_SECONDS_BETWEEN_CLOCK_IN_AND_OUT)
    else:
        action, outcome = _staff_clock_teacher(school, user, device, occurred_at, event, MIN_SECONDS_BETWEEN_CLOCK_IN_AND_OUT)
    _log_punch(*punch, action, outcome)
    return outcome == 'recorded'


def _staff_clock_teacher(school, user, device, occurred_at, event, min_seconds):
    from attendance.models import TeacherAttendance

    today = occurred_at.date()
    existing = TeacherAttendance.objects.filter(teacher=user, attendance_date=today).first()
    if existing is None:
        record = TeacherAttendance.objects.create(
            teacher=user, tenant=school, status='late' if event == 'late' else 'present',
            device_info=f'FaceGate terminal {device.device_id}'[:255],
        )
        # check_in_time / attendance_date are auto_now_add: backdate to the real tap.
        TeacherAttendance.objects.filter(pk=record.pk).update(check_in_time=occurred_at, attendance_date=today)
        return 'clock_in', 'recorded'
    if existing.check_out_time is not None:
        return 'none', 'already_out'
    if event != 'clockout' and (occurred_at - existing.check_in_time).total_seconds() < min_seconds:
        return 'none', 'too_soon'
    TeacherAttendance.objects.filter(pk=existing.pk).update(check_out_time=occurred_at)
    return 'clock_out', 'recorded'


def _staff_clock_hr(profile, occurred_at, event, min_seconds):
    from hr.models import StaffAttendance

    today = occurred_at.date()
    existing = StaffAttendance.objects.filter(staff=profile, date=today).first()
    if existing is None or existing.check_in is None:
        StaffAttendance.objects.update_or_create(
            staff=profile, date=today,
            defaults={
                'status': StaffAttendance.LATE if event == 'late' else StaffAttendance.PRESENT,
                'check_in': occurred_at.time().replace(microsecond=0),
            },
        )
        return 'clock_in', 'recorded'
    if existing.check_out is not None:
        return 'none', 'already_out'
    elapsed = (
        datetime.combine(today, occurred_at.time()) - datetime.combine(today, existing.check_in)
    ).total_seconds()
    if event != 'clockout' and elapsed < min_seconds:
        return 'none', 'too_soon'
    StaffAttendance.objects.filter(pk=existing.pk).update(check_out=occurred_at.time().replace(microsecond=0))
    return 'clock_out', 'recorded'


# ── Outside-platform partner connections (facegate.partner_api) ────────────

def connect_partner_to_device(device, partner, actor=None):
    """Link `partner` to `device`, issuing it a fresh bearer token for
    facegate.partner_api. Any existing active connection on this device is
    deactivated first - a device has at most one active partner connection
    at a time (enforced here, not by a DB constraint - same convention as
    FaceGateDevice.allocate_lowest_free_number)."""
    with transaction.atomic():
        FaceGateDevice.objects.select_for_update().get(pk=device.pk)
        FaceGatePartnerConnection.objects.filter(device=device, is_active=True).update(
            is_active=False, disconnected_at=timezone.now(), disconnected_by=actor,
        )
        return FaceGatePartnerConnection.objects.create(
            partner=partner, device=device, auth_token=secrets.token_hex(32), connected_by=actor,
        )


def disconnect_partner_from_device(device, actor=None):
    """Cut the device's active partner connection, if it has one. Blanks the
    token so it stops authenticating immediately, even if the partner's own
    system still has it cached - mirrors device_fleet's own revoke-by-blanking."""
    connection = FaceGatePartnerConnection.objects.filter(device=device, is_active=True).first()
    if connection is None:
        return False
    FaceGatePartnerConnection.objects.filter(pk=connection.pk).update(
        is_active=False, auth_token='', disconnected_at=timezone.now(), disconnected_by=actor,
    )
    return True
