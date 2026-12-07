"""Device endpoint for face-gate terminals that speak the "FK" HTTP protocol
(fk_bin_data_lib FKDataHS105, e.g. firmware ALDS37_NHSTM1W16ENR) - a second
hardware family next to the AT3003F "cloud solution" protocol in views.py.
Both feed the SAME FaceGateDevice / FaceGateEnrollment rows and the same
services.record_checkin, so a check-in from either family is clocked and
texted to parents exactly like an RFID gate tap.

Wire format, as captured from a real unit (2026-12-04):

* The device POSTs to "/" over HTTP/1.0. Routing information is in
  underscore-named headers: `request_code` (what this message is),
  `dev_id` (the unit's serial - its only credential), `trans_id`,
  `blk_no`, `blk_len`.
* Body: 4-byte little-endian length N, then N bytes of NUL-terminated JSON,
  then (for enrolment uploads) the raw biometric template. We read only
  the JSON; the template is never stored.
* Reply: the same framing, JSON `{"response_code": "OK"}`, with the
  response code and trans_id echoed as headers too.

request_codes seen so far:
  realtime_glog         one check-in: user_id, io_time "YYYYMMDDHHMMSS"
                        (device local time), verify_mode, doorMode
  realtime_enroll_data  someone enrolled a face/finger on the device's own
                        keypad: user_id, user_name, enroll_data_array
  receive_cmd           a poll for commands, carrying fk_info (firmware,
                        supported enrol types) and fk_time (device clock)

The device keeps an unacknowledged log and resends it until it gets OK, so
a check-in for an unregistered device is refused (not acked): the backlog
stays on the terminal and uploads once an admin registers it. A check-in
for a user_id SchoolDom never allocated is acked and dropped - there's no
person to attribute it to, and refusing would stall the queue behind it.

Header names: gunicorn drops request headers containing underscores, and
Django's runserver does too. In production nginx re-sends them as
X-FK-Request-Code / X-FK-Dev-Id / X-FK-Trans-Id (see
backend/facegate/docs/fk-device-setup.md). Both spellings are read here.

  send_cmd_result       the outcome of a command we handed over: trans_id
                        (our FaceGateCommand pk) + cmd_return_code header

Commands (fk_commands.py): a queued FaceGateCommand is handed over in the
reply to receive_cmd - `cmd_code` and `trans_id` headers plus a framed JSON
body - instead of "no command". That is how enrolled students' names and
numbers get onto the terminal (SET_USER_INFO), how they are removed
(DELETE_USER), and how a drifting clock is corrected (SET_TIME, queued
automatically when fk_time is more than CLOCK_SKEW_WARNING off).
"""
import json
import logging
import struct
from datetime import datetime, timedelta

from django.core.cache import cache
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import fk_commands
from .models import FaceGateDevice, FaceGateEnrollment
from .services import _school_tzinfo, record_checkin

logger = logging.getLogger(__name__)

CLOCK_SKEW_WARNING = timedelta(minutes=10)


def _header(request, name):
    """`name` like "request_code": nginx's X-FK-Request-Code first, then
    the device's own underscore header (test client / direct access)."""
    key = name.upper()
    return str(
        request.META.get(f"HTTP_X_FK_{key}") or request.META.get(f"HTTP_{key}") or ""
    ).strip()


def parse_body(raw):
    """4-byte LE length + NUL-terminated JSON (+ ignored binary) -> dict or None."""
    if len(raw) < 4:
        return None
    (length,) = struct.unpack_from("<I", raw, 0)
    chunk = raw[4:4 + length]
    try:
        text = chunk.decode("utf-8", errors="replace").rstrip("\x00 \r\n\t")
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def build_reply(trans_id, response_code="OK", status=200, cmd_code="", body_json=None):
    """Framed reply. With cmd_code, body_json is the command's parameters
    (the firmware reads them from block 0, so the framing matters)."""
    content = body_json if cmd_code else {"response_code": response_code}
    payload = json.dumps(content, ensure_ascii=False).encode("utf-8") + b"\x00"
    body = struct.pack("<I", len(payload)) + payload
    response = HttpResponse(body, content_type="application/octet-stream", status=status)
    response["response_code"] = response_code
    response["trans_id"] = str(trans_id)
    response["cmd_code"] = cmd_code
    response["blk_no"] = "0"
    response["blk_len"] = str(len(body))
    return response


def parse_io_time(school, value):
    """Device wall-clock "YYYYMMDDHHMMSS" -> aware datetime in the school's
    timezone (same rule as services.parse_device_note_time). None if bad."""
    try:
        naive = datetime.strptime(str(value).strip(), "%Y%m%d%H%M%S")
    except (TypeError, ValueError):
        return None
    return naive.replace(tzinfo=_school_tzinfo(school))


def _enrollment(device, user_id):
    try:
        number = int(str(user_id).strip())
    except (TypeError, ValueError):
        return None
    return (
        FaceGateEnrollment.objects.filter(device=device, device_employee_number=number)
        .select_related("user", "user__student_profile")
        .first()
    )


def _handle_glog(device, data):
    occurred_at = parse_io_time(device.tenant, data.get("io_time"))
    if occurred_at is None:
        logger.warning("FK device %s sent a check-in with a bad io_time %r", device.device_id, data.get("io_time"))
        return
    enrollment = _enrollment(device, data.get("user_id"))
    if enrollment is None:
        logger.info(
            "FK device %s: check-in for device user %r, who is not enrolled in SchoolDom - ignored",
            device.device_id, data.get("user_id"),
        )
        return
    record_checkin(device, enrollment, occurred_at)


def biometric_kinds(enroll_data_array):
    """FK backup numbers -> readable kinds: 0-9 fingerprints, 10 password,
    11 card, 12 face, 13-19 palm vein (FK SDK numbering). Anything else is
    kept as "type<N>" so an unexpected capture is still visible."""
    kinds = []
    for item in enroll_data_array or []:
        try:
            number = int(item.get("backup_number"))
        except (AttributeError, TypeError, ValueError):
            continue
        if 0 <= number <= 9:
            kind = "finger"
        elif number == 10:
            kind = "password"
        elif number == 11:
            kind = "card"
        elif number == 12:
            kind = "face"
        elif 13 <= number <= 19:
            kind = "palm"
        else:
            kind = f"type{number}"
        if kind not in kinds:
            kinds.append(kind)
    return kinds


def _handle_enroll_data(device, data):
    """A face/palm/finger captured on the device for this user_id - mark
    the matching enrolment synced and note what was captured. The template
    itself is never stored."""
    enrollment = _enrollment(device, data.get("user_id"))
    if enrollment is None:
        logger.info(
            "FK device %s: enrolment for device user %r (%s) has no SchoolDom match",
            device.device_id, data.get("user_id"), str(data.get("user_name") or "")[:40],
        )
        return
    kinds = [k for k in (enrollment.biometrics or "").split(",") if k]
    for kind in biometric_kinds(data.get("enroll_data_array")):
        if kind not in kinds:
            kinds.append(kind)
    FaceGateEnrollment.objects.filter(pk=enrollment.pk).update(
        status=FaceGateEnrollment.STATUS_SYNCED, error_message="",
        biometrics=",".join(kinds)[:64], updated_at=timezone.now(),
    )


def _handle_receive_cmd(device, data):
    info = data.get("fk_info") or {}
    updates = {}
    if info.get("firmware"):
        updates["firmware_version"] = str(info["firmware"])[:63]
    if info.get("fk_bin_data_lib"):
        updates["device_type"] = str(info["fk_bin_data_lib"])[:31]
    if updates:
        FaceGateDevice.objects.filter(pk=device.pk).update(**updates)

    device_now = parse_io_time(device.tenant, data.get("fk_time"))
    if device_now is not None:
        FaceGateDevice.objects.filter(pk=device.pk).update(
            clock_skew_seconds=int((device_now - timezone.now()).total_seconds()),
            clock_reported_at=timezone.now(),
        )
    if device_now is not None and abs(device_now - timezone.now()) > CLOCK_SKEW_WARNING:
        queued = fk_commands.queue_set_time(device)
        logger.warning(
            "FK device %s clock is off by %s - %s",
            device.device_id, abs(device_now - timezone.now()),
            "queued a clock sync" if queued else "a clock sync was already sent recently",
        )


def _handle_cmd_result(device, request, trans_id):
    """The device reporting how a command we handed it went. Results bigger
    than one block arrive in pieces (blk_no 1..n, then 0); we never ask for
    anything that large, so a non-final piece is simply acknowledged."""
    blk_no = _header(request, "blk_no")
    fragment_key = f"fk_frag:{device.pk}:{trans_id}"
    if blk_no not in ("", "0"):
        # A long result (a big user list) arrives in pieces, then a final
        # blk_no 0. Keep the pieces until it does.
        cache.set(fragment_key, (cache.get(fragment_key) or b"") + request.body, 600)
        return
    body = (cache.get(fragment_key) or b"") + request.body
    cache.delete(fragment_key)
    return_code = _header(request, "cmd_return_code")
    if not return_code:
        # nginx not yet forwarding X-FK-Cmd-Return-Code (fk-device-setup.md).
        logger.warning("FK device %s: send_cmd_result without cmd_return_code; assuming OK", device.device_id)
        return_code = "OK"
    command = fk_commands.apply_result(device, trans_id, return_code)
    if command is not None and command.cmd_code == "GET_USER_ID_LIST" and return_code.upper() == "OK":
        fk_commands.store_user_scan(device, body)


# Port 8001 is reachable from the internet and the serial number is the only
# credential, so an address that tries several unregistered serials is
# guessing. A real terminal that is simply not registered yet only ever
# sends its own one serial, so this never affects it.
GUESS_WINDOW_SECONDS = 600
GUESS_MAX_DISTINCT_SERIALS = 5


def client_ip(request):
    """nginx overwrites X-Forwarded-For with the real peer address."""
    forwarded = str(request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    return forwarded or str(request.META.get("REMOTE_ADDR") or "").strip() or None


def _too_many_guesses(ip, dev_id):
    if not ip:
        return False
    key = f"fk_unreg:{ip}"
    seen = cache.get(key) or []
    if dev_id not in seen:
        seen = (seen + [dev_id])[:GUESS_MAX_DISTINCT_SERIALS + 1]
        cache.set(key, seen, GUESS_WINDOW_SECONDS)
    return len(seen) > GUESS_MAX_DISTINCT_SERIALS


def _track_source_ip(device, ip):
    """Remember where the terminal connects from; note when that changes."""
    if not ip or ip == device.last_ip:
        return
    updates = {"last_ip": ip}
    if device.last_ip:
        updates.update(previous_ip=device.last_ip, ip_changed_at=timezone.now())
        logger.warning("FK device %s now connects from %s (was %s)", device.device_id, ip, device.last_ip)
    FaceGateDevice.objects.filter(pk=device.pk).update(**updates)


@csrf_exempt
@require_POST
def fk_device_api(request):
    request_code = _header(request, "request_code")
    dev_id = _header(request, "dev_id")
    trans_id = _header(request, "trans_id")
    if not dev_id or not request_code:
        # Names only, never values - says which routing header got lost on
        # the way in (nginx underscores_in_headers / proxy_set_header).
        received = sorted(k[5:] for k in request.META if k.startswith("HTTP_"))
        logger.warning("FK request without request_code/dev_id; headers received: %s", ", ".join(received))
        return HttpResponse(status=400)

    device = (
        FaceGateDevice.objects.select_related("tenant").filter(device_id=dev_id, is_active=True).first()
    )
    ip = client_ip(request)
    if device is None:
        if _too_many_guesses(ip, dev_id):
            logger.warning("FK: %s is trying many unregistered serials (latest %s) - refused", ip, dev_id)
            return HttpResponse(status=429)
        # Not acked on purpose: the terminal keeps its log and resends it
        # once the device is registered.
        logger.warning("FK device %s (%s) from %s is not registered in SchoolDom", dev_id, request_code, ip)
        return HttpResponse(status=403)

    FaceGateDevice.objects.filter(pk=device.pk).update(last_seen_at=timezone.now())
    _track_source_ip(device, ip)
    data = parse_body(request.body) or {}

    if request_code == "realtime_glog":
        _handle_glog(device, data)
    elif request_code == "realtime_enroll_data":
        _handle_enroll_data(device, data)
    elif request_code == "receive_cmd":
        _handle_receive_cmd(device, data)
        command = fk_commands.next_command(device)
        if command is None:
            return build_reply(trans_id, "ERROR_NO_CMD")
        return build_reply(
            command.pk, "OK", cmd_code=command.cmd_code,
            body_json=fk_commands.command_body(device, command),
        )
    elif request_code == "send_cmd_result":
        _handle_cmd_result(device, request, trans_id)
    else:
        logger.info("FK device %s sent unhandled request_code %r", device.device_id, request_code)

    return build_reply(trans_id, "OK")
