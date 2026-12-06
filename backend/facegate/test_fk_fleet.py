"""FK command queue (SET_USER_INFO / DELETE_USER / SET_TIME over
receive_cmd + send_cmd_result) and the superadmin Face Gates fleet API."""
import io
import struct
from datetime import timedelta

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from academic.models import Class
from core.models import SchoolTenant
from users.models import StudentProfile, User

from . import fk_commands
from .fk_protocol import biometric_kinds
from .models import FaceGateCommand, FaceGateDevice, FaceGateEnrollment
from .services import enroll_user_on_device, unenroll_user_from_device
from .test_fk_protocol import DEV_ID, FK_URL, _decode, _frame
from .tests import _make_student


def _post(client, request_code, payload=None, trans_id="T1", extra=None):
    headers = {
        "HTTP_X_FK_REQUEST_CODE": request_code,
        "HTTP_X_FK_DEV_ID": DEV_ID,
        "HTTP_X_FK_TRANS_ID": str(trans_id),
    }
    headers.update(extra or {})
    return client.generic("POST", FK_URL, _frame(payload or {}), content_type="application/octet-stream", **headers)


class FkCommandQueueTests(TestCase):
    def setUp(self):
        cache.clear()
        self.school = SchoolTenant.objects.create(name="Queue School", schema_name="facegate_queue_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)
        self.student = _make_student(self.school, "Tolu", "Adebayo", "Q001")
        self.client = APIClient()

    def _poll(self):
        return _post(self.client, "receive_cmd", {"fk_info": {}, "fk_name": "Device"})

    def test_enrolling_queues_the_name_and_number(self):
        enrollment = enroll_user_on_device(self.device, self.student)
        command = FaceGateCommand.objects.get()
        self.assertEqual(command.cmd_code, "SET_USER_INFO")
        self.assertEqual(command.enrollment, enrollment)
        self.assertEqual(command.params, {
            "user_id": str(enrollment.device_employee_number),
            "user_name": self.student.get_full_name(),
            "user_privilege": "USER",
        })

    def test_a_command_queued_after_an_idle_poll_is_delivered_on_the_next_poll(self):
        # Identical poll bodies must never be answered from the idempotency cache.
        self.assertEqual(self._poll()["response_code"], "ERROR_NO_CMD")
        enroll_user_on_device(self.device, self.student)
        self.assertEqual(self._poll()["cmd_code"], "SET_USER_INFO")

    def test_removing_students_frees_their_numbers_for_the_next_push(self):
        b = _make_student(self.school, "Bola", "Bello", "Q002")
        c = _make_student(self.school, "Chidi", "Cole", "Q003")
        numbers = [enroll_user_on_device(self.device, u).device_employee_number for u in (self.student, b, c)]
        self.assertEqual(numbers, [1, 2, 3])

        unenroll_user_from_device(self.device, self.student)
        unenroll_user_from_device(self.device, b)
        again = enroll_user_on_device(self.device, b).device_employee_number
        also = enroll_user_on_device(self.device, self.student).device_employee_number
        self.assertEqual((again, also), (1, 2))
        # A brand-new student never takes a number somebody still holds.
        d = _make_student(self.school, "Dayo", "Dada", "Q004")
        self.assertEqual(enroll_user_on_device(self.device, d).device_employee_number, 4)

    def test_a_reused_number_is_wiped_on_the_terminal_before_the_new_person_is_sent(self):
        first = enroll_user_on_device(self.device, self.student)
        unenroll_user_from_device(self.device, self.student)
        FaceGateCommand.objects.all().delete()
        b = _make_student(self.school, "Bola", "Bello", "Q002")
        reused = enroll_user_on_device(self.device, b)
        self.assertEqual(reused.device_employee_number, first.device_employee_number)
        codes = list(FaceGateCommand.objects.order_by("id").values_list("cmd_code", flat=True))
        self.assertEqual(codes, ["DELETE_USER", "SET_USER_INFO"])
        self.assertEqual(self._poll()["cmd_code"], "DELETE_USER")
        self.assertEqual(self._poll()["cmd_code"], "SET_USER_INFO")

    def test_a_fresh_number_gets_no_delete(self):
        enroll_user_on_device(self.device, self.student)
        self.assertEqual(list(FaceGateCommand.objects.values_list("cmd_code", flat=True)), ["SET_USER_INFO"])

    def test_an_old_delete_is_not_resent_over_the_new_owner_of_the_number(self):
        first = enroll_user_on_device(self.device, self.student)
        unenroll_user_from_device(self.device, self.student)
        FaceGateCommand.objects.filter(cmd_code="SET_USER_INFO").delete()
        old_delete = FaceGateCommand.objects.get(cmd_code="DELETE_USER")
        self._poll()  # old delete handed over, no reply yet
        b = _make_student(self.school, "Bola", "Bello", "Q002")
        enroll_user_on_device(self.device, b)
        self.assertEqual(
            FaceGateCommand.objects.get(pk=old_delete.pk).return_code, "SUPERSEDED",
        )  # superseded by the fresh delete for the same number
        FaceGateCommand.objects.update(sent_at=timezone.now() - timedelta(minutes=5))
        self._poll()
        self.assertEqual(FaceGateCommand.objects.get(pk=old_delete.pk).status, FaceGateCommand.STATUS_ERROR)
        self.assertEqual(first.device_employee_number, 1)

    def test_a_cloud_protocol_device_gets_no_fk_commands(self):
        self.device.protocol = FaceGateDevice.PROTOCOL_CLOUD
        self.device.save()
        enroll_user_on_device(self.device, self.student)
        self.assertFalse(FaceGateCommand.objects.exists())

    def test_the_poll_reply_carries_the_command_then_the_result_marks_it_on_device(self):
        enrollment = enroll_user_on_device(self.device, self.student)
        command = FaceGateCommand.objects.get()

        response = self._poll()
        self.assertEqual(response["cmd_code"], "SET_USER_INFO")
        self.assertEqual(response["trans_id"], str(command.pk))
        self.assertEqual(response["response_code"], "OK")
        self.assertEqual(_decode(response)["user_id"], str(enrollment.device_employee_number))
        command.refresh_from_db()
        self.assertEqual(command.status, FaceGateCommand.STATUS_SENT)
        self.assertEqual(command.attempts, 1)

        # Nothing else queued: the next poll is a plain "no command".
        self.assertEqual(self._poll()["response_code"], "ERROR_NO_CMD")

        result = _post(self.client, "send_cmd_result", trans_id=command.pk, extra={"HTTP_X_FK_CMD_RETURN_CODE": "OK"})
        self.assertEqual(_decode(result), {"response_code": "OK"})
        command.refresh_from_db()
        enrollment.refresh_from_db()
        self.assertEqual(command.status, FaceGateCommand.STATUS_OK)
        self.assertEqual(enrollment.status, FaceGateEnrollment.STATUS_ON_DEVICE)

    def test_a_refused_push_marks_the_enrolment_failed_and_retry_requeues_it(self):
        enrollment = enroll_user_on_device(self.device, self.student)
        command = FaceGateCommand.objects.get()
        self._poll()
        _post(self.client, "send_cmd_result", trans_id=command.pk, extra={"HTTP_X_FK_CMD_RETURN_CODE": "ERROR"})
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, FaceGateEnrollment.STATUS_FAILED)
        self.assertIn("ERROR", enrollment.error_message)

        retry = fk_commands.retry_user_push(enrollment)
        self.assertIsNotNone(retry)
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, FaceGateEnrollment.STATUS_PENDING_ADD)

    def test_capturing_on_the_device_marks_synced_with_the_biometrics(self):
        enrollment = enroll_user_on_device(self.device, self.student)
        _post(self.client, "realtime_enroll_data", {
            "user_id": str(enrollment.device_employee_number),
            "enroll_data_array": [{"backup_number": 12}, {"backup_number": 13}, {"backup_number": 0}],
        })
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, FaceGateEnrollment.STATUS_SYNCED)
        self.assertEqual(enrollment.biometrics, "face,palm,finger")

    def test_biometric_kinds(self):
        self.assertEqual(biometric_kinds([{"backup_number": 3}, {"backup_number": 5}, {"backup_number": 11}]), ["finger", "card"])
        self.assertEqual(biometric_kinds([{"backup_number": 42}, {"x": 1}, "junk"]), ["type42"])

    def test_a_synced_person_is_never_pushed_again(self):
        enrollment = enroll_user_on_device(self.device, self.student)
        FaceGateCommand.objects.all().delete()
        FaceGateEnrollment.objects.filter(pk=enrollment.pk).update(status=FaceGateEnrollment.STATUS_SYNCED)
        enrollment.refresh_from_db()
        self.assertIsNone(fk_commands.queue_user_push(enrollment))
        self.assertIsNone(fk_commands.retry_user_push(enrollment))
        self.assertFalse(FaceGateCommand.objects.exists())

    def test_unenrolling_cancels_a_waiting_push_and_queues_a_delete(self):
        enrollment = enroll_user_on_device(self.device, self.student)
        number = enrollment.device_employee_number
        unenroll_user_from_device(self.device, self.student)
        push = FaceGateCommand.objects.get(cmd_code="SET_USER_INFO")
        self.assertEqual((push.status, push.return_code), ("error", "CANCELLED"))
        delete = FaceGateCommand.objects.get(cmd_code="DELETE_USER")
        self.assertEqual(delete.params, {"user_id": str(number)})
        self.assertFalse(FaceGateEnrollment.objects.exists())

    def test_a_skewed_clock_queues_one_sync_stamped_at_delivery(self):
        _post(self.client, "receive_cmd", {"fk_time": "20000101000000"})
        sync = FaceGateCommand.objects.get(cmd_code="SET_TIME")
        self.assertEqual(sync.params, {})
        # Delivered on that same poll, with the time filled in.
        sync.refresh_from_db()
        self.assertEqual(sync.status, FaceGateCommand.STATUS_SENT)
        # A second skewed poll within the hour does not pile up more syncs.
        _post(self.client, "send_cmd_result", trans_id=sync.pk, extra={"HTTP_X_FK_CMD_RETURN_CODE": "OK"})
        _post(self.client, "receive_cmd", {"fk_time": "20000101000000"})
        self.assertEqual(FaceGateCommand.objects.filter(cmd_code="SET_TIME").count(), 1)

    def test_set_time_body_has_the_school_wall_clock(self):
        command = fk_commands.queue_set_time(self.device, force=True)
        body = fk_commands.command_body(self.device, command)
        self.assertRegex(body["time"], r"^\d{14}$")

    def test_a_push_the_device_never_confirms_is_failed_not_resent(self):
        enrollment = enroll_user_on_device(self.device, self.student)
        self._poll()
        FaceGateCommand.objects.update(sent_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self._poll()["response_code"], "ERROR_NO_CMD")
        enrollment.refresh_from_db()
        self.assertEqual(enrollment.status, FaceGateEnrollment.STATUS_FAILED)
        self.assertEqual(FaceGateCommand.objects.get().return_code, "NO_REPLY")

    def test_an_unconfirmed_delete_is_resent(self):
        command = fk_commands.queue_user_delete(self.device, 7)
        self._poll()
        FaceGateCommand.objects.update(sent_at=timezone.now() - timedelta(minutes=5))
        response = self._poll()
        self.assertEqual(response["cmd_code"], "DELETE_USER")
        command.refresh_from_db()
        self.assertEqual(command.attempts, 2)

    def test_a_result_without_a_return_code_counts_as_ok(self):
        enroll_user_on_device(self.device, self.student)
        command = FaceGateCommand.objects.get()
        self._poll()
        _post(self.client, "send_cmd_result", trans_id=command.pk)
        command.refresh_from_db()
        self.assertEqual(command.status, FaceGateCommand.STATUS_OK)

    def test_a_result_for_a_foreign_trans_id_is_acked_and_ignored(self):
        response = _post(self.client, "send_cmd_result", trans_id="abc", extra={"HTTP_X_FK_CMD_RETURN_CODE": "OK"})
        self.assertEqual(_decode(response), {"response_code": "OK"})


def _jpeg(size=(900, 1200)):
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, (120, 80, 200)).save(buffer, "JPEG")
    return buffer.getvalue()


def _blocks(content):
    """Split a framed reply body into its length-prefixed blocks."""
    out, offset = [], 0
    while offset + 4 <= len(content):
        (length,) = struct.unpack_from("<I", content, offset)
        out.append(content[offset + 4:offset + 4 + length])
        offset += 4 + length
    return out


class FkSourceAddressTests(TestCase):
    def setUp(self):
        cache.clear()
        self.school = SchoolTenant.objects.create(name="Addr School", schema_name="facegate_addr_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)
        self.client = APIClient()

    def _poll(self, ip, dev_id=DEV_ID):
        headers = {
            "HTTP_X_FK_REQUEST_CODE": "receive_cmd", "HTTP_X_FK_DEV_ID": dev_id,
            "HTTP_X_FK_TRANS_ID": "T", "HTTP_X_FORWARDED_FOR": ip,
        }
        return self.client.generic("POST", FK_URL, _frame({"fk_info": {}}), content_type="application/octet-stream", **headers)

    def test_the_source_address_is_recorded_and_a_change_is_noted(self):
        self._poll("129.205.124.245")
        self.device.refresh_from_db()
        self.assertEqual(self.device.last_ip, "129.205.124.245")
        self.assertIsNone(self.device.ip_changed_at)

        self._poll("129.205.124.216")
        self.device.refresh_from_db()
        self.assertEqual((self.device.last_ip, self.device.previous_ip), ("129.205.124.216", "129.205.124.245"))
        self.assertIsNotNone(self.device.ip_changed_at)

    def test_trying_many_unregistered_serials_from_one_address_is_refused(self):
        statuses = [self._poll("203.0.113.9", dev_id=f"GUESS{i}").status_code for i in range(8)]
        self.assertEqual(statuses[:5], [403] * 5)
        self.assertEqual(statuses[5:], [429] * 3)
        # A registered terminal behind the same address is not affected.
        self.assertEqual(self._poll("203.0.113.9").status_code, 200)

    def test_one_unregistered_terminal_retrying_is_never_throttled(self):
        statuses = {self._poll("203.0.113.10", dev_id="NEWUNIT").status_code for _ in range(30)}
        self.assertEqual(statuses, {403})


class FkPhotoPushTests(TestCase):
    def setUp(self):
        cache.clear()
        self.school = SchoolTenant.objects.create(name="Photo School", schema_name="facegate_photo_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id=DEV_ID)
        self.with_pic = _make_student(self.school, "Pic", "Student", "PH001")
        self.with_pic.profile_picture = SimpleUploadedFile("p.jpg", _jpeg(), content_type="image/jpeg")
        self.with_pic.save(update_fields=["profile_picture"])
        self.without = _make_student(self.school, "Nopic", "Student", "PH002")
        self.client = APIClient()

    def _poll(self):
        return _post(self.client, "receive_cmd", {"fk_info": {}})

    def test_photo_is_delivered_as_a_second_block_and_resized(self):
        enrollment = enroll_user_on_device(self.device, self.with_pic)
        FaceGateCommand.objects.all().delete()
        command = fk_commands.queue_photo_push(enrollment)
        response = self._poll()
        blocks = _blocks(response.content)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(json_load(blocks[0])["user_photo"], "BIN_1")
        self.assertNotIn("with_photo", json_load(blocks[0]))
        self.assertTrue(blocks[1].startswith(b"\xff\xd8"))  # JPEG
        self.assertLessEqual(len(blocks[1]), fk_commands.PHOTO_MAX_BYTES)
        from PIL import Image

        self.assertLessEqual(max(Image.open(io.BytesIO(blocks[1])).size), fk_commands.PHOTO_MAX_SIDE)
        self.assertEqual(int(response["blk_len"]), len(response.content))
        self.assertEqual(response["trans_id"], str(command.pk))

    def test_a_name_only_push_has_a_single_block(self):
        enroll_user_on_device(self.device, self.with_pic)
        self.assertEqual(len(_blocks(self._poll().content)), 1)

    def test_students_without_a_picture_or_already_captured_are_skipped(self):
        e_no = enroll_user_on_device(self.device, self.without)
        self.assertEqual(fk_commands.queue_photo_push(e_no), "no_photo")

        e_pic = enroll_user_on_device(self.device, self.with_pic)
        FaceGateEnrollment.objects.filter(pk=e_pic.pk).update(status=FaceGateEnrollment.STATUS_SYNCED)
        e_pic.refresh_from_db()
        self.assertEqual(fk_commands.queue_photo_push(e_pic), "synced")

    def test_an_unreadable_picture_is_treated_as_no_photo(self):
        self.with_pic.profile_picture = SimpleUploadedFile("bad.jpg", b"not an image", content_type="image/jpeg")
        self.with_pic.save(update_fields=["profile_picture"])
        self.assertIsNone(fk_commands.photo_bytes(self.with_pic))

    def test_fleet_endpoint_reports_what_it_did(self):
        superadmin = User.objects.create_user(email="sa2@facegate.test", password="x", role="super_admin")
        client = APIClient()
        client.force_authenticate(superadmin)
        e1 = enroll_user_on_device(self.device, self.with_pic)
        enroll_user_on_device(self.device, self.without)
        from users.models import StudentProfile

        ids = [str(p.id) for p in StudentProfile.objects.filter(user__tenant=self.school)]
        response = client.post(f"/api/facegate/fleet/devices/{self.device.id}/push-photos/", {"student_ids": ids}, format="json")
        body = response.json()
        self.assertEqual((body["queued"], body["no_photo"], body["waiting"]), (0, 1, 1))  # push already waiting
        FaceGateCommand.objects.filter(enrollment=e1).update(status="ok")
        cache.clear()
        body = client.post(f"/api/facegate/fleet/devices/{self.device.id}/push-photos/", {"student_ids": ids}, format="json").json()
        self.assertEqual(body["queued"], 1)


def json_load(raw):
    import json

    return json.loads(raw.rstrip(b"\x00"))


class FaceGateFleetApiTests(TestCase):
    def setUp(self):
        cache.clear()  # IdempotencyMiddleware replays identical POSTs for 10 s
        self.school = SchoolTenant.objects.create(name="Fleet School", schema_name="facegate_fleet_school")
        self.other = SchoolTenant.objects.create(name="Other School", schema_name="facegate_fleet_other")
        self.superadmin = User.objects.create_user(email="sa@facegate.test", password="x", role="super_admin")
        self.client = APIClient()
        self.client.force_authenticate(self.superadmin)
        self.jss = Class.objects.create(tenant=self._legacy_tenant(), name="JSS 3")
        self.a = _make_student(self.school, "Ada", "Able", "FL001")
        self.b = _make_student(self.school, "Ben", "Bell", "FL002")
        StudentProfile.objects.filter(user=self.a).update(current_class=self.jss)

    def _legacy_tenant(self):
        from rfid_attendance.services import _legacy_tenant_for_attendance

        return _legacy_tenant_for_attendance(self.school)

    def _register(self, device_id=DEV_ID, school=None):
        return self.client.post("/api/facegate/fleet/devices/register/", {
            "device_id": device_id, "school_id": str((school or self.school).id), "label": "Main gate",
        }, format="json")

    def test_only_superadmins(self):
        admin = User.objects.create_user(email="ad@facegate.test", password="x", role="school_admin", tenant=self.school)
        client = APIClient()
        client.force_authenticate(admin)
        self.assertEqual(client.get("/api/facegate/fleet/devices/").status_code, 403)

    def test_register_list_and_clock_sync_on_first_poll(self):
        response = self._register()
        self.assertEqual(response.status_code, 201, response.content)
        device = FaceGateDevice.objects.get(device_id=DEV_ID)
        self.assertTrue(FaceGateCommand.objects.filter(device=device, cmd_code="SET_TIME").exists())

        listing = self.client.get("/api/facegate/fleet/devices/").json()
        self.assertEqual(listing["stats"]["total"], 1)
        self.assertEqual(listing["data"][0]["school_name"], "Fleet School")
        self.assertFalse(listing["data"][0]["is_online"])

    def test_register_refuses_a_device_owned_by_another_school(self):
        self._register()
        response = self._register(school=self.other)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Fleet School", response.json()["message"])

    def test_register_validates_input(self):
        bad = self.client.post("/api/facegate/fleet/devices/register/", {"device_id": "X", "school_id": "nope"}, format="json")
        self.assertEqual(bad.status_code, 400)

    def test_enrol_a_class_then_roster_shows_state(self):
        self._register()
        device = FaceGateDevice.objects.get()
        url = f"/api/facegate/fleet/devices/{device.id}/"
        response = self.client.post(url + "enroll/", {"class_name": "JSS 3"}, format="json")
        self.assertEqual(response.json()["added"], 1)
        cache.clear()
        again = self.client.post(url + "enroll/", {"class_name": "JSS 3"}, format="json").json()
        self.assertEqual((again["added"], again["already_enrolled"]), (0, 1))

        roster = self.client.get(url + "roster/").json()
        by_id = {r["student_id"]: r for r in roster["students"]}
        self.assertEqual(by_id["FL001"]["status"], "pending_add")
        self.assertIsNone(by_id["FL002"]["status"])
        self.assertIn({"name": "JSS 3", "count": 1}, roster["classes"])
        self.assertEqual(FaceGateCommand.objects.filter(cmd_code="SET_USER_INFO").count(), 1)

    def test_unenrol_and_move_school(self):
        self._register()
        device = FaceGateDevice.objects.get()
        url = f"/api/facegate/fleet/devices/{device.id}/"
        profile = StudentProfile.objects.get(user=self.b)
        self.client.post(url + "enroll/", {"student_ids": [str(profile.id)]}, format="json")
        moved = self.client.post(url + "update/", {"school_id": str(self.other.id)}, format="json")
        self.assertEqual(moved.status_code, 400)

        removed = self.client.post(url + "unenroll/", {"student_ids": [str(profile.id)]}, format="json").json()
        self.assertEqual(removed["removed"], 1)
        moved = self.client.post(url + "update/", {"school_id": str(self.other.id), "label": "Back gate"}, format="json")
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(moved.json()["device"]["school_name"], "Other School")

    def test_deactivate_then_delete(self):
        self._register()
        device = FaceGateDevice.objects.get()
        url = f"/api/facegate/fleet/devices/{device.id}/"
        self.assertEqual(self.client.post(url + "delete/").status_code, 400)
        self.client.post(url + "update/", {"is_active": False}, format="json")
        self.assertEqual(self.client.post(url + "delete/").status_code, 200)
        self.assertFalse(FaceGateDevice.objects.exists())

    def test_push_pending_requeues_failed_and_unsent(self):
        self._register()
        device = FaceGateDevice.objects.get()
        e1 = enroll_user_on_device(device, self.a)
        e2 = enroll_user_on_device(device, self.b)
        FaceGateCommand.objects.filter(cmd_code="SET_USER_INFO").delete()
        FaceGateEnrollment.objects.filter(pk=e2.pk).update(status=FaceGateEnrollment.STATUS_FAILED)
        response = self.client.post(f"/api/facegate/fleet/devices/{device.id}/push-pending/").json()
        self.assertEqual(response["queued"], 2)
        e2.refresh_from_db()
        self.assertEqual(e2.status, FaceGateEnrollment.STATUS_PENDING_ADD)
        self.assertEqual(e1.commands.count(), 1)

    def test_detail_lists_recent_commands(self):
        self._register()
        device = FaceGateDevice.objects.get()
        detail = self.client.get(f"/api/facegate/fleet/devices/{device.id}/").json()
        self.assertEqual(detail["commands"][0]["cmd_code"], "SET_TIME")
