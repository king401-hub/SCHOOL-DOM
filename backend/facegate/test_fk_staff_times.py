"""Face-gate taps for staff and admins, class-specific gate times, the punch
log, and the panel endpoints that expose them."""
import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from academic.models import AttendanceRecord, Class
from attendance.models import TeacherAttendance
from core.models import SchoolTenant
from hr.models import StaffAttendance, StaffProfile
from rfid_attendance.services import _legacy_tenant_for_attendance
from users.models import StudentProfile, User

from .models import ClassGateWindow, FaceGateCommand, FaceGateDevice, FaceGateEnrollment, FaceGatePunch, SchoolGateShift2
from .services import enroll_user_on_device, record_checkin
from .tests import _make_student

LAGOS = ZoneInfo("Africa/Lagos")


def fresh(enrollment):
    """Load the enrolment the way fk_protocol does (user + student profile
    straight from the database), so a class set after the user object was
    built is seen."""
    return FaceGateEnrollment.objects.select_related("user", "user__student_profile").get(pk=enrollment.pk)


def at(hour, minute=0, day=15):
    return datetime.datetime(2026, 1, day, hour, minute, tzinfo=LAGOS)


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.school = SchoolTenant.objects.create(name="Times School", schema_name="facegate_times_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id="TIMESDEV01")
        self.legacy = _legacy_tenant_for_attendance(self.school)

    def staff_member(self, email, role="teacher", with_hr=False):
        user = User.objects.create_user(
            email=email, password="x", role=role, tenant=self.school, first_name="Sam", last_name=role.title(),
        )
        if with_hr:
            StaffProfile.objects.create(
                tenant=self.school, user=user, staff_code=f"S-{email}", first_name="Sam", last_name="Guard",
                role="Security", staff_type="non_teaching",
            )
        return user, enroll_user_on_device(self.device, user)


class StaffCheckInTests(_Base):
    def test_a_teachers_first_tap_clocks_in_and_a_later_one_clocks_out(self):
        user, enrollment = self.staff_member("t1@times.test")
        self.assertTrue(record_checkin(self.device, enrollment, at(7, 50)))
        record = TeacherAttendance.objects.get(teacher=user)
        self.assertEqual(record.status, "present")
        self.assertEqual(record.check_in_time, at(7, 50))
        self.assertEqual(record.attendance_date, datetime.date(2026, 1, 15))

        self.assertTrue(record_checkin(self.device, enrollment, at(14, 0)))
        record.refresh_from_db()
        self.assertEqual(record.check_out_time, at(14, 0))

        # Nothing more once clocked out, but the tap is still logged.
        self.assertFalse(record_checkin(self.device, enrollment, at(14, 30)))
        record.refresh_from_db()
        self.assertEqual(record.check_out_time, at(14, 0))
        actions = list(FaceGatePunch.objects.order_by("occurred_at").values_list("action", "outcome"))
        self.assertEqual(actions, [("clock_in", "recorded"), ("clock_out", "recorded"), ("none", "already_out")])

    def test_a_tap_after_the_clock_in_window_is_marked_late(self):
        user, enrollment = self.staff_member("t2@times.test")
        record_checkin(self.device, enrollment, at(9, 15))
        self.assertEqual(TeacherAttendance.objects.get(teacher=user).status, "late")
        self.assertEqual(FaceGatePunch.objects.get().window, "late")

    def test_a_tap_before_clock_in_opens_is_ignored_but_logged(self):
        user, enrollment = self.staff_member("t3@times.test")
        self.assertFalse(record_checkin(self.device, enrollment, at(6, 45)))
        self.assertFalse(TeacherAttendance.objects.filter(teacher=user).exists())
        punch = FaceGatePunch.objects.get()
        self.assertEqual((punch.outcome, punch.action, punch.person_type), ("too_early", "none", "staff"))

    def test_an_accidental_second_tap_soon_after_clock_in_is_ignored(self):
        user, enrollment = self.staff_member("t4@times.test")
        record_checkin(self.device, enrollment, at(8, 0))
        self.assertFalse(record_checkin(self.device, enrollment, at(9, 0)))
        self.assertIsNone(TeacherAttendance.objects.get(teacher=user).check_out_time)
        self.assertEqual(FaceGatePunch.objects.get(occurred_at=at(9, 0)).outcome, "too_soon")

    def test_admins_are_recorded_like_teachers(self):
        user, enrollment = self.staff_member("a1@times.test", role="school_admin")
        record_checkin(self.device, enrollment, at(8, 0))
        self.assertTrue(TeacherAttendance.objects.filter(teacher=user).exists())

    def test_non_teaching_staff_go_to_hr_attendance(self):
        user, enrollment = self.staff_member("g1@times.test", role="staff", with_hr=True)
        record_checkin(self.device, enrollment, at(7, 40))
        record = StaffAttendance.objects.get(staff=user.hr_staff_profile)
        self.assertEqual((record.status, record.check_in), ("present", datetime.time(7, 40)))
        record_checkin(self.device, enrollment, at(15, 0))
        record.refresh_from_db()
        self.assertEqual(record.check_out, datetime.time(15, 0))
        self.assertFalse(TeacherAttendance.objects.filter(teacher=user).exists())

    def test_a_late_non_teaching_staff_member_is_marked_late(self):
        user, enrollment = self.staff_member("g2@times.test", role="staff", with_hr=True)
        record_checkin(self.device, enrollment, at(10, 5))
        self.assertEqual(StaffAttendance.objects.get(staff=user.hr_staff_profile).status, "late")

    def test_a_resent_tap_is_logged_once(self):
        user, enrollment = self.staff_member("t5@times.test")
        record_checkin(self.device, enrollment, at(8, 0))
        record_checkin(self.device, enrollment, at(14, 0))
        self.assertFalse(record_checkin(self.device, enrollment, at(8, 0)))  # older replay
        self.assertEqual(FaceGatePunch.objects.filter(user=user).count(), 2)
        self.assertEqual(TeacherAttendance.objects.filter(teacher=user).count(), 1)


class ClassTimesTests(_Base):
    def setUp(self):
        super().setUp()
        self.klass = Class.objects.create(tenant=self.legacy, name="JSS 1")
        self.student = _make_student(self.school, "Ada", "Able", "CT001")
        StudentProfile.objects.filter(user=self.student).update(current_class=self.klass)
        self.enrollment = fresh(enroll_user_on_device(self.device, self.student))
        patcher = patch("facegate.services.sms_wallet_is_dry", return_value=False)
        sms = patch("rfid_attendance.views._send_gate_sms_from_wallet")
        self.addCleanup(patcher.stop)
        self.addCleanup(sms.stop)
        patcher.start()
        self.sms = sms.start()

    def set_class_times(self):
        ClassGateWindow.objects.create(
            tenant=self.school, class_ref=self.klass,
            early_start=datetime.time(9, 0), early_end=datetime.time(10, 0),
            clockout_start=datetime.time(12, 0), clockout_end=datetime.time(14, 0),
        )

    def test_without_custom_times_the_school_windows_apply(self):
        self.assertTrue(record_checkin(self.device, self.enrollment, at(8, 0)))
        self.assertTrue(AttendanceRecord.objects.filter(student=self.student).exists())
        self.assertEqual(FaceGatePunch.objects.get().window, "early")

    def test_a_class_with_its_own_times_uses_them(self):
        self.set_class_times()
        # 8:00 is on time for the school but before this class opens.
        self.assertFalse(record_checkin(self.device, self.enrollment, at(8, 0)))
        self.assertFalse(AttendanceRecord.objects.exists())
        self.assertEqual(FaceGatePunch.objects.get().outcome, "too_early")
        # 9:30 is inside the class's own clock-in window.
        self.assertTrue(record_checkin(self.device, self.enrollment, at(9, 30)))
        self.assertEqual(FaceGatePunch.objects.get(occurred_at=at(9, 30)).window, "early")

    def test_class_times_make_a_tap_late_or_clock_out(self):
        self.set_class_times()
        record_checkin(self.device, self.enrollment, at(9, 30))
        late = _make_student(self.school, "Late", "Student", "CT002")
        StudentProfile.objects.filter(user=late).update(current_class=self.klass)
        late_enrollment = fresh(enroll_user_on_device(self.device, late))
        record_checkin(self.device, late_enrollment, at(10, 30))
        self.assertEqual(FaceGatePunch.objects.get(user=late).window, "late")
        record_checkin(self.device, self.enrollment, at(12, 30))
        # 12:30 is inside this class's clock-out window (school's opens at 13:00).
        punch = FaceGatePunch.objects.get(user=self.student, occurred_at=at(12, 30))
        self.assertEqual((punch.window, punch.action), ("clockout", "clock_out"))

    def test_other_classes_and_staff_keep_the_school_times(self):
        self.set_class_times()
        other = Class.objects.create(tenant=self.legacy, name="JSS 2")
        pupil = _make_student(self.school, "Other", "Pupil", "CT003")
        StudentProfile.objects.filter(user=pupil).update(current_class=other)
        self.assertTrue(record_checkin(self.device, fresh(enroll_user_on_device(self.device, pupil)), at(8, 0)))
        staff, enrollment = self.staff_member("t9@times.test")
        self.assertTrue(record_checkin(self.device, enrollment, at(8, 0)))

    def test_a_second_tap_soon_after_clocking_in_is_not_a_clock_out(self):
        # 10:52 clock-in (late window), 11:16 tap: ignored, no early clock-out, no second SMS.
        self.assertTrue(record_checkin(self.device, self.enrollment, at(10, 52)))
        self.assertFalse(record_checkin(self.device, self.enrollment, at(11, 16)))
        record = AttendanceRecord.objects.get(student=self.student)
        self.assertIsNotNone(record.clock_in_at)
        self.assertIsNone(record.clock_out_at)
        self.assertEqual(FaceGatePunch.objects.get(occurred_at=at(11, 16)).outcome, "too_soon")
        self.assertEqual(self.sms.call_count, 1)

    def test_the_clock_out_window_clocks_out_even_soon_after_clocking_in(self):
        self.assertTrue(record_checkin(self.device, self.enrollment, at(12, 50)))
        self.assertTrue(record_checkin(self.device, self.enrollment, at(13, 10)))  # clock-out window open
        self.assertIsNotNone(AttendanceRecord.objects.get(student=self.student).clock_out_at)

    def test_a_tap_hours_after_clocking_in_clocks_out(self):
        record_checkin(self.device, self.enrollment, at(8, 0))
        self.assertTrue(record_checkin(self.device, self.enrollment, at(12, 30)))  # 4.5h later, still before clock-out opens
        self.assertIsNotNone(AttendanceRecord.objects.get(student=self.student).clock_out_at)

    def test_a_student_tap_is_logged_even_when_the_sms_wallet_is_empty(self):
        with patch("facegate.services.sms_wallet_is_dry", return_value=True):
            self.assertFalse(record_checkin(self.device, self.enrollment, at(8, 0)))
        self.assertEqual(FaceGatePunch.objects.get().outcome, "wallet_empty")


class Shift2Tests(_Base):
    """A school running two cohorts through the same face gate at
    different times of day - shift 2 is a face-gate-only fallback tried
    only when shift 1's window (the school's or a class's own) doesn't
    cover the tap's time at all."""

    def setUp(self):
        super().setUp()
        self.klass = Class.objects.create(tenant=self.legacy, name="JSS 1")
        self.student = _make_student(self.school, "Shift", "Student", "SH001")
        StudentProfile.objects.filter(user=self.student).update(current_class=self.klass)
        self.enrollment = fresh(enroll_user_on_device(self.device, self.student))
        patcher = patch("facegate.services.sms_wallet_is_dry", return_value=False)
        sms = patch("rfid_attendance.views._send_gate_sms_from_wallet")
        self.addCleanup(patcher.stop)
        self.addCleanup(sms.stop)
        patcher.start()
        self.sms = sms.start()

    def set_shift2(self):
        # Shift 1 (GateSettings defaults) runs 07:30-16:00; shift 2 is an
        # evening cohort entirely outside that span, with a gap in between.
        SchoolGateShift2.objects.create(
            tenant=self.school,
            early_start=datetime.time(17, 0), early_end=datetime.time(18, 0),
            clockout_start=datetime.time(20, 0), clockout_end=datetime.time(20, 30),
        )

    def test_without_shift2_a_tap_after_school_hours_is_unaffected(self):
        self.assertFalse(record_checkin(self.device, self.enrollment, at(5, 0)))
        self.assertEqual(FaceGatePunch.objects.get().outcome, "too_early")

    def test_a_tap_after_shift_1_closes_uses_shift_2(self):
        self.set_shift2()
        self.assertTrue(record_checkin(self.device, self.enrollment, at(17, 30)))
        self.assertEqual(FaceGatePunch.objects.get().window, "early")
        self.assertTrue(AttendanceRecord.objects.filter(student=self.student).exists())

    def test_a_late_shift_2_tap_is_marked_late(self):
        self.set_shift2()
        self.assertTrue(record_checkin(self.device, self.enrollment, at(19, 0)))
        self.assertEqual(FaceGatePunch.objects.get().window, "late")

    def test_a_shift_2_clock_out_tap_is_recorded(self):
        self.set_shift2()
        record_checkin(self.device, self.enrollment, at(17, 30))
        self.assertTrue(record_checkin(self.device, self.enrollment, at(20, 15)))
        record = AttendanceRecord.objects.get(student=self.student)
        self.assertIsNotNone(record.clock_out_at)

    def test_the_gap_between_shifts_is_still_too_early(self):
        self.set_shift2()
        self.assertFalse(record_checkin(self.device, self.enrollment, at(16, 30)))
        self.assertEqual(FaceGatePunch.objects.get().outcome, "too_early")

    def test_shift_1_wins_when_its_own_window_covers_the_tap(self):
        self.set_shift2()
        self.assertTrue(record_checkin(self.device, self.enrollment, at(8, 0)))
        self.assertEqual(FaceGatePunch.objects.get().window, "early")

    def test_shift_2_applies_on_top_of_a_class_override(self):
        ClassGateWindow.objects.create(
            tenant=self.school, class_ref=self.klass,
            early_start=datetime.time(9, 0), early_end=datetime.time(10, 0),
            clockout_start=datetime.time(12, 0), clockout_end=datetime.time(14, 0),
        )
        self.set_shift2()
        self.assertTrue(record_checkin(self.device, self.enrollment, at(17, 30)))
        self.assertEqual(FaceGatePunch.objects.get().window, "early")

    def test_staff_also_get_the_shift_2_fallback(self):
        self.set_shift2()
        staff, enrollment = self.staff_member("stf@shift2.test")
        self.assertTrue(record_checkin(self.device, enrollment, at(19, 0)))
        self.assertEqual(TeacherAttendance.objects.get(teacher=staff).status, "late")

    def test_classify_event_called_directly_ignores_shift2(self):
        # RFID gates call GateSettings.classify_event directly, never
        # classify_gate_event - confirms shift 2 can never reach them.
        self.set_shift2()
        from rfid_attendance.views import get_or_create_gate_settings

        gate_settings = get_or_create_gate_settings(self.school)
        self.assertEqual(gate_settings.classify_event(datetime.time(17, 30)), "other")


class FleetTimesApiTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(email="sa@times.test", password="x", role="super_admin")
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.klass = Class.objects.create(tenant=self.legacy, name="SSS 1")
        self.base = f"/api/facegate/fleet/schools/{self.school.id}/gate-times/"

    def post(self, **body):
        cache.clear()  # the idempotency middleware replays identical POSTs
        return self.client.post(self.base + "set/", {"class_id": self.klass.id, **body}, format="json")

    def good(self, **over):
        return {"early_start": "09:00", "early_end": "10:00", "clockout_start": "12:00", "clockout_end": "14:00", **over}

    def test_get_lists_school_defaults_and_classes(self):
        data = self.client.get(self.base).json()
        self.assertEqual(data["school"]["early_start"], "07:30")
        self.assertEqual(data["school"]["clockout_end"], "16:00")
        self.assertEqual([c["name"] for c in data["classes"]], ["SSS 1"])
        self.assertIsNone(data["classes"][0]["custom"])

    def test_set_then_reset_a_class(self):
        response = self.post(**self.good())
        self.assertEqual(response.status_code, 200, response.content)
        custom = self.client.get(self.base).json()["classes"][0]["custom"]
        self.assertEqual((custom["early_start"], custom["clockout_end"]), ("09:00", "14:00"))
        self.post(**self.good(early_end="10:30"))
        self.assertEqual(ClassGateWindow.objects.get().early_end, datetime.time(10, 30))
        self.assertEqual(self.post(reset=True).status_code, 200)
        self.assertFalse(ClassGateWindow.objects.exists())

    def test_the_whole_school_times_can_be_set_and_take_effect(self):
        cache.clear()
        response = self.client.post(self.base + "school/", {
            "early_start": "08:00", "early_end": "09:00", "clockout_start": "14:00", "clockout_end": "16:30",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        school = self.client.get(self.base).json()["school"]
        self.assertEqual((school["early_start"], school["early_end"]), ("08:00", "09:00"))
        self.assertEqual((school["clockout_start"], school["clockout_end"]), ("14:00", "16:30"))

        # Staff use the school times: 7:45 is now before clock-in opens.
        teacher = User.objects.create_user(email="st@times.test", password="x", role="teacher", tenant=self.school)
        device = FaceGateDevice.objects.create(tenant=self.school, device_id="SCHOOLTIMES1")
        enrollment = enroll_user_on_device(device, teacher)
        self.assertFalse(record_checkin(device, enrollment, at(7, 45)))
        self.assertEqual(FaceGatePunch.objects.get().outcome, "too_early")
        self.assertTrue(record_checkin(device, enrollment, at(8, 30)))

    def test_school_times_must_be_valid_and_in_order(self):
        cache.clear()
        bad = self.client.post(self.base + "school/", {
            "early_start": "09:00", "early_end": "08:00", "clockout_start": "14:00", "clockout_end": "16:00",
        }, format="json")
        self.assertEqual(bad.status_code, 400)
        cache.clear()
        missing = self.client.post(self.base + "school/", {"early_start": "08:00"}, format="json")
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(self.client.get(self.base).json()["school"]["early_start"], "07:30")

    def test_only_superadmins_can_set_school_times(self):
        admin = User.objects.create_user(email="sch@times.test", password="x", role="school_admin", tenant=self.school)
        client = APIClient()
        client.force_authenticate(admin)
        self.assertEqual(client.post(self.base + "school/", {}, format="json").status_code, 403)

    def test_times_must_be_valid_and_in_order(self):
        self.assertEqual(self.post(**self.good(early_start="nine")).status_code, 400)
        self.assertEqual(self.post(**self.good(early_end="08:00")).status_code, 400)
        self.assertEqual(self.post(**self.good(clockout_end="12:00")).status_code, 400)
        self.assertFalse(ClassGateWindow.objects.exists())

    def test_a_class_from_another_school_is_refused(self):
        other_school = SchoolTenant.objects.create(name="Other", schema_name="facegate_times_other")
        foreign = Class.objects.create(tenant=_legacy_tenant_for_attendance(other_school), name="Foreign")
        cache.clear()
        response = self.client.post(self.base + "set/", {"class_id": foreign.id, **self.good()}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_only_superadmins(self):
        teacher = User.objects.create_user(email="t@times.test", password="x", role="school_admin", tenant=self.school)
        client = APIClient()
        client.force_authenticate(teacher)
        self.assertEqual(client.get(self.base).status_code, 403)
        self.assertEqual(client.post(self.base + "set/", {}, format="json").status_code, 403)


class Shift2ApiTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(email="sa@shift2api.test", password="x", role="super_admin")
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.base = f"/api/facegate/fleet/schools/{self.school.id}/gate-times/"

    def school_times(self, **shift2_over):
        body = {"early_start": "07:30", "early_end": "08:30", "clockout_start": "13:00", "clockout_end": "16:00"}
        body.update(shift2_over)
        return body

    def post_school_times(self, **shift2_over):
        cache.clear()
        return self.client.post(self.base + "school/", self.school_times(**shift2_over), format="json")

    def test_shift2_is_null_by_default(self):
        self.assertIsNone(self.client.get(self.base).json()["school"]["shift2"])

    def test_setting_all_four_shift2_times_saves_them(self):
        response = self.post_school_times(
            shift2_early_start="17:00", shift2_early_end="18:00",
            shift2_clockout_start="20:00", shift2_clockout_end="20:30",
        )
        self.assertEqual(response.status_code, 200, response.content)
        shift2 = self.client.get(self.base).json()["school"]["shift2"]
        self.assertEqual(
            (shift2["early_start"], shift2["early_end"], shift2["clockout_start"], shift2["clockout_end"]),
            ("17:00", "18:00", "20:00", "20:30"),
        )

    def test_giving_only_some_shift2_times_is_rejected(self):
        response = self.post_school_times(shift2_early_start="17:00", shift2_early_end="18:00")
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.client.get(self.base).json()["school"]["shift2"])

    def test_leaving_shift2_blank_clears_it(self):
        self.post_school_times(
            shift2_early_start="17:00", shift2_early_end="18:00",
            shift2_clockout_start="20:00", shift2_clockout_end="20:30",
        )
        self.post_school_times()
        self.assertIsNone(self.client.get(self.base).json()["school"]["shift2"])
        self.assertFalse(SchoolGateShift2.objects.exists())

    def test_shift2_times_must_be_in_order(self):
        response = self.post_school_times(
            shift2_early_start="18:00", shift2_early_end="17:00",
            shift2_clockout_start="20:00", shift2_clockout_end="20:30",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(SchoolGateShift2.objects.exists())


class FleetStaffApiTests(_Base):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_user(email="sa@staff.test", password="x", role="super_admin")
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.url = f"/api/facegate/fleet/devices/{self.device.id}/"
        self.teacher = User.objects.create_user(
            email="teach@staff.test", password="x", role="teacher", tenant=self.school, first_name="Tee", last_name="Cher",
        )
        self.guard = User.objects.create_user(
            email="guard@staff.test", password="x", role="staff", tenant=self.school, first_name="Gar", last_name="Dee",
        )
        self.pupil = _make_student(self.school, "Pu", "Pil", "SF001")

    def test_the_staff_roster_lists_staff_not_students(self):
        data = self.client.get(self.url + "roster/?people=staff").json()
        emails = {r["student_id"] for r in data["students"]}
        self.assertEqual(emails, {"teach@staff.test", "guard@staff.test"})
        self.assertTrue(all(r["kind"] == "staff" for r in data["students"]))
        self.assertEqual({c["name"] for c in data["classes"]}, {"teacher", "staff"})
        students = self.client.get(self.url + "roster/").json()["students"]
        self.assertEqual([r["student_id"] for r in students], ["SF001"])

    def test_enrol_staff_by_id_and_by_role_then_remove(self):
        response = self.client.post(self.url + "enroll/", {"staff_ids": [str(self.teacher.id)]}, format="json").json()
        self.assertEqual(response["added"], 1)
        cache.clear()
        by_role = self.client.post(self.url + "enroll/", {"staff_role": "staff"}, format="json").json()
        self.assertEqual(by_role["added"], 1)
        self.assertEqual(self.device.enrollments.count(), 2)
        self.assertFalse(self.device.enrollments.filter(user=self.pupil).exists())

        cache.clear()
        removed = self.client.post(self.url + "unenroll/", {"staff_ids": [str(self.teacher.id)]}, format="json").json()
        self.assertEqual(removed["removed"], 1)
        self.assertEqual(self.device.enrollments.count(), 1)

    def test_scanner_kiosk_service_accounts_are_not_listed_or_enrolled(self):
        scanner = User.objects.create_user(
            email="device-scn-036@scanner.schooldom.internal", password="x", role="staff", tenant=self.school,
            first_name="SCN-036", last_name="SchoolDom Scanner",
        )
        listed = {r["student_id"] for r in self.client.get(self.url + "roster/?people=staff").json()["students"]}
        self.assertNotIn(scanner.email, listed)
        cache.clear()
        self.client.post(self.url + "enroll/", {"all_staff": True}, format="json")
        self.assertFalse(self.device.enrollments.filter(user=scanner).exists())
        self.assertTrue(self.device.enrollments.filter(user=self.teacher).exists())

    def test_cancel_pending_drops_waiting_pushes_and_frees_their_numbers(self):
        waiting = enroll_user_on_device(self.device, self.teacher)
        on_device = enroll_user_on_device(self.device, self.guard)
        FaceGateEnrollment.objects.filter(pk=on_device.pk).update(status=FaceGateEnrollment.STATUS_ON_DEVICE)
        cache.clear()
        result = self.client.post(self.url + "cancel-pending/", {}, format="json").json()
        self.assertEqual((result["cancelled"], result["in_flight"]), (1, 0))
        self.assertFalse(FaceGateEnrollment.objects.filter(pk=waiting.pk).exists())
        self.assertTrue(FaceGateEnrollment.objects.filter(pk=on_device.pk).exists())
        command = FaceGateCommand.objects.get(cmd_code="SET_USER_INFO", params__user_id=str(waiting.device_employee_number))
        self.assertEqual((command.status, command.return_code), ("error", "CANCELLED"))
        # The freed number is handed out again.
        again = enroll_user_on_device(self.device, self.teacher)
        self.assertEqual(again.device_employee_number, waiting.device_employee_number)

    def test_cancel_pending_can_target_selected_people_and_skips_ones_being_delivered(self):
        a = enroll_user_on_device(self.device, self.teacher)
        b = enroll_user_on_device(self.device, self.guard)
        FaceGateCommand.objects.filter(enrollment=b).update(status=FaceGateCommand.STATUS_SENT)
        cache.clear()
        picked = self.client.post(self.url + "cancel-pending/", {"staff_ids": [str(self.teacher.id)]}, format="json").json()
        self.assertEqual((picked["cancelled"], picked["in_flight"]), (1, 0))
        self.assertFalse(FaceGateEnrollment.objects.filter(pk=a.pk).exists())
        cache.clear()
        everyone = self.client.post(self.url + "cancel-pending/", {}, format="json").json()
        self.assertEqual((everyone["cancelled"], everyone["in_flight"]), (0, 1))
        self.assertTrue(FaceGateEnrollment.objects.filter(pk=b.pk).exists())

    def test_only_superadmins_can_cancel(self):
        admin = User.objects.create_user(email="x@staff.test", password="x", role="school_admin", tenant=self.school)
        client = APIClient()
        client.force_authenticate(admin)
        self.assertEqual(client.post(self.url + "cancel-pending/", {}, format="json").status_code, 403)

    def test_enrolling_nobody_is_an_error(self):
        self.assertEqual(self.client.post(self.url + "enroll/", {}, format="json").status_code, 400)

    def test_punches_endpoint_lists_recent_taps(self):
        enrollment = enroll_user_on_device(self.device, self.teacher)
        record_checkin(self.device, enrollment, at(9, 20))
        punches = self.client.get(self.url + "punches/").json()["punches"]
        self.assertEqual(len(punches), 1)
        self.assertEqual(
            (punches[0]["person_type"], punches[0]["window"], punches[0]["action_label"], punches[0]["time"]),
            ("staff", "late", "Clock in", "2026-01-15 09:20:00"),
        )

    def test_the_device_row_carries_the_school_time_and_clock_skew(self):
        FaceGateDevice.objects.filter(pk=self.device.pk).update(clock_skew_seconds=-7200)
        row = self.client.get(self.url).json()["device"]
        self.assertEqual(row["clock_skew_seconds"], -7200)
        self.assertRegex(row["school_time"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertTrue(row["school_timezone"])
