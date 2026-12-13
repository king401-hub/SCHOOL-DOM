"""Tests for the outside-platform partner API (partner_api.py) and the
admin/fleet endpoints that connect/disconnect a device to a partner
(views.admin_partner_*, fleet_views.fleet_partner_*)."""
import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from core.models import SchoolTenant

from .models import FaceGateDevice, FaceGatePartner, FaceGatePartnerConnection, FaceGatePunch
from .services import connect_partner_to_device, disconnect_partner_from_device

User = get_user_model()

PARTNER_DEVICE = "/api/facegate/partner/device/"
PARTNER_ATTENDANCE = "/api/facegate/partner/attendance/"


def _make_student(tenant, first, last, student_id):
    from users.models import StudentProfile

    user = User.objects.create_user(
        email=f"{student_id.lower()}@partnerapi.test", password="testpass123", role="student",
        tenant=tenant, first_name=first, last_name=last,
    )
    StudentProfile.objects.create(
        user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
        admission_date=datetime.date(2024, 9, 1), guardian_name="Guardian",
        guardian_phone="08010000000", guardian_relation="Parent",
    )
    return user


class PartnerApiTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Partner School", schema_name="partner_api_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id="AT3003-PARTNER", label="Front Gate")
        self.partner = FaceGatePartner.objects.create(name="Other SIS", contact_email="ops@othersis.test")
        self.connection = connect_partner_to_device(self.device, self.partner)
        self.student = _make_student(self.school, "Ada", "Lovelace", "PNR001")
        self.client = APIClient()

    def _auth(self, token=None):
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token or self.connection.auth_token}")

    def test_device_status_requires_a_token(self):
        resp = self.client.get(PARTNER_DEVICE)
        self.assertEqual(resp.status_code, 401, resp.data)

    def test_device_status_rejects_an_unknown_token(self):
        self._auth("not-a-real-token")
        resp = self.client.get(PARTNER_DEVICE)
        self.assertEqual(resp.status_code, 401, resp.data)

    def test_device_status_reports_the_device_and_its_school(self):
        self._auth()
        resp = self.client.get(PARTNER_DEVICE)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["device"]["device_id"], "AT3003-PARTNER")
        self.assertEqual(resp.data["school"]["name"], "Partner School")
        self.assertEqual(resp.data["partner"]["name"], "Other SIS")

    def test_attendance_returns_recorded_rows_with_student_details(self):
        FaceGatePunch.objects.create(
            device=self.device, user=self.student, person_type=FaceGatePunch.PERSON_STUDENT,
            occurred_at=timezone.now(), action="clock_in", outcome="recorded",
        )
        self._auth()
        resp = self.client.get(PARTNER_ATTENDANCE)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(len(resp.data["attendance"]), 1)
        row = resp.data["attendance"][0]
        self.assertEqual(row["name"], "Lovelace Ada")
        self.assertEqual(row["student_id"], "PNR001")
        self.assertEqual(row["action"], "clock_in")

    def test_attendance_excludes_rejected_taps_unless_asked_for(self):
        FaceGatePunch.objects.create(
            device=self.device, user=self.student, person_type=FaceGatePunch.PERSON_STUDENT,
            occurred_at=timezone.now(), action="none", outcome="too_early",
        )
        self._auth()
        resp = self.client.get(PARTNER_ATTENDANCE)
        self.assertEqual(resp.data["attendance"], [])

        resp = self.client.get(PARTNER_ATTENDANCE, {"include_rejected": "true"})
        self.assertEqual(len(resp.data["attendance"]), 1)
        self.assertEqual(resp.data["attendance"][0]["outcome"], "too_early")

    def test_attendance_since_id_only_returns_newer_rows(self):
        now = timezone.now()
        older = FaceGatePunch.objects.create(
            device=self.device, user=self.student, person_type=FaceGatePunch.PERSON_STUDENT,
            occurred_at=now, action="clock_in", outcome="recorded",
        )
        newer = FaceGatePunch.objects.create(
            device=self.device, user=self.student, person_type=FaceGatePunch.PERSON_STUDENT,
            occurred_at=now + datetime.timedelta(minutes=5), action="clock_out", outcome="recorded",
        )
        self._auth()
        resp = self.client.get(PARTNER_ATTENDANCE, {"since_id": older.pk})
        ids = [row["id"] for row in resp.data["attendance"]]
        self.assertEqual(ids, [newer.pk])

    def test_a_revoked_connection_stops_authenticating_immediately(self):
        disconnect_partner_from_device(self.device)
        self._auth()
        resp = self.client.get(PARTNER_DEVICE)
        self.assertEqual(resp.status_code, 401, resp.data)

    def test_connecting_a_new_partner_deactivates_the_previous_connection(self):
        old_token = self.connection.auth_token
        other_partner = FaceGatePartner.objects.create(name="Another Platform")
        connect_partner_to_device(self.device, other_partner)

        self._auth(old_token)
        resp = self.client.get(PARTNER_DEVICE)
        self.assertEqual(resp.status_code, 401, resp.data)
        self.assertEqual(
            FaceGatePartnerConnection.objects.filter(device=self.device, is_active=True).count(), 1,
        )


class PartnerConnectionAdminEndpointTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Admin Connect School", schema_name="partner_admin_school")
        self.other_school = SchoolTenant.objects.create(name="Other School", schema_name="partner_other_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id="AT3003-ADMIN", label="Gate")
        self.other_device = FaceGateDevice.objects.create(tenant=self.other_school, device_id="AT3003-OTHER", label="Gate")
        self.partner = FaceGatePartner.objects.create(name="Other SIS")
        self.admin = User.objects.create_user(
            email="admin@partnerapi.test", password="testpass123", role="school_admin", tenant=self.school,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def test_admin_can_connect_and_see_the_token(self):
        resp = self.client.post(
            f"/api/facegate/admin/devices/{self.device.pk}/partner-connect",
            {"partner_id": str(self.partner.id)}, format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(resp.data["connection"]["auth_token"])

        resp = self.client.get(f"/api/facegate/admin/devices/{self.device.pk}/partner-connection")
        self.assertEqual(resp.data["connection"]["partner_name"], "Other SIS")

    def test_admin_can_disconnect(self):
        connect_partner_to_device(self.device, self.partner)
        resp = self.client.post(f"/api/facegate/admin/devices/{self.device.pk}/partner-disconnect")
        self.assertEqual(resp.status_code, 200, resp.data)

        resp = self.client.get(f"/api/facegate/admin/devices/{self.device.pk}/partner-connection")
        self.assertIsNone(resp.data["connection"])

    def test_disconnecting_with_nothing_active_is_a_bad_request(self):
        resp = self.client.post(f"/api/facegate/admin/devices/{self.device.pk}/partner-disconnect")
        self.assertEqual(resp.status_code, 400, resp.data)

    def test_admin_cannot_connect_a_device_belonging_to_another_school(self):
        resp = self.client.post(
            f"/api/facegate/admin/devices/{self.other_device.pk}/partner-connect",
            {"partner_id": str(self.partner.id)}, format="json",
        )
        self.assertEqual(resp.status_code, 404, resp.data)

    def test_connect_rejects_a_malformed_partner_id(self):
        resp = self.client.post(
            f"/api/facegate/admin/devices/{self.device.pk}/partner-connect",
            {"partner_id": "not-a-uuid"}, format="json",
        )
        self.assertEqual(resp.status_code, 400, resp.data)


class PartnerConnectionFleetEndpointTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Fleet Connect School", schema_name="partner_fleet_school")
        self.device = FaceGateDevice.objects.create(tenant=self.school, device_id="AT3003-FLEET", label="Gate")
        self.superadmin = User.objects.create_user(email="sa@partnerapi.test", password="x", role="super_admin")
        self.client = APIClient()
        self.client.force_authenticate(user=self.superadmin)

    def test_superadmin_can_create_a_partner_and_connect_any_device(self):
        resp = self.client.post("/api/facegate/fleet/partners/create/", {"name": "Fleet Partner"}, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        partner_id = resp.data["partner"]["id"]

        resp = self.client.post(
            f"/api/facegate/fleet/devices/{self.device.pk}/partner-connect/",
            {"partner_id": partner_id}, format="json",
        )
        self.assertEqual(resp.status_code, 201, resp.data)

        resp = self.client.post(f"/api/facegate/fleet/devices/{self.device.pk}/partner-disconnect/")
        self.assertEqual(resp.status_code, 200, resp.data)

    def test_a_non_superadmin_cannot_manage_partners(self):
        teacher = User.objects.create_user(
            email="teacher@partnerapi.test", password="x", role="teacher", tenant=self.school,
        )
        self.client.force_authenticate(user=teacher)
        resp = self.client.get("/api/facegate/fleet/partners/")
        self.assertEqual(resp.status_code, 403, resp.data)
