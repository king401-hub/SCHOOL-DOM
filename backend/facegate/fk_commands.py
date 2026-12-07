"""Server-to-device commands for FK-protocol face gates (see fk_protocol.py).

The terminal polls with `receive_cmd` every few seconds. When a command is
queued, the reply to that poll carries it (`cmd_code` + `trans_id` headers,
framed JSON body); the device runs it and reports back with a
`send_cmd_result` request carrying the same trans_id and a
`cmd_return_code` header. Wire behaviour follows the community FK protocol
notes (verified on WS535/WS545 firmware), adapted for our device family:

* SET_USER_INFO {user_id, user_name, user_privilege} creates a person on the
  terminal with no biometrics yet, so the operator can pick them from the
  user list and capture face / palm / finger without typing anything.
  It is NEVER sent for someone who already has biometrics on the device: on
  an existing user it makes the firmware rebuild its whole user table. Only
  PENDING_ADD enrolments are pushed, and it is never auto-retried.
* DELETE_USER {user_id} removes a person and their templates.
* SET_TIME {time: YYYYMMDDhhmmss} - stamped at delivery, not at queue time,
  so it isn't seconds stale by the time the device picks it up.
"""
import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import FaceGateCommand, FaceGateDevice, FaceGateEnrollment

logger = logging.getLogger(__name__)

# A sent command with no send_cmd_result after this long is given up on
# (idempotent ones are re-sent instead, up to MAX_ATTEMPTS).
SENT_TIMEOUT = timedelta(minutes=2)
MAX_ATTEMPTS = 3
RETRYABLE = {FaceGateCommand.SET_TIME, FaceGateCommand.DELETE_USER}
OPEN_STATUSES = (FaceGateCommand.STATUS_QUEUED, FaceGateCommand.STATUS_SENT)
CLOCK_SYNC_MIN_INTERVAL = timedelta(hours=1)
DEVICE_NAME_MAX = 24


def device_user_name(user):
    name = (user.get_full_name() or '').strip() or (user.email or '').split('@')[0]
    return ' '.join(name.split())[:DEVICE_NAME_MAX]


def _is_fk(device):
    return device.protocol == FaceGateDevice.PROTOCOL_FK


def queue_user_push(enrollment):
    """Queue SET_USER_INFO for a PENDING_ADD enrolment on an FK terminal.
    No-op (returns None) for any other state or protocol, or if a push for
    this enrolment is already waiting."""
    device = enrollment.device
    if not _is_fk(device) or enrollment.status != FaceGateEnrollment.STATUS_PENDING_ADD:
        return None
    if enrollment.commands.filter(cmd_code=FaceGateCommand.SET_USER_INFO, status__in=OPEN_STATUSES).exists():
        return None
    return FaceGateCommand.objects.create(
        device=device,
        enrollment=enrollment,
        cmd_code=FaceGateCommand.SET_USER_INFO,
        params={
            'user_id': str(enrollment.device_employee_number),
            'user_name': device_user_name(enrollment.user),
            'user_privilege': 'USER',
        },
    )


def retry_user_push(enrollment):
    """Admin "retry" on a FAILED enrolment: back to PENDING_ADD and queue
    the push again. Synced / on-device rows are left alone (see module
    docstring - a second SET_USER_INFO on an existing user is destructive)."""
    if enrollment.status != FaceGateEnrollment.STATUS_FAILED:
        return None
    FaceGateEnrollment.objects.filter(pk=enrollment.pk).update(
        status=FaceGateEnrollment.STATUS_PENDING_ADD, error_message='', updated_at=timezone.now(),
    )
    enrollment.status = FaceGateEnrollment.STATUS_PENDING_ADD
    return queue_user_push(enrollment)


def queue_user_delete(device, device_number):
    if not _is_fk(device):
        return None
    return FaceGateCommand.objects.create(
        device=device, cmd_code=FaceGateCommand.DELETE_USER, params={'user_id': str(device_number)},
    )


def queue_clean_slate(device, device_number):
    """Before a reused number gets a new person: drop any delete still
    waiting for that number (so a late retry can't remove the NEW person),
    then queue a fresh DELETE_USER so the terminal holds nothing under it."""
    if not _is_fk(device):
        return None
    uid = str(device_number)
    for old in device.commands.filter(cmd_code=FaceGateCommand.DELETE_USER, status__in=OPEN_STATUSES):
        if (old.params or {}).get('user_id') == uid:
            FaceGateCommand.objects.filter(pk=old.pk).update(
                status=FaceGateCommand.STATUS_ERROR, return_code='SUPERSEDED', completed_at=timezone.now(),
            )
    return queue_user_delete(device, device_number)


def queue_user_scan(device):
    """Ask the terminal which user IDs it holds. None if a scan is already
    waiting or the device is not FK."""
    if not _is_fk(device):
        return None
    if device.commands.filter(cmd_code=FaceGateCommand.GET_USER_ID_LIST, status__in=OPEN_STATUSES).exists():
        return None
    return FaceGateCommand.objects.create(device=device, cmd_code=FaceGateCommand.GET_USER_ID_LIST, params={})


def parse_blocks(raw):
    """Split a framed body (uint32 LE length + block, repeated) into its blocks."""
    import struct

    blocks, offset = [], 0
    while offset + 4 <= len(raw):
        (length,) = struct.unpack_from('<I', raw, offset)
        if length == 0 or offset + 4 + length > len(raw):
            break
        blocks.append(raw[offset + 4:offset + 4 + length])
        offset += 4 + length
    return blocks


def parse_user_id_list(raw):
    """GET_USER_ID_LIST result -> sorted user IDs, or None if it isn't one.
    Block 0 is JSON {user_id_count, one_user_id_size, user_id_array: "BIN_1"};
    block 1 holds one fixed-size entry per user, the ID first (uint32 LE)."""
    import json

    blocks = parse_blocks(raw)
    if not blocks:
        return None
    try:
        meta = json.loads(blocks[0].rstrip(b'\x00 \r\n\t').decode('utf-8', errors='replace'))
    except ValueError:
        return None
    if not isinstance(meta, dict) or 'user_id_count' not in meta:
        return None
    try:
        size = int(meta.get('one_user_id_size') or 8)
        count = int(meta.get('user_id_count') or 0)
    except (TypeError, ValueError):
        return None
    entries = blocks[1] if len(blocks) > 1 else b''
    if size < 4:
        return None
    ids = {int.from_bytes(entries[i:i + 4], 'little') for i in range(0, len(entries) - size + 1, size)}
    if len(ids) != count:
        logger.warning('GET_USER_ID_LIST said %s users but %s were readable', count, len(ids))
    return sorted(ids)


def store_user_scan(device, raw):
    ids = parse_user_id_list(raw)
    if ids is None:
        logger.warning('FK device %s: unreadable GET_USER_ID_LIST result', device.device_id)
        return None
    FaceGateDevice.objects.filter(pk=device.pk).update(
        terminal_user_ids=ids, terminal_users_at=timezone.now(), updated_at=timezone.now(),
    )
    return ids


def queue_set_time(device, force=False):
    """Queue a clock sync. Without `force`, at most one per
    CLOCK_SYNC_MIN_INTERVAL (the automatic skew fix calls this every poll)."""
    if not _is_fk(device):
        return None
    existing = device.commands.filter(cmd_code=FaceGateCommand.SET_TIME)
    if existing.filter(status__in=OPEN_STATUSES).exists():
        return None
    if not force and existing.filter(created_at__gte=timezone.now() - CLOCK_SYNC_MIN_INTERVAL).exists():
        return None
    return FaceGateCommand.objects.create(device=device, cmd_code=FaceGateCommand.SET_TIME, params={})


def _expire_stale(device, now):
    stale = device.commands.filter(status=FaceGateCommand.STATUS_SENT, sent_at__lt=now - SENT_TIMEOUT)
    for command in stale.select_related('enrollment'):
        if command.cmd_code == FaceGateCommand.DELETE_USER and _number_reassigned_since(device, command):
            # The number has a new owner now; resending the delete would remove them.
            FaceGateCommand.objects.filter(pk=command.pk).update(
                status=FaceGateCommand.STATUS_ERROR, return_code='SUPERSEDED', completed_at=now,
            )
            continue
        if command.cmd_code in RETRYABLE and command.attempts < MAX_ATTEMPTS:
            FaceGateCommand.objects.filter(pk=command.pk).update(status=FaceGateCommand.STATUS_QUEUED)
            continue
        FaceGateCommand.objects.filter(pk=command.pk).update(
            status=FaceGateCommand.STATUS_ERROR, return_code='NO_REPLY', completed_at=now,
        )
        if command.cmd_code == FaceGateCommand.SET_USER_INFO and command.enrollment_id:
            _mark_push_failed(command.enrollment_id, 'The terminal never confirmed the push. Retry it.')


def _number_reassigned_since(device, delete_command):
    uid = (delete_command.params or {}).get('user_id')
    later = device.commands.filter(cmd_code=FaceGateCommand.SET_USER_INFO, id__gt=delete_command.pk)
    return any((c.params or {}).get('user_id') == uid for c in later)


def next_command(device):
    """The command to hand over in reply to this `receive_cmd` poll, already
    marked SENT - or None."""
    now = timezone.now()
    with transaction.atomic():
        _expire_stale(device, now)
        command = (
            FaceGateCommand.objects.select_for_update()
            .filter(device=device, status=FaceGateCommand.STATUS_QUEUED)
            .order_by('id')
            .first()
        )
        if command is None:
            return None
        command.status = FaceGateCommand.STATUS_SENT
        command.sent_at = now
        command.attempts += 1
        command.save(update_fields=['status', 'sent_at', 'attempts'])
    return command


def command_body(device, command):
    """JSON parameters to put on the wire for this command."""
    params = dict(command.params or {})
    if command.cmd_code == FaceGateCommand.SET_TIME and not params.get('time'):
        from .services import _school_tzinfo

        params['time'] = timezone.now().astimezone(_school_tzinfo(device.tenant)).strftime('%Y%m%d%H%M%S')
    return params


def _mark_push_failed(enrollment_id, message):
    FaceGateEnrollment.objects.filter(
        pk=enrollment_id, status=FaceGateEnrollment.STATUS_PENDING_ADD,
    ).update(status=FaceGateEnrollment.STATUS_FAILED, error_message=message[:255], updated_at=timezone.now())


def apply_result(device, trans_id, return_code):
    """Record a `send_cmd_result`. Returns the command, or None if the
    trans_id isn't one of ours (e.g. a result for a command another server
    queued before this one took over the device)."""
    try:
        pk = int(str(trans_id).strip())
    except (TypeError, ValueError):
        return None
    command = FaceGateCommand.objects.filter(device=device, pk=pk).first()
    if command is None:
        logger.info("FK device %s: result for unknown trans_id %r", device.device_id, trans_id)
        return None

    code = (return_code or '').strip()
    ok = code.upper() == 'OK'
    now = timezone.now()
    FaceGateCommand.objects.filter(pk=command.pk).update(
        status=FaceGateCommand.STATUS_OK if ok else FaceGateCommand.STATUS_ERROR,
        return_code=code[:63],
        completed_at=now,
    )
    if command.cmd_code == FaceGateCommand.SET_USER_INFO and command.enrollment_id:
        if ok:
            FaceGateEnrollment.objects.filter(
                pk=command.enrollment_id, status=FaceGateEnrollment.STATUS_PENDING_ADD,
            ).update(status=FaceGateEnrollment.STATUS_ON_DEVICE, error_message='', updated_at=now)
        else:
            _mark_push_failed(command.enrollment_id, f'The terminal refused the push ({code or "no code"}).')
    elif not ok:
        logger.warning("FK device %s: %s #%s failed with %r", device.device_id, command.cmd_code, pk, code)
    return command
