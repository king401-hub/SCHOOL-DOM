"""Tests for the self-serve developer portal: signup provisions a real
SchoolGate tenant, sign-in/password-reset issue and honor session tokens,
API keys are self-serve and immediately useless once revoked, and the
partner API is strictly scoped to the calling key's own school."""
import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from core.models import SchoolTenant
from facegate.models import FaceGateDevice, FaceGatePunch
from users.models import StudentProfile

from .models import DeveloperAccount, DeveloperApiKey

User = get_user_model()

SIGNUP = "/api/dev-portal/signup/"
SIGNIN = "/api/dev-portal/signin/"
API_KEYS = "/api/dev-portal/api-keys/"


class DevPortalSignupTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_signup_provisions_a_schoolgate_tenant_and_an_account(self):
        resp = self.client.post(SIGNUP, {
            "school_name": "Bright Future Academy",
            "email": "dev@brightfuture.test",
            "password": "StrongPass123",
            "contact_name": "Ada the Developer",
        }, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)

        account = DeveloperAccount.objects.get(email="dev@brightfuture.test")
        self.assertEqual(account.tenant.product, SchoolTenant.PRODUCT_SCHOOLGATE)
        self.assertEqual(account.tenant.name, "Bright Future Academy")
        self.assertTrue(resp.data["session_token"])
        self.assertTrue(resp.data["api_key"]["token"])
        self.assertTrue(DeveloperApiKey.objects.filter(account=account, token=resp.data["api_key"]["token"]).exists())

    def test_signup_with_a_duplicate_email_is_rejected(self):
        self.client.post(SIGNUP, {
            "school_name": "First School", "email": "dup@x.test", "password": "StrongPass123",
        }, format="json")
        resp = self.client.post(SIGNUP, {
            "school_name": "Second School", "email": "dup@x.test", "password": "AnotherPass123",
        }, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(SchoolTenant.objects.filter(name="Second School").count(), 0)

    def test_signup_requires_a_school_name(self):
        resp = self.client.post(SIGNUP, {
            "email": "noschool@x.test", "password": "StrongPass123",
        }, format="json")
        self.assertEqual(resp.status_code, 400)


class DevPortalSigninAndSessionTests(TestCase):
    def setUp(self):
        # A unique email per test method - the project's global
        # IdempotencyMiddleware (backend/middleware/idempotency.py) replays
        # a cached response for any byte-identical POST body within a
        # 10-second window, which would otherwise hand two different test
        # methods the exact same signup response.
        self.email = f"owner-{self._testMethodName}@session.test"
        self.client = APIClient()
        signup_resp = self.client.post(SIGNUP, {
            "school_name": f"Session School {self._testMethodName}", "email": self.email, "password": "StrongPass123",
        }, format="json")
        self.session_token = signup_resp.data["session_token"]

    def test_signin_with_correct_password_issues_a_session_token(self):
        resp = self.client.post(SIGNIN, {"email": self.email, "password": "StrongPass123"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertTrue(resp.data["session_token"])

    def test_signin_with_wrong_password_is_rejected(self):
        resp = self.client.post(SIGNIN, {"email": self.email, "password": "WrongPass123"}, format="json")
        self.assertEqual(resp.status_code, 401)

    def test_session_token_can_list_and_create_api_keys(self):
        resp = self.client.get(API_KEYS, HTTP_AUTHORIZATION=f"Bearer {self.session_token}")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(len(resp.data["api_keys"]), 1)  # the one signup already created

        resp = self.client.post(API_KEYS, {"label": "Staging"}, format="json", HTTP_AUTHORIZATION=f"Bearer {self.session_token}")
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["api_key"]["label"], "Staging")

    def test_api_keys_endpoint_rejects_a_missing_session_token(self):
        resp = self.client.get(API_KEYS)
        self.assertEqual(resp.status_code, 401)

    def test_revoking_an_api_key_makes_it_unusable(self):
        account = DeveloperAccount.objects.get(email=self.email)
        key = account.api_keys.first()
        resp = self.client.post(
            f"/api/dev-portal/api-keys/{key.id}/revoke/", HTTP_AUTHORIZATION=f"Bearer {self.session_token}",
        )
        self.assertEqual(resp.status_code, 200, resp.data)

        resp = self.client.get(
            "/api/dev-portal/partner/device/ANY/", HTTP_AUTHORIZATION=f"Bearer {key.token}",
        )
        self.assertEqual(resp.status_code, 401)


class DevPortalPasswordResetTests(TestCase):
    def setUp(self):
        # Unique email per test method - see the comment in
        # DevPortalSigninAndSessionTests.setUp for why.
        self.email = f"forgetful-{self._testMethodName}@reset.test"
        self.client = APIClient()
        self.client.post(SIGNUP, {
            "school_name": f"Reset School {self._testMethodName}", "email": self.email, "password": "OldPass123",
        }, format="json")

    def test_full_reset_flow_changes_the_password(self):
        from django.contrib.auth.hashers import make_password

        from .models import DeveloperPasswordReset
        from .services import confirm_password_reset

        resp = self.client.post(
            "/api/dev-portal/password-reset/request/", {"email": self.email}, format="json",
        )
        self.assertEqual(resp.status_code, 200)
        challenge = resp.data["challenge"]
        self.assertTrue(challenge)

        # The code itself is only ever emailed (never returned by the API,
        # by design) - overwrite the stored hash with a known code's hash
        # so this test can exercise confirm_password_reset without needing
        # to read a real inbox.
        reset = DeveloperPasswordReset.objects.get(challenge=challenge)
        known_code = "123456"
        reset.code_hash = make_password(known_code)
        reset.save(update_fields=["code_hash"])

        confirm_password_reset(reset.account, challenge, known_code, "BrandNewPass123")
        reset.account.refresh_from_db()
        self.assertTrue(reset.account.check_password("BrandNewPass123"))

    def test_an_incorrect_code_is_rejected(self):
        from .services import confirm_password_reset, send_password_reset_otp

        account = DeveloperAccount.objects.get(email=self.email)
        challenge = send_password_reset_otp(account)
        with self.assertRaises(ValueError):
            confirm_password_reset(account, challenge, "000000", "BrandNewPass123")


class DevPortalPartnerApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Partner School", schema_name="dev_portal_partner_school")
        self.account = DeveloperAccount(tenant=self.school, email="api@partner.test")
        self.account.set_password("StrongPass123")
        self.account.save()
        self.api_key = DeveloperApiKey.objects.create(account=self.account, label="Default", token="tok-partner-1")

        self.other_school = SchoolTenant.objects.create(name="Other School", schema_name="dev_portal_other_school")
        self.other_account = DeveloperAccount(tenant=self.other_school, email="api@other.test")
        self.other_account.set_password("StrongPass123")
        self.other_account.save()
        self.other_key = DeveloperApiKey.objects.create(account=self.other_account, label="Default", token="tok-other-1")

    def _auth(self, token):
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    def test_registering_a_device_scopes_it_to_the_keys_school(self):
        resp = self.client.post(
            "/api/dev-portal/partner/devices/register/", {"device_id": "DP-0001", "label": "Front Gate"},
            format="json", **self._auth(self.api_key.token),
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(FaceGateDevice.objects.filter(tenant=self.school, device_id="DP-0001").exists())

    def test_a_device_id_already_registered_elsewhere_is_rejected(self):
        FaceGateDevice.objects.create(tenant=self.other_school, device_id="DP-SHARED", label="Theirs")
        resp = self.client.post(
            "/api/dev-portal/partner/devices/register/", {"device_id": "DP-SHARED"},
            format="json", **self._auth(self.api_key.token),
        )
        self.assertEqual(resp.status_code, 400)

    def test_device_status_is_scoped_to_the_callers_own_school(self):
        FaceGateDevice.objects.create(tenant=self.school, device_id="DP-0002", label="Mine")
        FaceGateDevice.objects.create(tenant=self.other_school, device_id="DP-0003", label="Theirs")

        resp = self.client.get("/api/dev-portal/partner/device/DP-0002/", **self._auth(self.api_key.token))
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["school"]["name"], "Partner School")

        resp = self.client.get("/api/dev-portal/partner/device/DP-0003/", **self._auth(self.api_key.token))
        self.assertEqual(resp.status_code, 404)

    def test_missing_or_unknown_token_is_unauthorized(self):
        resp = self.client.get("/api/dev-portal/partner/device/DP-0002/")
        self.assertEqual(resp.status_code, 401)
        resp = self.client.get("/api/dev-portal/partner/device/DP-0002/", **self._auth("not-a-real-token"))
        self.assertEqual(resp.status_code, 401)

    def test_pushing_a_student_creates_a_real_user_and_enrolls_them(self):
        FaceGateDevice.objects.create(tenant=self.school, device_id="DP-ENROLL", label="Gate")
        resp = self.client.post(
            "/api/dev-portal/partner/people/",
            {
                "person_type": "student", "email": "pupil@partner.test",
                "first_name": "Ada", "last_name": "Pupil",
                "guardian_name": "Mama Pupil", "guardian_phone": "08010000001",
            },
            format="json", **self._auth(self.api_key.token),
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["enrolled_on_devices"], 1)
        user = User.objects.get(email="pupil@partner.test")
        self.assertEqual(user.tenant_id, self.school.id)
        self.assertTrue(StudentProfile.objects.filter(user=user).exists())
        self.assertTrue(user.facegate_enrollments.filter(device__device_id="DP-ENROLL").exists())

    def test_pushing_a_staff_member_creates_a_teacher_without_a_guardian(self):
        FaceGateDevice.objects.create(tenant=self.school, device_id="DP-STAFF", label="Gate")
        resp = self.client.post(
            "/api/dev-portal/partner/people/",
            {"person_type": "staff", "email": "teacher@partner.test", "first_name": "Tee", "last_name": "Cher"},
            format="json", **self._auth(self.api_key.token),
        )
        self.assertEqual(resp.status_code, 201, resp.data)
        user = User.objects.get(email="teacher@partner.test")
        self.assertEqual(user.role, "teacher")

    def test_push_requires_guardian_name_for_a_new_student(self):
        resp = self.client.post(
            "/api/dev-portal/partner/people/",
            {"person_type": "student", "email": "noguardian@partner.test", "first_name": "No", "last_name": "Guardian"},
            format="json", **self._auth(self.api_key.token),
        )
        self.assertEqual(resp.status_code, 400)

    def test_removing_a_person_unenrolls_them_but_not_from_another_school(self):
        device = FaceGateDevice.objects.create(tenant=self.school, device_id="DP-REMOVE", label="Gate")
        other_device = FaceGateDevice.objects.create(tenant=self.other_school, device_id="DP-REMOVE-2", label="Theirs")
        user = User.objects.create_user(
            email="leaving@partner.test", password="x", role="student", tenant=self.school,
            first_name="Leaving", last_name="Soon",
        )
        from facegate.services import enroll_user_on_device
        enroll_user_on_device(device, user)

        resp = self.client.post(
            "/api/dev-portal/partner/people/remove/", {"email": "leaving@partner.test"},
            format="json", **self._auth(self.api_key.token),
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertFalse(user.facegate_enrollments.exists())

        # The other school's key can't find/remove this user at all.
        resp = self.client.post(
            "/api/dev-portal/partner/people/remove/", {"email": "leaving@partner.test"},
            format="json", **self._auth(self.other_key.token),
        )
        self.assertEqual(resp.status_code, 404)

    def test_attendance_is_scoped_to_the_callers_own_devices(self):
        device = FaceGateDevice.objects.create(tenant=self.school, device_id="DP-ATT", label="Gate")
        other_device = FaceGateDevice.objects.create(tenant=self.other_school, device_id="DP-ATT-2", label="Theirs")
        student = User.objects.create_user(
            email="attendee@partner.test", password="x", role="student", tenant=self.school,
            first_name="Att", last_name="Endee",
        )
        other_student = User.objects.create_user(
            email="other-attendee@other.test", password="x", role="student", tenant=self.other_school,
            first_name="Other", last_name="Endee",
        )
        from django.utils import timezone as _timezone

        now = _timezone.now()
        FaceGatePunch.objects.create(device=device, user=student, occurred_at=now, action="clock_in", outcome="recorded")
        FaceGatePunch.objects.create(
            device=other_device, user=other_student, occurred_at=now, action="clock_in", outcome="recorded",
        )

        resp = self.client.get("/api/dev-portal/partner/attendance/", **self._auth(self.api_key.token))
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(len(resp.data["attendance"]), 1)
        self.assertIn("Att", resp.data["attendance"][0]["name"])
        self.assertIn("Endee", resp.data["attendance"][0]["name"])

    def test_since_id_only_returns_newer_rows(self):
        device = FaceGateDevice.objects.create(tenant=self.school, device_id="DP-SINCEID", label="Gate")
        student = User.objects.create_user(
            email="sinceid@partner.test", password="x", role="student", tenant=self.school,
            first_name="Since", last_name="Id",
        )
        base = datetime.datetime(2026, 1, 10, 8, 0, tzinfo=datetime.timezone.utc)
        first = FaceGatePunch.objects.create(
            device=device, user=student, occurred_at=base, action="clock_in", outcome="recorded",
        )
        second = FaceGatePunch.objects.create(
            device=device, user=student, occurred_at=base + datetime.timedelta(minutes=5),
            action="clock_out", outcome="recorded",
        )

        resp = self.client.get(
            f"/api/dev-portal/partner/attendance/?since_id={first.pk}", **self._auth(self.api_key.token),
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(len(resp.data["attendance"]), 1)
        self.assertEqual(resp.data["attendance"][0]["id"], second.pk)
