"""Tests proving a shared dual-school kiosk device never leaks an
attendance record from one paired school into the other."""
import datetime
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from academic.models import AttendanceRecord
from core.tenant import SchoolGroup, SchoolTenant

from .models import CardAssignment, GateSettings

User = get_user_model()


class SharedDeviceTenantIsolationTestCase(TestCase):
    """Two schools in one group, one shared scanner_user (simulating a
    dual-school kiosk) - simulates a completed "switch" by flipping
    scanner_user.tenant directly, since that's exactly what
    device_switch_active_school does under the hood."""

    def setUp(self):
        owner = User.objects.create_user(email="owner@test.com", password="testpass123", role="school_superadmin")
        self.group = SchoolGroup.objects.create(name="Shared Kiosk Group", owner=owner)
        self.school_a = SchoolTenant.objects.create(name="School A", schema_name="school_a", school_group=self.group)
        self.school_b = SchoolTenant.objects.create(name="School B", schema_name="school_b", school_group=self.group)

        self.scanner_user = User.objects.create_user(
            email="scanner@test.com", password="testpass123", role="staff", tenant=self.school_a,
        )

        self.student_a = self._make_student(self.school_a, "Alice A", "STU-A-001", "ADM-A-001")
        self.student_b = self._make_student(self.school_b, "Bob B", "STU-B-001", "ADM-B-001")

        # Same physical card UID, independently assigned in each school -
        # CardAssignment's tenant-scoped uniqueness constraint allows this.
        CardAssignment.objects.create(tenant=self.school_a, holder=self.student_a, card_uid="1111")
        CardAssignment.objects.create(tenant=self.school_b, holder=self.student_b, card_uid="1111")

        GateSettings.objects.create(tenant=self.school_a, mode=GateSettings.MODE_ATTENDANCE_ONLY)
        GateSettings.objects.create(tenant=self.school_b, mode=GateSettings.MODE_FEE_TRACKER)

        self.client = APIClient()
        self.client.force_authenticate(user=self.scanner_user)

    def _make_student(self, tenant, name, student_id, admission_number):
        first, last = name.split(" ", 1)
        user = User.objects.create_user(
            email=f"{student_id.lower()}@test.com", password="testpass123", role="student",
            tenant=tenant, first_name=first, last_name=last,
        )
        from users.models import StudentProfile

        StudentProfile.objects.create(
            user=user,
            student_id=student_id,
            admission_number=admission_number,
            admission_date=datetime.date(2024, 9, 1),
            guardian_name="Test Guardian",
            guardian_phone="08010000000",
            guardian_relation="Parent",
        )
        return user

    def _scan(self, card_uid, idempotency_key):
        return self.client.post(
            "/api/rfid/attendance/scan/",
            {"card_uid": card_uid, "idempotency_key": idempotency_key},
            format="json",
        )

    def test_scan_while_school_a_active_resolves_school_a_holder(self):
        resp = self._scan("1111", "key-a-1")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["person"]["name"], "A Alice")  # surname first

        record = AttendanceRecord.objects.get(student=self.student_a)
        self.assertEqual(record.tenant.slug.lower(), "school_a")
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_b).exists())

    def test_scan_after_switch_resolves_school_b_holder_never_school_a(self):
        # Simulate a completed switch - exactly what device_switch_active_school does.
        self.scanner_user.tenant = self.school_b
        self.scanner_user.save(update_fields=["tenant"])

        resp = self._scan("1111", "key-b-1")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["person"]["name"], "B Bob")  # surname first

        record = AttendanceRecord.objects.get(student=self.student_b)
        self.assertEqual(record.tenant.slug.lower(), "school_b")
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_a).exists())

    def test_card_only_assigned_in_inactive_school_is_not_recognized(self):
        # A UID that's only ever been assigned inside School B must not be
        # reachable while School A is active - no cross-tenant fallback.
        # A different School B student: a person can only hold one active card,
        # and self.student_b already holds "1111".
        another_student_b = self._make_student(self.school_b, "Carl B", "STU-B-002", "ADM-B-002")
        CardAssignment.objects.create(tenant=self.school_b, holder=another_student_b, card_uid="2222")

        resp = self._scan("2222", "key-2222")
        self.assertEqual(resp.status_code, 404)
        self.assertTrue(resp.data["unregistered"])

    def test_gate_settings_mode_follows_the_active_school(self):
        from .views import get_or_create_gate_settings

        settings_a = get_or_create_gate_settings(self.school_a)
        self.assertEqual(settings_a.mode, GateSettings.MODE_ATTENDANCE_ONLY)

        self.scanner_user.tenant = self.school_b
        self.scanner_user.save(update_fields=["tenant"])
        settings_b = get_or_create_gate_settings(self.school_b)
        self.assertEqual(settings_b.mode, GateSettings.MODE_FEE_TRACKER)


class BranchAwareCardRecognitionTestCase(TestCase):
    """The opposite case from SharedDeviceTenantIsolationTestCase above: Main
    and Secondary here are two TRUE branches of the SAME school (non-blank
    branch_label, same name - see users.branch_views.create_branch), not two
    genuinely separate schools sharing a kiosk. A card assigned on one must
    be recognized by a terminal whose active branch is the other, with
    nobody at the gate switching branches first - that's the whole point of
    them sharing one school and one login."""

    def setUp(self):
        owner = User.objects.create_user(email="owner2@test.com", password="testpass123", role="school_admin")
        self.group = SchoolGroup.objects.create(name="Greenwood Group", owner=owner)
        self.main = SchoolTenant.objects.create(
            name="Greenwood School", schema_name="greenwood_main", school_group=self.group, branch_label="Main",
        )
        self.secondary = SchoolTenant.objects.create(
            name="Greenwood School", schema_name="greenwood_secondary", school_group=self.group, branch_label="Secondary",
        )

        self.scanner_user = User.objects.create_user(
            email="scanner2@test.com", password="testpass123", role="staff", tenant=self.main,
        )

        self.student_secondary = self._make_student(self.secondary, "Sam Secondary", "STU-S-001", "ADM-S-001")
        CardAssignment.objects.create(tenant=self.secondary, holder=self.student_secondary, card_uid="9999")

        GateSettings.objects.create(tenant=self.main)
        GateSettings.objects.create(tenant=self.secondary)

        self.client = APIClient()
        self.client.force_authenticate(user=self.scanner_user)

    def _make_student(self, tenant, name, student_id, admission_number):
        first, last = name.split(" ", 1)
        user = User.objects.create_user(
            email=f"{student_id.lower()}@test.com", password="testpass123", role="student",
            tenant=tenant, first_name=first, last_name=last,
        )
        from users.models import StudentProfile

        StudentProfile.objects.create(
            user=user,
            student_id=student_id,
            admission_number=admission_number,
            admission_date=datetime.date(2024, 9, 1),
            guardian_name="Test Guardian",
            guardian_phone="08010000000",
            guardian_relation="Parent",
        )
        return user

    def _scan(self, card_uid, idempotency_key):
        return self.client.post(
            "/api/rfid/attendance/scan/",
            {"card_uid": card_uid, "idempotency_key": idempotency_key},
            format="json",
        )

    def test_a_card_assigned_on_a_sibling_branch_is_recognized_without_switching(self):
        # scanner_user's active branch is Main; the card was only ever
        # assigned on Secondary. No switch - the scan must still succeed.
        resp = self._scan("9999", "key-cross-branch-1")
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["person"]["name"], "Secondary Sam")  # surname first

        record = AttendanceRecord.objects.get(student=self.student_secondary)
        self.assertEqual(
            record.tenant.slug.lower(), "greenwood_secondary",
            "attendance lands on the holder's own branch, not the operator's active one",
        )

    def test_assigning_a_card_already_active_on_a_sibling_branch_is_a_conflict(self):
        admin_user = User.objects.create_user(
            email="admin2@test.com", password="testpass123", role="school_admin", tenant=self.main,
        )
        other_student = User.objects.create_user(
            email="other@test.com", password="testpass123", role="student", tenant=self.main,
            first_name="Other", last_name="Student",
        )
        self.client.force_authenticate(user=admin_user)

        resp = self.client.post(
            "/api/rfid/card-assignments/assign/",
            {"card_uid": "9999", "person_id": str(other_student.id)},
            format="json",
        )
        self.assertEqual(resp.status_code, 409, resp.data)
        self.assertTrue(resp.data["conflict"])


@override_settings(SCHOOLGATE_SMS_PROVIDER="kudisms")
class SchoolGateSmsProviderTests(TestCase):
    """Gate clock-in/out SMS: free, funded by SchoolDom and sent via
    KudiSMS only for a premium SchoolGate school - every other school
    scanning at the gate (SchoolGate Basic, and every full-product school)
    bills its own SMS wallet instead (see _record_student_scan's dispatch
    choice). The on-demand "Send Fee Reminder" button is a separate,
    always-free-via-KudiSMS feature untouched by that split.

    The provider setting is pinned so an environment override
    (SCHOOLGATE_SMS_PROVIDER=ebulksms, the emergency fallback) can't change
    what the free-path test below checks."""

    class _ImmediateThread:
        """Stands in for threading.Thread so a wallet-billed SMS send
        (fired on a background thread so the scan response stays instant)
        runs synchronously within the test instead of racing the
        assertions."""

        def __init__(self, target=None, args=(), kwargs=None, daemon=None):
            self._target, self._args, self._kwargs = target, args, kwargs or {}

        def start(self):
            self._target(*self._args, **self._kwargs)

    def setUp(self):
        # A plain full-product tenant - no SchoolGate device/term payment
        # fixtures needed, since require_full_product only gates SchoolGate
        # tenants and this one isn't.
        self.school = SchoolTenant.objects.create(
            name="Gate SMS School", schema_name="gate_sms_school", is_active=True,
        )
        self.scanner_user = User.objects.create_user(
            email="scanner@gatesms.test", password="testpass123", role="staff", tenant=self.school,
        )
        self.student_user = User.objects.create_user(
            email="student@gatesms.test", password="testpass123", role="student",
            tenant=self.school, first_name="Gate", last_name="Student",
        )
        from users.models import StudentProfile

        self.student_profile = StudentProfile.objects.create(
            user=self.student_user, student_id="GATESMS001", admission_number="ADM-GATESMS-001",
            admission_date=datetime.date(2024, 9, 1), guardian_name="Test Guardian",
            guardian_phone="08010000099", guardian_relation="Parent",
        )
        CardAssignment.objects.create(tenant=self.school, holder=self.student_profile.user, card_uid="9999")
        GateSettings.objects.create(tenant=self.school, mode=GateSettings.MODE_ATTENDANCE_ONLY)

        self.client = APIClient()
        self.client.force_authenticate(user=self.scanner_user)

    def test_gate_scan_on_a_full_product_school_bills_the_wallet(self):
        from finance.models import SmsMessageLog
        from finance.services import get_or_create_sms_wallet

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        with patch("finance.services._dispatch_wallet_sms") as mock_send, \
                patch("rfid_attendance.views.threading.Thread", self._ImmediateThread):
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            resp = self.client.post(
                "/api/rfid/attendance/scan/",
                {"card_uid": "9999", "idempotency_key": "gate-wallet-1"},
                format="json",
            )

        self.assertEqual(resp.status_code, 201)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)
        log = SmsMessageLog.objects.get(category=SmsMessageLog.ATTENDANCE)
        self.assertEqual(log.recipient_phone, "08010000099")

    def test_gate_scan_on_a_schoolgate_basic_school_bills_the_wallet(self):
        from finance.models import SmsMessageLog
        from finance.services import get_or_create_sms_wallet

        self.school.product = SchoolTenant.PRODUCT_SCHOOLGATE
        self.school.subscription_tier = "basic"
        self.school.save(update_fields=["product", "subscription_tier"])

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        with patch("rfid_attendance.views.require_full_product", return_value=None), \
                patch("finance.services._dispatch_wallet_sms") as mock_send, \
                patch("rfid_attendance.views.threading.Thread", self._ImmediateThread):
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            resp = self.client.post(
                "/api/rfid/attendance/scan/",
                {"card_uid": "9999", "idempotency_key": "gate-wallet-basic-1"},
                format="json",
            )

        self.assertEqual(resp.status_code, 201)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)
        self.assertTrue(SmsMessageLog.objects.filter(category=SmsMessageLog.ATTENDANCE).exists())

    def test_gate_scan_on_a_premium_schoolgate_school_is_free_via_kudisms(self):
        from finance.models import SmsMessageLog
        from finance.services import get_or_create_sms_wallet

        self.school.product = SchoolTenant.PRODUCT_SCHOOLGATE
        self.school.subscription_tier = "premium"
        self.school.save(update_fields=["product", "subscription_tier"])

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        with patch("rfid_attendance.views.require_full_product", return_value=None), \
                patch("rfid_attendance.views.threading.Thread") as mock_thread:
            resp = self.client.post(
                "/api/rfid/attendance/scan/",
                {"card_uid": "9999", "idempotency_key": "gate-kudisms-premium-1"},
                format="json",
            )

        self.assertEqual(resp.status_code, 201)
        mock_thread.assert_called_once()
        _call_args, call_kwargs = mock_thread.call_args
        self.assertEqual(call_kwargs["args"][1], "kudisms")
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 10)
        self.assertFalse(SmsMessageLog.objects.filter(category=SmsMessageLog.ATTENDANCE).exists())

    def test_a_dry_wallet_blocks_the_scan_itself_not_just_the_sms(self):
        from academic.models import AttendanceRecord
        from finance.services import get_or_create_sms_wallet

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])

        resp = self.client.post(
            "/api/rfid/attendance/scan/",
            {"card_uid": "9999", "idempotency_key": "gate-dry-wallet-1"},
            format="json",
        )

        self.assertEqual(resp.status_code, 400)
        self.assertIn("wallet", resp.data["message"].lower())
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_user).exists())

    def test_a_premium_schoolgate_school_is_exempt_from_the_dry_wallet_block(self):
        from finance.services import get_or_create_sms_wallet

        self.school.product = SchoolTenant.PRODUCT_SCHOOLGATE
        self.school.subscription_tier = "premium"
        self.school.save(update_fields=["product", "subscription_tier"])
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])

        with patch("rfid_attendance.views.require_full_product", return_value=None), \
                patch("rfid_attendance.views.threading.Thread"):
            resp = self.client.post(
                "/api/rfid/attendance/scan/",
                {"card_uid": "9999", "idempotency_key": "gate-dry-wallet-premium-1"},
                format="json",
            )

        self.assertEqual(resp.status_code, 201)

    def test_sim_capable_scan_skips_the_wallet_and_returns_guardian_sms(self):
        from finance.models import SmsMessageLog
        from finance.services import get_or_create_sms_wallet

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        resp = self.client.post(
            "/api/rfid/attendance/scan/",
            {"card_uid": "9999", "idempotency_key": "gate-sim-1", "sim_capable": True},
            format="json",
        )

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["guardian_sms"]["phone"], "08010000099")
        self.assertIn("arrived", resp.data["guardian_sms"]["message"])
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 10)
        self.assertFalse(SmsMessageLog.objects.filter(category=SmsMessageLog.ATTENDANCE).exists())

    def test_sim_capable_scan_bypasses_the_dry_wallet_block(self):
        from finance.services import get_or_create_sms_wallet

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])

        resp = self.client.post(
            "/api/rfid/attendance/scan/",
            {"card_uid": "9999", "idempotency_key": "gate-sim-dry-1", "sim_capable": True},
            format="json",
        )

        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["guardian_sms"]["phone"], "08010000099")

    def test_gate_sms_fallback_bills_the_wallet_once(self):
        from finance.models import SmsMessageLog
        from finance.services import get_or_create_sms_wallet

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        scan_resp = self.client.post(
            "/api/rfid/attendance/scan/",
            {"card_uid": "9999", "idempotency_key": "gate-sim-fallback-1", "sim_capable": True},
            format="json",
        )
        self.assertEqual(scan_resp.status_code, 201)

        with patch("finance.services._dispatch_wallet_sms") as mock_send:
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            fallback_resp = self.client.post(
                "/api/rfid/attendance/gate-sms-fallback/",
                {
                    "idempotency_key": "gate-sim-fallback-1",
                    "action": scan_resp.data["action"],
                    "event": scan_resp.data["attendance_event"],
                },
                format="json",
            )
        self.assertEqual(fallback_resp.status_code, 200, fallback_resp.data)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)
        self.assertEqual(SmsMessageLog.objects.filter(category=SmsMessageLog.ATTENDANCE).count(), 1)

        # A retried fallback call (e.g. the kiosk didn't get our response)
        # must never bill the wallet a second time for the same scan.
        with patch("finance.services._dispatch_wallet_sms") as mock_send_again:
            retry_resp = self.client.post(
                "/api/rfid/attendance/gate-sms-fallback/",
                {
                    "idempotency_key": "gate-sim-fallback-1",
                    "action": scan_resp.data["action"],
                    "event": scan_resp.data["attendance_event"],
                },
                format="json",
            )
        self.assertEqual(retry_resp.status_code, 200)
        mock_send_again.assert_not_called()
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)

    def test_fee_reminder_button_dispatches_via_kudisms(self):
        admin = User.objects.create_user(
            email="admin@gatesms.test", password="testpass123", role="school_admin", tenant=self.school,
        )
        client = APIClient()
        client.force_authenticate(user=admin)
        with patch("rfid_attendance.views.threading.Thread") as mock_thread:
            resp = client.post(
                "/api/rfid/fee-reminder/send/",
                {"student_id": str(self.student_user.id)},
                format="json",
            )
        self.assertEqual(resp.status_code, 200)
        mock_thread.assert_called_once()
        _call_args, call_kwargs = mock_thread.call_args
        self.assertEqual(call_kwargs["args"][1], "kudisms")


class WeeklyReportServiceTests(TestCase):
    """weekly_attendance report: rfid_attendance.services.send_weekly_reports.
    Split out of the Celery task so it can be tested and run from a management
    command without needing a Celery worker/beat - see
    project-no-celery-in-production memory."""

    def setUp(self):
        import datetime as _dt

        self.today = _dt.date(2026, 9, 25)  # a Friday
        self.week_start = self.today - _dt.timedelta(days=self.today.weekday())
        self.school = SchoolTenant.objects.create(
            name="Weekly Report School", schema_name="weekly_report_school",
            product=SchoolTenant.PRODUCT_SCHOOLGATE, is_active=True,
        )
        from tenants.models import Tenant

        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

    def _student(self, first, last, phone="08010000000"):
        from users.models import StudentProfile

        user = User.objects.create_user(
            email=f"{first}.{last}@weeklyreport.test".lower(), password="testpass123",
            first_name=first, last_name=last, role="student", tenant=self.school,
            is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=f"WR{user.id.hex[:6].upper()}", admission_number=f"ADM-{user.id.hex[:6]}",
            admission_date=self.week_start, guardian_name=last, guardian_phone=phone, guardian_relation="Parent",
        )

    def _mark(self, profile, day_offset, status):
        AttendanceRecord.objects.create(
            tenant=self.legacy_tenant, student=profile.user,
            date=self.week_start + datetime.timedelta(days=day_offset), status=status,
        )

    def test_dry_run_describes_every_message_and_sends_nothing(self):
        from rfid_attendance.services import send_weekly_reports

        present = self._student("Present", "Pupil")
        self._mark(present, 0, "present")
        self._mark(present, 1, "late")

        with patch("finance.services.send_kudisms") as mock_send:
            results = send_weekly_reports(school_code=self.school.schema_name, today=self.today, dry_run=True)

        mock_send.assert_not_called()
        rows = results[self.school.schema_name]["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "dry_run")
        self.assertIn("present 2/5 days", rows[0]["message"])
        self.assertIn("Absent: 3", rows[0]["message"])
        self.assertIn("Late: 1", rows[0]["message"])
        self.assertIn("Attendance: 40%", rows[0]["message"])

    def test_a_student_who_never_showed_up_all_week_is_reported_absent_5(self):
        from rfid_attendance.services import send_weekly_reports

        self._student("Ghost", "Pupil")

        results = send_weekly_reports(school_code=self.school.schema_name, today=self.today, dry_run=True)

        message = results[self.school.schema_name]["rows"][0]["message"]
        self.assertIn("present 0/5 days", message)
        self.assertIn("Absent: 5", message)

    def test_a_student_with_no_guardian_phone_is_skipped_not_failed(self):
        from rfid_attendance.services import send_weekly_reports

        self._student("Nophone", "Pupil", phone="")

        results = send_weekly_reports(school_code=self.school.schema_name, today=self.today, dry_run=True)

        row = results[self.school.schema_name]["rows"][0]
        self.assertEqual(row["outcome"], "skipped (no guardian phone on file)")
        self.assertEqual(results[self.school.schema_name]["skipped"], 1)

    def test_committing_actually_sends_through_the_configured_provider(self):
        from rfid_attendance.services import send_weekly_reports

        self._student("Real", "Send")

        with override_settings(SCHOOLGATE_SMS_PROVIDER="kudisms"), \
                patch("finance.services.send_kudisms") as mock_kudisms:
            results = send_weekly_reports(school_code=self.school.schema_name, today=self.today, dry_run=False)

        mock_kudisms.assert_called_once()
        self.assertEqual(results[self.school.schema_name]["sent"], 1)
        self.assertEqual(results[self.school.schema_name]["rows"][0]["outcome"], "sent")

    def test_a_send_failure_is_reported_not_raised(self):
        from rfid_attendance.services import send_weekly_reports

        self._student("Fails", "Pupil")

        with override_settings(SCHOOLGATE_SMS_PROVIDER="kudisms"), \
                patch("finance.services.send_kudisms", side_effect=RuntimeError("gateway down")):
            results = send_weekly_reports(school_code=self.school.schema_name, today=self.today, dry_run=False)

        self.assertEqual(results[self.school.schema_name]["failed"], 1)
        self.assertIn("gateway down", results[self.school.schema_name]["rows"][0]["outcome"])

    def test_an_inactive_or_non_schoolgate_school_is_left_out(self):
        from rfid_attendance.services import send_weekly_reports

        inactive = SchoolTenant.objects.create(
            name="Inactive Gate School", schema_name="inactive_gate_school",
            product=SchoolTenant.PRODUCT_SCHOOLGATE, is_active=False,
        )
        other_product = SchoolTenant.objects.create(
            name="Full Product School", schema_name="full_product_school", is_active=True,
        )
        results = send_weekly_reports(today=self.today, dry_run=True)
        self.assertNotIn(inactive.schema_name, results)
        self.assertNotIn(other_product.schema_name, results)
        self.assertIn(self.school.schema_name, results)

    def test_only_the_named_schools_students_are_included(self):
        from rfid_attendance.services import send_weekly_reports

        other = SchoolTenant.objects.create(
            name="Other Weekly Report School", schema_name="other_weekly_report_school",
            product=SchoolTenant.PRODUCT_SCHOOLGATE, is_active=True,
        )
        self._student("Ours", "Pupil")
        User.objects.create_user(
            email="theirs@weeklyreport.test", password="testpass123", first_name="Theirs", last_name="Pupil",
            role="student", tenant=other, is_active=True, is_verified=True,
        )

        results = send_weekly_reports(school_code=self.school.schema_name, today=self.today, dry_run=True)

        self.assertEqual(len(results), 1)
        self.assertEqual(len(results[self.school.schema_name]["rows"]), 1)


class SendWeeklyReportsCommandTests(TestCase):
    """`manage.py send_weekly_reports`: the way to test the weekly report
    without Celery, and the command an OS cron entry on the VPS should call."""

    def setUp(self):
        import datetime as _dt
        from tenants.models import Tenant
        from users.models import StudentProfile

        self.school = SchoolTenant.objects.create(
            name="Command Weekly School", schema_name="command_weekly_school",
            product=SchoolTenant.PRODUCT_SCHOOLGATE, is_active=True,
        )
        Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        user = User.objects.create_user(
            email="pupil@commandweekly.test", password="testpass123", first_name="Command", last_name="Pupil",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=user, student_id="CW0001", admission_number="ADM-CW0001",
            admission_date=_dt.date(2026, 9, 21), guardian_name="Pupil", guardian_phone="08010000000",
            guardian_relation="Parent",
        )

    def _run(self, **options):
        from io import StringIO
        from django.core.management import call_command

        out = StringIO()
        call_command("send_weekly_reports", stdout=out, **options)
        return out.getvalue()

    def test_without_commit_nothing_is_sent(self):
        with patch("finance.services.send_kudisms") as mock_send:
            out = self._run(school=self.school.schema_name)
        mock_send.assert_not_called()
        self.assertIn("Pupil Command", out)  # surname first
        self.assertIn("Dry run", out)

    def test_commit_without_a_school_is_refused(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self._run(commit=True)

    def test_commit_with_a_school_sends(self):
        with override_settings(SCHOOLGATE_SMS_PROVIDER="kudisms"), \
                patch("finance.services.send_kudisms") as mock_send:
            out = self._run(school=self.school.schema_name, commit=True)
        mock_send.assert_called_once()
        self.assertIn("1 to send", out)
        self.assertNotIn("Dry run", out)

    def test_an_unknown_school_reports_nothing_found(self):
        out = self._run(school="no_such_school")
        self.assertIn("No active SchoolGate school matches", out)


class PendingCardScanTapToCaptureTests(TestCase):
    """An admin can tap an unassigned card on any terminal already in the
    field and have its UID appear in the "Assign Student Card" wizard on
    its own, instead of reading it off the terminal's screen and typing it
    in by hand - see pending_card_scan and the unregistered-card branch of
    attendance_scan_create."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # LocMemCache isn't rolled back between tests like the DB is

        self.school = SchoolTenant.objects.create(name="Tap School", schema_name="tap_school")
        self.admin = User.objects.create_user(
            email="admin@tap-school.edu", password="AdminPass123", role="school_admin", tenant=self.school,
        )
        self.scanner_user = User.objects.create_user(
            email="scanner@tap-school.edu", password="ScannerPass123", role="staff", tenant=self.school,
        )
        self.client = APIClient()

    def _tap_unknown_card(self, card_uid, idempotency_key="tap-key-1"):
        self.client.force_authenticate(user=self.scanner_user)
        response = self.client.post(
            "/api/rfid/attendance/scan/",
            {"card_uid": card_uid, "idempotency_key": idempotency_key},
            format="json",
        )
        self.assertEqual(response.status_code, 404, response.data)
        self.assertTrue(response.data["unregistered"])

    def _poll(self, since=""):
        self.client.force_authenticate(user=self.admin)
        # The "+" UTC-offset in an ISO timestamp is URL-unsafe (it decodes
        # as a space) - quote() it exactly like the real wizard's
        # encodeURIComponent(since) already does.
        suffix = f"&since={quote(since)}" if since else ""
        return self.client.get(f"/api/rfid/card-assignments/pending-scan/?school_code={self.school.schema_name}{suffix}")

    def test_tapping_an_unregistered_card_makes_it_available_to_poll_for(self):
        self._tap_unknown_card("NEWCARD1")

        response = self._poll()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["found"])
        self.assertEqual(response.data["card_uid"], "NEWCARD1")

    def test_since_excludes_a_tap_that_happened_before_it(self):
        from django.core.cache import cache

        self._tap_unknown_card("OLDCARD1")
        # Derived from the actual recorded tap time, not a second
        # independent timezone.now() call - back-to-back in a fast test
        # run, two real clock reads can land in the same microsecond,
        # which made a strict "<" comparison flaky. A human tapping a card
        # and then separately clicking "wait for tap" never has this
        # problem in practice.
        tapped_at = timezone.datetime.fromisoformat(cache.get("pending_card_scan:tap_school")["scanned_at"])
        since = (tapped_at + datetime.timedelta(milliseconds=1)).isoformat()

        response = self._poll(since)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["found"])

    def test_a_tap_after_since_is_included(self):
        from django.core.cache import cache

        self._tap_unknown_card("NEWCARD2")
        tapped_at = timezone.datetime.fromisoformat(cache.get("pending_card_scan:tap_school")["scanned_at"])
        since = (tapped_at - datetime.timedelta(milliseconds=1)).isoformat()

        response = self._poll(since)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["found"])
        self.assertEqual(response.data["card_uid"], "NEWCARD2")

    def test_with_no_pending_tap_nothing_is_found(self):
        response = self._poll()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["found"])

    def test_a_non_admin_cannot_poll_for_pending_scans(self):
        self._tap_unknown_card("NEWCARD3")

        self.client.force_authenticate(user=self.scanner_user)
        response = self.client.get(f"/api/rfid/card-assignments/pending-scan/?school_code={self.school.schema_name}")

        self.assertEqual(response.status_code, 403, response.data)

    def test_assigning_the_tapped_card_clears_the_pending_entry(self):
        self._tap_unknown_card("NEWCARD4")

        student_user = User.objects.create_user(
            email="student@tap-school.edu", password="StudentPass123", role="student", tenant=self.school,
            first_name="Stu", last_name="Dent",
        )
        from users.models import StudentProfile
        StudentProfile.objects.create(
            user=student_user, student_id="STU-TAP-1", admission_number="ADM-TAP-1",
            admission_date=datetime.date(2024, 1, 1), guardian_name="Guardian", guardian_phone="08010000001",
            guardian_relation="Parent",
        )

        self.client.force_authenticate(user=self.admin)
        assign = self.client.post(
            "/api/rfid/card-assignments/assign/",
            {"school_code": self.school.schema_name, "person_id": str(student_user.id), "card_uid": "NEWCARD4"},
            format="json",
        )
        self.assertEqual(assign.status_code, 201, assign.data)

        response = self._poll()
        self.assertFalse(response.data["found"])


class PeopleLookupTestCase(TestCase):
    """people_lookup backs the Card Assign app's picker. It used to cap the
    result set at 300 rows with no pagination and no signal to the client -
    any school with more than 300 assignable people in a role would just
    silently lose everyone past the 300th in alphabetical order."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Big School", schema_name="big_school")
        self.admin = User.objects.create_user(
            email="admin@test.com", password="testpass123", role="school_admin", tenant=self.school,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _make_student(self, tenant, first, last):
        return User.objects.create_user(
            email=f"{first}.{last}@test.com".lower(), password="testpass123",
            role="student", tenant=tenant, first_name=first, last_name=last,
        )

    def test_every_student_past_the_old_300_cap_is_still_returned(self):
        # bulk_create with one shared pre-hashed password, not 320 individual
        # create_user() calls - password hashing is deliberately slow, and
        # none of these accounts is ever logged in with.
        from django.contrib.auth.hashers import make_password

        shared_password = make_password("testpass123")
        User.objects.bulk_create([
            User(
                email=f"student{i:04d}@test.com", password=shared_password,
                role="student", tenant=self.school, first_name=f"Student{i:04d}", last_name="Zzz",
            )
            for i in range(320)
        ])

        response = self.client.get("/api/rfid/people/?roles=student")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["data"]), 320)

    def test_a_different_schools_people_are_never_counted_into_the_cap(self):
        other_school = SchoolTenant.objects.create(name="Other School", schema_name="other_school")
        self._make_student(other_school, "Outside", "Student")
        self._make_student(self.school, "Inside", "Student")

        response = self.client.get("/api/rfid/people/?roles=student")

        names = [row["name"] for row in response.data["data"]]
        self.assertEqual(names, ["Student Inside"])  # surname first


class MarkSchoolgateAbsenteesTestCase(TestCase):
    """mark_schoolgate_absentees - the server-side no-show backstop that
    marks a student absent once their school's gate clock-out window has
    closed, regardless of whether the gate terminal itself is online. No
    ParentProfile is created for any student below, so
    _notify_parents_on_attendance finds no one to text and never touches
    the network - exactly the same reason none of the other tests in this
    file mock an SMS provider."""

    MONDAY_UTC_NOON = datetime.datetime(2024, 9, 2, 12, 0, tzinfo=datetime.timezone.utc)  # 13:00 in Africa/Lagos
    SATURDAY_UTC_NOON = datetime.datetime(2024, 9, 7, 12, 0, tzinfo=datetime.timezone.utc)

    def setUp(self):
        from core.tenant import SchoolTenant

        self.school = SchoolTenant.objects.create(name="Gate School", schema_name="gate_school")
        self.gate_settings = GateSettings.objects.create(
            tenant=self.school, clockout_end=datetime.time(13, 0),
        )
        self.student_no_scan = self._make_student("No Scan", "STU-NS-001", "ADM-NS-001")
        self.student_present = self._make_student("Already Present", "STU-AP-001", "ADM-AP-001")
        AttendanceRecord.objects.create(
            student=self.student_present, date=datetime.date(2024, 9, 2), status="present",
        )

    def _make_student(self, name, student_id, admission_number):
        from users.models import StudentProfile

        first, last = name.split(" ", 1)
        user = User.objects.create_user(
            email=f"{student_id.lower()}@gate-school.edu", password="testpass123", role="student",
            tenant=self.school, first_name=first, last_name=last,
        )
        StudentProfile.objects.create(
            user=user, student_id=student_id, admission_number=admission_number,
            admission_date=datetime.date(2024, 1, 1), guardian_name="Guardian", guardian_phone="",
            guardian_relation="Parent",
        )
        return user

    def test_student_with_no_scan_marked_absent_after_clockout_window_closes(self):
        from .services import mark_schoolgate_absentees

        results = mark_schoolgate_absentees(school_code=self.school.schema_name, now=self.MONDAY_UTC_NOON)

        result = results[self.school.schema_name]
        self.assertTrue(result["ran"], result["reason"])
        outcomes = {row["profile"].user_id: row["outcome"] for row in result["rows"]}
        self.assertEqual(outcomes, {self.student_no_scan.id: "marked_absent"})

        record = AttendanceRecord.objects.get(student=self.student_no_scan)
        self.assertEqual(record.status, "absent")
        self.assertEqual(record.date, datetime.date(2024, 9, 2))

        # The student already marked present is left exactly as-is - no
        # second row, no status change.
        self.assertEqual(
            AttendanceRecord.objects.get(student=self.student_present).status, "present",
        )
        self.assertEqual(AttendanceRecord.objects.filter(student=self.student_present).count(), 1)

    def test_school_with_window_still_open_is_left_alone(self):
        from .services import mark_schoolgate_absentees

        still_open = datetime.datetime(2024, 9, 2, 10, 0, tzinfo=datetime.timezone.utc)  # 11:00 Lagos, before 13:00
        results = mark_schoolgate_absentees(school_code=self.school.schema_name, now=still_open)

        result = results[self.school.schema_name]
        self.assertFalse(result["ran"])
        self.assertEqual(result["reason"], "clock-out window still open")
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_no_scan).exists())

    def test_weekend_is_skipped_even_past_clockout(self):
        from .services import mark_schoolgate_absentees

        results = mark_schoolgate_absentees(school_code=self.school.schema_name, now=self.SATURDAY_UTC_NOON)

        result = results[self.school.schema_name]
        self.assertFalse(result["ran"])
        self.assertEqual(result["reason"], "weekend")
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_no_scan).exists())

    def test_dry_run_writes_nothing(self):
        from .services import mark_schoolgate_absentees

        results = mark_schoolgate_absentees(
            school_code=self.school.schema_name, now=self.MONDAY_UTC_NOON, dry_run=True,
        )

        result = results[self.school.schema_name]
        self.assertTrue(result["ran"])
        outcomes = [row["outcome"] for row in result["rows"]]
        self.assertEqual(outcomes, ["dry_run"])
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_no_scan).exists())

    def test_running_twice_the_same_day_does_not_duplicate(self):
        from .services import mark_schoolgate_absentees

        mark_schoolgate_absentees(school_code=self.school.schema_name, now=self.MONDAY_UTC_NOON)
        later_same_day = self.MONDAY_UTC_NOON + datetime.timedelta(hours=2)
        second = mark_schoolgate_absentees(school_code=self.school.schema_name, now=later_same_day)

        self.assertEqual(second[self.school.schema_name]["rows"], [])
        self.assertEqual(AttendanceRecord.objects.filter(student=self.student_no_scan).count(), 1)

    def _legacy_tenant(self):
        from tenants.models import Tenant

        return Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)

    def test_k12_school_is_left_alone_once_its_term_has_ended(self):
        from academic.models import Term
        from .services import mark_schoolgate_absentees

        legacy_tenant = self._legacy_tenant()
        Term.objects.create(
            tenant=legacy_tenant, name="First Term",
            start_date=datetime.date(2024, 1, 1), end_date=datetime.date(2024, 8, 30), is_active=True,
        )

        results = mark_schoolgate_absentees(school_code=self.school.schema_name, now=self.MONDAY_UTC_NOON)

        result = results[self.school.schema_name]
        self.assertFalse(result["ran"])
        self.assertEqual(result["reason"], "term has ended (K-12 only)")
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_no_scan).exists())

    def test_k12_school_still_marked_absent_while_a_term_covers_today(self):
        from academic.models import Term
        from .services import mark_schoolgate_absentees

        legacy_tenant = self._legacy_tenant()
        Term.objects.create(
            tenant=legacy_tenant, name="First Term",
            start_date=datetime.date(2024, 8, 1), end_date=datetime.date(2024, 12, 1), is_active=True,
        )

        results = mark_schoolgate_absentees(school_code=self.school.schema_name, now=self.MONDAY_UTC_NOON)

        result = results[self.school.schema_name]
        self.assertTrue(result["ran"], result["reason"])
        self.assertEqual(
            {row["profile"].user_id: row["outcome"] for row in result["rows"]},
            {self.student_no_scan.id: "marked_absent"},
        )

    def test_non_k12_school_keeps_marking_absent_even_between_terms(self):
        """The term-end pause is K-12 only - a non-K12 school's implicit
        session-long Term wouldn't normally leave a gap like this, but if
        one somehow exists it must not pause SchoolGate for a non-K12
        school either way."""
        from core.tenant import SchoolTenant
        from academic.models import Term
        from .services import mark_schoolgate_absentees

        non_k12_school = SchoolTenant.objects.create(
            name="Non K12 Gate School", schema_name="non_k12_gate_school", school_type=SchoolTenant.NON_K12,
        )
        GateSettings.objects.create(tenant=non_k12_school, clockout_end=datetime.time(13, 0))
        student = self._make_student("Non K Student", "STU-NK-001", "ADM-NK-001")
        student.tenant = non_k12_school
        student.save(update_fields=["tenant"])

        from tenants.models import Tenant

        legacy_tenant = Tenant.objects.create(slug=non_k12_school.schema_name, name=non_k12_school.name)
        Term.objects.create(
            tenant=legacy_tenant, name="Ended Session",
            start_date=datetime.date(2024, 1, 1), end_date=datetime.date(2024, 8, 30), is_active=True,
        )

        results = mark_schoolgate_absentees(school_code=non_k12_school.schema_name, now=self.MONDAY_UTC_NOON)

        result = results[non_k12_school.schema_name]
        self.assertTrue(result["ran"], result["reason"])
        self.assertEqual(
            {row["profile"].user_id: row["outcome"] for row in result["rows"]},
            {student.id: "marked_absent"},
        )
