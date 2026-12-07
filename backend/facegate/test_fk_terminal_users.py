"""Asking an FK terminal which user IDs it holds (GET_USER_ID_LIST), and
finding/deleting IDs SchoolDom does not know - the usual cause of "duplicate
face" refusals."""
import json
import struct
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from rest_framework.test import APIClient

from core.models import SchoolTenant
from users.models import User

from . import fk_commands
from .models import FaceGateCommand, FaceGateDevice, FaceGateEnrollment
from .services import enroll_user_on_device
from .test_fk_protocol import DEV_ID, FK_URL, _decode, _frame
from .tests import _make_student


def user_list_body(ids, count=None, size=8):
    """The result the terminal sends: framed JSON, then one entry per user
    (ID as uint32 LE, then 4 more bytes) as the second block."""
    meta = json.dumps({
        "user_id_count": len(ids) if count is None else count,
        "one_user_id_size": size, "user_id_array": "BIN_1",
    }).encode() + b"\x00"
    entries = b"".join(struct.pack("<I", i) + b"\x01\x01\x08\x00" for i in ids)
    return struct.pack("<I", len(meta)) + meta + struct.pack("<I", len(entries)) + entries


def post_result(client, trans_id, body, blk_no="0", code="OK"):
    return client.generic(
        "POST", FK_URL, body, content_type="application/octet-stream",
        HTTP_X_FK_REQUEST_CODE="send_cmd_result", HTTP_X_FK_DEV_ID=DEV_ID,
        HTTP_X_FK_TRANS_ID=str(trans_id), HTTP_X_FK_CMD_RETURN_CODE=code, HTTP_X_FK_BLK_NO=blk_no,
    )


class UserListParsingTests(TestCase):
    def test_reads_ids_from_the_second_block(self):
        self.assertEqual(fk_commands.parse_user_id_list(user_list_body([3, 1, 12])), [1, 3, 12])

    def test_an_empty_list(self):
        self.assertEqual(fk_commands.parse_user_id_list(user_list_body([])), [])

    def test_a_different_entry_size_is_honoured(self):
        meta = json.dumps({"user_id_count": 2, "one_user_id_size": 12, "user_id_array": "BIN_1"}).encode() + b"\x00"
        entries = struct.pack("<I", 7) + b"\x00" * 8 + struct.pack("<I", 9) + b"\x00" * 8
        raw = struct.pack("<I", len(meta)) + meta + struct.pack("<I", len(entries)) + entries
        self.assertEqual(fk_commands.parse_user_id_list(raw), [7, 9])

    def test_garbage_is_not_a_user_list(self):
        self.assertIsNone(fk_commands.parse_user_id_list(b""))
        self.assertIsNone(fk_commands.parse_user_id_list(b"\x01\x02"))
        self.assertIsNone(fk_commands.parse_user_id_list(_frame({"something": "else"})))


class TerminalScanTests(TestCase):
    def setUp(self):
        cache.clear()
        self.school = SchoolTenant.objects.create(name="Scan School", schema_name="facegate_scan_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)
        self.client = APIClient()

    def poll(self):
        return self.client.generic(
            "POST", FK_URL, _frame({"fk_info": {}}), content_type="application/octet-stream",
            HTTP_X_FK_REQUEST_CODE="receive_cmd", HTTP_X_FK_DEV_ID=DEV_ID, HTTP_X_FK_TRANS_ID="T",
        )

    def test_scan_is_handed_over_and_the_answer_is_stored(self):
        command = fk_commands.queue_user_scan(self.device)
        response = self.poll()
        self.assertEqual(response["cmd_code"], "GET_USER_ID_LIST")
        self.assertEqual(response["trans_id"], str(command.pk))

        self.assertEqual(_decode(post_result(self.client, command.pk, user_list_body([2, 5, 9]))), {"response_code": "OK"})
        self.device.refresh_from_db()
        self.assertEqual(self.device.terminal_user_ids, [2, 5, 9])
        self.assertIsNotNone(self.device.terminal_users_at)
        command.refresh_from_db()
        self.assertEqual(command.status, FaceGateCommand.STATUS_OK)

    def test_a_long_answer_arrives_in_pieces(self):
        command = fk_commands.queue_user_scan(self.device)
        self.poll()
        body = user_list_body(list(range(1, 40)))
        cut = len(body) // 2
        post_result(self.client, command.pk, body[:cut], blk_no="1")
        self.device.refresh_from_db()
        self.assertIsNone(self.device.terminal_users_at)  # not stored until the last piece
        post_result(self.client, command.pk, body[cut:], blk_no="0")
        self.device.refresh_from_db()
        self.assertEqual(self.device.terminal_user_ids, list(range(1, 40)))

    def test_a_failed_or_unreadable_answer_changes_nothing(self):
        FaceGateDevice.objects.filter(pk=self.device.pk).update(terminal_user_ids=[1])
        command = fk_commands.queue_user_scan(self.device)
        self.poll()
        post_result(self.client, command.pk, b"", code="Error")
        self.device.refresh_from_db()
        self.assertEqual(self.device.terminal_user_ids, [1])
        self.assertIsNone(self.device.terminal_users_at)

        second = fk_commands.queue_user_scan(self.device)
        self.poll()
        post_result(self.client, second.pk, b"\x07\x00\x00\x00junkjunk")
        self.device.refresh_from_db()
        self.assertEqual(self.device.terminal_user_ids, [1])

    def test_only_one_scan_waits_at_a_time(self):
        self.assertIsNotNone(fk_commands.queue_user_scan(self.device))
        self.assertIsNone(fk_commands.queue_user_scan(self.device))


class TerminalUsersApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.school = SchoolTenant.objects.create(name="Users School", schema_name="facegate_users_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)
        self.admin = User.objects.create_user(email="sa@users.test", password="x", role="super_admin")
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.url = f"/api/facegate/fleet/devices/{self.device.id}/"
        self.ada = enroll_user_on_device(self.device, _make_student(self.school, "Ada", "Able", "TU001"))
        self.ben = enroll_user_on_device(self.device, _make_student(self.school, "Ben", "Bell", "TU002"))
        FaceGateEnrollment.objects.filter(pk__in=[self.ada.pk, self.ben.pk]).update(status=FaceGateEnrollment.STATUS_SYNCED)

    def hold(self, ids):
        from django.utils import timezone

        FaceGateDevice.objects.filter(pk=self.device.pk).update(terminal_user_ids=ids, terminal_users_at=timezone.now())

    def post(self, path, body=None):
        cache.clear()  # the idempotency middleware replays identical POSTs
        return self.client.post(self.url + path, body or {}, format="json")

    def test_before_any_scan_nothing_is_reported(self):
        data = self.client.get(self.url + "terminal-users/").json()
        self.assertIsNone(data["scanned_at"])

    def test_unknown_known_and_missing_ids(self):
        self.hold([1, 7, 13])  # 1 is Ada; 2 (Ben) is not on the terminal; 7 and 13 are unknown
        data = self.client.get(self.url + "terminal-users/").json()
        self.assertEqual([u["id"] for u in data["unknown"]], [7, 13])
        self.assertEqual([k["id"] for k in data["known"]], [1])
        self.assertEqual([m["id"] for m in data["missing"]], [2])

    def test_scan_endpoint_queues_one_scan(self):
        self.assertEqual(self.post("scan-users/").status_code, 200)
        self.assertEqual(self.device.commands.filter(cmd_code="GET_USER_ID_LIST").count(), 1)
        self.post("scan-users/")
        self.assertEqual(self.device.commands.filter(cmd_code="GET_USER_ID_LIST").count(), 1)

    def test_delete_unknown_ids_queues_deletes_and_updates_the_list(self):
        self.hold([1, 7, 13])
        FaceGateCommand.objects.all().delete()
        response = self.post("delete-ids/", {"ids": [7, 13]})
        self.assertEqual(response.status_code, 200, response.content)
        deletes = sorted(str(c.params["user_id"]) for c in self.device.commands.filter(cmd_code="DELETE_USER"))
        self.assertEqual(deletes, ["13", "7"])
        self.device.refresh_from_db()
        self.assertEqual(self.device.terminal_user_ids, [1])

    def test_an_id_held_by_an_enrolled_person_is_refused(self):
        FaceGateCommand.objects.all().delete()
        response = self.post("delete-ids/", {"ids": [7, self.ada.device_employee_number]})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Remove selected", response.json()["message"])
        self.assertFalse(FaceGateCommand.objects.filter(cmd_code="DELETE_USER").exists())

    def test_bad_ids_are_refused(self):
        for bad in ([], ["abc"], [0], [-3], [99999999999]):
            self.assertEqual(self.post("delete-ids/", {"ids": bad}).status_code, 400, bad)

    def test_only_superadmins(self):
        admin = User.objects.create_user(email="sch@users.test", password="x", role="school_admin", tenant=self.school)
        client = APIClient()
        client.force_authenticate(admin)
        for path in ("scan-users/", "delete-ids/"):
            self.assertEqual(client.post(self.url + path, {}, format="json").status_code, 403)
        self.assertEqual(client.get(self.url + "terminal-users/").status_code, 403)


class NeverTouchUsersSchoolDomDoesNotOwnTests(TestCase):
    """People enrolled on the terminal by hand must not be overwritten or
    deleted by SchoolDom reusing their number."""

    def setUp(self):
        cache.clear()
        self.school = SchoolTenant.objects.create(name="Safe School", schema_name="facegate_safe_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)

    def hold(self, ids):
        from django.utils import timezone

        FaceGateDevice.objects.filter(pk=self.device.pk).update(terminal_user_ids=ids, terminal_users_at=timezone.now())
        self.device.refresh_from_db()

    def test_a_number_the_terminal_holds_is_never_handed_out(self):
        self.hold([1, 2, 4])  # three people enrolled by hand
        a = enroll_user_on_device(self.device, _make_student(self.school, "Ada", "Able", "SF001"))
        b = enroll_user_on_device(self.device, _make_student(self.school, "Ben", "Bell", "SF002"))
        self.assertEqual((a.device_employee_number, b.device_employee_number), (3, 5))
        # Pushing the new people sent no delete for anyone's number.
        self.assertFalse(self.device.commands.filter(cmd_code="DELETE_USER").exists())

    def test_a_reused_number_the_terminal_does_not_hold_needs_no_delete(self):
        first = enroll_user_on_device(self.device, _make_student(self.school, "Ada", "Able", "SF003"))
        FaceGateEnrollment.objects.filter(pk=first.pk).delete()
        FaceGateCommand.objects.all().delete()
        self.hold([])  # a fresh check: the terminal holds nobody
        again = enroll_user_on_device(self.device, _make_student(self.school, "Ben", "Bell", "SF004"))
        self.assertEqual(again.device_employee_number, first.device_employee_number)
        self.assertFalse(self.device.commands.filter(cmd_code="DELETE_USER").exists())

    def test_without_a_check_a_reused_number_is_still_wiped_first(self):
        first = enroll_user_on_device(self.device, _make_student(self.school, "Ada", "Able", "SF005"))
        FaceGateEnrollment.objects.filter(pk=first.pk).delete()
        FaceGateCommand.objects.all().delete()
        enroll_user_on_device(self.device, _make_student(self.school, "Ben", "Bell", "SF006"))
        self.assertTrue(self.device.commands.filter(cmd_code="DELETE_USER").exists())

    def test_checking_the_terminal_never_deletes_anything(self):
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user(email="sa@safe.test", password="x", role="super_admin"))
        self.client.post(f"/api/facegate/fleet/devices/{self.device.id}/scan-users/", {}, format="json")
        self.assertEqual(list(self.device.commands.values_list("cmd_code", flat=True)), ["GET_USER_ID_LIST"])


class TerminalUsersCommandTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Cmd School 2", schema_name="facegate_cmd2_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)
        self.enrollment = enroll_user_on_device(self.device, _make_student(self.school, "Ada", "Able", "TC001"))

    def run_cmd(self, *args):
        out = StringIO()
        call_command("facegate", *args, stdout=out)
        return out.getvalue()

    def test_scan_users_and_deleteid(self):
        self.assertIn("Asked the terminal", self.run_cmd("scan", "--device", DEV_ID))
        with self.assertRaises(CommandError):
            self.run_cmd("users", "--device", DEV_ID)  # no answer yet

        from django.utils import timezone

        FaceGateDevice.objects.filter(pk=self.device.pk).update(
            terminal_user_ids=[self.enrollment.device_employee_number, 40], terminal_users_at=timezone.now(),
        )
        listing = self.run_cmd("users", "--device", DEV_ID)
        self.assertIn("UNKNOWN", listing)
        self.assertIn("40", listing)

        self.assertIn("Delete queued", self.run_cmd("deleteid", "--device", DEV_ID, "--id", "40"))
        self.assertTrue(self.device.commands.filter(cmd_code="DELETE_USER", params__user_id="40").exists())
        with self.assertRaises(CommandError):
            self.run_cmd("deleteid", "--device", DEV_ID, "--id", str(self.enrollment.device_employee_number))
