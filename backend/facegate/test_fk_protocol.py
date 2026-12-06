"""FK-protocol terminal tests, built from frames captured from a real unit
(dev_id 02016C4DBD292FCC, firmware ALDS37_NHSTM1W16ENR v102)."""
import json
import struct
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from academic.models import AttendanceRecord
from core.models import SchoolTenant

from .fk_protocol import build_reply, parse_body
from .models import FaceGateCommand, FaceGateDevice, FaceGateEnrollment
from .services import enroll_user_on_device
from .tests import _ImmediateThread, _make_student

FK_URL = "/api/facegate/fk/"
DEV_ID = "02016C4DBD292FCC"
SMS_OK = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}


def _frame(payload, trailer=b""):
    data = json.dumps(payload).encode() + b"\x00"
    return struct.pack("<I", len(data)) + data + trailer


def _decode(response):
    (length,) = struct.unpack_from("<I", response.content, 0)
    return json.loads(response.content[4:4 + length].rstrip(b"\x00"))


class FkFramingTests(TestCase):
    def test_parse_body_reads_json_and_ignores_the_binary_template(self):
        raw = _frame({"user_id": "1", "user_name": "twjp"}, trailer=b"\x8a\x00\xffBINARY")
        self.assertEqual(parse_body(raw), {"user_id": "1", "user_name": "twjp"})

    def test_parse_body_rejects_garbage(self):
        self.assertIsNone(parse_body(b"\x01"))
        self.assertIsNone(parse_body(struct.pack("<I", 3) + b"{x}"))

    def test_reply_is_length_prefixed_json_with_echo_headers(self):
        response = build_reply("RTLogSendAction", "OK")
        self.assertEqual(_decode(response), {"response_code": "OK"})
        self.assertEqual(response["response_code"], "OK")
        self.assertEqual(response["trans_id"], "RTLogSendAction")
        self.assertEqual(int(response["blk_len"]), len(response.content))


class FkDeviceTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="FK School", schema_name="facegate_fk_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)
        self.student = _make_student(self.school, "Face", "Student", "FK001", phone="08010000123")
        self.enrollment = enroll_user_on_device(self.device, self.student)
        self.client = APIClient()

    def _post(self, request_code, payload, dev_id=DEV_ID, nginx=True, trailer=b""):
        prefix = "HTTP_X_FK_" if nginx else "HTTP_"
        headers = {
            f"{prefix}REQUEST_CODE": request_code,
            f"{prefix}DEV_ID": dev_id,
            f"{prefix}TRANS_ID": "TestAction",
        }
        return self.client.generic(
            "POST", FK_URL, _frame(payload, trailer), content_type="application/octet-stream", **headers,
        )

    def _glog(self, io_time, user_id=None, **kwargs):
        return self._post("realtime_glog", {
            "doorMode": "open", "fk_bin_data_lib": "FKDataHS105", "io_mode": 285212736,
            "io_time": io_time, "log_image": None,
            "user_id": str(user_id if user_id is not None else self.enrollment.device_employee_number),
            "verify_mode": 20,
        }, **kwargs)

    def _with_sms(self):
        return patch("rfid_attendance.views.threading.Thread", _ImmediateThread), patch(
            "finance.services._dispatch_wallet_sms", return_value=SMS_OK,
        )

    def _fund_wallet(self):
        from finance.services import get_or_create_sms_wallet

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

    def test_a_morning_check_in_clocks_the_student_in(self):
        self._fund_wallet()
        thread_patch, sms_patch = self._with_sms()
        with thread_patch, sms_patch as send:
            response = self._glog("20260115080000")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(_decode(response), {"response_code": "OK"})
        record = AttendanceRecord.objects.get(student=self.student)
        self.assertIsNotNone(record.clock_in_at)
        send.assert_called_once()
        self.device.refresh_from_db()
        self.assertIsNotNone(self.device.last_seen_at)

    def test_the_raw_underscore_headers_work_too(self):
        self._fund_wallet()
        thread_patch, sms_patch = self._with_sms()
        with thread_patch, sms_patch:
            response = self._glog("20260115080000", nginx=False)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(AttendanceRecord.objects.filter(student=self.student).exists())

    def test_a_resent_check_in_is_not_recorded_twice(self):
        self._fund_wallet()
        thread_patch, sms_patch = self._with_sms()
        with thread_patch, sms_patch as send:
            self._glog("20260115080000")
            self._glog("20260115080000")
        self.assertEqual(AttendanceRecord.objects.filter(student=self.student).count(), 1)
        send.assert_called_once()

    def test_an_unknown_device_user_is_acked_and_ignored(self):
        response = self._glog("20260115080000", user_id=999)
        self.assertEqual(_decode(response), {"response_code": "OK"})
        self.assertFalse(AttendanceRecord.objects.exists())

    def test_a_bad_io_time_is_acked_not_crashed(self):
        response = self._glog("not-a-time")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(AttendanceRecord.objects.exists())

    def test_an_unregistered_device_is_refused_so_it_keeps_its_log(self):
        response = self._glog("20260115080000", dev_id="NOT-REGISTERED")
        self.assertEqual(response.status_code, 403)

    def test_an_inactive_device_is_refused(self):
        FaceGateDevice.objects.filter(pk=self.device.pk).update(is_active=False)
        self.assertEqual(self._glog("20260115080000").status_code, 403)

    def test_missing_routing_headers_is_a_bad_request(self):
        response = self.client.generic("POST", FK_URL, _frame({}), content_type="application/octet-stream")
        self.assertEqual(response.status_code, 400)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(FK_URL).status_code, 405)

    def test_device_enrolment_marks_the_enrollment_synced_without_storing_the_template(self):
        response = self._post("realtime_enroll_data", {
            "enroll_data_array": [{"backup_number": 12, "enroll_data": "BIN_1"}],
            "user_id": str(self.enrollment.device_employee_number), "user_name": "twjp",
            "user_privilege": "USER",
        }, trailer=b"\x8a\x00\xffTEMPLATE")
        self.assertEqual(_decode(response), {"response_code": "OK"})
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.status, FaceGateEnrollment.STATUS_SYNCED)
        self.assertEqual(self.enrollment.biometrics, "face")

    def test_receive_cmd_says_no_command_and_records_firmware(self):
        from django.utils import timezone

        from .services import _school_tzinfo

        FaceGateCommand.objects.all().delete()
        device_now = timezone.now().astimezone(_school_tzinfo(self.school)).strftime("%Y%m%d%H%M%S")
        response = self._post("receive_cmd", {
            "fk_info": {
                "face_data_ver": 1024, "firmware": "ALDS37_NHSTM1W16ENR v102",
                "fk_bin_data_lib": "FKDataHS105", "supported_enroll_data": ["FACE", "FP"],
            },
            "fk_name": "Device", "fk_time": device_now,
        })
        self.assertEqual(_decode(response), {"response_code": "ERROR_NO_CMD"})
        self.assertEqual(response["response_code"], "ERROR_NO_CMD")
        self.device.refresh_from_db()
        self.assertEqual(self.device.firmware_version, "ALDS37_NHSTM1W16ENR v102")
        self.assertEqual(self.device.device_type, "FKDataHS105")


class FaceGateCommandTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Cmd School", schema_name="facegate_cmd_school")
        self.a = _make_student(self.school, "Ada", "Able", "CMD001")
        self.b = _make_student(self.school, "Ben", "Bell", "CMD002")

    def _run(self, *args):
        out = StringIO()
        call_command("facegate", *args, stdout=out)
        return out.getvalue()

    def test_register_enroll_and_list(self):
        self._run("register", "--school", "facegate_cmd_school", "--device", DEV_ID, "--label", "Main gate")
        device = FaceGateDevice.objects.get(device_id=DEV_ID)
        self.assertEqual(device.tenant, self.school)
        self.assertEqual(device.label, "Main gate")

        output = self._run("enroll", "--device", DEV_ID, "--all")
        self.assertEqual(device.enrollments.count(), 2)
        self.assertIn(self.a.get_full_name(), output)
        self.assertIn(self.b.get_full_name(), output)

        # Re-running is safe: same numbers, no duplicates.
        self._run("enroll", "--device", DEV_ID, "--student", "CMD001")
        self.assertEqual(device.enrollments.count(), 2)

    def test_an_unknown_class_lists_the_real_class_names(self):
        from django.core.management.base import CommandError

        self._run("register", "--school", "facegate_cmd_school", "--device", DEV_ID)
        with self.assertRaises(CommandError) as ctx:
            self._run("enroll", "--device", DEV_ID, "--class", "JSS 1")
        self.assertIn("Classes it has", str(ctx.exception))
        self.assertIn("(no class)", self._run("classes", "--school", "facegate_cmd_school"))

    def test_register_refuses_a_device_owned_by_another_school(self):
        other = SchoolTenant.objects.create(name="Other", schema_name="facegate_other_school")
        FaceGateDevice.objects.create(tenant=other, device_id=DEV_ID)
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self._run("register", "--school", "facegate_cmd_school", "--device", DEV_ID)
