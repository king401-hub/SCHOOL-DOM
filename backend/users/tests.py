import re
from datetime import date, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail, signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from academic.models import (
    AcademicYear,
    AttendanceRecord,
    Class,
    ClassResultSnapshot,
    GradeScale,
    LessonPlan,
    QuestionPrompt,
    QuestionResponse,
    ResultBatch,
    SchoolActivityCalendar,
    StudentClassPromotion,
    StudentSubjectScore,
    StudentTraitRecord,
    Subject,
    Term,
    TermTransitionState,
    TimetableEntry,
    TimetableSettings,
)
from core.models import Domain, SchoolGroup, SchoolTenant
from device_fleet.models import Device
from exams.models import Exam, ExamAttempt, ExamGroup, ExamPin, Question, QuestionBank
from finance.models import ActivationCreditPool, ActivationCreditTransaction, ClassFee, PaymentReceiptLink, SchoolFee, SmsMessageLog, StudentPaymentReference
from finance.services import (
    activate_kids_monitor_subscription,
    get_or_create_activation_credit_pool,
    get_or_create_sms_wallet,
    get_or_create_student_activation_credit,
    normalize_phone_number,
)
from hr.models import StaffProfile
from notifications.models import Announcement, InAppMessage, MessageGroup, Notification
from tenants.models import Tenant
from users.models import KidsMonitorSubscription, ParentProfile, ServiceAgreement, StudentActivityTitle, StudentEnrollment, StudentProfile, SupportTicket, TeacherProfile, User
from rfid_attendance.models import CardAssignment
from users.app_views import (
    ID_CARD_SIGNING_SALT,
    _class_broadsheet,
    _resolve_school_signature_url,
    _send_attendance_sms_batch,
    _transcript_payload,
)


class AttendanceSmsBatchProviderTests(TestCase):
    """_send_attendance_sms_batch is shared by two call sites with different
    SMS providers: the Kids Monitor path below (default, eBulkSMS - funded
    by the parent's own paid subscription) and rfid_attendance's SchoolGate-
    only gate/fee-reminder/weekly-digest SMS (provider="kudisms", funded
    outside the school's SMS wallet). Getting this dispatch wrong would
    either bill SchoolGate SMS through the wrong provider or silently start
    charging the school's SMS wallet for what's supposed to be free."""

    @patch("finance.services.send_kudisms")
    @patch("finance.services.send_ebulksms")
    def test_default_provider_is_ebulksms(self, mock_ebulksms, mock_kudisms):
        _send_attendance_sms_batch([("08012345678", "Test message")])
        # No sender override for eBulkSMS - "XCEL" is KudiSMS's approved
        # sender ID, not eBulkSMS's; it uses its own ("SchoolDom") default.
        mock_ebulksms.assert_called_once_with("08012345678", "Test message")
        mock_kudisms.assert_not_called()

    @patch("finance.services.send_kudisms")
    @patch("finance.services.send_ebulksms")
    def test_kudisms_provider_is_used_when_requested(self, mock_ebulksms, mock_kudisms):
        _send_attendance_sms_batch([("08012345678", "Test message")], provider="kudisms")
        # No sender here: send_kudisms reads settings.SCHOOLGATE_SMS_SENDER.
        mock_kudisms.assert_called_once_with("08012345678", "Test message")
        mock_ebulksms.assert_not_called()

    @patch("finance.services.send_kudisms")
    @patch("finance.services.send_ebulksms")
    def test_a_failed_send_does_not_stop_the_rest_of_the_batch(self, mock_ebulksms, mock_kudisms):
        mock_ebulksms.side_effect = [Exception("boom"), {"status": "success"}]
        _send_attendance_sms_batch([("08010000001", "First"), ("08010000002", "Second")])
        self.assertEqual(mock_ebulksms.call_count, 2)


class SchoolRegistrationCreditTests(TestCase):
    def setUp(self):
        # This class calls create-school many times across its methods, all
        # sharing the same per-IP 'auth' throttle scope (see
        # users.views.AuthRateThrottle) - clear it so one method's calls
        # don't push a later method over the limit.
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()

    def test_create_school_receives_fifty_free_activation_credits(self):
        response = self.client.post(
            "/api/auth/create-school/",
            data={
                "school_name": "Credit Gift Academy",
                "school_code": "credit_gift_academy",
                "email": "admin@creditgift.test",
                "phone": "08012345678",
                "address": "12 School Road",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["school"]["free_credits"], 50)

        school = SchoolTenant.objects.get(schema_name=response.data["school"]["school_code"])
        pool = ActivationCreditPool.objects.get(tenant=school)
        self.assertEqual(pool.balance, 50)
        self.assertTrue(
            ActivationCreditTransaction.objects.filter(
                pool=pool,
                tx_type=ActivationCreditTransaction.ADJUSTMENT,
                credits=50,
                amount=0,
                metadata__bonus="school_registration",
            ).exists()
        )

    def test_create_school_with_non_k12_tier_is_never_mixed_up_with_k12(self):
        """Selecting Non-K12 at signup must persist as Non-K12 end-to-end — the
        tier drives pricing (activation_credit_price_for_tenant) and downstream
        gating (attendance, Child Monitor), so a mix-up here breaks everything."""
        response = self.client.post(
            "/api/auth/create-school/",
            data={
                "school_name": "Precision Vocational Institute",
                "school_code": "precision_vocational",
                "email": "admin@precisionvoc.test",
                "school_type": "non_k12",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["school"]["school_type"], "non_k12")

        school = SchoolTenant.objects.get(schema_name=response.data["school"]["school_code"])
        self.assertEqual(school.school_type, SchoolTenant.NON_K12)

        pool = get_or_create_activation_credit_pool(school)
        self.assertEqual(pool.price_per_credit, Decimal("200.00"))

    def test_create_school_with_k12_tier_is_never_mixed_up_with_non_k12(self):
        response = self.client.post(
            "/api/auth/create-school/",
            data={
                "school_name": "Precision Primary School",
                "school_code": "precision_primary",
                "email": "admin@precisionprimary.test",
                "school_type": "k12",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["school"]["school_type"], "k12")

        school = SchoolTenant.objects.get(schema_name=response.data["school"]["school_code"])
        self.assertEqual(school.school_type, SchoolTenant.K12)

        pool = get_or_create_activation_credit_pool(school)
        self.assertEqual(pool.price_per_credit, Decimal("500.00"))

    def test_create_school_omitting_tier_defaults_to_k12_not_non_k12(self):
        response = self.client.post(
            "/api/auth/create-school/",
            data={
                "school_name": "Default Tier Academy",
                "school_code": "default_tier_academy",
                "email": "admin@defaulttier.test",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["school"]["school_type"], "k12")
        school = SchoolTenant.objects.get(schema_name=response.data["school"]["school_code"])
        self.assertEqual(school.school_type, SchoolTenant.K12)

    def test_create_school_rejects_invalid_tier_instead_of_silently_defaulting(self):
        response = self.client.post(
            "/api/auth/create-school/",
            data={
                "school_name": "Bogus Tier Academy",
                "school_code": "bogus_tier_academy",
                "school_type": "high_school",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_type", response.data["errors"])
        self.assertFalse(SchoolTenant.objects.filter(schema_name="bogus_tier_academy").exists())

    def test_retrying_create_school_with_same_email_does_not_create_a_duplicate_school(self):
        """Regression: the sign-up wizard retries create-school if the
        follow-up /register/ call fails - this used to create a brand new
        SchoolTenant every retry."""
        first = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Retry Academy", "email": "retry.parent@school.test", "address": "1 First Street"},
            format="json",
        )
        self.assertEqual(first.status_code, 201, first.data)
        first_code = first.data["school"]["school_code"]

        # Different body (not an exact duplicate) so this exercises the
        # view's own email-based dedup, not just the IdempotencyMiddleware
        # replaying an identical cached response.
        second = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Retry Academy Retry", "email": "retry.parent@school.test", "address": "2 Second Street"},
            format="json",
        )
        self.assertEqual(second.status_code, 201, second.data)
        self.assertEqual(second.data["school"]["school_code"], first_code)
        self.assertEqual(SchoolTenant.objects.filter(email__iexact="retry.parent@school.test").count(), 1)

    def test_retry_does_not_grant_free_activation_credits_twice(self):
        self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Credit Retry Academy", "email": "credit.retry@school.test"},
            format="json",
        )
        self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Credit Retry Academy", "email": "credit.retry@school.test", "address": "Second try"},
            format="json",
        )
        school = SchoolTenant.objects.get(email__iexact="credit.retry@school.test")
        pool = ActivationCreditPool.objects.get(tenant=school)
        self.assertEqual(pool.balance, 50)

    def test_new_school_allowed_for_email_once_previous_signup_actually_completed(self):
        """A school with a real admin user already means that sign-up
        finished - a later create-school call for the same email (e.g. a
        proprietor genuinely registering a second school) must not be
        merged into the first one."""
        first = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Completed Academy", "email": "completed.admin@school.test"},
            format="json",
        )
        self.assertEqual(first.status_code, 201, first.data)
        completed_school = SchoolTenant.objects.get(schema_name=first.data["school"]["school_code"])
        User.objects.create_user(
            email="completed.admin@school.test",
            password="AdminPass123",
            first_name="Completed",
            last_name="Admin",
            role="school_admin",
            tenant=completed_school,
            is_active=True,
            is_verified=True,
        )

        second = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Second Genuine School", "email": "completed.admin@school.test"},
            format="json",
        )
        self.assertEqual(second.status_code, 201, second.data)
        self.assertNotEqual(second.data["school"]["school_code"], completed_school.schema_name)
        self.assertEqual(SchoolTenant.objects.filter(email__iexact="completed.admin@school.test").count(), 2)


class CreateSchoolRequiresContactEmailTests(TestCase):
    """create-school is public/unauthenticated and hands out 50 free
    activation credits per call with no verification step - a blank email
    used to let a tenant get created with no way to ever reach whoever
    signed it up, and no way for anyone to claim/complete it later. See
    [[project-ghost-school-signup-gap]]."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()

    def test_create_school_without_email_is_rejected(self):
        response = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "No Email Academy", "school_code": "no_email_academy"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data["errors"])
        self.assertFalse(SchoolTenant.objects.filter(schema_name="no_email_academy").exists())

    def test_create_school_with_blank_email_is_rejected(self):
        response = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Blank Email Academy", "school_code": "blank_email_academy", "email": ""},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data["errors"])
        self.assertFalse(SchoolTenant.objects.filter(schema_name="blank_email_academy").exists())

    def test_create_school_with_malformed_email_is_rejected(self):
        response = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Bad Email Academy", "school_code": "bad_email_academy", "email": "not-an-email"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("email", response.data["errors"])
        self.assertFalse(SchoolTenant.objects.filter(schema_name="bad_email_academy").exists())


class CreateSchoolRateThrottleTests(TestCase):
    """create-school needs no verified email/phone yet and hands out 50 free
    activation credits per call - it gets a tighter, dedicated per-IP limit
    on top of the shared 'auth' scope (see users.views.CreateSchoolRateThrottle)."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()

    def tearDown(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()

    def test_create_school_gets_throttled_after_ten_calls_from_same_ip(self):
        for i in range(10):
            response = self.client.post(
                "/api/auth/create-school/",
                data={"school_name": f"Throttle Academy {i}", "email": f"throttle{i}@create-school-limit.test"},
                format="json",
            )
            self.assertNotEqual(response.status_code, 429)

        throttled = self.client.post(
            "/api/auth/create-school/",
            data={"school_name": "Throttle Academy 11", "email": "throttle11@create-school-limit.test"},
            format="json",
        )
        self.assertEqual(throttled.status_code, 429)


class CleanupUnclaimedSchoolsCommandTests(TestCase):
    """See [[project-ghost-school-signup-gap]] - a school whose sign-up
    never got past create-school (no admin user ever created) must be
    deactivated after a grace period, but a real school, or one still
    inside that grace period, must never be touched."""

    def _run(self, **options):
        from io import StringIO
        from django.core.management import call_command

        out = StringIO()
        call_command("cleanup_unclaimed_schools", stdout=out, **options)
        return out.getvalue()

    def _backdate(self, school, days):
        SchoolTenant.objects.filter(pk=school.pk).update(
            created_on=timezone.now().date() - timedelta(days=days)
        )
        school.refresh_from_db()

    def test_dry_run_reports_but_does_not_deactivate_an_old_unclaimed_school(self):
        ghost = SchoolTenant.objects.create(name="Old Ghost Academy", schema_name="old_ghost_academy", is_active=True)
        self._backdate(ghost, days=5)

        output = self._run(days=2)

        self.assertIn("Old Ghost Academy", output)
        self.assertIn("Would deactivate", output)
        ghost.refresh_from_db()
        self.assertTrue(ghost.is_active)

    def test_commit_deactivates_an_old_unclaimed_school(self):
        ghost = SchoolTenant.objects.create(name="Deactivate Me Academy", schema_name="deactivate_me_academy", is_active=True)
        self._backdate(ghost, days=5)

        self._run(days=2, commit=True)

        ghost.refresh_from_db()
        self.assertFalse(ghost.is_active)

    def test_school_still_inside_grace_period_is_left_alone(self):
        fresh = SchoolTenant.objects.create(name="Brand New Academy", schema_name="brand_new_academy", is_active=True)
        self._backdate(fresh, days=1)

        output = self._run(days=2, commit=True)

        self.assertNotIn("Brand New Academy", output)
        fresh.refresh_from_db()
        self.assertTrue(fresh.is_active)

    def test_school_with_a_real_admin_is_never_touched_however_old(self):
        claimed = SchoolTenant.objects.create(name="Claimed Academy", schema_name="claimed_academy", is_active=True)
        self._backdate(claimed, days=30)
        User.objects.create_user(
            email="admin@claimedacademy.test", password="AdminPass123", first_name="Claimed", last_name="Admin",
            role="school_admin", tenant=claimed, is_active=True, is_verified=True,
        )

        output = self._run(days=2, commit=True)

        self.assertNotIn("Claimed Academy", output)
        claimed.refresh_from_db()
        self.assertTrue(claimed.is_active)

    def test_already_inactive_school_is_not_reported_again(self):
        already_off = SchoolTenant.objects.create(name="Already Off Academy", schema_name="already_off_academy", is_active=False)
        self._backdate(already_off, days=30)

        output = self._run(days=2, commit=True)

        self.assertNotIn("Already Off Academy", output)

    def test_a_branch_with_no_admin_of_its_own_is_flagged_but_never_deactivated(self):
        """A branch (users.branch_views.create_branch) shares its admin's
        login with its sibling branches instead of having a User.tenant of
        its own - that must never be mistaken for an unclaimed sign-up."""
        main = SchoolTenant.objects.create(name="Lakeside Prep", schema_name="lakeside_prep_main", branch_label="Main", is_active=True)
        group = SchoolGroup.objects.create(
            name="Lakeside Prep",
            owner=User.objects.create_user(
                email="owner@lakesideprep.test", password="OwnerPass123", first_name="Lake", last_name="Owner",
                role="school_admin", tenant=main, is_active=True, is_verified=True,
            ),
        )
        main.school_group = group
        main.save(update_fields=["school_group"])
        secondary = SchoolTenant.objects.create(
            name="Lakeside Prep", schema_name="lakeside_prep_secondary", branch_label="Secondary",
            school_group=group, is_active=True,
        )
        self._backdate(secondary, days=30)

        output = self._run(days=2, commit=True)

        self.assertIn("branch", output)
        self.assertIn("Secondary", output)
        secondary.refresh_from_db()
        self.assertTrue(secondary.is_active, "a branch must never be auto-deactivated just for having no admin of its own")


class SchoolWelcomeEmailTests(TestCase):
    """A newly onboarded school must receive exactly one welcome email, sent
    to the school's own address once its founding admin's account is truly
    active - never on retries, resends, or for roles that aren't a school's
    own admin (school_superadmin has no single tenant at registration)."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Welcome Academy", schema_name="welcome_academy", email="admin@welcomeacademy.test", is_active=True,
        )

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_register_without_otp_sends_one_welcome_email_to_school_address(self):
        response = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "Wel", "last_name": "Come", "email": "founder@welcomeacademy.test",
                "password": "AdminPass123", "confirm_password": "AdminPass123",
                "role": "school_admin", "school_code": self.school.schema_name, "terms_accepted": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)

        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertIn(self.school.email, sent.to)
        self.assertIn("Welcome to Schooldom", sent.subject)
        self.assertIn(self.school.name, sent.subject)
        # HTML alternative must include the header logo and the school name.
        html_body = sent.alternatives[0][0]
        self.assertIn("schooldom-favicon.jpeg", html_body)
        self.assertIn(self.school.name, html_body)

        self.school.refresh_from_db()
        self.assertIsNotNone(self.school.welcome_email_sent_at)

    @patch("users.views.ADMIN_OTP_ENABLED", True)
    def test_welcome_email_sent_only_after_first_otp_verification_not_before(self):
        user = User.objects.create_user(
            email="pending.admin@welcomeacademy.test", password="AdminPass123",
            first_name="Pending", last_name="Admin", role="school_admin",
            tenant=self.school, is_active=True, is_verified=False,
        )
        from users.views import send_admin_otp
        challenge = send_admin_otp(user, purpose="signup")
        # OTP itself already sent one email (the code) - only the *second*
        # email (after verification) should be the welcome email.
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("Welcome to Schooldom", mail.outbox[0].subject)

        code = user._admin_otp_debug_code
        response = self.client.post(
            "/api/auth/admin/verify-otp/",
            data={"email": user.email, "code": code, "challenge": challenge},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("Welcome to Schooldom", mail.outbox[1].subject)
        self.school.refresh_from_db()
        self.assertIsNotNone(self.school.welcome_email_sent_at)

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_welcome_email_never_sent_twice_for_the_same_school(self):
        first = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "First", "last_name": "Admin", "email": "first.admin@welcomeacademy.test",
                "password": "AdminPass123", "confirm_password": "AdminPass123",
                "role": "school_admin", "school_code": self.school.schema_name, "terms_accepted": True,
            },
            format="json",
        )
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(len(mail.outbox), 1)

        second = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "Second", "last_name": "Admin", "email": "second.admin@welcomeacademy.test",
                "password": "AdminPass123", "confirm_password": "AdminPass123",
                "role": "principal", "school_code": self.school.schema_name, "terms_accepted": True,
            },
            format="json",
        )
        self.assertEqual(second.status_code, 201, second.data)
        # A second admin joining the same already-welcomed school must not
        # trigger a second welcome email.
        self.assertEqual(len(mail.outbox), 1)

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_teacher_registration_never_triggers_a_school_welcome_email(self):
        # Only a school's own admin (school_admin/principal) triggers the
        # welcome email - a teacher joining the same school must not.
        response = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "Some", "last_name": "Teacher", "email": "teacher@welcomeacademy.test",
                "password": "TeacherPass123", "confirm_password": "TeacherPass123",
                "role": "teacher", "school_code": self.school.schema_name,
                "terms_accepted": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(mail.outbox), 0)
        self.school.refresh_from_db()
        self.assertIsNone(self.school.welcome_email_sent_at)


@patch("users.views.ADMIN_OTP_ENABLED", False)
class ChangeLoginEmailTests(TestCase):
    """Changing the email a user signs in with is unconditional password +
    emailed-OTP, same shape as finance's subaccount-change and
    branch_views' delete-branch step-ups - never gated by ADMIN_OTP_ENABLED,
    since this protects account access itself, not just login. The class
    patch is only so test_can_sign_in_with_the_new_email_afterwards's plain
    login isn't itself blocked by the unrelated login-OTP gate."""

    def setUp(self):
        # IdempotencyMiddleware caches by (requester, method, path, body) for
        # 10s - every test here hits request-otp/ with the exact same empty
        # body, so without clearing it a later test would silently replay an
        # earlier test's cached response (see test_branches.py's same note).
        cache.clear()
        self.school = SchoolTenant.objects.create(
            name="Email Change School", schema_name="email_change_school", is_active=True,
        )
        self.user = User.objects.create_user(
            email="original@emailchange.edu", password="OriginalPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _latest_otp_code(self):
        match = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
        self.assertIsNotNone(match, "no 6-digit code found in the latest email")
        return match.group(1)

    def _request_otp(self):
        response = self.client.post("/api/auth/account/email/request-otp/")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data["otp_challenge"], self._latest_otp_code()

    def test_otp_is_sent_to_the_current_address_not_the_new_one(self):
        self._request_otp()

        self.assertEqual(mail.outbox[-1].to, ["original@emailchange.edu"])

    def test_change_requires_password_and_otp(self):
        challenge, code = self._request_otp()

        response = self.client.post("/api/auth/account/email/", {"new_email": "new@emailchange.edu"}, format="json")

        self.assertEqual(response.status_code, 400, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "original@emailchange.edu")

    def test_change_succeeds_with_correct_password_and_otp(self):
        challenge, code = self._request_otp()

        response = self.client.post(
            "/api/auth/account/email/",
            {"new_email": "New@EmailChange.edu", "current_password": "OriginalPass123", "otp_code": code, "otp_challenge": challenge},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new@emailchange.edu")  # stored lowercased
        # The OTP is consumed on success - replaying it must fail.
        self.assertIsNone(self.user.admin_otp_hash)

    def test_change_rejects_wrong_password(self):
        challenge, code = self._request_otp()

        response = self.client.post(
            "/api/auth/account/email/",
            {"new_email": "new@emailchange.edu", "current_password": "WrongPassword", "otp_code": code, "otp_challenge": challenge},
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "original@emailchange.edu")

    def test_change_rejects_wrong_otp_code(self):
        challenge, code = self._request_otp()
        wrong = "111111" if code != "111111" else "222222"

        response = self.client.post(
            "/api/auth/account/email/",
            {"new_email": "new@emailchange.edu", "current_password": "OriginalPass123", "otp_code": wrong, "otp_challenge": challenge},
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "original@emailchange.edu")

    def test_otp_cannot_be_replayed(self):
        challenge, code = self._request_otp()
        first = self.client.post(
            "/api/auth/account/email/",
            {"new_email": "new@emailchange.edu", "current_password": "OriginalPass123", "otp_code": code, "otp_challenge": challenge},
            format="json",
        )
        self.assertEqual(first.status_code, 200, first.data)

        second = self.client.post(
            "/api/auth/account/email/",
            {"new_email": "another@emailchange.edu", "current_password": "OriginalPass123", "otp_code": code, "otp_challenge": challenge},
            format="json",
        )

        self.assertEqual(second.status_code, 400, second.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new@emailchange.edu")

    def test_cannot_change_to_an_email_already_in_use(self):
        User.objects.create_user(
            email="taken@emailchange.edu", password="OtherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        challenge, code = self._request_otp()

        response = self.client.post(
            "/api/auth/account/email/",
            {"new_email": "Taken@EmailChange.edu", "current_password": "OriginalPass123", "otp_code": code, "otp_challenge": challenge},
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "original@emailchange.edu")

    def test_rejects_an_invalid_email_format(self):
        challenge, code = self._request_otp()

        response = self.client.post(
            "/api/auth/account/email/",
            {"new_email": "not-an-email", "current_password": "OriginalPass123", "otp_code": code, "otp_challenge": challenge},
            format="json",
        )

        self.assertEqual(response.status_code, 400, response.data)

    def test_can_sign_in_with_the_new_email_afterwards(self):
        challenge, code = self._request_otp()
        self.client.post(
            "/api/auth/account/email/",
            {"new_email": "new@emailchange.edu", "current_password": "OriginalPass123", "otp_code": code, "otp_challenge": challenge},
            format="json",
        )

        response = APIClient().post(
            "/api/auth/login/", {"email": "new@emailchange.edu", "password": "OriginalPass123"}, format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)


class StudentEnrollmentTests(TestCase):
    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Blue Ridge Academy",
            schema_name="blue_ridge",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Blue Ridge Academy Legacy",
            slug="blue_ridge",
        )

        self.admin_user = User.objects.create_user(
            email="admin@blueridge.edu",
            password="AdminPass123",
            first_name="Alice",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
        )

        self.student_user = User.objects.create_user(
            email="student@blueridge.edu",
            password="StudentPass123",
            first_name="Sam",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
        )

        self.student_profile = StudentProfile.objects.create(
            user=self.student_user,
            student_id="STU-BR-001",
            admission_number="ADM-BR-001",
            admission_date=timezone.now().date(),
            guardian_name="Jordan Student",
            guardian_phone="+15550001111",
            guardian_relation="Parent",
        )

        self.classroom = Class.objects.create(
            name="Grade 9",
            section="A",
            tenant=self.legacy_tenant,
        )

        start_date = timezone.now() + timedelta(days=1)
        self.exam = Exam.objects.create(
            title="Mathematics Midterm",
            class_group=self.classroom,
            teacher=self.admin_user,
            start_date=start_date,
            end_date=start_date + timedelta(hours=2),
            duration_minutes=120,
            tenant=self.legacy_tenant,
            is_published=True,
        )

    def test_apply_links_assigns_class_creates_exam_attempt_and_message(self):
        enrollment = StudentEnrollment.objects.create(
            school=self.school,
            student=self.student_profile,
            assigned_class=self.classroom,
            created_by=self.admin_user,
            welcome_subject="Welcome to Grade 9",
            welcome_message="You are now enrolled. Please check your timetable.",
        )
        enrollment.exams.add(self.exam)

        enrollment.apply_links()
        enrollment.refresh_from_db()
        self.student_profile.refresh_from_db()

        self.assertEqual(self.student_profile.current_class, self.classroom)

        attempt = ExamAttempt.objects.filter(exam=self.exam, student=self.student_user).first()
        self.assertIsNotNone(attempt)
        self.assertEqual(attempt.tenant, self.legacy_tenant)

        self.assertIsNotNone(enrollment.enrollment_message)
        message = enrollment.enrollment_message
        self.assertEqual(message.sender, self.admin_user)
        self.assertEqual(message.recipient, self.student_user)
        self.assertEqual(message.tenant, self.school)
        self.assertIn("enrolled", message.body.lower())

        # Running the linker twice should not duplicate exam attempts or messages.
        enrollment.apply_links()
        self.assertEqual(ExamAttempt.objects.filter(exam=self.exam, student=self.student_user).count(), 1)
        self.assertEqual(InAppMessage.objects.filter(recipient=self.student_user, subject="Welcome to Grade 9").count(), 1)

    def test_enrollment_rejects_class_from_different_school(self):
        SchoolTenant.objects.create(
            name="Red River High",
            schema_name="red_river",
            is_active=True,
        )
        other_legacy_tenant = Tenant.objects.create(
            name="Red River Legacy",
            slug="red_river",
        )
        foreign_class = Class.objects.create(
            name="Grade 10",
            section="B",
            tenant=other_legacy_tenant,
        )

        enrollment = StudentEnrollment(
            school=self.school,
            student=self.student_profile,
            assigned_class=foreign_class,
            created_by=self.admin_user,
        )

        with self.assertRaises(ValidationError):
            enrollment.full_clean()


class EnrollmentsAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Smoke School",
            schema_name="smoke_20260306072129",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Smoke School Legacy",
            slug="smoke_20260306072129",
        )
        self.admin_user = User.objects.create_user(
            email="admin@smoke.edu",
            password="AdminPass123",
            first_name="Casey",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.client.force_authenticate(user=self.admin_user)

        self.classroom = Class.objects.create(
            name="Grade 9",
            section="A",
            tenant=self.legacy_tenant,
        )
        now = timezone.now() + timedelta(days=1)
        self.exam = Exam.objects.create(
            title="Biology Test",
            class_group=self.classroom,
            teacher=self.admin_user,
            start_date=now,
            end_date=now + timedelta(hours=1),
            duration_minutes=60,
            tenant=self.legacy_tenant,
            is_published=True,
        )

    def test_create_enrollment_api_creates_student_and_links(self):
        response = self.client.post(
            "/api/app/enrollments/create/",
            data={
                "student_email": "newstudent@smoke.edu",
                "first_name": "Nia",
                "last_name": "Student",
                "guardian_name": "Dana Guardian",
                "guardian_phone": "+15550002222",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "class_id": self.classroom.id,
                "exam_ids": [self.exam.id],
                "welcome_subject": "Welcome aboard",
                "welcome_message": "You have been enrolled.",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])

        student_profile = StudentProfile.objects.get(user__email="newstudent@smoke.edu")
        self.assertEqual(student_profile.current_class, self.classroom)
        self.assertTrue(student_profile.user.check_password("StudentPass123"))
        self.assertTrue(
            ExamAttempt.objects.filter(
                exam=self.exam,
                student=student_profile.user,
                tenant=self.legacy_tenant,
            ).exists()
        )
        self.assertTrue(
            InAppMessage.objects.filter(
                recipient=student_profile.user,
                sender=self.admin_user,
                tenant=self.school,
            ).exists()
        )

    def test_create_enrollment_api_accepts_student_profile_picture(self):
        photo = SimpleUploadedFile("student.jpg", b"student-photo-bytes", content_type="image/jpeg")
        response = self.client.post(
            "/api/app/enrollments/create/",
            data={
                "student_email": "photo.student@smoke.edu",
                "first_name": "Photo",
                "last_name": "Student",
                "guardian_name": "Photo Guardian",
                "guardian_phone": "+15550006666",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "profile_picture": photo,
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        student_profile = StudentProfile.objects.get(user__email="photo.student@smoke.edu")
        self.assertTrue(bool(student_profile.user.profile_picture))
        self.assertIn("profiles/", student_profile.user.profile_picture.name)
        self.assertTrue(student_profile.user.check_password("StudentPass123"))

    def test_create_enrollment_api_requires_password_for_new_student(self):
        response = self.client.post(
            "/api/app/enrollments/create/",
            data={
                "student_email": "nopassword@smoke.edu",
                "first_name": "No",
                "last_name": "Password",
                "guardian_name": "Guardian",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("student_password is required", response.data["message"])
        self.assertFalse(User.objects.filter(email="nopassword@smoke.edu").exists())

    def test_enrollments_snapshot_returns_summary_and_options(self):
        student_user = User.objects.create_user(
            email="existing@smoke.edu",
            password="StudentPass123",
            first_name="Existing",
            last_name="Learner",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student_profile = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-SMOKE-1",
            admission_number="ADM-SMOKE-1",
            admission_date=timezone.now().date(),
            guardian_name="Guardian One",
            guardian_phone="+15550003333",
            guardian_relation="Parent",
        )
        enrollment = StudentEnrollment.objects.create(
            school=self.school,
            student=student_profile,
            assigned_class=self.classroom,
            created_by=self.admin_user,
            welcome_message="Welcome",
        )
        enrollment.exams.add(self.exam)
        enrollment.apply_links()

        response = self.client.get("/api/app/enrollments/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertGreaterEqual(response.data["summary"]["total_enrollments"], 1)
        self.assertGreaterEqual(len(response.data["options"]["classes"]), 1)
        self.assertGreaterEqual(len(response.data["options"]["exams"]), 1)

    def test_enrollment_full_clean_without_student_returns_field_error(self):
        enrollment = StudentEnrollment(
            school=self.school,
            created_by=self.admin_user,
        )

        with self.assertRaises(ValidationError) as exc:
            enrollment.full_clean()

        self.assertIn("student", exc.exception.message_dict)

    def test_dashboard_snapshot_includes_recent_registered_students(self):
        student_user = User.objects.create_user(
            email="recent@smoke.edu",
            password="StudentPass123",
            first_name="Recent",
            last_name="Learner",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=student_user,
            student_id="STU-SMOKE-RECENT",
            admission_number="ADM-SMOKE-RECENT",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Recent",
            guardian_phone="+15550005555",
            guardian_relation="Parent",
        )

        response = self.client.get("/api/app/dashboard/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertGreaterEqual(len(response.data["recent_students"]), 1)
        self.assertIn("profile_picture", response.data["recent_students"][0])

    def test_dashboard_snapshot_warns_on_a_low_or_dry_sms_wallet(self):
        from finance.services import get_or_create_sms_wallet

        wallet = get_or_create_sms_wallet(self.school)  # starts at 100, well above the default threshold

        response = self.client.get("/api/app/dashboard/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(a["type"].startswith("sms_wallet_") for a in response.data["alerts"]))

        wallet.balance = 30
        wallet.save(update_fields=["balance", "updated_at"])
        response = self.client.get("/api/app/dashboard/")
        low_alerts = [a for a in response.data["alerts"] if a["type"] == "sms_wallet_low"]
        self.assertEqual(len(low_alerts), 1)

        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])
        response = self.client.get("/api/app/dashboard/")
        dry_alerts = [a for a in response.data["alerts"] if a["type"] == "sms_wallet_dry"]
        self.assertEqual(len(dry_alerts), 1)

    def test_messages_snapshot_includes_recipient_directory(self):
        teacher_user = User.objects.create_user(
            email="teacher.msg@smoke.edu",
            password="TeacherPass123",
            first_name="Mia",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        InAppMessage.objects.create(
            tenant=self.school,
            sender=teacher_user,
            recipient=self.admin_user,
            subject="Attendance follow-up",
            body="Could we confirm the updated attendance list?",
        )

        response = self.client.get("/api/app/messages/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertIn("recipients", response.data)
        self.assertTrue(any(item["email"] == "teacher.msg@smoke.edu" for item in response.data["recipients"]))
        self.assertGreaterEqual(len(response.data["inbox"]), 1)
        first_message = response.data["inbox"][0]
        self.assertIn("from_email", first_message)
        self.assertIn("body", first_message)
        self.assertIn("attachments", first_message)

    def test_messages_snapshot_never_lists_parents_as_recipients(self):
        """In-app messaging is staff and students only - a newly created parent
        account must never show up as someone an admin (or anyone else) can
        message."""
        User.objects.create_user(
            email="parent.msg@smoke.edu",
            password="ParentPass123",
            first_name="Priya",
            last_name="Parent",
            role="parent",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        response = self.client.get("/api/app/messages/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(item["email"] == "parent.msg@smoke.edu" for item in response.data["recipients"]))

    def test_messages_snapshot_never_lists_a_scanner_kiosk_as_a_recipient(self):
        """Every registered scanner device gets its own real, active,
        role="staff" User (Device.scanner_user) so a scan can authenticate -
        it must never show up as a person an admin can message."""
        device = Device.objects.create(tenant=self.school, status="active", authorized=True)
        device.scanner_user = User.objects.create_user(
            email=f"device-{device.device_id.lower()}@scanner.schooldom.internal",
            password=None,
            first_name="SchoolDom Scanner",
            last_name=device.device_id,
            role="staff",
            tenant=self.school,
            is_active=True,
        )
        device.save(update_fields=["scanner_user"])

        response = self.client.get("/api/app/messages/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(item["email"] == device.scanner_user.email for item in response.data["recipients"]))

    def test_messages_snapshot_never_lists_an_orphaned_scanner_account(self):
        """A scanner's User account can outlive its Device row (SET_NULL on
        delete, or a registration retry that never committed the Device - see
        Device._next_device_id's note on SCN-025) - the scanner_device
        exclusion alone misses that case since there's no Device row left to
        match against, so the email-domain exclusion must catch it too."""
        User.objects.create_user(
            email="device-scn-999@scanner.schooldom.internal",
            password=None,
            first_name="SchoolDom Scanner",
            last_name="SCN-999",
            role="staff",
            tenant=self.school,
            is_active=True,
        )

        response = self.client.get("/api/app/messages/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(item["email"] == "device-scn-999@scanner.schooldom.internal" for item in response.data["recipients"]))

    def test_parent_gets_no_message_recipients_and_cannot_send(self):
        parent_user = User.objects.create_user(
            email="parent.sender@smoke.edu",
            password="ParentPass123",
            first_name="Priya",
            last_name="Parent",
            role="parent",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.client.force_authenticate(user=parent_user)

        response = self.client.get("/api/app/messages/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["recipients"], [])

        send_response = self.client.post(
            "/api/app/messages/send/",
            data={"recipient_email": self.admin_user.email, "body": "Hello"},
            format="json",
        )
        self.assertEqual(send_response.status_code, 403)

    def test_admin_cannot_message_a_parent_directly(self):
        """Even an admin's elevated messaging permission must not let them
        target a parent account - parents are outside the messaging system
        entirely, not just outside the default recipient list."""
        parent_user = User.objects.create_user(
            email="parent.target@smoke.edu",
            password="ParentPass123",
            first_name="Priya",
            last_name="Parent",
            role="parent",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        response = self.client.post(
            "/api/app/messages/send/",
            data={"recipient_email": parent_user.email, "body": "Hello parent"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(InAppMessage.objects.filter(recipient=parent_user).exists())

    def test_messages_snapshot_hides_cross_tenant_rows_even_for_same_user(self):
        other_school = SchoolTenant.objects.create(name="Other School", schema_name="other_school", is_active=True)
        other_sender = User.objects.create_user(
            email="other.sender@smoke.edu",
            password="TeacherPass123",
            first_name="Other",
            last_name="Sender",
            role="teacher",
            tenant=other_school,
            is_active=True,
            is_verified=True,
        )
        InAppMessage.objects.bulk_create(
            [
                InAppMessage(
                    tenant=other_school,
                    sender=other_sender,
                    recipient=self.admin_user,
                    subject="Wrong tenant message",
                    body="This should not appear.",
                )
            ]
        )
        Notification.objects.bulk_create(
            [
                Notification(
                    tenant=other_school,
                    user=self.admin_user,
                    title="Wrong tenant notification",
                    message="This should not appear.",
                    notification_type="info",
                    priority=2,
                    channel="in_app",
                    is_delivered=True,
                    delivered_at=timezone.now(),
                )
            ]
        )

        response = self.client.get("/api/app/messages/")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(item["subject"] == "Wrong tenant message" for item in response.data["inbox"]))
        self.assertFalse(any(item["title"] == "Wrong tenant notification" for item in response.data["notifications"]))
        self.assertEqual(response.data["summary"]["unread_inbox"], 0)
        self.assertEqual(response.data["summary"]["unread_notifications"], 0)

    def test_cross_tenant_notification_and_message_writes_are_rejected(self):
        other_school = SchoolTenant.objects.create(name="Other Guard School", schema_name="other_guard", is_active=True)
        other_user = User.objects.create_user(
            email="other.guard@smoke.edu",
            password="TeacherPass123",
            role="teacher",
            tenant=other_school,
            is_active=True,
            is_verified=True,
        )

        with self.assertRaises(ValidationError):
            Notification.objects.create(
                tenant=other_school,
                user=self.admin_user,
                title="Wrong tenant notification",
                message="Blocked",
                notification_type="info",
                priority=2,
                channel="in_app",
            )

        with self.assertRaises(ValidationError):
            InAppMessage.objects.create(
                tenant=self.school,
                sender=self.admin_user,
                recipient=other_user,
                subject="Wrong tenant message",
                body="Blocked",
            )

    def test_message_send_accepts_attachments(self):
        teacher_user = User.objects.create_user(
            email="teacher.attachment@smoke.edu",
            password="TeacherPass123",
            first_name="File",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        upload = SimpleUploadedFile("notice.txt", b"Bring your notebook.", content_type="text/plain")

        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "recipient_email": teacher_user.email,
                "subject": "Attached note",
                "body": "Please check the file.",
                "attachments": [upload],
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        message = InAppMessage.objects.get(recipient=teacher_user)
        self.assertEqual(len(message.attachments), 1)
        self.assertEqual(message.attachments[0]["name"], "notice.txt")

        self.client.force_authenticate(user=teacher_user)
        inbox_response = self.client.get("/api/app/messages/")
        self.assertEqual(inbox_response.status_code, 200)
        self.assertEqual(inbox_response.data["inbox"][0]["attachments"][0]["name"], "notice.txt")

    def test_messages_snapshot_includes_guardian_sms_contacts_for_admins(self):
        student_user = User.objects.create_user(
            email="guardian.snapshot@smoke.edu",
            password="StudentPass123",
            first_name="Guardian",
            last_name="Snapshot",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=student_user,
            student_id="STU-SMOKE-SMS",
            admission_number="ADM-SMOKE-SMS",
            admission_date=timezone.now().date(),
            guardian_name="First Guardian",
            guardian_phone="09036425748",
            guardian_relation="Parent",
            second_guardian_name="Second Guardian",
            second_guardian_phone="+2348153197053",
            second_guardian_relation="Mother",
        )

        response = self.client.get("/api/app/messages/")

        self.assertEqual(response.status_code, 200)
        phones = {item["phone"] for item in response.data["guardian_sms_recipients"]}
        self.assertIn("2349036425748", phones)
        self.assertIn("2348153197053", phones)

    @patch("finance.services._dispatch_wallet_sms")
    def test_admin_can_send_guardian_bulk_sms(self, mock_send):
        # Guardian SMS is billed to the school's SMS wallet and sent one number
        # at a time through eBulkSMS (it used to go out via a school's own
        # KudiSMS token in a single bulk request).
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "guardian_sms",
                "body": "School closes by 2 PM today.",
                "recipients": ["09036425748", "+2348153197053", "09036425748"],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        # The repeated number is only sent to once.
        self.assertEqual(response.data["sms_data"], {"sent": 2, "failed": 0})
        self.assertEqual(mock_send.call_count, 2)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance - 2)
        self.assertEqual(
            SmsMessageLog.objects.filter(category=SmsMessageLog.BULK, delivery_status=SmsMessageLog.SENT).count(),
            2,
        )

    @patch("finance.services._dispatch_wallet_sms")
    def test_report_card_sms_is_billed_to_school_wallet_and_creates_secure_link(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "report_card_sms",
                "body": "Report card",
                "phone": "08010000099",
                "report_data": {
                    "student": {"name": "Report Student", "class_name": "JSS1"},
                    "school": {"name": "Smoke School"},
                    "average_score": 72.5,
                    "class_position": 3,
                    "class_size": 30,
                    "scores": [{"subject": "Maths", "score": 80, "max_score": 100, "grade": "A"}],
                },
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance - 1)
        link = PaymentReceiptLink.objects.get(phone="08010000099", receipt_type="report_card")
        self.assertEqual(link.data["student_name"], "Report Student")
        log = SmsMessageLog.objects.get(recipient_phone="08010000099")
        self.assertEqual(log.category, SmsMessageLog.RESULTS)
        self.assertEqual(log.delivery_status, SmsMessageLog.SENT)

    @patch("finance.services._dispatch_wallet_sms")
    def test_report_card_sms_provider_failure_is_not_billed_and_shows_clear_reason(self, mock_send):
        mock_send.return_value = {"response": {"status": "FAILED", "totalsent": 0}}
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "report_card_sms",
                "body": "Report card",
                "phone": "08010000098",
                "report_data": {"student": {"name": "Failed Student"}, "school": {"name": "Smoke School"}},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 502)
        self.assertIn("FAILED", response.data["message"])
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance)

    def test_report_card_sms_with_empty_wallet_charges_nothing(self):
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 0
        wallet.save(update_fields=["balance", "updated_at"])

        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "report_card_sms",
                "body": "Report card",
                "phone": "08010000097",
                "report_data": {"student": {"name": "Broke School Student"}, "school": {"name": "Smoke School"}},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 402)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 0)
        self.assertFalse(SmsMessageLog.objects.filter(recipient_phone="08010000097").exists())

    def test_admin_can_publish_announcement_for_students_and_teachers(self):
        student_user = User.objects.create_user(
            email="student.msg@smoke.edu",
            password="StudentPass123",
            first_name="Stu",
            last_name="Dent",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        teacher_user = User.objects.create_user(
            email="teacher.broadcast@smoke.edu",
            password="TeacherPass123",
            first_name="Teach",
            last_name="Er",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "students_teachers_announcement",
                "subject": "Schedule update",
                "body": "Classes start at 9 AM tomorrow.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertIn("Announcement published", response.data["message"])
        self.assertEqual(InAppMessage.objects.count(), 0)

        announcement = Announcement.objects.filter(tenant=self.school, title="Schedule update").first()
        self.assertIsNotNone(announcement)
        self.assertEqual(announcement.audience_type, "role")
        self.assertCountEqual(announcement.target_roles, ["student", "teacher", "staff"])
        self.assertEqual(announcement.author, self.admin_user)

        self.client.force_authenticate(user=student_user)
        student_feed = self.client.get("/api/app/messages/")
        self.assertEqual(student_feed.status_code, 200)
        self.assertTrue(any(item["title"] == "Schedule update" for item in student_feed.data["announcements"]))

        self.client.force_authenticate(user=teacher_user)
        teacher_feed = self.client.get("/api/app/messages/")
        self.assertEqual(teacher_feed.status_code, 200)
        self.assertTrue(any(item["title"] == "Schedule update" for item in teacher_feed.data["announcements"]))

    def test_non_admin_cannot_publish_students_teachers_announcement(self):
        teacher_user = User.objects.create_user(
            email="teacher.only@smoke.edu",
            password="TeacherPass123",
            first_name="Nina",
            last_name="Teach",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.client.force_authenticate(user=teacher_user)

        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "students_teachers_announcement",
                "subject": "Unauthorized",
                "body": "This should be blocked.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.data["success"])
        self.assertEqual(Announcement.objects.filter(tenant=self.school, title="Unauthorized").count(), 0)


class StudentDashboardAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Student Dashboard School",
            schema_name="student_dashboard_20260306",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Student Dashboard Legacy",
            slug="student_dashboard_20260306",
        )
        self.classroom = Class.objects.create(
            name="Grade 10",
            section="C",
            tenant=self.legacy_tenant,
        )
        self.subject = Subject.objects.create(
            name="Mathematics",
            code="MATH",
            tenant=self.legacy_tenant,
        )
        self.classroom.subjects.add(self.subject)
        self.admin_user = User.objects.create_user(
            email="admin@student-dashboard.edu",
            password="AdminPass123",
            first_name="Dashboard",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@student-dashboard.edu",
            password="StudentPass123",
            first_name="Dash",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student_profile = StudentProfile.objects.create(
            user=self.student_user,
            student_id="STU-DASH-1",
            admission_number="ADM-DASH-1",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Dash",
            guardian_phone="+15550001234",
            guardian_relation="Parent",
            current_class=self.classroom,
        )
        student_profile.subjects.add(self.subject)
        start = timezone.now() + timedelta(days=1)
        self.exam = Exam.objects.create(
            title="Student Dashboard Exam",
            subject=self.subject,
            class_group=self.classroom,
            teacher=self.admin_user,
            start_date=start,
            end_date=start + timedelta(hours=1),
            duration_minutes=60,
            tenant=self.legacy_tenant,
            is_published=True,
        )
        ExamAttempt.objects.create(
            exam=self.exam,
            student=self.student_user,
            tenant=self.legacy_tenant,
            is_submitted=False,
            is_completed=False,
        )
        past_start = timezone.now() - timedelta(days=5)
        self.completed_exam = Exam.objects.create(
            title="Completed Dashboard Exam",
            subject=self.subject,
            class_group=self.classroom,
            teacher=self.admin_user,
            start_date=past_start,
            end_date=past_start + timedelta(hours=1),
            duration_minutes=60,
            tenant=self.legacy_tenant,
            is_published=True,
        )
        ExamAttempt.objects.create(
            exam=self.completed_exam,
            student=self.student_user,
            tenant=self.legacy_tenant,
            is_submitted=True,
            is_completed=True,
            end_time=timezone.now() - timedelta(days=4),
        )
        InAppMessage.objects.create(
            tenant=self.school,
            sender=self.admin_user,
            recipient=self.student_user,
            subject="Welcome",
            body="Dashboard message",
        )

    def test_student_dashboard_returns_student_payload(self):
        self.client.force_authenticate(user=self.student_user)
        response = self.client.get("/api/app/student/dashboard/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["student"]["email"], "student@student-dashboard.edu")
        self.assertGreaterEqual(response.data["metrics"]["upcoming_exams"], 1)
        self.assertGreaterEqual(len(response.data["upcoming_exams"]), 1)
        self.assertGreaterEqual(len(response.data["inbox"]), 1)
        self.assertGreaterEqual(len(response.data["recent_results"]), 1)
        self.assertGreaterEqual(response.data["metrics"]["available_results"], 1)
        self.assertEqual(response.data["metrics"]["subjects_offered"], 1)
        self.assertEqual(response.data["subjects"][0]["name"], "Mathematics")
        self.assertTrue(any(item["email"] == "admin@student-dashboard.edu" for item in response.data["admin_contacts"]))
        self.assertIn("from_email", response.data["inbox"][0])
        self.assertIn("body", response.data["inbox"][0])

    def test_student_dashboard_recent_results_never_include_score(self):
        # Students must never see their own CBT score/grade - the dashboard
        # can say a result exists (status/title/date) but not the score.
        self.client.force_authenticate(user=self.student_user)
        response = self.client.get("/api/app/student/dashboard/")

        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(len(response.data["recent_results"]), 1)
        for item in response.data["recent_results"]:
            self.assertNotIn("score", item)
            self.assertNotIn("percentage", item)
            self.assertNotIn("grade", item)

    def test_non_student_cannot_access_student_dashboard(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/student/dashboard/")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.data["success"])

    def test_student_dashboard_lists_an_ongoing_meeting_invite(self):
        Notification.objects.create(
            tenant=self.school,
            user=self.student_user,
            title="Meeting invite: Grade 10 C",
            message="Join us now.",
            notification_type="alert",
            priority=3,
            channel="in_app",
            event_type="meeting_invite",
            action_url="https://meet.google.com/abc-defg-hij",
            action_text="Join Meeting",
            expires_at=timezone.now() + timedelta(minutes=30),
        )

        self.client.force_authenticate(user=self.student_user)
        response = self.client.get("/api/app/student/dashboard/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["ongoing_meetings"]), 1)
        self.assertEqual(response.data["ongoing_meetings"][0]["meet_link"], "https://meet.google.com/abc-defg-hij")

    def test_student_dashboard_hides_an_expired_meeting_invite(self):
        Notification.objects.create(
            tenant=self.school,
            user=self.student_user,
            title="Meeting invite: Grade 10 C",
            message="This already ended.",
            notification_type="alert",
            priority=3,
            channel="in_app",
            event_type="meeting_invite",
            action_url="https://meet.google.com/abc-defg-hij",
            action_text="Join Meeting",
            expires_at=timezone.now() - timedelta(minutes=5),
        )

        self.client.force_authenticate(user=self.student_user)
        response = self.client.get("/api/app/student/dashboard/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["ongoing_meetings"], [])

    def test_student_can_reply_to_school_admin(self):
        self.client.force_authenticate(user=self.student_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "recipient_email": "admin@student-dashboard.edu",
                "subject": "Re: Welcome",
                "body": "Thanks admin, I have a follow up question.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertTrue(
            InAppMessage.objects.filter(
                sender=self.student_user,
                recipient=self.admin_user,
                subject__iexact="Re: Welcome",
            ).exists()
        )

    def test_student_can_message_teacher(self):
        teacher_user = User.objects.create_user(
            email="teacher.student-message@student-dashboard.edu",
            password="TeacherPass123",
            first_name="Message",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        self.client.force_authenticate(user=self.student_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "recipient_email": teacher_user.email,
                "subject": "Question",
                "body": "Please I need help with the assignment.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertTrue(
            InAppMessage.objects.filter(
                sender=self.student_user,
                recipient=teacher_user,
                subject="Question",
            ).exists()
        )


class TeacherDashboardAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Teacher Dashboard School",
            schema_name="teacher_dashboard_20260307",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Teacher Dashboard Legacy",
            slug="teacher_dashboard_20260307",
        )
        self.classroom = Class.objects.create(
            name="Grade 8",
            section="B",
            tenant=self.legacy_tenant,
        )
        self.subject = Subject.objects.create(
            tenant=self.legacy_tenant,
            name="Mathematics",
            code="MATH-8",
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@teacher-dashboard.edu",
            password="TeacherPass123",
            first_name="Taylor",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.admin_user = User.objects.create_user(
            email="admin@teacher-dashboard.edu",
            password="AdminPass123",
            first_name="Alex",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        teacher_profile = TeacherProfile.objects.create(
            user=self.teacher_user,
            employee_id="TCH-DASH-1",
            qualification="B.Ed",
            specialization="Mathematics",
            years_of_experience=6,
            hire_date=timezone.now().date(),
            employment_type="full_time",
            emergency_contact_name="Guardian Contact",
            emergency_contact_phone="+15554443333",
            emergency_contact_relation="Sibling",
        )
        teacher_profile.assigned_classes.add(self.classroom)
        teacher_profile.subjects.add(self.subject)
        start = timezone.now() + timedelta(days=2)
        Exam.objects.create(
            title="Teacher Dashboard Midterm",
            subject=self.subject,
            class_group=self.classroom,
            teacher=self.teacher_user,
            start_date=start,
            end_date=start + timedelta(hours=2),
            duration_minutes=120,
            tenant=self.legacy_tenant,
            is_published=True,
        )

    def test_teacher_dashboard_returns_profile_subjects_and_options(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/teacher/dashboard/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["profile"]["email"], "teacher@teacher-dashboard.edu")
        self.assertIn("Mathematics", response.data["profile"]["subjects_taught"])
        self.assertGreaterEqual(response.data["metrics"]["total_assessments"], 1)
        self.assertGreaterEqual(len(response.data["upcoming_assessments"]), 1)
        self.assertTrue(any(item["id"] == self.classroom.id for item in response.data["options"]["classes"]))
        self.assertTrue(any(item["id"] == self.subject.id for item in response.data["options"]["subjects"]))

    def test_teacher_dashboard_announcements_carry_a_bounded_preview(self):
        Announcement.objects.create(
            tenant=self.school,
            title="Staff meeting moved",
            slug="staff-meeting-moved-20260920",
            summary="Now on Friday",
            content="x" * 1000,
            author=self.admin_user,
            audience_type="all",
            is_published=True,
        )
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/teacher/dashboard/")

        self.assertEqual(response.status_code, 200)
        item = next(a for a in response.data["announcements"] if a["title"] == "Staff meeting moved")
        self.assertEqual(item["summary"], "Now on Friday")
        # The body is trimmed so a long announcement can't bloat the dashboard payload.
        self.assertEqual(len(item["content"]), 400)

    def test_non_teacher_cannot_access_teacher_dashboard(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/teacher/dashboard/")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.data["success"])

    def test_teacher_can_message_students_in_assigned_class(self):
        student_user = User.objects.create_user(
            email="student.class-message@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="Class",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=student_user,
            student_id="STD-MSG-1",
            admission_number="ADM-MSG-1",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Parent",
            guardian_phone="+15550001111",
            guardian_relation="Parent",
        )

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "class",
                "class_id": self.classroom.id,
                "subject": "Class update",
                "body": "Bring your workbook tomorrow.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["message_data"]["recipient_count"], 1)
        self.assertTrue(
            InAppMessage.objects.filter(
                sender=self.teacher_user,
                recipient=student_user,
                subject="Class update",
                body="Bring your workbook tomorrow.",
            ).exists()
        )

    def _add_student_to_classroom(self, email="meet.student@teacher-dashboard.edu"):
        student_user = User.objects.create_user(
            email=email,
            password="StudentPass123",
            first_name="Meet",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=student_user,
            student_id=f"STD-{email}",
            admission_number=f"ADM-{email}",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Parent",
            guardian_phone="+15550009999",
            guardian_relation="Parent",
        )
        return student_user

    def test_teacher_can_send_meeting_invite_to_assigned_class(self):
        student_user = self._add_student_to_classroom()

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "class",
                "class_id": self.classroom.id,
                "body": "Join us for today's lesson.",
                "meet_link": "https://meet.google.com/abc-defg-hij",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["message_data"]["recipient_count"], 1)
        message = InAppMessage.objects.get(sender=self.teacher_user, recipient=student_user)
        self.assertEqual(message.attachments[-1]["url"], "https://meet.google.com/abc-defg-hij")
        self.assertEqual(message.attachments[-1]["content_type"], "meeting/google-meet")
        notification = Notification.objects.get(user=student_user, reference_id=message.id)
        self.assertEqual(notification.action_url, "https://meet.google.com/abc-defg-hij")
        self.assertEqual(notification.action_text, "Join Meeting")
        self.assertEqual(notification.notification_type, "alert")
        self.assertEqual(notification.priority, 3)
        self.assertIsNotNone(notification.expires_at)
        self.assertGreater(notification.expires_at, timezone.now())

    def test_admin_is_notified_when_teacher_starts_a_class_meeting(self):
        self._add_student_to_classroom()

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "class",
                "class_id": self.classroom.id,
                "body": "Join us for today's lesson.",
                "meet_link": "https://meet.google.com/abc-defg-hij",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        admin_notification = Notification.objects.get(
            user=self.admin_user, event_type="meeting_invite", action_url="https://meet.google.com/abc-defg-hij",
        )
        self.assertEqual(admin_notification.action_text, "Join Meeting")
        self.assertIsNotNone(admin_notification.expires_at)

        self.client.force_authenticate(user=self.admin_user)
        dashboard = self.client.get("/api/app/dashboard/")
        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(len(dashboard.data["ongoing_meetings"]), 1)
        self.assertEqual(dashboard.data["ongoing_meetings"][0]["meet_link"], "https://meet.google.com/abc-defg-hij")

    def test_class_meeting_invite_rejects_a_non_meet_link(self):
        self._add_student_to_classroom()

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "class",
                "class_id": self.classroom.id,
                "body": "Join us for today's lesson.",
                "meet_link": "https://evil.example.com/not-meet",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(InAppMessage.objects.exists())

    def test_teacher_can_send_a_meeting_invite_in_a_direct_message(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "recipient_email": self.admin_user.email,
                "body": "Can we hop on a quick call?",
                "meet_link": "https://meet.google.com/abc-defg-hij",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        message = InAppMessage.objects.get(sender=self.teacher_user, recipient=self.admin_user)
        self.assertEqual(message.attachments[-1]["url"], "https://meet.google.com/abc-defg-hij")
        self.assertEqual(message.subject, f"Meeting invite from {self.teacher_user.get_full_name()}")
        notification = Notification.objects.get(user=self.admin_user, reference_id=message.id)
        self.assertEqual(notification.action_url, "https://meet.google.com/abc-defg-hij")
        self.assertEqual(notification.action_text, "Join Meeting")
        self.assertEqual(notification.event_type, "meeting_invite")
        self.assertIsNotNone(notification.expires_at)

    def test_direct_message_without_a_meet_link_is_unaffected(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={"recipient_email": self.admin_user.email, "body": "Just a note, no meeting."},
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        message = InAppMessage.objects.get(sender=self.teacher_user, recipient=self.admin_user)
        self.assertEqual(message.attachments, [])
        notification = Notification.objects.get(user=self.admin_user, reference_id=message.id)
        self.assertEqual(notification.event_type, "message_received")
        self.assertIsNone(notification.action_url)
        self.assertIsNone(notification.expires_at)

    def test_only_admin_can_send_department_meeting_invite(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={"target": "department", "department": "Mathematics", "body": "Staff meeting"},
            format="json",
        )

        self.assertEqual(response.status_code, 403)

    def test_admin_sends_meeting_invite_to_department(self):
        colleague = User.objects.create_user(
            email="colleague@teacher-dashboard.edu",
            password="TeacherPass123",
            first_name="Colleague",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StaffProfile.objects.create(
            tenant=self.school,
            user=colleague,
            staff_code="MATH-DEPT-1",
            first_name="Colleague",
            last_name="Teacher",
            staff_type=StaffProfile.TEACHING,
            role="Teacher",
            department="Mathematics",
        )

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={
                "target": "department",
                "department": "mathematics",
                "body": "Staff meeting now.",
                "meet_link": "https://meet.google.com/abc-defg-hij",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["message_data"]["recipient_count"], 1)
        message = InAppMessage.objects.get(sender=self.admin_user, recipient=colleague)
        self.assertEqual(message.attachments[-1]["url"], "https://meet.google.com/abc-defg-hij")
        notification = Notification.objects.get(user=colleague, reference_id=message.id)
        self.assertEqual(notification.action_url, "https://meet.google.com/abc-defg-hij")
        self.assertIn("mathematics", notification.title)

    def test_department_meeting_invite_with_no_matching_staff_returns_400(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post(
            "/api/app/messages/send/",
            data={"target": "department", "department": "Nonexistent", "body": "Hello"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)

    def test_message_departments_lists_distinct_departments_for_admin(self):
        StaffProfile.objects.create(
            tenant=self.school, staff_code="SCI-1", first_name="Sam", last_name="Science",
            staff_type=StaffProfile.TEACHING, role="Teacher", department="Sciences",
        )
        StaffProfile.objects.create(
            tenant=self.school, staff_code="SCI-2", first_name="Sue", last_name="Science",
            staff_type=StaffProfile.TEACHING, role="Teacher", department="Sciences",
        )
        StaffProfile.objects.create(
            tenant=self.school, staff_code="EXITED-1", first_name="Ex", last_name="Staff",
            staff_type=StaffProfile.TEACHING, role="Teacher", department="Arts",
            employment_status=StaffProfile.EXITED,
        )

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/messages/departments/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["departments"], ["Sciences"])

    def test_message_departments_forbidden_for_non_admin(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/messages/departments/")

        self.assertEqual(response.status_code, 403)

    def test_teacher_can_message_admin_and_assigned_student_directly(self):
        student_user = User.objects.create_user(
            email="direct.student@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="Direct",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=student_user,
            student_id="STD-DIRECT-1",
            admission_number="ADM-DIRECT-1",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Parent",
            guardian_phone="+15550002222",
            guardian_relation="Parent",
        )

        self.client.force_authenticate(user=self.teacher_user)
        admin_response = self.client.post(
            "/api/app/messages/send/",
            data={
                "recipient_email": self.admin_user.email,
                "subject": "Admin note",
                "body": "Please review this request.",
            },
            format="json",
        )
        student_response = self.client.post(
            "/api/app/messages/send/",
            data={
                "recipient_email": student_user.email,
                "subject": "Student note",
                "body": "Please submit your classwork.",
            },
            format="json",
        )

        self.assertEqual(admin_response.status_code, 201)
        self.assertEqual(student_response.status_code, 201)
        self.assertTrue(InAppMessage.objects.filter(sender=self.teacher_user, recipient=self.admin_user).exists())
        self.assertTrue(InAppMessage.objects.filter(sender=self.teacher_user, recipient=student_user).exists())

    def test_teacher_can_create_test_for_all_classes(self):
        self.client.force_authenticate(user=self.teacher_user)
        start = timezone.now() + timedelta(days=4)
        end = start + timedelta(hours=2)

        response = self.client.post(
            "/api/app/exams/create/",
            data={
                "title": "Weekly Quiz",
                "assessment_type": "test",
                "subject_id": self.subject.id,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "duration_minutes": 45,
                "is_published": True,
                "questions": [
                    {
                        "text": "What is 2 + 2?",
                        "options": ["3", "4", "5", "6"],
                        "correct_answer": "4",
                        "points": 1,
                    }
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["exam"]["assessment_type"], "test")
        self.assertEqual(response.data["exam"]["class_name"], "All classes")

        created = Exam.objects.get(id=response.data["exam"]["id"])
        self.assertIsNone(created.class_group)
        self.assertIsNotNone(created.exam_type)
        self.assertEqual(created.exam_type.name.lower(), "test")
        self.assertEqual(created.duration_minutes, 45)

        exams_response = self.client.get("/api/app/exams/")
        self.assertEqual(exams_response.status_code, 200)
        self.assertTrue(exams_response.data["success"])
        self.assertGreaterEqual(exams_response.data["summary"]["tests_count"], 1)
        self.assertIn("assessment_type", exams_response.data["exams"][0])

    def _exam_create_payload(self, **overrides):
        start = timezone.now() + timedelta(days=4)
        end = start + timedelta(hours=2)
        payload = {
            "title": "Save vs Publish Exam",
            "class_id": self.classroom.id,
            "subject_id": self.subject.id,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "duration_minutes": 45,
            "questions": [
                {"text": "2 + 2?", "options": ["3", "4", "5", "6"], "correct_answer": "4", "points": 1},
            ],
        }
        payload.update(overrides)
        return payload

    def test_teacher_save_draft_does_not_notify_admin_or_publish(self):
        # Plain "Save Draft" (no notify_admin, no is_published) must never
        # spam admins - that's the exact bug notify-on-every-save used to be.
        self.client.force_authenticate(user=self.teacher_user)
        before = Notification.objects.filter(event_type="exam_ready_for_publishing").count()
        response = self.client.post("/api/app/exams/create/", data=self._exam_create_payload(), format="json")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["message"], "Draft saved successfully.")
        exam = Exam.objects.get(id=response.data["exam"]["id"])
        self.assertFalse(exam.is_published)
        self.assertEqual(Notification.objects.filter(event_type="exam_ready_for_publishing").count(), before)

    def test_teacher_send_to_admin_notifies_but_stays_draft(self):
        self.client.force_authenticate(user=self.teacher_user)
        before = Notification.objects.filter(event_type="exam_ready_for_publishing").count()
        response = self.client.post(
            "/api/app/exams/create/", data=self._exam_create_payload(notify_admin=True), format="json"
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["message"], "Exam sent to admin for publishing.")
        exam = Exam.objects.get(id=response.data["exam"]["id"])
        # A teacher can never publish directly, notify_admin or not.
        self.assertFalse(exam.is_published)
        self.assertEqual(Notification.objects.filter(event_type="exam_ready_for_publishing").count(), before + 1)

    def test_class_ids_creates_one_independent_exam_per_class(self):
        self.client.force_authenticate(user=self.teacher_user)
        second_class = Class.objects.create(name="Grade 8", section="C", tenant=self.legacy_tenant)

        response = self.client.post(
            "/api/app/exams/create/",
            data=self._exam_create_payload(class_ids=[self.classroom.id, second_class.id]),
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data["exams"]), 2)
        # `exam` (singular) still points at the first one, for every caller
        # that only ever expects one exam back.
        self.assertEqual(response.data["exam"]["id"], response.data["exams"][0]["id"])

        created = Exam.objects.filter(title=self._exam_create_payload()["title"]).order_by("class_group__section")
        self.assertEqual(created.count(), 2)
        self.assertEqual(list(created.values_list("class_group_id", flat=True)), [self.classroom.id, second_class.id])
        # Independent rows: deleting one must never touch the other.
        first_exam, second_exam = created
        self.assertNotEqual(first_exam.id, second_exam.id)
        self.assertEqual(set(first_exam.questions.all()), set(second_exam.questions.all()))

        first_exam.delete()
        self.assertTrue(Exam.objects.filter(id=second_exam.id).exists())

    def test_class_id_alone_still_creates_exactly_one_exam(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post("/api/app/exams/create/", data=self._exam_create_payload(), format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data["exams"]), 1)
        self.assertEqual(response.data["exams"][0]["id"], response.data["exam"]["id"])

    def test_admin_patch_save_draft_never_touches_publish_state(self):
        self.client.force_authenticate(user=self.admin_user)
        create_response = self.client.post(
            "/api/app/exams/create/", data=self._exam_create_payload(is_published=True), format="json"
        )
        self.assertEqual(create_response.status_code, 201)
        exam_id = create_response.data["exam"]["id"]
        self.assertTrue(Exam.objects.get(id=exam_id).is_published)

        # A plain content save (no is_published key at all) must leave an
        # already-published exam published - "Save Draft" never un-publishes.
        patch_response = self.client.patch(
            f"/api/app/exams/{exam_id}/", data={"title": "Renamed via Save Draft"}, format="json"
        )
        self.assertEqual(patch_response.status_code, 200)
        self.assertEqual(patch_response.data["message"], "Draft saved successfully.")
        exam = Exam.objects.get(id=exam_id)
        self.assertTrue(exam.is_published)
        self.assertEqual(exam.title, "Renamed via Save Draft")

    def test_admin_patch_publish_exam_sets_published_and_message(self):
        self.client.force_authenticate(user=self.admin_user)
        create_response = self.client.post("/api/app/exams/create/", data=self._exam_create_payload(), format="json")
        exam_id = create_response.data["exam"]["id"]
        self.assertFalse(Exam.objects.get(id=exam_id).is_published)

        publish_response = self.client.patch(
            f"/api/app/exams/{exam_id}/", data={"is_published": True}, format="json"
        )
        self.assertEqual(publish_response.status_code, 200)
        self.assertEqual(publish_response.data["message"], "Exam published successfully.")
        self.assertTrue(Exam.objects.get(id=exam_id).is_published)

    def test_teacher_patch_save_draft_does_not_notify_admin(self):
        self.client.force_authenticate(user=self.teacher_user)
        create_response = self.client.post("/api/app/exams/create/", data=self._exam_create_payload(), format="json")
        exam_id = create_response.data["exam"]["id"]

        before = Notification.objects.filter(event_type="exam_ready_for_publishing").count()
        response = self.client.patch(f"/api/app/exams/{exam_id}/", data={"title": "Quietly renamed"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["message"], "Draft saved successfully.")
        self.assertEqual(Notification.objects.filter(event_type="exam_ready_for_publishing").count(), before)

    def test_teacher_patch_with_notify_admin_notifies_and_stays_draft(self):
        self.client.force_authenticate(user=self.teacher_user)
        create_response = self.client.post("/api/app/exams/create/", data=self._exam_create_payload(), format="json")
        exam_id = create_response.data["exam"]["id"]

        before = Notification.objects.filter(event_type="exam_ready_for_publishing").count()
        response = self.client.patch(
            f"/api/app/exams/{exam_id}/", data={"notify_admin": True}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["message"], "Exam sent to admin for publishing.")
        self.assertFalse(Exam.objects.get(id=exam_id).is_published)
        self.assertEqual(Notification.objects.filter(event_type="exam_ready_for_publishing").count(), before + 1)

    def test_teacher_still_cannot_publish_directly_via_patch(self):
        # Unchanged, pre-existing safeguard - only notify_admin changed, not this.
        self.client.force_authenticate(user=self.teacher_user)
        create_response = self.client.post("/api/app/exams/create/", data=self._exam_create_payload(), format="json")
        exam_id = create_response.data["exam"]["id"]

        response = self.client.patch(f"/api/app/exams/{exam_id}/", data={"is_published": True}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Exam.objects.get(id=exam_id).is_published)

    def test_only_admin_can_generate_cbt_pin_and_pin_is_numeric(self):
        exam = Exam.objects.filter(teacher=self.teacher_user).first()

        self.client.force_authenticate(user=self.teacher_user)
        teacher_response = self.client.post(
            "/api/app/exams/pins/",
            data={"exam_id": exam.id, "length": 12},
            format="json",
        )
        self.assertEqual(teacher_response.status_code, 403)

        self.client.force_authenticate(user=self.admin_user)
        admin_response = self.client.post(
            "/api/app/exams/pins/",
            data={"exam_id": exam.id, "length": 12},
            format="json",
        )

        self.assertEqual(admin_response.status_code, 201)
        self.assertTrue(admin_response.data["success"])
        plain_pin = admin_response.data["plain_pin"]
        self.assertRegex(plain_pin, r"^\d{6}$")

    def test_teacher_exam_list_does_not_expose_pin_status(self):
        exam = Exam.objects.filter(teacher=self.teacher_user).first()
        plain_pin = ExamPin.generate_plain_pin()
        pin = ExamPin(
            tenant=exam.tenant,
            exam=exam,
            usage_policy=ExamPin.USE_REUSABLE,
            created_by=self.admin_user,
        )
        pin.set_pin(plain_pin)
        pin.save()

        self.client.force_authenticate(user=self.teacher_user)
        teacher_response = self.client.get("/api/app/exams/")
        self.assertEqual(teacher_response.status_code, 200)
        teacher_exam = next(item for item in teacher_response.data["exams"] if item["id"] == exam.id)
        self.assertFalse(teacher_exam["pin_required"])
        self.assertEqual(teacher_exam["active_pin_count"], 0)

        self.client.force_authenticate(user=self.admin_user)
        admin_response = self.client.get("/api/app/exams/")
        self.assertEqual(admin_response.status_code, 200)
        admin_exam = next(item for item in admin_response.data["exams"] if item["id"] == exam.id)
        self.assertTrue(admin_exam["pin_required"])
        self.assertEqual(admin_exam["active_pin_count"], 1)

    def test_teacher_cbt_bank_only_includes_assigned_subjects(self):
        chemistry = Subject.objects.create(
            tenant=self.legacy_tenant,
            name="Chemistry",
            code="CHEM",
        )
        math_question = Question.objects.create(
            tenant=self.legacy_tenant,
            question_type="mcq",
            text="Mathematics bank question?",
            options=["A", "B"],
            correct_answer="A",
            points=1,
        )
        chemistry_question = Question.objects.create(
            tenant=self.legacy_tenant,
            question_type="mcq",
            text="Chemistry quiz bank question?",
            options=["Atom", "Cell"],
            correct_answer="Atom",
            points=1,
        )
        math_bank = QuestionBank.objects.create(
            tenant=self.legacy_tenant,
            name="Shared Mathematics Bank",
            subject=self.subject,
            teacher=self.admin_user,
            is_shared=True,
        )
        chemistry_bank = QuestionBank.objects.create(
            tenant=self.legacy_tenant,
            name="Shared Chemistry Quiz Bank",
            subject=chemistry,
            teacher=self.admin_user,
            is_shared=True,
        )
        math_bank.questions.add(math_question)
        chemistry_bank.questions.add(chemistry_question)

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/exams/question-bank/")

        self.assertEqual(response.status_code, 200)
        question_texts = [item["text"] for item in response.data["questions"]]
        self.assertIn("Mathematics bank question?", question_texts)
        self.assertNotIn("Chemistry quiz bank question?", question_texts)

    def test_admin_cbt_bank_hides_chemistry_subject_pool(self):
        chemistry = Subject.objects.create(
            tenant=self.legacy_tenant,
            name="Chemistry",
            code="CHEM",
        )
        chemistry_question = Question.objects.create(
            tenant=self.legacy_tenant,
            question_type="mcq",
            text="Chemistry personal quiz pool question?",
            options=["Atom", "Cell"],
            correct_answer="Atom",
            points=1,
        )
        chemistry_bank = QuestionBank.objects.create(
            tenant=self.legacy_tenant,
            name="Chemistry Quiz Question Bank",
            subject=chemistry,
            teacher=self.teacher_user,
            is_shared=True,
        )
        chemistry_bank.questions.add(chemistry_question)

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/exams/question-bank/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["questions"], [])
        self.assertEqual(response.data["banks"], [])

    def test_teacher_can_view_and_edit_own_exam_questions(self):
        self.client.force_authenticate(user=self.teacher_user)
        start = timezone.now() - timedelta(days=3)
        exam = Exam.objects.create(
            title="Past Algebra Exam",
            subject=self.subject,
            class_group=self.classroom,
            teacher=self.teacher_user,
            start_date=start,
            end_date=start + timedelta(hours=1),
            duration_minutes=60,
            tenant=self.legacy_tenant,
            is_published=False,
        )
        question = Question.objects.create(
            tenant=self.legacy_tenant,
            question_type="mcq",
            text="Original question?",
            options=["A", "B"],
            correct_answer="A",
            points=1,
        )
        exam.questions.add(question)

        detail_response = self.client.get(f"/api/app/exams/{exam.id}/")
        self.assertEqual(detail_response.status_code, 200)
        self.assertTrue(detail_response.data["success"])
        self.assertEqual(detail_response.data["exam"]["id"], exam.id)
        self.assertEqual(len(detail_response.data["exam"]["questions"]), 1)

        publish_response = self.client.patch(
            f"/api/app/exams/{exam.id}/",
            data={
                "title": "Edited Algebra Exam",
                "is_published": True,
                "questions": [
                    {
                        "text": "Edited question?",
                        "options": ["True", "False"],
                        "correct_answer": "True",
                        "points": 2,
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(publish_response.status_code, 403)

        patch_response = self.client.patch(
            f"/api/app/exams/{exam.id}/",
            data={
                "title": "Edited Algebra Exam",
                "start_date": start.isoformat(),
                "end_date": (start + timedelta(hours=3)).isoformat(),
                "duration_minutes": 45,
                "questions": [
                    {
                        "text": "Edited question?",
                        "options": ["True", "False"],
                        "correct_answer": "True",
                        "points": 2,
                    }
                ],
            },
            format="json",
        )

        self.assertEqual(patch_response.status_code, 200)
        self.assertTrue(patch_response.data["success"])
        exam.refresh_from_db()
        self.assertEqual(exam.title, "Edited Algebra Exam")
        self.assertFalse(exam.is_published)
        self.assertEqual(exam.questions.count(), 1)
        self.assertEqual(exam.questions.first().text, "Edited question?")
        self.assertEqual(exam.duration_minutes, 45)

    def test_admin_configured_grade_scale_is_used_when_teacher_submits_and_pushes_results(self):
        # Grading configuration moved to admin-only - the teacher only enters
        # scores; grading itself resolves through whatever scale the admin
        # has configured, and re-resolves when the teacher later pushes.
        student_user = User.objects.create_user(
            email="grade.student@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="Grade",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-GRADE-1",
            admission_number="ADM-GRADE-1",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Guardian",
            guardian_phone="+15550001111",
            guardian_relation="Parent",
        )
        TeacherProfile.objects.filter(user=self.teacher_user).first().subjects.add(self.subject)

        self.client.force_authenticate(user=self.admin_user)
        grade_response = self.client.post(
            "/api/app/results/grades/",
            data={"letter": "A", "min_percentage": "80", "max_percentage": "100", "remark": "Distinction"},
            format="json",
        )
        self.assertEqual(grade_response.status_code, 200)
        self.client.post(
            "/api/app/results/grades/",
            data={"letter": "B", "min_percentage": "70", "max_percentage": "79.99", "remark": "Very good"},
            format="json",
        )
        self.assertTrue(GradeScale.objects.filter(tenant=self.legacy_tenant, letter="A", min_percentage=80).exists())

        self.client.force_authenticate(user=self.teacher_user)
        score_response = self.client.post(
            "/api/app/results/submit/",
            data={
                "student_id": student.student_id,
                "subject_id": self.subject.id,
                "class_id": self.classroom.id,
                "score": 75,
                "max_score": 100,
            },
            format="json",
        )
        self.assertEqual(score_response.status_code, 201)
        score = StudentSubjectScore.objects.get(student=student, subject=self.subject)
        self.assertEqual(score.grade, "B")

        self.client.force_authenticate(user=self.admin_user)
        self.client.post(
            "/api/app/results/grades/",
            data={"letter": "A", "min_percentage": "70", "max_percentage": "100", "remark": "Excellent"},
            format="json",
        )

        self.client.force_authenticate(user=self.teacher_user)
        push_response = self.client.post(
            "/api/app/results/push/",
            data={"class_id": self.classroom.id, "title": "Teacher compiled results"},
            format="json",
        )
        self.assertEqual(push_response.status_code, 200)
        score.refresh_from_db()
        self.assertEqual(score.grade, "A")
        self.assertEqual(score.approval_status, ResultBatch.PENDING)

    def test_teacher_cannot_manage_grading_scales(self):
        # IdempotencyMiddleware caches successful POST responses per (user,
        # method, path, body) fingerprint for 10s. This test's POST body is
        # identical to test_admin_configured_grade_scale_is_used_when_teacher_
        # submits_and_pushes_results's admin POST above, and per-test-method
        # transaction rollback can hand out the same pk to a different user
        # across methods - clear the cache so that admin's cached 200 can
        # never be replayed for this teacher's (expected-403) request.
        from django.core.cache import cache as django_cache
        django_cache.clear()

        self.client.force_authenticate(user=self.teacher_user)
        get_response = self.client.get("/api/app/results/grades/")
        self.assertEqual(get_response.status_code, 403)

        post_response = self.client.post(
            "/api/app/results/grades/",
            data={"letter": "A", "min_percentage": "80", "max_percentage": "100", "remark": "Distinction"},
            format="json",
        )
        self.assertEqual(post_response.status_code, 403)

    def test_teacher_cannot_submit_score_for_subject_student_outside_assigned_class(self):
        """Teaching a subject somewhere does not authorize grading it for
        every class in the school - the teacher here is assigned to
        self.classroom only, not other_class, so this must be rejected even
        though self.subject is one they teach."""
        other_class = Class.objects.create(
            name="Grade 9",
            section="A",
            tenant=self.legacy_tenant,
        )
        student_user = User.objects.create_user(
            email="subject.student@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="Subject",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-SUBJECT-1",
            admission_number="ADM-SUBJECT-1",
            admission_date=timezone.now().date(),
            current_class=other_class,
            guardian_name="Guardian",
            guardian_phone="+15550001111",
            guardian_relation="Parent",
        )

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/results/submit/",
            data={
                "student_id": student.student_id,
                "subject_id": self.subject.id,
                "class_id": other_class.id,
                "score": 68,
                "max_score": 100,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(StudentSubjectScore.objects.filter(student=student, subject=self.subject).exists())

    def test_admin_can_delete_result_batch_and_scores(self):
        self.client.force_authenticate(user=self.teacher_user)
        student_user = User.objects.create_user(
            email="delete.batch.student@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="Delete",
            last_name="Batch",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-DEL-1",
            admission_number="ADM-DEL-1",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Guardian",
            guardian_phone="+15550001111",
            guardian_relation="Parent",
        )
        score_response = self.client.post(
            "/api/app/results/submit/",
            data={
                "student_id": student.student_id,
                "subject_id": self.subject.id,
                "class_id": self.classroom.id,
                "score": 82,
                "max_score": 100,
            },
            format="json",
        )
        self.assertEqual(score_response.status_code, 201)
        push_response = self.client.post(
            "/api/app/results/push/",
            data={"class_id": self.classroom.id, "title": "Delete me"},
            format="json",
        )
        self.assertEqual(push_response.status_code, 200)
        batch_id = push_response.data["batch_id"]

        self.client.force_authenticate(user=self.admin_user)
        delete_response = self.client.delete(f"/api/app/results/batches/{batch_id}/")
        self.assertEqual(delete_response.status_code, 200)
        self.assertFalse(ResultBatch.objects.filter(id=batch_id).exists())
        self.assertFalse(StudentSubjectScore.objects.filter(student=student, subject=self.subject).exists())

    def test_admin_can_view_result_batch_detail_exactly_as_submitted(self):
        self.client.force_authenticate(user=self.teacher_user)
        student_user = User.objects.create_user(
            email="view.batch.student@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="View",
            last_name="Batch",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-VIEW-1",
            admission_number="ADM-VIEW-1",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Guardian",
            guardian_phone="+15550002222",
            guardian_relation="Parent",
        )
        score_response = self.client.post(
            "/api/app/results/submit/",
            data={
                "student_id": student.student_id,
                "subject_id": self.subject.id,
                "class_id": self.classroom.id,
                "score": 65,
                "max_score": 100,
            },
            format="json",
        )
        self.assertEqual(score_response.status_code, 201)
        push_response = self.client.post(
            "/api/app/results/push/",
            data={"class_id": self.classroom.id, "title": "View me"},
            format="json",
        )
        self.assertEqual(push_response.status_code, 200)
        batch_id = push_response.data["batch_id"]

        # A teacher must not be able to peek at the admin review payload.
        forbidden_response = self.client.get(f"/api/app/results/batches/{batch_id}/")
        self.assertEqual(forbidden_response.status_code, 403)

        self.client.force_authenticate(user=self.admin_user)
        detail_response = self.client.get(f"/api/app/results/batches/{batch_id}/")
        self.assertEqual(detail_response.status_code, 200)
        batch_payload = detail_response.data["batch"]
        self.assertEqual(batch_payload["title"], "View me")
        self.assertEqual(batch_payload["status"], "pending")
        self.assertEqual(batch_payload["student_count"], 1)
        self.assertEqual(batch_payload["score_count"], 1)

        student_payload = batch_payload["students"][0]
        self.assertEqual(student_payload["student_id"], "STU-VIEW-1")
        self.assertEqual(student_payload["total_score"], 65)
        self.assertEqual(student_payload["total_max"], 100)
        self.assertEqual(student_payload["percentage"], 65.0)

        subject_payload = student_payload["subjects"][0]
        self.assertEqual(subject_payload["subject"], self.subject.name)
        self.assertEqual(subject_payload["score"], 65)
        self.assertEqual(subject_payload["max_score"], 100)

        # The batch is untouched by viewing it - still pending, not approved/reviewed.
        batch = ResultBatch.objects.get(id=batch_id)
        self.assertEqual(batch.status, ResultBatch.PENDING)
        self.assertIsNone(batch.reviewed_by)

    def test_admin_can_edit_a_submitted_score_without_disturbing_teacher_or_status(self):
        self.client.force_authenticate(user=self.teacher_user)
        student_user = User.objects.create_user(
            email="edit.batch.student@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="Edit",
            last_name="Batch",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-EDIT-1",
            admission_number="ADM-EDIT-1",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Guardian",
            guardian_phone="+15550003333",
            guardian_relation="Parent",
        )
        score_response = self.client.post(
            "/api/app/results/submit/",
            data={
                "student_id": student.student_id,
                "subject_id": self.subject.id,
                "class_id": self.classroom.id,
                "theory_score": 30,
                "cbt_score": 20,
                "assessment_score": 10,
                "assignment_score": 5,
                "attendance_score": 5,
                "other_score": 0,
                "max_score": 100,
                "remarks": "Teacher's original note",
            },
            format="json",
        )
        self.assertEqual(score_response.status_code, 201)
        self.assertEqual(score_response.data["score"]["score"], 70)
        score_id = score_response.data["score"]["id"]

        push_response = self.client.post(
            "/api/app/results/push/",
            data={"class_id": self.classroom.id, "title": "Edit me"},
            format="json",
        )
        self.assertEqual(push_response.status_code, 200)
        batch_id = push_response.data["batch_id"]

        # Publish it live first - editing an already-published score should
        # correct it in place, not silently un-publish it.
        self.client.force_authenticate(user=self.admin_user)
        publish_response = self.client.post(f"/api/app/results/batches/{batch_id}/review/", data={"status": "published"}, format="json")
        self.assertEqual(publish_response.status_code, 200)

        # A teacher must not be able to use the admin edit path.
        self.client.force_authenticate(user=self.teacher_user)
        forbidden_response = self.client.patch(
            f"/api/app/results/batches/{batch_id}/scores/{score_id}/",
            data={"theory_score": 40},
            format="json",
        )
        self.assertEqual(forbidden_response.status_code, 403)

        self.client.force_authenticate(user=self.admin_user)
        edit_response = self.client.patch(
            f"/api/app/results/batches/{batch_id}/scores/{score_id}/",
            data={
                "theory_score": 40,
                "cbt_score": 20,
                "assessment_score": 10,
                "assignment_score": 5,
                "attendance_score": 5,
                "other_score": 0,
                "max_score": 100,
                "remarks": "Corrected by admin",
            },
            format="json",
        )
        self.assertEqual(edit_response.status_code, 200)
        edited_subject = edit_response.data["batch"]["students"][0]["subjects"][0]
        self.assertEqual(edited_subject["score"], 80)

        score = StudentSubjectScore.objects.get(id=score_id)
        self.assertEqual(score.score, 80)
        self.assertEqual(score.theory_score, 40)
        # The free-text remark is saved even though the batch-detail payload's
        # "remark" field prefers the auto grade remark (performance_remark)
        # when one is set - same precedence _result_batch_detail_payload uses
        # everywhere else, not something this edit path changes.
        self.assertEqual(score.remarks, "Corrected by admin")
        # Correcting a typo isn't a new submission: the original teacher stays
        # the submitter, and an already-published score stays published.
        self.assertEqual(score.teacher, self.teacher_user)
        self.assertEqual(score.approval_status, ResultBatch.PUBLISHED)

        # The corrected score is what the student now actually sees.
        self.client.force_authenticate(user=student_user)
        my_results = self.client.get("/api/app/results/my/")
        self.assertEqual(my_results.status_code, 200)
        self.assertEqual(my_results.data["report_card"]["scores"][0]["score"], 80)

    def test_teachers_own_signature_appears_on_the_class_teachers_report_card_line(self):
        # A teacher sets their own signature the same way an admin sets the
        # school-wide one - draw/upload via self-service, stored on their HR
        # StaffProfile (auto-provisioned on first /api/hr/me/ access).
        self.client.force_authenticate(user=self.teacher_user)
        signature_response = self.client.patch(
            "/api/hr/me/",
            data={"signature": SimpleUploadedFile("sig.png", b"fake-signature-bytes", content_type="image/png")},
            format="multipart",
        )
        self.assertEqual(signature_response.status_code, 200)
        self.assertTrue(signature_response.data["staff"]["signature_url"])
        staff = StaffProfile.objects.get(user=self.teacher_user)
        self.assertTrue(staff.signature.name.endswith(".png"))

        student_user = User.objects.create_user(
            email="signature.student@teacher-dashboard.edu",
            password="StudentPass123",
            first_name="Signature",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-SIG-1",
            admission_number="ADM-SIG-1",
            admission_date=timezone.now().date(),
            current_class=self.classroom,
            guardian_name="Guardian",
            guardian_phone="+15550004444",
            guardian_relation="Parent",
        )
        score_response = self.client.post(
            "/api/app/results/submit/",
            data={"student_id": student.student_id, "subject_id": self.subject.id, "class_id": self.classroom.id, "score": 72, "max_score": 100},
            format="json",
        )
        self.assertEqual(score_response.status_code, 201)
        push_response = self.client.post("/api/app/results/push/", data={"class_id": self.classroom.id, "title": "Signature check"}, format="json")
        self.assertEqual(push_response.status_code, 200)
        batch_id = push_response.data["batch_id"]

        self.client.force_authenticate(user=self.admin_user)
        publish_response = self.client.post(f"/api/app/results/batches/{batch_id}/review/", data={"status": "published"}, format="json")
        self.assertEqual(publish_response.status_code, 200)

        self.client.force_authenticate(user=student_user)
        my_results = self.client.get("/api/app/results/my/")
        self.assertEqual(my_results.status_code, 200)
        self.assertTrue(my_results.data["report_card"]["class_teacher_signature"])
        self.assertEqual(
            my_results.data["report_card"]["class_teacher_signature"],
            signature_response.data["staff"]["signature_url"],
        )


class GradingSystemAdminAPITests(TestCase):
    """Grading scale CRUD, now admin-only, with the new grade_point field and
    the new delete endpoint (there was previously no way to delete a grade
    band at all)."""

    def setUp(self):
        # IdempotencyMiddleware caches successful mutating responses per
        # (user, method, path, body) fingerprint for 10s, and this test class
        # creates several small, similarly-shaped POST/DELETE requests whose
        # user pk can coincide with another test's due to per-test rollback -
        # start each test with a clean cache so one test's cached response
        # can never be silently replayed for another.
        from django.core.cache import cache as django_cache
        django_cache.clear()

        self.school = SchoolTenant.objects.create(name="Grading Admin School", schema_name="grading_admin_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@grading-admin.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@grading-admin.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()

    def test_admin_can_create_grade_with_grade_point(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post(
            "/api/app/results/grades/",
            data={"letter": "A", "min_percentage": "75", "max_percentage": "100", "remark": "Distinction", "grade_point": "5"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        scale = GradeScale.objects.get(tenant=self.legacy_tenant, letter="A")
        self.assertEqual(scale.grade_point, Decimal("5.00"))
        grade_row = next(item for item in response.data["grades"] if item["letter"] == "A")
        self.assertEqual(grade_row["grade_point"], 5.0)

    def test_admin_can_delete_a_grade_scale(self):
        self.client.force_authenticate(user=self.admin_user)
        self.client.post(
            "/api/app/results/grades/",
            data={"letter": "Z", "min_percentage": "0", "max_percentage": "1", "remark": "Test", "grade_point": "0"},
            format="json",
        )
        scale = GradeScale.objects.get(tenant=self.legacy_tenant, letter="Z")

        delete_response = self.client.delete(f"/api/app/results/grades/{scale.id}/")
        self.assertEqual(delete_response.status_code, 200)
        self.assertFalse(GradeScale.objects.filter(id=scale.id).exists())

    def test_teacher_gets_403_on_grading_endpoints(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self.client.get("/api/app/results/grades/").status_code, 403)
        self.assertEqual(
            self.client.post("/api/app/results/grades/", data={"letter": "A"}, format="json").status_code, 403
        )

        # Distinct payload from other tests in this class (e.g.
        # test_admin_can_delete_a_grade_scale) - IdempotencyMiddleware caches
        # successful POST responses per (user, method, path, body) fingerprint
        # for 10s, and Django's test client uses a fixed multipart boundary,
        # so an identical payload posted elsewhere in the same run would
        # return a cached response here instead of actually hitting the view.
        self.client.force_authenticate(user=self.admin_user)
        create_response = self.client.post(
            "/api/app/results/grades/",
            data={"letter": "Y", "min_percentage": "1", "max_percentage": "2", "remark": "Teacher 403 check", "grade_point": "0"},
            format="json",
        )
        scale_id = next(item for item in create_response.data["grades"] if item["letter"] == "Y")["id"]

        self.client.force_authenticate(user=self.teacher_user)
        delete_response = self.client.delete(f"/api/app/results/grades/{scale_id}/")
        self.assertEqual(delete_response.status_code, 403)
        self.assertTrue(GradeScale.objects.filter(id=scale_id).exists())

    def test_deactivated_grade_still_appears_in_list_for_management(self):
        self.client.force_authenticate(user=self.admin_user)
        self.client.post(
            "/api/app/results/grades/",
            data={"letter": "Z", "min_percentage": "0", "max_percentage": "1", "remark": "Test", "grade_point": "0", "is_active": "false"},
            format="json",
        )
        response = self.client.get("/api/app/results/grades/")
        letters = [item["letter"] for item in response.data["grades"]]
        self.assertIn("Z", letters)
        z_row = next(item for item in response.data["grades"] if item["letter"] == "Z")
        self.assertFalse(z_row["is_active"])


class TranscriptGpaTests(TestCase):
    """GPA on the transcript payload comes from the same admin-configured
    GradeScale.grade_point values used for letter grades."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="GPA School", schema_name="gpa_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@gpa.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        GradeScale.objects.create(tenant=self.legacy_tenant, letter="A", min_percentage=70, max_percentage=100, remark="Excellent", grade_point=Decimal("5.00"))
        GradeScale.objects.create(tenant=self.legacy_tenant, letter="B", min_percentage=60, max_percentage=69.99, remark="Very good", grade_point=Decimal("4.00"))

        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.term = Term.objects.create(tenant=self.legacy_tenant, name="First Term", start_date=timezone.localdate(), end_date=timezone.localdate())
        self.math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        self.english = Subject.objects.create(tenant=self.legacy_tenant, name="English", code="ENG")

        student_user = User.objects.create_user(
            email="student@gpa.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="GPA001", admission_number="ADM-GPA-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        # Grade "A" (grade_point 5) and grade "B" (grade_point 4) -> GPA 4.5
        StudentSubjectScore.objects.create(
            student=self.student, subject=self.math, class_group=self.school_class, term=self.term,
            score=Decimal("80.00"), max_score=Decimal("100.00"), grade="A", performance_remark="Excellent",
        )
        StudentSubjectScore.objects.create(
            student=self.student, subject=self.english, class_group=self.school_class, term=self.term,
            score=Decimal("65.00"), max_score=Decimal("100.00"), grade="B", performance_remark="Very good",
        )

    def test_cumulative_and_term_gpa_average_subject_grade_points(self):
        payload = _transcript_payload(self.student)

        self.assertEqual(payload["cumulative"]["gpa"], 4.5)
        self.assertEqual(len(payload["term_records"]), 1)
        self.assertEqual(payload["term_records"][0]["gpa"], 4.5)


class GradingToggleTests(TestCase):
    """A Non K-12 school can switch the grading system off in School Settings:
    no letters/remarks anywhere (even ones saved while it was on), no grade
    scale to manage, and CBT pass/fail falls back to a 40% pass mark. K-12
    schools always grade."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()  # IdempotencyMiddleware replays identical PATCH/POST bodies

        self.school = SchoolTenant.objects.create(
            name="Tutorial College", schema_name="tutorial_college_toggle", is_active=True,
            school_type=SchoolTenant.NON_K12,
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@tutorial-toggle.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@tutorial-toggle.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Batch 1", section="A")
        self.term = Term.objects.create(tenant=self.legacy_tenant, name="First Term", start_date=timezone.localdate(), end_date=timezone.localdate())
        self.math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        student_user = User.objects.create_user(
            email="student@tutorial-toggle.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="TOG001", admission_number="ADM-TOG-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        # Saved while grading was on: the letter and remark are already stored.
        StudentSubjectScore.objects.create(
            student=self.student, subject=self.math, class_group=self.school_class, term=self.term,
            score=Decimal("80.00"), max_score=Decimal("100.00"), grade="A", performance_remark="Excellent",
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def _set_grading(self, enabled):
        return self.client.patch("/api/app/school/settings/", data={"grading_enabled": enabled}, format="json")

    def test_non_k12_admin_can_turn_grading_off_and_back_on(self):
        response = self._set_grading(False)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["school"]["grading_enabled"])
        self.school.refresh_from_db()
        self.assertFalse(self.school.grading_enabled)

        response = self._set_grading(True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["school"]["grading_enabled"])
        self.school.refresh_from_db()
        self.assertTrue(self.school.grading_enabled)

    def test_k12_school_cannot_turn_grading_off(self):
        k12 = SchoolTenant.objects.create(name="K12 Toggle School", schema_name="k12_toggle_school", is_active=True)
        k12_admin = User.objects.create_user(
            email="admin@k12-toggle.edu", password="AdminPass123", role="school_admin",
            tenant=k12, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=k12_admin)

        response = self._set_grading(False)
        self.assertEqual(response.status_code, 400)
        k12.refresh_from_db()
        self.assertTrue(k12.grading_enabled)

        # Saving "on" is a harmless no-op, so a settings form can always send it.
        self.assertEqual(self._set_grading(True).status_code, 200)

    def test_k12_school_keeps_grading_even_if_the_flag_is_somehow_false(self):
        from users.app_views import grade_scale_for_percentage
        k12 = SchoolTenant.objects.create(name="K12 Flag School", schema_name="k12_flag_school", is_active=True)
        k12_legacy = Tenant.objects.create(name=k12.name, slug=k12.schema_name)
        SchoolTenant.objects.filter(pk=k12.pk).update(grading_enabled=False)

        self.assertEqual(grade_scale_for_percentage(k12_legacy, 85)[0], "A")

    def test_only_school_admins_can_change_the_setting(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self._set_grading(False).status_code, 403)
        self.school.refresh_from_db()
        self.assertTrue(self.school.grading_enabled)

    def test_grading_off_gives_no_letters_or_remarks_even_for_saved_scores(self):
        from users.app_views import grade_scale_for_percentage
        self.assertEqual(grade_scale_for_percentage(self.legacy_tenant, 85), ("A", "Excellent"))
        self.assertEqual(_transcript_payload(self.student)["cumulative"]["grade"], "A")

        self.assertEqual(self._set_grading(False).status_code, 200)

        self.assertEqual(grade_scale_for_percentage(self.legacy_tenant, 85), ("", ""))
        transcript = _transcript_payload(self.student)
        self.assertFalse(transcript["grading_enabled"])
        self.assertEqual(transcript["cumulative"]["grade"], "")
        self.assertEqual(transcript["cumulative"]["gpa"], 0.0)
        subject = transcript["term_records"][0]["subjects"][0]
        self.assertEqual((subject["grade"], subject["remark"]), ("", ""))
        self.assertEqual(subject["score"], 80.0)  # the score itself is untouched

        results = self.client.get("/api/app/results/")
        self.assertEqual(results.status_code, 200)
        self.assertFalse(results.data["grading_enabled"])
        row = results.data["results"][0]
        self.assertEqual((row["grade"], row["remark"]), ("", ""))
        self.assertEqual(results.data["grade_scales"], [])

    def test_turning_grading_back_on_brings_the_letters_back(self):
        from users.app_views import grade_scale_for_percentage
        self._set_grading(False)
        self._set_grading(True)

        self.assertEqual(grade_scale_for_percentage(self.legacy_tenant, 85), ("A", "Excellent"))
        row = self.client.get("/api/app/results/").data["results"][0]
        self.assertEqual((row["grade"], row["remark"]), ("A", "Excellent"))

    def test_grade_scale_endpoints_refuse_changes_while_grading_is_off(self):
        existing = GradeScale.objects.create(
            tenant=self.legacy_tenant, letter="Z", min_percentage=0, max_percentage=1,
            remark="Existing", grade_point=Decimal("0.00"),
        )
        self._set_grading(False)

        listing = self.client.get("/api/app/results/grades/")
        self.assertEqual(listing.status_code, 200)
        self.assertFalse(listing.data["grading_enabled"])
        self.assertEqual(listing.data["grades"], [])

        create = self.client.post(
            "/api/app/results/grades/",
            data={"letter": "Q", "min_percentage": "0", "max_percentage": "1", "grade_point": "0"},
            format="json",
        )
        self.assertEqual(create.status_code, 403)
        self.assertFalse(GradeScale.objects.filter(tenant=self.legacy_tenant, letter="Q").exists())

        self.assertEqual(self.client.delete(f"/api/app/results/grades/{existing.id}/").status_code, 403)
        self.assertTrue(GradeScale.objects.filter(id=existing.id).exists())

    def test_cbt_pass_mark_falls_back_to_40_percent_while_grading_is_off(self):
        from exams.exam_views import ExamResultView
        view = ExamResultView()
        self._set_grading(False)

        self.assertEqual(view._calculate_grade(self.admin_user, 55), ("", True))
        self.assertEqual(view._calculate_grade(self.admin_user, 40), ("", True))
        self.assertEqual(view._calculate_grade(self.admin_user, 39), ("", False))

        self._set_grading(True)
        letter, passed = view._calculate_grade(self.admin_user, 85)
        self.assertEqual(letter, "A")
        self.assertTrue(passed)


class ExamInterfaceStyleTests(TestCase):
    """Only a Non K-12 school may choose a simulated student CBT interface
    (jamb/waec) for an exam or exam group - a K-12 school always stays on
    "classic", the only interface that existed before this feature. See
    Exam.interface_style/ExamGroup.interface_style and _resolve_interface_style."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()  # IdempotencyMiddleware replays identical POST/PATCH bodies

        self.k12_school = SchoolTenant.objects.create(
            name="K12 Interface School", schema_name="k12_interface_school", is_active=True,
        )
        self.k12_legacy_tenant = Tenant.objects.create(name=self.k12_school.name, slug=self.k12_school.schema_name)
        self.k12_admin = User.objects.create_user(
            email="admin@k12-interface.edu", password="AdminPass123", role="school_admin",
            tenant=self.k12_school, is_active=True, is_verified=True,
        )
        self.k12_class = Class.objects.create(tenant=self.k12_legacy_tenant, name="JSS1", section="A")
        self.k12_subject = Subject.objects.create(tenant=self.k12_legacy_tenant, name="Mathematics", code="MATH")

        self.non_k12_school = SchoolTenant.objects.create(
            name="Tutorial College Interface", schema_name="non_k12_interface_school", is_active=True,
            school_type=SchoolTenant.NON_K12,
        )
        self.non_k12_legacy_tenant = Tenant.objects.create(name=self.non_k12_school.name, slug=self.non_k12_school.schema_name)
        self.non_k12_admin = User.objects.create_user(
            email="admin@non-k12-interface.edu", password="AdminPass123", role="school_admin",
            tenant=self.non_k12_school, is_active=True, is_verified=True,
        )
        self.non_k12_class = Class.objects.create(tenant=self.non_k12_legacy_tenant, name="Batch 1", section="A")
        self.non_k12_subject = Subject.objects.create(tenant=self.non_k12_legacy_tenant, name="Use of English", code="ENG")
        self.non_k12_subject_2 = Subject.objects.create(tenant=self.non_k12_legacy_tenant, name="Mathematics", code="MATH-NK")

        self.client = APIClient()

    def _exam_payload(self, school_class, subject, **overrides):
        start = timezone.now() + timedelta(days=4)
        end = start + timedelta(hours=2)
        payload = {
            "title": "Interface Style Exam",
            "class_id": school_class.id,
            "subject_id": subject.id,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "duration_minutes": 45,
            "is_published": True,
            "questions": [
                {"text": "2 + 2?", "options": ["3", "4", "5", "6"], "correct_answer": "4", "points": 1},
            ],
        }
        payload.update(overrides)
        return payload

    def test_create_exam_defaults_to_classic_interface(self):
        self.client.force_authenticate(user=self.k12_admin)
        response = self.client.post(
            "/api/app/exams/create/", data=self._exam_payload(self.k12_class, self.k12_subject), format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["exam"]["interface_style"], Exam.INTERFACE_CLASSIC)
        exam = Exam.objects.get(id=response.data["exam"]["id"])
        self.assertEqual(exam.interface_style, Exam.INTERFACE_CLASSIC)

    def test_k12_school_cannot_create_an_exam_with_a_simulated_interface(self):
        self.client.force_authenticate(user=self.k12_admin)
        response = self.client.post(
            "/api/app/exams/create/",
            data=self._exam_payload(self.k12_class, self.k12_subject, interface_style="waec"),
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Exam.objects.filter(title="Interface Style Exam").exists())

    def test_non_k12_school_can_create_an_exam_with_a_simulated_interface(self):
        self.client.force_authenticate(user=self.non_k12_admin)
        response = self.client.post(
            "/api/app/exams/create/",
            data=self._exam_payload(self.non_k12_class, self.non_k12_subject, interface_style="waec"),
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["exam"]["interface_style"], "waec")
        exam = Exam.objects.get(id=response.data["exam"]["id"])
        self.assertEqual(exam.interface_style, "waec")

    def test_invalid_interface_style_value_is_rejected(self):
        self.client.force_authenticate(user=self.non_k12_admin)
        response = self.client.post(
            "/api/app/exams/create/",
            data=self._exam_payload(self.non_k12_class, self.non_k12_subject, interface_style="neco"),
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)

    def test_non_k12_admin_can_patch_an_existing_exam_to_jamb_style(self):
        self.client.force_authenticate(user=self.non_k12_admin)
        create_response = self.client.post(
            "/api/app/exams/create/", data=self._exam_payload(self.non_k12_class, self.non_k12_subject), format="json",
        )
        exam_id = create_response.data["exam"]["id"]

        response = self.client.patch(f"/api/app/exams/{exam_id}/", data={"interface_style": "jamb"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        exam = Exam.objects.get(id=exam_id)
        self.assertEqual(exam.interface_style, "jamb")

    def test_k12_admin_cannot_patch_an_existing_exam_to_jamb_style(self):
        self.client.force_authenticate(user=self.k12_admin)
        create_response = self.client.post(
            "/api/app/exams/create/", data=self._exam_payload(self.k12_class, self.k12_subject), format="json",
        )
        exam_id = create_response.data["exam"]["id"]

        response = self.client.patch(f"/api/app/exams/{exam_id}/", data={"interface_style": "jamb"}, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        exam = Exam.objects.get(id=exam_id)
        self.assertEqual(exam.interface_style, Exam.INTERFACE_CLASSIC)

    def _exam_group_payload(self, **overrides):
        start = timezone.now() + timedelta(days=4)
        end = start + timedelta(hours=3)
        payload = {
            "title": "JAMB Mock Group",
            "class_id": self.non_k12_class.id,
            "timing_mode": "general",
            "duration_minutes": 120,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "is_published": True,
            "subjects": [
                {"subject_id": self.non_k12_subject.id, "exam_format": "objective", "questions": [
                    {"text": "2 + 2?", "options": ["3", "4", "5", "6"], "correct_answer": "4", "points": 1},
                ]},
                {"subject_id": self.non_k12_subject_2.id, "exam_format": "objective", "questions": [
                    {"text": "3 + 3?", "options": ["5", "6", "7", "8"], "correct_answer": "6", "points": 1},
                ]},
            ],
        }
        payload.update(overrides)
        return payload

    def test_non_k12_exam_group_cascades_interface_style_to_members_on_create(self):
        self.client.force_authenticate(user=self.non_k12_admin)
        response = self.client.post(
            "/api/app/exam-groups/create/",
            data=self._exam_group_payload(interface_style="jamb"),
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        group = ExamGroup.objects.get(id=response.data["group"]["id"])
        self.assertEqual(group.interface_style, "jamb")
        member_styles = set(group.group_exams.values_list("interface_style", flat=True))
        self.assertEqual(member_styles, {"jamb"})

    def test_k12_school_cannot_create_an_exam_group_with_a_simulated_interface(self):
        self.client.force_authenticate(user=self.k12_admin)
        response = self.client.post(
            "/api/app/exam-groups/create/",
            data=self._exam_group_payload(
                class_id=self.k12_class.id,
                interface_style="jamb",
                subjects=[
                    {"subject_id": self.k12_subject.id, "exam_format": "objective", "questions": [
                        {"text": "2 + 2?", "options": ["3", "4", "5", "6"], "correct_answer": "4", "points": 1},
                    ]},
                ],
            ),
            format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(ExamGroup.objects.filter(title="JAMB Mock Group").exists())

    def test_patching_exam_group_interface_style_cascades_to_members(self):
        self.client.force_authenticate(user=self.non_k12_admin)
        create_response = self.client.post(
            "/api/app/exam-groups/create/", data=self._exam_group_payload(), format="json",
        )
        self.assertEqual(create_response.status_code, 201, create_response.data)
        group_id = create_response.data["group"]["id"]
        group = ExamGroup.objects.get(id=group_id)
        self.assertEqual(set(group.group_exams.values_list("interface_style", flat=True)), {Exam.INTERFACE_CLASSIC})

        response = self.client.patch(f"/api/app/exam-groups/{group_id}/", data={"interface_style": "waec"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        group.refresh_from_db()
        self.assertEqual(group.interface_style, "waec")
        self.assertEqual(set(group.group_exams.values_list("interface_style", flat=True)), {"waec"})


class ClassReportCardSmsTests(TestCase):
    """SMS Wallet -> "Send to a whole class": report cards go to guardians in
    one action, built server-side from *published* results and billed one wallet
    credit per confirmed message."""

    OK = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}

    def setUp(self):
        from django.core.cache import cache as django_cache
        from finance.models import SmsWallet
        django_cache.clear()  # IdempotencyMiddleware replays identical POST bodies

        self.school = SchoolTenant.objects.create(name="Report SMS School", schema_name="report_sms_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@report-sms.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@report-sms.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS 1", section="A")
        self.other_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS 2", section="A")
        self.term = Term.objects.create(tenant=self.legacy_tenant, name="First Term", start_date=timezone.localdate(), end_date=timezone.localdate())
        self.math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")

        self.ada = self._student("ada", "Ada", "Ready", "08010000001")
        self.bola = self._student("bola", "Bola", "NoPhone", "")
        self.chi = self._student("chi", "Chi", "NoResults", "08010000003")
        self.dayo = self._student("dayo", "Dayo", "Draft", "08010000004")
        self.femi = self._student("femi", "Femi", "SecondPhone", "", second_phone="08010000006")
        self.other = self._student("other", "Other", "ClassKid", "08010000007", school_class=self.other_class)

        for student, published in ((self.ada, True), (self.bola, True), (self.dayo, False), (self.femi, True), (self.other, True)):
            StudentSubjectScore.objects.create(
                student=student, subject=self.math, class_group=student.current_class, term=self.term,
                score=Decimal("75.00"), max_score=Decimal("100.00"),
                approval_status=ResultBatch.PUBLISHED if published else ResultBatch.DRAFT,
            )

        self.wallet = get_or_create_sms_wallet(self.school)
        SmsWallet.objects.filter(pk=self.wallet.pk).update(balance=10)
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def _student(self, key, first, last, phone, second_phone="", school_class=None):
        user = User.objects.create_user(
            email=f"{key}@report-sms.edu", password="StudentPass123", first_name=first, last_name=last,
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=f"RSMS-{key.upper()}", admission_number=f"ADM-RSMS-{key.upper()}",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            guardian_phone=phone, second_guardian_phone=second_phone,
            current_class=school_class or self.school_class,
        )

    def _recipients(self, **params):
        return self.client.get("/api/app/results/report-cards/recipients/", params)

    def _send(self, students, **overrides):
        payload = {
            "class_id": self.school_class.id, "term_id": self.term.id,
            "student_ids": [str(student.id) for student in students],
        }
        payload.update(overrides)
        return self.client.post("/api/app/results/report-cards/send/", data=payload, format="json")

    def _balance(self):
        from finance.models import SmsWallet
        return SmsWallet.objects.get(pk=self.wallet.pk).balance

    def test_options_come_back_without_choosing_a_class(self):
        response = self._recipients()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["wallet"]["balance"], 10)
        self.assertEqual(response.data["students"], [])
        self.assertIn(self.school_class.id, [item["id"] for item in response.data["options"]["classes"]])
        self.assertIn(self.term.id, [item["id"] for item in response.data["options"]["terms"]])

    def test_class_list_says_who_can_be_sent_a_report_card(self):
        response = self._recipients(class_id=self.school_class.id, term_id=self.term.id)

        self.assertEqual(response.status_code, 200, response.data)
        states = {item["name"]: item["state"] for item in response.data["students"]}
        self.assertEqual(states, {
            "Ready Ada": "ready",
            "NoPhone Bola": "no_phone",
            "NoResults Chi": "no_results",     # no scores at all
            "Draft Dayo": "no_results",        # scores exist but are not published
            "SecondPhone Femi": "ready",       # falls back to the second guardian
        })
        femi = next(item for item in response.data["students"] if item["name"] == "SecondPhone Femi")
        self.assertEqual(femi["phone"], "08010000006")

    @patch("finance.services._dispatch_wallet_sms")
    def test_sends_to_ready_students_only_and_bills_one_credit_each(self, mock_send):
        mock_send.return_value = self.OK

        response = self._send([self.ada, self.bola, self.chi, self.dayo, self.femi])

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data["sent"], response.data["skipped"], response.data["failed"]), (2, 3, 0))
        self.assertEqual(response.data["balance"], 8)
        self.assertEqual(self._balance(), 8)
        self.assertEqual(mock_send.call_count, 2)
        # Each parent gets their own secure link, built from the database.
        links = PaymentReceiptLink.objects.filter(receipt_type="report_card")
        self.assertEqual(sorted(links.values_list("phone", flat=True)), ["08010000001", "08010000006"])
        self.assertEqual(SmsMessageLog.objects.filter(category=SmsMessageLog.RESULTS, delivery_status=SmsMessageLog.SENT).count(), 2)
        sent_bodies = " ".join(call.args[1] for call in mock_send.call_args_list)
        self.assertIn("Report Card: Ready Ada", sent_bodies)
        self.assertIn("Report Card: SecondPhone Femi", sent_bodies)
        self.assertNotIn("Draft Dayo", sent_bodies)  # unpublished results are never sent
        reasons = {item["name"]: item["reason"] for item in response.data["problems"]}
        self.assertIn("No guardian phone", reasons["NoPhone Bola"])
        self.assertIn("No published results", reasons["Draft Dayo"])

    @patch("finance.services._dispatch_wallet_sms")
    def test_stops_when_the_wallet_runs_out_of_credits(self, mock_send):
        from finance.models import SmsWallet
        mock_send.return_value = self.OK
        SmsWallet.objects.filter(pk=self.wallet.pk).update(balance=1)

        response = self._send([self.ada, self.femi])

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data["sent"], response.data["not_sent"]), (1, 1))
        self.assertTrue(response.data["out_of_credits"])
        self.assertEqual(response.data["balance"], 0)
        self.assertEqual(mock_send.call_count, 1)  # the second send never reached the provider

    @patch("finance.services.send_ebulksms")
    def test_a_message_the_provider_rejects_is_not_billed(self, mock_send):
        mock_send.return_value = {"response": {"status": "FAILED", "totalsent": 0}}

        response = self._send([self.ada, self.femi])

        self.assertEqual((response.data["sent"], response.data["failed"]), (0, 2))
        self.assertEqual(self._balance(), 10)

    @patch("finance.services.send_ebulksms")
    def test_students_outside_the_class_or_school_are_unreachable(self, mock_send):
        mock_send.return_value = self.OK
        other_school = SchoolTenant.objects.create(name="Elsewhere School", schema_name="elsewhere_report_sms", is_active=True)
        stranger_user = User.objects.create_user(
            email="stranger@elsewhere.edu", password="StudentPass123", role="student",
            tenant=other_school, is_active=True, is_verified=True,
        )
        stranger = StudentProfile.objects.create(
            user=stranger_user, student_id="ELSE-1", admission_number="ADM-ELSE-1", admission_date=timezone.localdate(),
            guardian_name="G", guardian_relation="Parent", guardian_phone="08010000099", current_class=self.school_class,
        )

        response = self._send([self.other, stranger])   # another class, another school

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data["sent"], response.data["skipped"], response.data["failed"]), (0, 0, 0))
        mock_send.assert_not_called()
        self.assertEqual(self._balance(), 10)

    def test_a_request_may_carry_only_a_small_batch(self):
        response = self._send([self.ada] * 11)
        self.assertEqual(response.status_code, 400)
        self.assertIn("at most 10", response.data["message"])

    def test_nothing_selected_is_refused(self):
        self.assertEqual(self._send([]).status_code, 400)

    def test_only_administrators_can_use_it(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self._recipients().status_code, 403)
        self.assertEqual(self._send([self.ada]).status_code, 403)


class CurrentTermAPITests(TestCase):
    """GET /api/app/current-term/ feeds the "Current Term" indicator that every
    page frame shows. Any signed-in role at the school gets the same answer, and
    never another school's term."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Term Chip School", schema_name="term_chip_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        today = timezone.localdate()
        self.year = AcademicYear.objects.create(
            tenant=self.legacy_tenant, name="2026/2027", start_date=today - timedelta(days=60),
            end_date=today + timedelta(days=300), is_active=True,
        )
        self.term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year,
            start_date=today - timedelta(days=30), end_date=today + timedelta(days=45), is_active=True,
        )
        self.users = {
            role: User.objects.create_user(
                email=f"{role}@term-chip.edu", password="Pass12345", role=role,
                tenant=self.school, is_active=True, is_verified=True,
            )
            for role in ("school_admin", "teacher", "student", "parent")
        }
        self.client = APIClient()

    def _get(self, user):
        self.client.force_authenticate(user=user)
        return self.client.get("/api/app/current-term/")

    def test_every_role_at_the_school_sees_the_active_term_and_year(self):
        for role, user in self.users.items():
            response = self._get(user)
            self.assertEqual(response.status_code, 200, (role, response.data))
            self.assertEqual(response.data["term"]["name"], "First Term", role)
            self.assertEqual(response.data["academic_year"]["name"], "2026/2027", role)

    def test_reports_how_many_days_are_left_in_the_term(self):
        response = self._get(self.users["student"])
        self.assertEqual(response.data["term"]["days_left"], 45)

    def test_a_finished_term_reports_zero_days_left_not_a_negative(self):
        today = timezone.localdate()
        Term.objects.filter(pk=self.term.pk).update(end_date=today - timedelta(days=3))
        self.assertEqual(self._get(self.users["teacher"]).data["term"]["days_left"], 0)

    def test_an_inactive_term_is_not_shown(self):
        Term.objects.filter(pk=self.term.pk).update(is_active=False)
        response = self._get(self.users["school_admin"])

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["term"])

    def test_the_newest_active_term_wins_when_two_are_marked_active(self):
        today = timezone.localdate()
        Term.objects.create(
            tenant=self.legacy_tenant, name="Second Term", academic_year=self.year,
            start_date=today - timedelta(days=1), end_date=today + timedelta(days=90), is_active=True,
        )
        self.assertEqual(self._get(self.users["student"]).data["term"]["name"], "Second Term")

    def test_another_schools_term_is_never_shown(self):
        other = SchoolTenant.objects.create(name="Other Term School", schema_name="other_term_school", is_active=True)
        other_legacy = Tenant.objects.create(name=other.name, slug=other.schema_name)
        Term.objects.create(
            tenant=other_legacy, name="Their Term", start_date=timezone.localdate(),
            end_date=timezone.localdate() + timedelta(days=10), is_active=True,
        )
        Term.objects.filter(pk=self.term.pk).update(is_active=False)
        outsider = User.objects.create_user(
            email="admin@other-term.edu", password="Pass12345", role="school_admin",
            tenant=other, is_active=True, is_verified=True,
        )

        self.assertEqual(self._get(outsider).data["term"]["name"], "Their Term")
        self.assertIsNone(self._get(self.users["school_admin"]).data["term"])

    def test_signing_in_is_required(self):
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get("/api/app/current-term/").status_code, (401, 403))


class MiddleNameTests(TestCase):
    """Every kind of user can have an optional middle name. It is folded into
    get_full_name(), so it appears wherever a name is shown (report cards, ID
    cards, lists), and it can be set and cleared where names are edited. A full
    name reads surname first: last, first, then middle name."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()  # IdempotencyMiddleware replays identical POST/PATCH bodies

        self.school = SchoolTenant.objects.create(name="Middle Name School", schema_name="middle_name_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@middle-name.edu", password="AdminPass123", first_name="Head", last_name="Admin",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _student(self, email="ada@middle-name.edu", **extra):
        response = self.client.post(
            "/api/app/students/create/",
            {
                "student_email": email, "first_name": "Ada", "last_name": "Obi", "guardian_name": "Guardian",
                "guardian_phone": "08010000001", "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123", **extra,
            },
        )
        self.assertEqual(response.status_code, 201, response.data)
        return StudentProfile.objects.get(user__email=email)

    # -- the name itself ----------------------------------------------------
    def test_full_name_is_surname_first_then_first_name_then_middle_name(self):
        user = User(email="x@y.edu", first_name="Ada", middle_name="Grace", last_name="Obi")
        self.assertEqual(user.get_full_name(), "Obi Ada Grace")

    def test_full_name_still_works_without_a_middle_name_and_falls_back_to_email(self):
        self.assertEqual(User(email="x@y.edu", first_name="Ada", last_name="Obi").get_full_name(), "Obi Ada")
        self.assertEqual(User(email="x@y.edu", first_name="Ada", middle_name="  ", last_name="Obi").get_full_name(), "Obi Ada")
        self.assertEqual(User(email="x@y.edu", first_name="Ada", middle_name="Grace").get_full_name(), "Ada Grace")
        self.assertEqual(User(email="x@y.edu", last_name="Obi").get_full_name(), "Obi")
        self.assertEqual(User(email="x@y.edu").get_full_name(), "x@y.edu")

    # -- students -----------------------------------------------------------
    def test_a_student_is_created_with_a_middle_name(self):
        student = self._student(middle_name="Grace")

        self.assertEqual(student.user.middle_name, "Grace")
        self.assertEqual(student.user.get_full_name(), "Obi Ada Grace")

    def test_a_student_without_a_middle_name_is_unaffected(self):
        student = self._student(email="plain@middle-name.edu")
        self.assertEqual(student.user.middle_name, "")
        self.assertEqual(student.user.get_full_name(), "Obi Ada")

    def test_a_students_middle_name_can_be_set_and_cleared_when_editing(self):
        student = self._student()

        response = self.client.patch(f"/api/app/students/{student.id}/", data={"middle_name": "Grace"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        student.user.refresh_from_db()
        self.assertEqual(student.user.middle_name, "Grace")
        self.assertEqual(response.data["student"]["middle_name"], "Grace")
        self.assertEqual(response.data["student"]["name"], "Obi Ada Grace")

        response = self.client.patch(f"/api/app/students/{student.id}/", data={"middle_name": ""}, format="json")
        student.user.refresh_from_db()
        self.assertEqual((student.user.middle_name, student.user.get_full_name()), ("", "Obi Ada"))

    def test_an_over_long_phone_is_a_clear_400_not_a_server_error(self):
        # The phone columns are varchar(17); Postgres raised DataError -> 500.
        student = self._student(email="longphone@middle-name.edu")

        for field in ("guardian_phone", "second_guardian_phone", "phone"):
            response = self.client.patch(
                f"/api/app/students/{student.id}/", data={field: "0803 123 4567 / 0805 111 2222"}, format="json",
            )
            self.assertEqual(response.status_code, 400, (field, response.data))
            self.assertIn("too long", response.data["message"])

        response = self.client.patch(
            f"/api/app/students/{student.id}/", data={"guardian_phone": "+2348031234567"}, format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

    def test_the_middle_name_shows_on_the_id_card_and_student_payload(self):
        from users.app_views import _id_card_student_payload
        student = self._student(middle_name="Grace")

        self.assertEqual(_id_card_student_payload(student)["name"], "Obi Ada Grace")

    def test_student_search_finds_a_student_by_middle_name(self):
        student = self._student(middle_name="Grace")

        for query in ("Grace", "Ada Grace", "Grace Obi", "Ada Obi"):
            response = self.client.get("/api/app/students/search/", {"q": query})
            self.assertEqual(response.status_code, 200, (query, response.data))
            self.assertEqual([item["student_id"] for item in response.data["results"]], [student.student_id], query)

    # -- teachers -----------------------------------------------------------
    def test_a_teacher_is_created_and_edited_with_a_middle_name(self):
        response = self.client.post(
            "/api/app/teachers/create/",
            data={
                "teacher_email": "nora@middle-name.edu", "first_name": "Nora", "middle_name": "Jane", "last_name": "Teacher",
                "employee_id": "TCH-MID-1", "specialization": "Maths", "qualification": "B.Ed", "employment_type": "full_time",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        profile = TeacherProfile.objects.get(user__email="nora@middle-name.edu")
        self.assertEqual(profile.user.get_full_name(), "Teacher Nora Jane")

        response = self.client.patch(f"/api/app/teachers/{profile.id}/", data={"middle_name": "Janet"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        profile.user.refresh_from_db()
        self.assertEqual(profile.user.middle_name, "Janet")
        self.assertEqual(response.data["teacher"]["name"], "Teacher Nora Janet")

    def test_a_teacher_save_that_does_not_mention_the_middle_name_leaves_it_alone(self):
        from users.app_views import _ensure_teacher_user_for_tenant
        teacher = User.objects.create_user(
            email="keep@middle-name.edu", password="TeacherPass123", first_name="Keep", middle_name="Me", last_name="Safe",
            role="teacher", tenant=self.school, is_active=True, is_verified=True,
        )

        _ensure_teacher_user_for_tenant(
            user=self.admin, email="keep@middle-name.edu", first_name="Keep", last_name="Safe", phone="", middle_name=None,
        )
        teacher.refresh_from_db()
        self.assertEqual(teacher.middle_name, "Me")

        _ensure_teacher_user_for_tenant(
            user=self.admin, email="keep@middle-name.edu", first_name="Keep", last_name="Safe", phone="", middle_name="",
        )
        teacher.refresh_from_db()
        self.assertEqual(teacher.middle_name, "")   # an explicit empty value clears it

    # -- parents ------------------------------------------------------------
    def test_a_parents_middle_name_can_be_edited(self):
        parent_user = User.objects.create_user(
            email="parent@middle-name.edu", password="ParentPass123", first_name="Pat", last_name="Parent",
            role="parent", tenant=self.school, is_active=True, is_verified=True,
        )
        parent = ParentProfile.objects.create(user=parent_user)

        response = self.client.patch(f"/api/app/parents/{parent.id}/", data={"middle_name": "Ann"}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        parent_user.refresh_from_db()
        self.assertEqual(parent_user.get_full_name(), "Parent Pat Ann")

    # -- staff (HR) -----------------------------------------------------------
    def test_a_staff_members_middle_name_is_saved_and_reaches_their_login(self):
        response = self.client.post(
            "/api/hr/staff/create/",
            data={
                "first_name": "Sam", "middle_name": "Tunde", "last_name": "Bello", "staff_type": "non_teaching",
                "role": "Accountant", "base_salary": "100000", "email": "sam@middle-name.edu",
                "staff_password": "StaffPass123", "confirm_staff_password": "StaffPass123",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        staff = StaffProfile.objects.get(email="sam@middle-name.edu")
        self.assertEqual(staff.full_name, "Bello Sam Tunde")
        self.assertEqual(response.data["staff"]["middle_name"], "Tunde")
        self.assertEqual(response.data["staff"]["name"], "Bello Sam Tunde")
        self.assertEqual(staff.user.middle_name, "Tunde")
        self.assertEqual(staff.user.get_full_name(), "Bello Sam Tunde")

    def test_a_staff_members_middle_name_can_be_edited_and_searched(self):
        staff = StaffProfile.objects.create(
            tenant=self.school, staff_code="NSMID001", first_name="Sam", last_name="Bello", role="Clerk",
            staff_type=StaffProfile.NON_TEACHING,
        )

        response = self.client.patch(f"/api/hr/staff/{staff.id}/", data={"middle_name": "Tunde"}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        staff.refresh_from_db()
        self.assertEqual(staff.full_name, "Bello Sam Tunde")
        self.assertEqual(StaffProfile.objects.filter(middle_name__icontains="tun").count(), 1)

    # -- admins and sign-up ------------------------------------------------------
    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_signing_up_accepts_an_optional_middle_name(self):
        payload = {
            "first_name": "Ada", "last_name": "Obi", "password": "AdminPass123", "confirm_password": "AdminPass123",
            "role": "school_admin", "school_code": self.school.schema_name, "terms_accepted": True,
        }
        with_middle = self.client.post(
            "/api/auth/register/", data={**payload, "middle_name": "Grace", "email": "with@middle-name.edu"}, format="json",
        )
        without = self.client.post("/api/auth/register/", data={**payload, "email": "without@middle-name.edu"}, format="json")

        self.assertEqual(with_middle.status_code, 201, with_middle.data)
        self.assertEqual(without.status_code, 201, without.data)
        self.assertEqual(User.objects.get(email="with@middle-name.edu").get_full_name(), "Obi Ada Grace")
        self.assertEqual(User.objects.get(email="without@middle-name.edu").middle_name, "")

    def test_a_school_admin_can_set_their_own_middle_name_in_school_settings(self):
        response = self.client.patch("/api/app/school/settings/", data={"admin_middle_name": "Chidi"}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["director"]["middle_name"], "Chidi")
        self.assertEqual(response.data["director"]["full_name"], "Admin Head Chidi")
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.middle_name, "Chidi")

    def test_a_school_admin_can_set_their_own_gender_and_date_of_birth(self):
        response = self.client.patch(
            "/api/app/school/settings/",
            data={"admin_gender": "F", "admin_date_of_birth": "1988-05-20"},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["director"]["gender"], "F")
        self.assertEqual(response.data["director"]["date_of_birth"].isoformat(), "1988-05-20")
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.gender, "F")
        self.assertEqual(str(self.admin.date_of_birth), "1988-05-20")

    def test_an_invalid_gender_is_rejected(self):
        gender_before = self.admin.gender
        response = self.client.patch("/api/app/school/settings/", data={"admin_gender": "X"}, format="json")

        self.assertEqual(response.status_code, 400, response.data)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.gender, gender_before)

    def test_the_login_user_payload_carries_the_middle_name(self):
        from users.serializers import UserSerializer
        self.admin.middle_name = "Chidi"
        self.admin.save(update_fields=["middle_name"])

        data = UserSerializer(self.admin).data
        self.assertEqual((data["middle_name"], data["full_name"]), ("Chidi", "Admin Head Chidi"))


class AdminSessionLifetimeTests(TestCase):
    """Admin-side accounts stay signed in for two hours on one access token,
    everyone else keeps the default hour. The super-admin desktop panel never
    refreshes a token, so this is how long an admin stays signed in there."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()  # IdempotencyMiddleware replays identical POST bodies

        self.school = SchoolTenant.objects.create(name="Session School", schema_name="session_school", is_active=True)
        self.client = APIClient()

    def _user(self, role, email=None):
        return User.objects.create_user(
            email=email or f"{role}@session.edu", password="SessionPass123", first_name="Sam", last_name=role.title(),
            role=role, tenant=self.school, is_active=True, is_verified=True,
        )

    @staticmethod
    def _lifetime_seconds(access):
        from rest_framework_simplejwt.tokens import AccessToken
        token = AccessToken(access)
        return token["exp"] - token["iat"]

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_an_admin_login_gets_a_two_hour_access_token(self):
        self._user("school_admin")

        response = self.client.post("/api/auth/login/", {"email": "school_admin@session.edu", "password": "SessionPass123"}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._lifetime_seconds(response.data["access"]), 2 * 60 * 60)

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_refreshing_an_admin_session_keeps_the_two_hour_lifetime(self):
        self._user("school_admin")
        login = self.client.post("/api/auth/login/", {"email": "school_admin@session.edu", "password": "SessionPass123"}, format="json")

        refreshed = self.client.post("/api/auth/refresh/", {"refresh": login.data["refresh"]}, format="json")

        self.assertEqual(refreshed.status_code, 200, refreshed.data)
        self.assertEqual(self._lifetime_seconds(refreshed.data["access"]), 2 * 60 * 60)

    def test_every_admin_side_role_gets_two_hours(self):
        from users.views import get_tokens_for_user
        for role in ("school_admin", "principal", "school_superadmin", "super_admin", "accountant"):
            with self.subTest(role=role):
                tokens = get_tokens_for_user(self._user(role))
                self.assertEqual(self._lifetime_seconds(tokens["access"]), 2 * 60 * 60)

    def test_other_roles_keep_the_default_hour(self):
        from users.views import get_tokens_for_user
        for role in ("teacher", "student", "parent"):
            with self.subTest(role=role):
                tokens = get_tokens_for_user(self._user(role))
                self.assertEqual(self._lifetime_seconds(tokens["access"]), 60 * 60)

                refreshed = self.client.post("/api/auth/refresh/", {"refresh": tokens["refresh"]}, format="json")
                # A student without an activation token cannot refresh at all;
                # every other role must come back on the default hour.
                if refreshed.status_code == 200:
                    self.assertEqual(self._lifetime_seconds(refreshed.data["access"]), 60 * 60)

    @override_settings(ADMIN_ACCESS_TOKEN_LIFETIME=timedelta(minutes=30))
    def test_the_admin_lifetime_comes_from_settings(self):
        from users.views import get_tokens_for_user
        tokens = get_tokens_for_user(self._user("principal"))
        self.assertEqual(self._lifetime_seconds(tokens["access"]), 30 * 60)

    def test_a_token_lifetime_change_takes_effect_on_the_next_refresh(self):
        """A demoted admin must not keep the long lifetime: refresh reads the
        account's current role, not the role baked into the old token."""
        from users.views import get_tokens_for_user
        user = self._user("school_admin")
        tokens = get_tokens_for_user(user)
        user.role = "teacher"
        user.save(update_fields=["role"])

        refreshed = self.client.post("/api/auth/refresh/", {"refresh": tokens["refresh"]}, format="json")

        self.assertEqual(refreshed.status_code, 200, refreshed.data)
        self.assertEqual(self._lifetime_seconds(refreshed.data["access"]), 60 * 60)


class DocumentSignatureResolutionTests(TestCase):
    """The signature shown on report cards/transcripts/testimonials/ID cards
    must resolve to whichever admin actually uploaded one - even when other
    users in the tenant have director_signature stored as NULL rather than
    an empty string (exactly what AddField backfills existing rows to), and
    even when that admin isn't the first user row in the tenant."""

    def test_resolves_admin_signature_even_when_later_user_has_null_signature(self):
        school = SchoolTenant.objects.create(
            name="Signature School", schema_name="signature_school_test", is_active=True,
        )

        # User.Meta.ordering is ["-created_at"] (most recent first), so the
        # admin must be created FIRST here to prove the query doesn't just
        # get lucky from default ordering - the decoy (created after, with
        # director_signature forced to NULL rather than "" to match what a
        # migration's AddField backfill actually produces for existing rows)
        # would otherwise sort ahead of the real signer.
        admin_user = User.objects.create_user(
            email="admin@signature.edu", password="AdminPass123", role="school_admin",
            tenant=school, is_active=True, is_verified=True,
        )
        admin_user.director_signature = SimpleUploadedFile("sig.png", b"fake-image-bytes", content_type="image/png")
        admin_user.save(update_fields=["director_signature"])

        decoy_student = User.objects.create_user(
            email="decoy@signature.edu", password="StudentPass123", role="student",
            tenant=school, is_active=True, is_verified=True,
        )
        User.objects.filter(pk=decoy_student.pk).update(director_signature=None)

        resolved_url = _resolve_school_signature_url(school)
        self.assertTrue(resolved_url)
        self.assertIn("sig", resolved_url)

    def test_returns_empty_string_when_nobody_has_uploaded_a_signature(self):
        school = SchoolTenant.objects.create(
            name="No Signature School", schema_name="no_signature_school_test", is_active=True,
        )
        admin_user = User.objects.create_user(
            email="admin@nosignature.edu", password="AdminPass123", role="school_admin",
            tenant=school, is_active=True, is_verified=True,
        )
        User.objects.filter(pk=admin_user.pk).update(director_signature=None)

        self.assertEqual(_resolve_school_signature_url(school), "")


class SchoolSettingsAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Settings School",
            schema_name="settings_school_20260306",
            is_active=True,
        )
        self.admin_user = User.objects.create_user(
            email="admin@settings.edu",
            password="AdminPass123",
            first_name="Admin",
            last_name="User",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="student@settings.edu",
            password="StudentPass123",
            first_name="Student",
            last_name="User",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

    def test_get_school_settings_returns_current_tenant_profile(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/school/settings/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["school"]["name"], "Settings School")
        self.assertEqual(response.data["school"]["school_code"], "settings_school_20260306")
        self.assertTrue(response.data["can_edit"])

    def test_school_admin_can_update_school_name(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch(
            "/api/app/school/settings/",
            data={"name": "Updated Settings School"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.school.refresh_from_db()
        self.assertEqual(self.school.name, "Updated Settings School")

    def test_school_admin_can_set_the_email_printed_on_documents(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch(
            "/api/app/school/settings/", data={"email": "  info@settings-school.edu  "}, format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["school"]["email"], "info@settings-school.edu")
        self.school.refresh_from_db()
        self.assertEqual(self.school.email, "info@settings-school.edu")
        # The same value feeds every document header (report card, transcript,
        # invoice, ...) through the school payload.
        self.assertEqual(
            self.client.get("/api/app/school/settings/").data["school"]["email"], "info@settings-school.edu",
        )

    def test_school_email_must_be_a_valid_address(self):
        self.client.force_authenticate(user=self.admin_user)
        self.school.email = "old@settings-school.edu"
        self.school.save(update_fields=["email"])

        response = self.client.patch("/api/app/school/settings/", data={"email": "not-an-email"}, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("valid school email", response.data["message"])
        self.school.refresh_from_db()
        self.assertEqual(self.school.email, "old@settings-school.edu")

    def test_clearing_the_school_email_hides_it_from_documents(self):
        self.client.force_authenticate(user=self.admin_user)
        self.school.email = "info@settings-school.edu"
        self.school.save(update_fields=["email"])

        response = self.client.patch("/api/app/school/settings/", data={"email": "   "}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["school"]["email"], "")
        self.school.refresh_from_db()
        self.assertIsNone(self.school.email)

    def test_an_old_malformed_email_does_not_block_saving_other_settings(self):
        # The settings form re-sends the stored email on every save.
        self.client.force_authenticate(user=self.admin_user)
        self.school.email = "n/a"
        self.school.save(update_fields=["email"])

        response = self.client.patch(
            "/api/app/school/settings/", data={"email": "n/a", "motto": "Knowledge first"}, format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.school.refresh_from_db()
        self.assertEqual(self.school.motto, "Knowledge first")

    def test_k12_school_rejects_term_longer_than_three_months_fifteen_days(self):
        # self.school defaults to K12 (SchoolTenant's own model default).
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch(
            "/api/app/school/settings/",
            data={
                "term_name": "First Term",
                "term_start_date": "2026-09-01",
                # One day past the 3-month-15-day cap (2026-12-16).
                "term_end_date": "2026-12-17",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("3 months and 15 days", response.data["message"])
        self.assertIn("2026-12-16", response.data["message"])
        # Term.tenant is the legacy tenants.Tenant model, not self.school
        # (core.SchoolTenant) - name is unique enough within this test's DB.
        self.assertFalse(Term.objects.filter(name="First Term").exists())

    def test_k12_school_accepts_term_exactly_at_the_cap(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch(
            "/api/app/school/settings/",
            data={
                "term_name": "First Term",
                "term_start_date": "2026-09-01",
                "term_end_date": "2026-12-16",  # exactly 3 months + 15 days
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        term = Term.objects.get(name="First Term")
        self.assertEqual(str(term.end_date), "2026-12-16")

    def test_non_k12_school_has_no_term_length_cap(self):
        non_k12_school = SchoolTenant.objects.create(
            name="Non-K12 Settings School",
            schema_name="non_k12_settings_school_20260306",
            is_active=True,
            school_type=SchoolTenant.NON_K12,
        )
        non_k12_admin = User.objects.create_user(
            email="admin@non-k12-settings.edu",
            password="AdminPass123",
            first_name="Admin",
            last_name="User",
            role="school_admin",
            tenant=non_k12_school,
            is_active=True,
            is_verified=True,
        )
        self.client.force_authenticate(user=non_k12_admin)
        response = self.client.patch(
            "/api/app/school/settings/",
            data={
                "term_name": "Semester 1",
                "term_start_date": "2026-09-01",
                "term_end_date": "2027-02-01",  # 5 months - well past the K12 cap
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        term = Term.objects.get(name="Semester 1")
        self.assertEqual(str(term.end_date), "2027-02-01")

    def test_school_rename_updates_code_domain_and_linked_ids(self):
        Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)
        Domain.objects.create(tenant=self.school, domain="settings_school_20260306.school.local", is_primary=True)
        student = StudentProfile.objects.create(
            user=self.student_user,
            student_id="STOLD001",
            admission_number="ADM-OLD-001",
            admission_date=timezone.localdate(),
            guardian_name="Guardian",
            guardian_relation="Parent",
        )
        StudentPaymentReference.objects.create(student=student, tenant=self.school, code="STOLD001")
        teacher_user = User.objects.create_user(
            email="teacher@settings.edu",
            password="TeacherPass123",
            first_name="Teacher",
            last_name="User",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        teacher = TeacherProfile.objects.create(
            user=teacher_user,
            employee_id="TCOLD001",
            qualification="B.Ed",
            specialization="Science",
            years_of_experience=2,
            hire_date=timezone.localdate(),
            emergency_contact_name="Guardian",
            emergency_contact_phone="+100000000",
            emergency_contact_relation="Parent",
        )
        teacher_staff = StaffProfile.objects.create(
            tenant=self.school,
            user=teacher_user,
            staff_code="TCOLD001",
            first_name="Teacher",
            last_name="User",
            staff_type=StaffProfile.TEACHING,
            role="Teacher",
        )
        non_teaching = StaffProfile.objects.create(
            tenant=self.school,
            staff_code="NSOLD001",
            first_name="Admin",
            last_name="Staff",
            staff_type=StaffProfile.NON_TEACHING,
            role="Accountant",
        )

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch(
            "/api/app/school/settings/",
            data={"name": "Icon Tutor"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["renamed"])
        self.school.refresh_from_db()
        student.refresh_from_db()
        teacher.refresh_from_db()
        teacher_staff.refresh_from_db()
        non_teaching.refresh_from_db()
        self.assertEqual(self.school.name, "Icon Tutor")
        self.assertEqual(self.school.schema_name, "icon_tutor")
        self.assertTrue(Tenant.objects.filter(slug="icon_tutor", name="Icon Tutor").exists())
        self.assertTrue(Domain.objects.filter(tenant=self.school, domain="icon_tutor.school.local", is_primary=True).exists())
        self.assertRegex(student.student_id, r"^STIT\d{3}$")
        self.assertRegex(teacher.employee_id, r"^TCIT\d{3}$")
        self.assertEqual(teacher_staff.staff_code, teacher.employee_id)
        self.assertRegex(non_teaching.staff_code, r"^NSIT\d{3}$")
        self.assertEqual(student.payment_reference.code, student.student_id)

    def test_school_admin_can_upload_school_logo(self):
        self.client.force_authenticate(user=self.admin_user)
        logo = SimpleUploadedFile(
            "logo.gif",
            b"GIF87a\x01\x00\x01\x00\x80\x01\x00\x00\x00\x00ccc,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;",
            content_type="image/gif",
        )
        response = self.client.patch(
            "/api/app/school/settings/",
            data={
                "name": "Settings School",
                "logo": logo,
                "currency": "NGN",
                "timezone": "Africa/Lagos",
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertIn("logo", response.data["school"])
        self.assertTrue(response.data["school"]["logo"])
        self.school.refresh_from_db()
        self.assertTrue(self.school.logo.name)
        self.assertEqual(self.school.currency, "NGN")

    def test_school_admin_can_upload_one_megabyte_school_logo(self):
        self.client.force_authenticate(user=self.admin_user)
        logo = SimpleUploadedFile(
            "logo.png",
            b"\x89PNG\r\n\x1a\n" + (b"0" * (1024 * 1024)),
            content_type="image/png",
        )
        response = self.client.patch(
            "/api/app/school/settings/",
            data={
                "name": "Settings School",
                "logo": logo,
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.school.refresh_from_db()
        self.assertTrue(self.school.logo.name.endswith(".png"))

    def test_non_admin_cannot_update_school_name(self):
        self.client.force_authenticate(user=self.student_user)
        response = self.client.patch(
            "/api/app/school/settings/",
            data={"name": "Student Should Not Update"},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.school.refresh_from_db()
        self.assertEqual(self.school.name, "Settings School")

    @patch("users.app_views.send_mail", return_value=1)
    def test_school_admin_can_submit_support_ticket(self, send_mail_mock):
        self.client.force_authenticate(user=self.admin_user)
        attachment = SimpleUploadedFile("error.txt", b"Traceback details", content_type="text/plain")

        response = self.client.post(
            "/api/app/support-tickets/",
            data={
                "category": "technical_issue",
                "subject": "CBT page is not loading",
                "description": "Students receive a blank CBT screen after signing in.",
                "attachment": attachment,
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        ticket = SupportTicket.objects.get()
        self.assertEqual(ticket.school, self.school)
        self.assertEqual(ticket.submitted_by, self.admin_user)
        self.assertEqual(ticket.status, "open")
        self.assertTrue(ticket.attachment.name)
        send_mail_mock.assert_called_once()

    @override_settings(SCHOOLDOM_SUPPORT_EMAIL="support@schooldom.academy")
    @patch("users.app_views.send_mail", return_value=1)
    def test_public_contact_form_sends_email_to_support_inbox(self, send_mail_mock):
        response = self.client.post(
            "/api/auth/contact/",
            data={
                "name": "Jordan Smith",
                "email": "jordan@example.com",
                "message": "Please call me back about onboarding and migration.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        send_mail_mock.assert_called_once()
        args, kwargs = send_mail_mock.call_args
        self.assertIn("Schooldom contact from Jordan Smith", args[0])
        self.assertIn("jordan@example.com", args[1])
        self.assertIn("support@schooldom.academy", args[3])

    def test_school_settings_includes_support_tickets(self):
        SupportTicket.objects.create(
            school=self.school,
            submitted_by=self.admin_user,
            category="billing_issue",
            subject="Token balance question",
            description="We need help reconciling our activation token balance.",
            requester_email=self.admin_user.email,
        )

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/school/settings/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["support_tickets"]), 1)
        self.assertEqual(response.data["support_tickets"][0]["status"], "open")

    def test_non_admin_cannot_submit_support_ticket(self):
        self.client.force_authenticate(user=self.student_user)
        response = self.client.post(
            "/api/app/support-tickets/",
            data={
                "category": "general_inquiry",
                "subject": "Need help",
                "description": "I need help with the platform.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 403)


class SchoolSettingsTermSwitchClosesFinanceTests(TestCase):
    """An admin can also start a new term by hand from School Settings, not
    just via the automatic end_date-based transition - switching the active
    term that way must close the old term's finance too, the same
    close_term_finance step academic.models.check_and_advance_term_transition
    calls automatically. Merely correcting the current term's own dates
    (same name, same academic year) must not trigger it."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Term Switch School", schema_name="term_switch_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@termswitch.edu", password="AdminPass123", first_name="Admin", last_name="User",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.year = AcademicYear.objects.create(
            tenant=self.legacy_tenant, name="2026/2027",
            start_date=timezone.localdate() - timedelta(days=30), end_date=timezone.localdate() + timedelta(days=330), is_active=True,
        )
        self.old_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate() - timedelta(days=30), end_date=timezone.localdate() + timedelta(days=60),
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.student_user = User.objects.create_user(
            email="student@termswitch.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="TSW001", admission_number="ADM-TSW-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        # ClassFee's post_save signal fans this out to every student in the
        # class as a SchoolFee - the thing close_term_finance should carry
        # forward as arrears once First Term closes.
        self.class_fee = ClassFee.objects.create(
            school_class=self.school_class, title="First Term Tuition", amount=Decimal("40000.00"),
            due_date=timezone.localdate(), term=self.old_term, is_active=True,
        )

    def test_switching_the_active_term_in_settings_closes_the_old_terms_finance(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch("/api/app/school/settings/", {
            "term_name": "Second Term",
            "term_start_date": (timezone.localdate() + timedelta(days=61)).isoformat(),
            "term_end_date": (timezone.localdate() + timedelta(days=150)).isoformat(),
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)

        new_term = Term.objects.get(tenant=self.legacy_tenant, name="Second Term")
        self.old_term.refresh_from_db()
        self.assertFalse(self.old_term.is_active)
        self.assertTrue(new_term.is_active)

        self.class_fee.refresh_from_db()
        self.assertFalse(self.class_fee.is_active)

        arrears = SchoolFee.objects.get(student=self.student, term=new_term)
        self.assertEqual(arrears.amount, Decimal("40000.00"))
        self.assertTrue(arrears.auto_deduct)
        self.assertIn("First Term", arrears.title)

    def test_merely_editing_the_current_terms_dates_does_not_close_finance(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch("/api/app/school/settings/", {
            "term_name": "First Term",
            "term_start_date": self.old_term.start_date.isoformat(),
            "term_end_date": (self.old_term.end_date + timedelta(days=5)).isoformat(),
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)

        self.old_term.refresh_from_db()
        self.assertTrue(self.old_term.is_active)
        self.class_fee.refresh_from_db()
        self.assertTrue(self.class_fee.is_active)
        self.assertFalse(SchoolFee.objects.filter(student=self.student, title__icontains="Arrears").exists())


class ServiceAgreementAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Agreement School",
            schema_name="agreement_school_20260306",
            is_active=True,
            address="12 Ikorodu Road, Lagos",
        )
        self.admin_user = User.objects.create_user(
            email="admin@agreement.edu",
            password="AdminPass123",
            first_name="Admin",
            last_name="User",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.accountant_user = User.objects.create_user(
            email="accountant@agreement.edu",
            password="AccountantPass123",
            first_name="Accountant",
            last_name="User",
            role="accountant",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

    def _signature(self):
        return SimpleUploadedFile(
            "sig.png",
            b"GIF87a\x01\x00\x01\x00\x80\x01\x00\x00\x00\x00ccc,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;",
            content_type="image/png",
        )

    def _valid_payload(self, **overrides):
        payload = {
            "agreement_date": "2026-09-01",
            "school_legal_name": "Agreement School Ltd",
            "school_registered_address": "12 Ikorodu Road, Lagos",
            "representative_name": "Jane Doe",
            "representative_title": "Proprietor",
            "signature": self._signature(),
        }
        payload.update(overrides)
        return payload

    def test_get_returns_empty_history_and_school_prefill(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/legal/service-agreement/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["agreements"], [])
        self.assertEqual(response.data["school_prefill"]["name"], "Agreement School")
        self.assertEqual(response.data["school_prefill"]["address"], "12 Ikorodu Road, Lagos")

    def test_admin_can_save_agreement_with_defaults_and_receives_email(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post(
            "/api/app/legal/service-agreement/",
            data=self._valid_payload(),
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        agreement_data = response.data["agreement"]
        self.assertEqual(agreement_data["notice_days"], 14)
        self.assertEqual(agreement_data["cure_period_days"], 14)
        self.assertEqual(agreement_data["negotiation_days"], 30)
        self.assertTrue(agreement_data["signature_url"])
        self.assertTrue(agreement_data["document_url"])

        agreement = ServiceAgreement.objects.get(id=agreement_data["id"])
        self.assertEqual(agreement.school, self.school)
        self.assertEqual(agreement.submitted_by, self.admin_user)
        self.assertIsNotNone(agreement.support_notified_at)

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.school.name, mail.outbox[0].subject)

    def test_custom_day_values_are_saved(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post(
            "/api/app/legal/service-agreement/",
            data=self._valid_payload(notice_days="21", cure_period_days="10", negotiation_days="45"),
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["agreement"]["notice_days"], 21)
        self.assertEqual(response.data["agreement"]["cure_period_days"], 10)
        self.assertEqual(response.data["agreement"]["negotiation_days"], 45)

    def test_missing_signature_returns_400(self):
        self.client.force_authenticate(user=self.admin_user)
        payload = self._valid_payload()
        del payload["signature"]
        response = self.client.post("/api/app/legal/service-agreement/", data=payload, format="multipart")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ServiceAgreement.objects.exists())

    def test_missing_required_field_returns_400(self):
        self.client.force_authenticate(user=self.admin_user)
        payload = self._valid_payload()
        del payload["representative_name"]
        response = self.client.post("/api/app/legal/service-agreement/", data=payload, format="multipart")

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ServiceAgreement.objects.exists())

    def test_accountant_role_is_forbidden(self):
        self.client.force_authenticate(user=self.accountant_user)
        response = self.client.post(
            "/api/app/legal/service-agreement/",
            data=self._valid_payload(),
            format="multipart",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ServiceAgreement.objects.exists())

    def test_email_failure_does_not_block_save(self):
        # Uses a distinct agreement_date from other tests in this class - the
        # IdempotencyMiddleware caches successful POST responses per
        # (user, method, path, body) fingerprint for 10s, and Django's test
        # client uses a fixed multipart boundary, so an identical payload
        # posted by another test in the same run would return a cached
        # response here instead of actually hitting the view.
        self.client.force_authenticate(user=self.admin_user)
        with patch("django.core.mail.EmailMultiAlternatives.send", side_effect=Exception("smtp down")):
            response = self.client.post(
                "/api/app/legal/service-agreement/",
                data=self._valid_payload(agreement_date="2026-03-03"),
                format="multipart",
            )

        self.assertEqual(response.status_code, 201)
        agreement = ServiceAgreement.objects.get(id=response.data["agreement"]["id"])
        self.assertIsNone(agreement.support_notified_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_multiple_saves_are_kept_as_history_ordered_newest_first(self):
        self.client.force_authenticate(user=self.admin_user)
        self.client.post("/api/app/legal/service-agreement/", data=self._valid_payload(agreement_date="2026-01-10"), format="multipart")
        self.client.post("/api/app/legal/service-agreement/", data=self._valid_payload(agreement_date="2026-01-11"), format="multipart")

        response = self.client.get("/api/app/legal/service-agreement/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["agreements"]), 2)
        self.assertEqual(response.data["agreements"][0]["agreement_date"], date(2026, 1, 11))
        self.assertEqual(response.data["agreements"][1]["agreement_date"], date(2026, 1, 10))


class StudentsAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Student Upload School",
            schema_name="student_upload_school_20260306",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Student Upload School Legacy",
            slug="student_upload_school_20260306",
        )
        self.classroom = Class.objects.create(
            name="Grade 7",
            section="B",
            tenant=self.legacy_tenant,
        )
        self.admin_user = User.objects.create_user(
            email="admin@student-upload.edu",
            password="AdminPass123",
            first_name="Admin",
            last_name="Uploader",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.client.force_authenticate(user=self.admin_user)

    def test_create_student_auto_assigns_one_activation_token(self):
        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 5
        pool.save(update_fields=["balance", "updated_at"])

        response = self.client.post(
            "/api/app/students/create/",
            {
                "student_email": "tokened.student@student-upload.edu",
                "first_name": "Tokened",
                "last_name": "Student",
                "guardian_name": "Guardian",
                "guardian_phone": "08010000000",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
            },
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data["token_assigned"])
        self.assertEqual(response.data["token_message"], "")

        profile = StudentProfile.objects.get(user__email="tokened.student@student-upload.edu")
        credit = get_or_create_student_activation_credit(profile)
        self.assertTrue(credit.has_login_credit)

        pool.refresh_from_db()
        self.assertEqual(pool.balance, 4)

    def test_create_student_with_empty_pool_still_creates_student_but_flags_no_token(self):
        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 0
        pool.save(update_fields=["balance", "updated_at"])

        response = self.client.post(
            "/api/app/students/create/",
            {
                "student_email": "notoken.student@student-upload.edu",
                "first_name": "NoToken",
                "last_name": "Student",
                "guardian_name": "Guardian",
                "guardian_phone": "08010000001",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
            },
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(response.data["token_assigned"])
        self.assertIn("Insufficient", response.data["token_message"])

        # The student must still exist - an empty token pool is not a reason
        # to fail the whole registration.
        profile = StudentProfile.objects.get(user__email="notoken.student@student-upload.edu")
        credit = get_or_create_student_activation_credit(profile)
        self.assertFalse(credit.has_login_credit)

    def test_saving_an_existing_student_again_does_not_re_assign_a_token(self):
        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 5
        pool.save(update_fields=["balance", "updated_at"])

        payload = {
            "student_email": "repeat.student@student-upload.edu",
            "first_name": "Repeat",
            "last_name": "Student",
            "guardian_name": "Guardian",
            "guardian_phone": "08010000002",
            "student_password": "StudentPass123",
            "confirm_student_password": "StudentPass123",
        }
        first = self.client.post("/api/app/students/create/", payload)
        self.assertEqual(first.status_code, 201, first.data)
        self.assertTrue(first.data["token_assigned"])

        second = self.client.post("/api/app/students/create/", {**payload, "student_password": "", "confirm_student_password": ""})
        self.assertEqual(second.status_code, 201, second.data)
        self.assertFalse(second.data["token_assigned"])
        self.assertEqual(second.data["token_message"], "")

        pool.refresh_from_db()
        self.assertEqual(pool.balance, 4)  # only decremented once, not twice

    def test_create_student_accepts_profile_picture_and_returns_visible_media_url(self):
        image_content = (
            b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
            b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
            b"\x00\x02\x02D\x01\x00;"
        )
        image = SimpleUploadedFile("student.gif", image_content, content_type="image/gif")

        response = self.client.post(
            "/api/app/students/create/",
            data={
                "student_email": "photo.student@student-upload.edu",
                "first_name": "Photo",
                "last_name": "Student",
                "guardian_name": "Guardian Photo",
                "guardian_phone": "+15550006666",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "class_id": self.classroom.id,
                "profile_picture": image,
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertIn("/media/profiles/", response.data["student"]["profile_picture"])

        profile = StudentProfile.objects.get(user__email="photo.student@student-upload.edu")
        self.assertEqual(profile.current_class, self.classroom)
        self.assertTrue(bool(profile.user.profile_picture))
        self.assertTrue(profile.user.profile_picture.storage.exists(profile.user.profile_picture.name))
        self.assertTrue(profile.user.check_password("StudentPass123"))

    def test_database_import_image_creates_student_from_filename(self):
        image_content = (
            b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
            b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
            b"\x00\x02\x02D\x01\x00;"
        )
        image = SimpleUploadedFile("Janet Jackson.gif", image_content, content_type="image/gif")

        response = self.client.post(
            "/api/app/database-imports/",
            data={
                "import_type": "students",
                "link_key": "filename",
                "file": image,
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"], response.data)
        self.assertIn("1 student image import", response.data["message"])

        profile = StudentProfile.objects.get(user__email__iexact="janet-jackson@student-upload-school-20260306.imported.local")
        self.assertEqual(profile.user.first_name, "Janet")
        self.assertEqual(profile.user.last_name, "Jackson")
        self.assertTrue(bool(profile.user.profile_picture))
        self.assertTrue(profile.user.check_password("StudentPass123"))

    def test_database_import_accepts_multiple_student_image_files(self):
        image_content = (
            b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
            b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
            b"\x00\x02\x02D\x01\x00;"
        )
        first = SimpleUploadedFile("Mary Stone.gif", image_content, content_type="image/gif")
        second = SimpleUploadedFile("Paul Green.gif", image_content, content_type="image/gif")

        response = self.client.post(
            "/api/app/database-imports/",
            data={
                "import_type": "students",
                "link_key": "filename",
                "file": [first, second],
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"], response.data)
        self.assertEqual(len(response.data["jobs"]), 2)
        self.assertTrue(StudentProfile.objects.filter(user__first_name="Mary", user__last_name="Stone").exists())
        self.assertTrue(StudentProfile.objects.filter(user__first_name="Paul", user__last_name="Green").exists())

    def test_update_student_profile_api_updates_user_and_profile(self):
        student_user = User.objects.create_user(
            email="update.student@student-upload.edu",
            password="StudentPass123",
            first_name="Old",
            last_name="Name",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-UPD-1",
            admission_number="ADM-UPD-1",
            admission_date=timezone.now().date(),
            guardian_name="Old Guardian",
            guardian_phone="+15550001111",
            guardian_relation="Parent",
        )

        response = self.client.patch(
            f"/api/app/students/{profile.id}/",
            data={
                "first_name": "Updated",
                "last_name": "Student",
                "phone": "+15551112222",
                "guardian_name": "Updated Guardian",
                "guardian_phone": "+15553334444",
                "class_id": self.classroom.id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        profile.refresh_from_db()
        student_user.refresh_from_db()
        self.assertEqual(student_user.first_name, "Updated")
        self.assertEqual(student_user.last_name, "Student")
        self.assertEqual(student_user.phone, "+15551112222")
        self.assertEqual(profile.guardian_name, "Updated Guardian")
        self.assertEqual(profile.guardian_phone, "+15553334444")
        self.assertEqual(profile.current_class, self.classroom)

    def test_delete_student_api_removes_profile_and_user(self):
        student_user = User.objects.create_user(
            email="delete.student@student-upload.edu",
            password="StudentPass123",
            first_name="Delete",
            last_name="Me",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-DEL-1",
            admission_number="ADM-DEL-1",
            admission_date=timezone.now().date(),
            guardian_name="Delete Guardian",
            guardian_phone="+15556667777",
            guardian_relation="Parent",
        )

        response = self.client.delete(f"/api/app/students/{profile.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertFalse(StudentProfile.objects.filter(id=profile.id).exists())
        self.assertFalse(User.objects.filter(id=student_user.id).exists())

    def test_create_student_requires_password_for_new_student(self):
        response = self.client.post(
            "/api/app/students/create/",
            data={
                "student_email": "nopassword@student-upload.edu",
                "first_name": "No",
                "last_name": "Password",
                "guardian_name": "Guardian",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("student_password is required", response.data["message"])
        self.assertFalse(User.objects.filter(email="nopassword@student-upload.edu").exists())

    def test_create_student_persists_explicit_subject_ids(self):
        further_maths = Subject.objects.create(name="Further Maths", code="FMATH", tenant=self.legacy_tenant)

        response = self.client.post(
            "/api/app/students/create/",
            data={
                "student_email": "explicit.subjects@student-upload.edu",
                "first_name": "Explicit",
                "last_name": "Student",
                "guardian_name": "Guardian",
                "guardian_phone": "08010000002",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "class_id": self.classroom.id,
                "subject_ids": [further_maths.id],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        profile = StudentProfile.objects.get(user__email="explicit.subjects@student-upload.edu")
        self.assertEqual(list(profile.subjects.values_list("id", flat=True)), [further_maths.id])
        self.assertIn(further_maths.id, response.data["student"]["subject_ids"])

    def test_create_student_without_subject_ids_defaults_to_class_subjects(self):
        further_maths = Subject.objects.create(name="Further Maths", code="FMATH-DEF", tenant=self.legacy_tenant)
        self.classroom.subjects.add(further_maths)

        response = self.client.post(
            "/api/app/students/create/",
            data={
                "student_email": "default.subjects@student-upload.edu",
                "first_name": "Default",
                "last_name": "Student",
                "guardian_name": "Guardian",
                "guardian_phone": "08010000003",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "class_id": self.classroom.id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        profile = StudentProfile.objects.get(user__email="default.subjects@student-upload.edu")
        self.assertEqual(list(profile.subjects.values_list("id", flat=True)), [further_maths.id])

    def test_editing_a_student_updates_subject_ids(self):
        further_maths = Subject.objects.create(name="Further Maths", code="FMATH2", tenant=self.legacy_tenant)
        student_user = User.objects.create_user(
            email="edit.subjects@student-upload.edu",
            password="StudentPass123",
            first_name="Edit",
            last_name="Subjects",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-EXCL-1",
            admission_number="ADM-EXCL-1",
            admission_date=timezone.now().date(),
            guardian_name="Guardian",
            guardian_phone="+15550002222",
            guardian_relation="Parent",
            current_class=self.classroom,
        )

        response = self.client.patch(
            f"/api/app/students/{profile.id}/",
            data={"subject_ids": [further_maths.id]},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        profile.refresh_from_db()
        self.assertEqual(list(profile.subjects.values_list("id", flat=True)), [further_maths.id])

        # Clearing it back out (an empty list, not omitting the field) must remove it again.
        response = self.client.patch(
            f"/api/app/students/{profile.id}/",
            data={"subject_ids": []},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        profile.refresh_from_db()
        self.assertEqual(list(profile.subjects.all()), [])


class StudentSubjectExclusionDashboardTests(TestCase):
    """A student's own subjects list is the sole authority on what they take,
    regardless of their class: an exam for a subject not on that list should
    disappear from their dashboard and be blocked at start, even though a
    classmate who does have it still sees and can take it. See
    StudentProfile.effective_subjects."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()  # IdempotencyMiddleware replays an identical POST made within 10 seconds

        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Exclusion School",
            schema_name="exclusion_school_20261223",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Exclusion School Legacy",
            slug="exclusion_school_20261223",
        )
        self.classroom = Class.objects.create(name="SS2", section="Science", tenant=self.legacy_tenant)
        self.further_maths = Subject.objects.create(name="Further Maths", code="FMATH3", tenant=self.legacy_tenant)
        self.classroom.subjects.add(self.further_maths)

        self.admin_user = User.objects.create_user(
            email="admin@exclusion-school.edu",
            password="AdminPass123",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        self.excluded_student_user = User.objects.create_user(
            email="excluded@exclusion-school.edu",
            password="StudentPass123",
            first_name="Excluded",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.excluded_profile = StudentProfile.objects.create(
            user=self.excluded_student_user,
            student_id="STU-EXCL-DASH-1",
            admission_number="ADM-EXCL-DASH-1",
            admission_date=timezone.now().date(),
            guardian_name="Guardian",
            guardian_phone="+15550003333",
            guardian_relation="Parent",
            current_class=self.classroom,
        )
        # Deliberately not given Further Maths, even though their class offers
        # it - their own subjects list is what counts, not the class's.

        self.classmate_user = User.objects.create_user(
            email="classmate@exclusion-school.edu",
            password="StudentPass123",
            first_name="Class",
            last_name="Mate",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.classmate_profile = StudentProfile.objects.create(
            user=self.classmate_user,
            student_id="STU-EXCL-DASH-2",
            admission_number="ADM-EXCL-DASH-2",
            admission_date=timezone.now().date(),
            guardian_name="Guardian",
            guardian_phone="+15550004444",
            guardian_relation="Parent",
            current_class=self.classroom,
        )
        self.classmate_profile.subjects.add(self.further_maths)

        start = timezone.now() - timedelta(minutes=5)
        self.exam = Exam.objects.create(
            title="Further Maths Test",
            subject=self.further_maths,
            class_group=self.classroom,
            teacher=self.admin_user,
            start_date=start,
            end_date=start + timedelta(hours=1),
            duration_minutes=60,
            tenant=self.legacy_tenant,
            is_published=True,
        )

    def test_excluded_student_does_not_see_the_exam_but_classmate_does(self):
        self.client.force_authenticate(user=self.excluded_student_user)
        response = self.client.get("/api/app/student/dashboard/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.exam.id, [item["id"] for item in response.data["upcoming_exams"]])

        self.client.force_authenticate(user=self.classmate_user)
        response = self.client.get("/api/app/student/dashboard/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.exam.id, [item["id"] for item in response.data["upcoming_exams"]])

    def test_excluded_student_is_blocked_from_starting_the_exam(self):
        from django.urls import reverse

        self.client.force_authenticate(user=self.excluded_student_user)
        response = self.client.post(reverse("exams:start_exam", args=[self.exam.id]), {}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(ExamAttempt.objects.filter(exam=self.exam, student=self.excluded_student_user).exists())

    def test_an_explicit_enrollment_overrides_the_exclusion(self):
        from django.urls import reverse

        from licensing.models import CBTLicense

        CBTLicense.objects.create(
            key="EXCL-DASH-TEST-LICENSE",
            school=self.school,
            status=CBTLicense.STATUS_ACTIVE,
            activated_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=30),
        )

        enrollment = StudentEnrollment.objects.create(
            school=self.school,
            student=self.excluded_profile,
            created_by=self.admin_user,
        )
        enrollment.exams.add(self.exam)

        self.client.force_authenticate(user=self.excluded_student_user)
        response = self.client.get("/api/app/student/dashboard/")
        self.assertIn(self.exam.id, [item["id"] for item in response.data["upcoming_exams"]])

        response = self.client.post(reverse("exams:start_exam", args=[self.exam.id]), {}, format="json")
        self.assertEqual(response.status_code, 201, response.data)


class AttendanceAndPromptTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Attendance School",
            schema_name="attendance_school_20260307",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Attendance School Legacy",
            slug="attendance_school_20260307",
        )
        self.classroom = Class.objects.create(
            name="Grade 8",
            section="C",
            tenant=self.legacy_tenant,
        )
        self.student_user = User.objects.create_user(
            email="attendance@student.edu",
            password="StudentPass123",
            first_name="Learner",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=self.student_user,
            student_id="STU-ATT-1",
            admission_number="ADM-ATT-1",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Lead",
            guardian_phone="+15550009999",
            guardian_relation="Parent",
            current_class=self.classroom,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@attendance.edu",
            password="TeacherPass123",
            first_name="Casey",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.teacher_profile = TeacherProfile.objects.create(
            user=self.teacher_user,
            employee_id="TCH-ATT-1",
            qualification="M.Ed",
            specialization="General Studies",
            years_of_experience=5,
            hire_date=timezone.now().date(),
            employment_type="full_time",
            emergency_contact_name="Assistant Lead",
            emergency_contact_phone="+15550008888",
            emergency_contact_relation="Sibling",
        )
        self.teacher_profile.assigned_classes.add(self.classroom)
        self.subject = Subject.objects.create(
            name="Science",
            code="SCI",
            tenant=self.legacy_tenant,
        )
        start = timezone.now() + timedelta(days=2)
        self.exam = Exam.objects.create(
            title="Attendance Lesson Quiz",
            subject=self.subject,
            class_group=self.classroom,
            teacher=self.teacher_user,
            start_date=start,
            end_date=start + timedelta(hours=1),
            duration_minutes=45,
            tenant=self.legacy_tenant,
            is_published=True,
        )

    def test_teacher_class_students_only_returns_assigned_class_students(self):
        other_class = Class.objects.create(name="Grade 9", section="A", tenant=self.legacy_tenant)
        other_student_user = User.objects.create_user(
            email="other.attendance@student.edu",
            password="StudentPass123",
            first_name="Other",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=other_student_user,
            student_id="STU-ATT-2",
            admission_number="ADM-ATT-2",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Two",
            guardian_phone="+15550007777",
            guardian_relation="Parent",
            current_class=other_class,
        )

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/attendance/class-students/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["student_id"] for item in response.data["students"]], ["STU-ATT-1"])
        self.assertEqual([item["id"] for item in response.data["classes"]], [self.classroom.id])

    def test_teacher_cannot_mark_unassigned_class_attendance(self):
        other_class = Class.objects.create(name="Grade 9", section="B", tenant=self.legacy_tenant)
        other_student_user = User.objects.create_user(
            email="blocked.attendance@student.edu",
            password="StudentPass123",
            first_name="Blocked",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=other_student_user,
            student_id="STU-ATT-3",
            admission_number="ADM-ATT-3",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Three",
            guardian_phone="+15550006666",
            guardian_relation="Parent",
            current_class=other_class,
        )

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={
                "student_id": "STU-ATT-3",
                "class_id": other_class.id,
                "status": "present",
                "location": {"latitude": 6.5243793, "longitude": 3.3792057, "accuracy": 12.5},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(AttendanceRecord.objects.filter(student=other_student_user).exists())

    def test_teacher_can_mark_attendance_without_geo_location(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "class_id": self.classroom.id, "status": "present"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertEqual(record.status, "present")
        self.assertIsNone(record.latitude)
        self.assertIsNone(record.longitude)

    def test_teacher_can_mark_assigned_class_attendance(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={
                "student_id": "STU-ATT-1",
                "class_id": self.classroom.id,
                "status": "present",
                "location": {
                    "latitude": 6.5243793,
                    "longitude": 3.3792057,
                    "accuracy": 12.5,
                    "address": "Lagos, Nigeria",
                    "device_info": "Test browser",
                },
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertEqual(record.status, "present")
        self.assertEqual(record.class_group, self.classroom)
        self.assertEqual(record.noted_by, self.teacher_user)
        self.assertEqual(str(record.latitude), "6.5243793")
        self.assertEqual(str(record.longitude), "3.3792057")
        self.assertEqual(record.location_address, "Lagos, Nigeria")

    def test_teacher_cannot_mark_attendance_once_the_k12_term_has_ended(self):
        today = timezone.localdate()
        Term.objects.create(
            tenant=self.legacy_tenant, name="First Term",
            start_date=today - timedelta(days=120), end_date=today - timedelta(days=1), is_active=True,
        )

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "class_id": self.classroom.id, "status": "present"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_user, date=today).exists())

    def test_teacher_can_still_mark_attendance_while_a_term_covers_today(self):
        today = timezone.localdate()
        Term.objects.create(
            tenant=self.legacy_tenant, name="First Term",
            start_date=today - timedelta(days=30), end_date=today + timedelta(days=30), is_active=True,
        )

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "class_id": self.classroom.id, "status": "present"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(AttendanceRecord.objects.filter(student=self.student_user, date=today).exists())

    def test_record_attendance_clock_blocks_k12_clock_in_once_term_has_ended(self):
        """_record_attendance_clock is the one shared choke point behind
        every clock-based attendance path (RFID gate, FaceGate, the staff
        ID-card scan, and this teacher clock-action) - called directly here
        so the guard is proven for all of them, not just whichever caller
        happens to have its own earlier check too."""
        from users.app_views import AttendanceClockError, _record_attendance_clock

        today = timezone.localdate()
        Term.objects.create(
            tenant=self.legacy_tenant, name="First Term",
            start_date=today - timedelta(days=120), end_date=today - timedelta(days=1), is_active=True,
        )
        student_profile = StudentProfile.objects.get(user=self.student_user)
        location = {"latitude": None, "longitude": None, "accuracy": None, "address": "", "device_info": ""}

        with self.assertRaises(AttendanceClockError):
            _record_attendance_clock(
                student_user=self.student_user,
                student_profile=student_profile,
                tenant_obj=self.legacy_tenant,
                actor=self.teacher_user,
                location=location,
                attendance_date=today,
                requested_action="clock_in",
                school_name=self.school.name,
            )
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_user, date=today).exists())

    def test_teacher_id_card_scan_attendance_does_not_require_geo_location(self):
        student_profile = StudentProfile.objects.get(user=self.student_user)
        token = signing.dumps(
            {
                "tenant_id": str(self.school.id),
                "person_type": "student",
                "person_id": str(student_profile.id),
                "unique_id": student_profile.student_id,
            },
            salt=ID_CARD_SIGNING_SALT,
            compress=True,
        )

        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/id-cards/scan-attendance/",
            data={"token": token},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertEqual(record.status, "present")
        self.assertEqual(record.noted_by, self.teacher_user)
        self.assertIsNone(record.latitude)
        self.assertIsNone(record.longitude)

    # --- Clock in / clock out ------------------------------------------------

    def _id_card_token(self):
        student_profile = StudentProfile.objects.get(user=self.student_user)
        return signing.dumps(
            {
                "tenant_id": str(self.school.id),
                "person_type": "student",
                "person_id": str(student_profile.id),
                "unique_id": student_profile.student_id,
            },
            salt=ID_CARD_SIGNING_SALT,
            compress=True,
        )

    def _scan(self, token, **extra):
        return self.client.post(
            "/api/app/id-cards/scan-attendance/",
            data={"token": token, **extra},
            format="json",
        )

    def _backdate_clock_in(self, minutes=30):
        """Push clock-in back so the double-scan guard does not block a clock-out."""
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        record.clock_in_at = timezone.now() - timedelta(minutes=minutes)
        record.save(update_fields=["clock_in_at"])
        return record

    def test_first_scan_clocks_in_and_second_scan_clocks_out(self):
        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)

        first = self._scan(token)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data["action"], "clock_in")
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertIsNotNone(record.clock_in_at)
        self.assertIsNone(record.clock_out_at)

        self._backdate_clock_in()
        second = self._scan(token)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.data["action"], "clock_out")
        record.refresh_from_db()
        self.assertIsNotNone(record.clock_out_at)
        self.assertEqual(record.clock_out_recorded_by, self.teacher_user)
        self.assertGreater(record.hours_on_site, 0)

    def test_accidental_double_scan_does_not_clock_the_student_straight_out(self):
        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)
        self._scan(token)

        immediate = self._scan(token)
        self.assertEqual(immediate.status_code, 400)
        self.assertIn("just clocked in", immediate.data["message"])
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertIsNone(record.clock_out_at)

    def test_scanning_again_after_clocking_out_is_rejected(self):
        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)
        self._scan(token)
        self._backdate_clock_in()
        self._scan(token)

        third = self._scan(token)
        self.assertEqual(third.status_code, 400)
        self.assertIn("already clocked out", third.data["message"])

    def test_clock_out_before_clocking_in_is_rejected(self):
        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)

        response = self._scan(token, action="clock_out")
        self.assertEqual(response.status_code, 400)
        self.assertIn("has not clocked in", response.data["message"])
        self.assertFalse(AttendanceRecord.objects.filter(student=self.student_user).exists())

    def test_explicit_clock_in_mode_never_clocks_a_student_out(self):
        """A dedicated entry-gate scanner must not send anyone home."""
        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)
        self._scan(token, action="clock_in")
        self._backdate_clock_in()

        again = self._scan(token, action="clock_in")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.data["action"], "clock_in")
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertIsNone(record.clock_out_at)

    def test_teacher_can_clock_a_student_out_manually(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "status": "present"},
            format="json",
        )
        self._backdate_clock_in()

        response = self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "action": "clock_out"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["action"], "clock_out")
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertIsNotNone(record.clock_out_at)

    def test_marking_present_records_arrival_but_marking_absent_does_not(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "status": "present"},
            format="json",
        )
        record = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertIsNotNone(record.clock_in_at)

        self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "status": "absent"},
            format="json",
        )
        record.refresh_from_db()
        self.assertEqual(record.status, "absent")

        AttendanceRecord.objects.filter(pk=record.pk).delete()
        self.client.post(
            "/api/app/attendance/teacher-mark/",
            data={"student_id": "STU-ATT-1", "status": "absent"},
            format="json",
        )
        fresh = AttendanceRecord.objects.get(student=self.student_user, date=timezone.localdate())
        self.assertIsNone(fresh.clock_in_at)

    def test_parent_sms_says_arrived_or_left_rather_than_marked_present(self):
        from users.app_views import _attendance_sms_text

        now = timezone.now()
        arrival = _attendance_sms_text(
            "Ada Obi", "Sunrise Academy", "present", timezone.localdate(), "clock_in", now
        )
        departure = _attendance_sms_text(
            "Ada Obi", "Sunrise Academy", "present", timezone.localdate(), "clock_out", now
        )
        self.assertIn("arrived at school at Sunrise Academy", arrival)
        self.assertIn("left school at Sunrise Academy", departure)

        # Absence has no clock time, so it keeps the original wording.
        absence = _attendance_sms_text(
            "Ada Obi", "Sunrise Academy", "absent", timezone.localdate(), "status", None
        )
        self.assertIn("marked ABSENT", absence)

    def test_clock_events_notify_parents_on_both_directions(self):
        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)

        with patch("users.app_views._notify_parents_on_attendance") as notify:
            self._scan(token)
            self._backdate_clock_in()
            self._scan(token)

        events = [call.kwargs.get("event") for call in notify.call_args_list]
        self.assertEqual(events, ["clock_in", "clock_out"])

    class _ImmediateThread:
        """Stands in for threading.Thread so a wallet-billed SMS send (fired
        on a background thread so attendance itself stays instant) runs
        synchronously within the test instead of racing the assertions."""

        def __init__(self, target=None, args=(), kwargs=None, daemon=None):
            self._target, self._args, self._kwargs = target, args, kwargs or {}

        def start(self):
            self._target(*self._args, **self._kwargs)

    def test_id_card_scan_bills_school_wallet_for_parent_sms_when_no_kids_monitor(self):
        """The web tap/scan flow (a teacher scanning a student's ID card) has
        no Kids Monitor subscription on this student, so the fallback added
        for this should bill the school's own SMS wallet for one attendance
        text rather than silently sending nothing - see
        users.app_views._send_wallet_billed_attendance_sms."""
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)

        with patch("finance.services._dispatch_wallet_sms") as mock_send, \
                patch("users.app_views.threading.Thread", self._ImmediateThread):
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            response = self._scan(token)

        self.assertEqual(response.status_code, 200)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)
        log = SmsMessageLog.objects.get(category=SmsMessageLog.ATTENDANCE)
        self.assertEqual(log.recipient_phone, "+15550009999")
        self.assertEqual(log.tenant_id, self.school.id)

    def test_id_card_scan_bills_wallet_even_when_kids_monitor_is_active(self):
        """A parent's Kids Monitor subscription used to make this text free
        instead of wallet-billed - it no longer does (see
        _notify_parents_on_attendance). The school's wallet is billed for
        this attendance SMS regardless of Kids Monitor coverage, same as for
        a family with no subscription at all."""
        parent_user = User.objects.create_user(
            email="parent@attendance.edu",
            password="ParentPass123",
            first_name="Guardian",
            last_name="Lead",
            role="parent",
            tenant=self.school,
            is_active=True,
            is_verified=True,
            phone="+15550001234",
        )
        parent_profile = ParentProfile.objects.create(user=parent_user)
        parent_profile.children.add(StudentProfile.objects.get(user=self.student_user))
        activate_kids_monitor_subscription(parent_profile, self.school, reference="km-attendance-test")

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)

        with patch("finance.services._dispatch_wallet_sms") as mock_send, \
                patch("users.app_views.threading.Thread", self._ImmediateThread):
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            response = self._scan(token)

        self.assertEqual(response.status_code, 200)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)
        log = SmsMessageLog.objects.get(category=SmsMessageLog.ATTENDANCE)
        self.assertEqual(log.recipient_phone, "+15550009999")

    def test_premium_schoolgate_school_attendance_sms_is_never_wallet_charged(self):
        """A premium SchoolGate school's termly fee already funds this text
        (see _bundle_kids_monitor_for_schoolgate_premium) - but a parent added
        after that bundling run has no Kids Monitor subscription yet either,
        so without this exemption the wallet fallback would wrongly bill a
        plan that's supposed to be free. The text must still go out - just
        never debited."""
        self.school.product = SchoolTenant.PRODUCT_SCHOOLGATE
        self.school.subscription_tier = "premium"
        self.school.save(update_fields=["product", "subscription_tier"])

        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        token = self._id_card_token()
        self.client.force_authenticate(user=self.teacher_user)

        with patch("finance.services._dispatch_wallet_sms") as mock_send, \
                patch("users.app_views.threading.Thread", self._ImmediateThread):
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            response = self._scan(token)

        self.assertEqual(response.status_code, 200)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 10)
        log = SmsMessageLog.objects.get(category=SmsMessageLog.ATTENDANCE)
        self.assertEqual(log.credits_charged, 0)
        self.assertEqual(log.delivery_status, SmsMessageLog.SENT)

    def test_teacher_manual_mark_bills_school_wallet_for_parent_sms_when_no_kids_monitor(self):
        """teacher-mark with no clock action (a plain present/absent/late
        status set) used to never pass `school=` to _notify_parents_on_attendance
        at all, so this student's guardian - no Kids Monitor subscription -
        never got the wallet-billed fallback every other attendance-marking
        path already gets. Covers the fix wiring that through."""
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        self.client.force_authenticate(user=self.teacher_user)

        with patch("finance.services._dispatch_wallet_sms") as mock_send, \
                patch("users.app_views.threading.Thread", self._ImmediateThread):
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            response = self.client.post(
                "/api/app/attendance/teacher-mark/",
                data={"student_id": "STU-ATT-1", "status": "present"},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 9)
        log = SmsMessageLog.objects.get(category=SmsMessageLog.ATTENDANCE)
        self.assertEqual(log.recipient_phone, "+15550009999")

    def test_marking_absent_never_sends_a_parent_sms(self):
        """Absent is the one status that must never text a parent, and must
        never bill the wallet either - see
        users.app_views._notify_parents_on_attendance."""
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 10
        wallet.save(update_fields=["balance", "updated_at"])

        self.client.force_authenticate(user=self.teacher_user)

        with patch("finance.services._dispatch_wallet_sms") as mock_send, \
                patch("users.app_views.threading.Thread", self._ImmediateThread):
            mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
            response = self.client.post(
                "/api/app/attendance/teacher-mark/",
                data={"student_id": "STU-ATT-1", "status": "absent"},
                format="json",
            )

        self.assertEqual(response.status_code, 200)
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, 10)
        mock_send.assert_not_called()
        self.assertFalse(SmsMessageLog.objects.filter(category=SmsMessageLog.ATTENDANCE).exists())

    def test_performance_heatmap_loads_with_attendance_records_present(self):
        """The heatmap selects AttendanceRecord, so it breaks the moment that
        table's columns and the model disagree - which is what an unapplied
        migration looks like in production."""
        AttendanceRecord.objects.create(
            student=self.student_user,
            class_group=self.classroom,
            date=timezone.localdate(),
            status="present",
            clock_in_at=timezone.now(),
            tenant=self.legacy_tenant,
        )
        admin_user = User.objects.create_user(
            email="heatmap.admin@attendance.edu",
            password="AdminPass123",
            first_name="Hana",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        self.client.force_authenticate(user=admin_user)
        response = self.client.get("/api/app/performance-heatmap/")

        self.assertEqual(response.status_code, 200, getattr(response, "data", response))

    def test_an_accountant_can_view_performance_analytics_too(self):
        """Added to the accountant's own nav alongside SMS Wallet, the Student
        Directory and Settings - viewing only, no other admin power."""
        accountant = User.objects.create_user(
            email="heatmap.accountant@attendance.edu", password="AccountantPass123",
            role="accountant", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=accountant)
        response = self.client.get("/api/app/performance-heatmap/")
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))

    def test_a_teacher_still_cannot_view_performance_analytics(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/performance-heatmap/")
        self.assertEqual(response.status_code, 403)

    def test_document_endpoints_do_not_consume_tokens(self):
        admin_user = User.objects.create_user(
            email="admin@attendance.edu",
            password="AdminPass123",
            first_name="Avery",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        transcript_student = StudentProfile.objects.create(
            user=User.objects.create_user(
                email="transcript@student.edu",
                password="StudentPass123",
                first_name="Transcript",
                last_name="Student",
                role="student",
                tenant=self.school,
                is_active=True,
                is_verified=True,
            ),
            student_id="STU-ATT-2",
            admission_number="ADM-ATT-2",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Two",
            guardian_phone="+15550007777",
            guardian_relation="Parent",
            current_class=self.classroom,
        )
        testimonial_class = Class.objects.create(name="SSS3", section="A", tenant=self.legacy_tenant)
        testimonial_student = StudentProfile.objects.create(
            user=User.objects.create_user(
                email="testimonial@student.edu",
                password="StudentPass123",
                first_name="Testimonial",
                last_name="Student",
                role="student",
                tenant=self.school,
                is_active=True,
                is_verified=True,
            ),
            student_id="STU-ATT-3",
            admission_number="ADM-ATT-3",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Three",
            guardian_phone="+15550006666",
            guardian_relation="Parent",
            current_class=testimonial_class,
        )

        self.client.force_authenticate(user=admin_user)

        transcript_response = self.client.get(
            f"/api/app/documents/transcripts/{transcript_student.id}/?generate=true"
        )
        self.assertEqual(transcript_response.status_code, 200)
        self.assertFalse(transcript_response.data["token_used"])
        self.assertEqual(transcript_response.data["tokens_used"], 0)

        testimonial_response = self.client.get(
            f"/api/app/documents/testimonials/{testimonial_student.id}/?generate=true"
        )
        self.assertEqual(testimonial_response.status_code, 200)
        self.assertFalse(testimonial_response.data["token_used"])
        self.assertEqual(testimonial_response.data["tokens_used"], 0)

        qr_response = self.client.get(
            f"/api/app/id-cards/qr/?person_type=student&person_id={transcript_student.id}&download=true"
        )
        self.assertEqual(qr_response.status_code, 200)
        self.assertEqual(qr_response.headers.get("X-Token-Used"), "0")
        self.assertEqual(qr_response.headers.get("X-Token-Message"), "ID card generated.")

    def test_testimonials_are_available_for_every_class_not_just_jss3_sss3(self):
        """Testimonials used to 400 outside JSS3/SSS3 - that restriction has been
        removed, so any class (this fixture's self.classroom is "Grade 8") must
        now be able to generate one, and the eligibility flag must say so."""
        admin_user = User.objects.create_user(
            email="admin@non-terminal-testimonial.edu",
            password="AdminPass123",
            first_name="Non",
            last_name="Terminal",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=User.objects.create_user(
                email="non-terminal@student.edu",
                password="StudentPass123",
                first_name="Junior",
                last_name="Student",
                role="student",
                tenant=self.school,
                is_active=True,
                is_verified=True,
            ),
            student_id="STU-ATT-4",
            admission_number="ADM-ATT-4",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Four",
            guardian_phone="+15550005555",
            guardian_relation="Parent",
            current_class=self.classroom,
        )

        self.client.force_authenticate(user=admin_user)

        documents_response = self.client.get("/api/app/documents/")
        self.assertEqual(documents_response.status_code, 200)
        student_payload = next(item for item in documents_response.data["students"] if item["id"] == str(student.id))
        self.assertTrue(student_payload["is_testimonial_eligible"])

        testimonial_response = self.client.get(f"/api/app/documents/testimonials/{student.id}/?generate=true")
        self.assertEqual(testimonial_response.status_code, 200)
        self.assertTrue(testimonial_response.data["success"])

    def test_student_cannot_mark_own_attendance(self):
        self.client.force_authenticate(user=self.student_user)
        response = self.client.post(
            "/api/app/attendance/mark/",
            data={"status": "present"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.data["success"])
        self.assertEqual(
            AttendanceRecord.objects.filter(student=self.student_user, date=timezone.localdate()).count(),
            0,
        )

    def test_student_can_answer_prompt(self):
        prompt = QuestionPrompt.objects.create(
            title="Daily Reflection",
            body="Share one highlight from today's lesson.",
            class_group=self.classroom,
            created_by=self.teacher_user,
            tenant=self.legacy_tenant,
        )
        self.client.force_authenticate(user=self.student_user)
        response = self.client.post(
            "/api/app/questions/answer/",
            data={"prompt_id": str(prompt.id), "response_text": "Learned about ecosystems."},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertTrue(
            QuestionResponse.objects.filter(prompt=prompt, student=self.student_user).exists()
        )

    def test_teacher_can_create_prompt_and_notify(self):
        self.client.force_authenticate(user=self.teacher_user)
        create_response = self.client.post(
            "/api/app/questions/create/",
            data={
                "title": "Weekly Poll",
                "body": "What topic should we revisit?",
                "class_id": self.classroom.id,
            },
            format="json",
        )
        self.assertEqual(create_response.status_code, 201)
        self.assertTrue(create_response.data["success"])
        self.assertEqual(create_response.data["prompt"]["class_name"], "Grade 8 - C")

        notify_response = self.client.post(
            f"/api/app/exams/{self.exam.id}/notify/",
            data={"message": "Don't forget the quiz tomorrow.", "subject": "Quiz reminder"},
            format="json",
        )
        self.assertEqual(notify_response.status_code, 200)
        self.assertTrue(notify_response.data["success"])
        self.assertEqual(notify_response.data["sent"], 1)
        self.assertTrue(
            InAppMessage.objects.filter(sender=self.teacher_user, recipient=self.student_user).exists()
        )


class AttendanceLogsAllStudentsTests(TestCase):
    """The Attendance Logs page used to require picking one student before it
    would show anything at all. student_id is now optional: with none given,
    student_attendance_logs returns every student's attendance instead,
    defaulting to today only unless a date range or class narrows it - see
    _student_attendance_logs_queryset. Picking one student still works
    exactly as before (full history unless narrowed)."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="All Students Log School",
            schema_name="all_students_log_school",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="All Students Log School Legacy",
            slug="all_students_log_school",
        )
        self.classroom = Class.objects.create(name="Grade 5", section="A", tenant=self.legacy_tenant)
        self.other_classroom = Class.objects.create(name="Grade 6", section="B", tenant=self.legacy_tenant)

        self.admin_user = User.objects.create_user(
            email="admin@allstudentslog.edu",
            password="AdminPass123",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        def _make_student(email, first_name, last_name, student_id, class_group):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name=first_name, last_name=last_name,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=timezone.now().date(), guardian_name="Guardian", guardian_phone="+15550001111",
                guardian_relation="Parent", current_class=class_group,
            )
            return user

        self.alice = _make_student("alice@allstudentslog.edu", "Alice", "Able", "STU-ALL-1", self.classroom)
        self.bob = _make_student("bob@allstudentslog.edu", "Bob", "Baker", "STU-ALL-2", self.other_classroom)

        self.today = timezone.localdate()
        self.yesterday = self.today - timedelta(days=1)
        AttendanceRecord.objects.create(
            student=self.alice, class_group=self.classroom, date=self.today, status="present", tenant=self.legacy_tenant,
        )
        AttendanceRecord.objects.create(
            student=self.bob, class_group=self.other_classroom, date=self.today, status="absent", tenant=self.legacy_tenant,
        )
        AttendanceRecord.objects.create(
            student=self.alice, class_group=self.classroom, date=self.yesterday, status="late", tenant=self.legacy_tenant,
        )

        other_school = SchoolTenant.objects.create(name="Other Log School", schema_name="other_log_school", is_active=True)
        other_legacy = Tenant.objects.create(name="Other Log School Legacy", slug="other_log_school")
        other_class = Class.objects.create(name="Grade 7", section="C", tenant=other_legacy)
        other_student = User.objects.create_user(
            email="carol@otherlogschool.edu", password="StudentPass123", role="student",
            tenant=other_school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=other_student, student_id="STU-OTHER-1", admission_number="ADM-OTHER-1",
            admission_date=timezone.now().date(), guardian_name="Guardian", guardian_phone="+15550002222",
            guardian_relation="Parent", current_class=other_class,
        )
        AttendanceRecord.objects.create(
            student=other_student, class_group=other_class, date=self.today, status="present", tenant=other_legacy,
        )

        self.client.force_authenticate(user=self.admin_user)

    def test_no_student_id_defaults_to_todays_records_for_every_student(self):
        response = self.client.get("/api/app/attendance/logs/students/")
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))
        names = {row["student_name"] for row in response.data["results"]}
        self.assertEqual(names, {"Able Alice", "Baker Bob"})
        self.assertEqual(response.data["count"], 2)

    def test_no_student_id_never_leaks_another_tenants_records(self):
        response = self.client.get("/api/app/attendance/logs/students/")
        self.assertEqual(response.status_code, 200)
        names = {row["student_name"] for row in response.data["results"]}
        self.assertNotIn("Carol", " ".join(names))

    def test_class_id_without_student_id_narrows_to_that_class(self):
        response = self.client.get(f"/api/app/attendance/logs/students/?class_id={self.classroom.id}")
        self.assertEqual(response.status_code, 200)
        names = {row["student_name"] for row in response.data["results"]}
        self.assertEqual(names, {"Able Alice"})

    def test_search_by_student_name_works_without_a_student_id(self):
        response = self.client.get("/api/app/attendance/logs/students/?search=Baker")
        self.assertEqual(response.status_code, 200)
        names = {row["student_name"] for row in response.data["results"]}
        self.assertEqual(names, {"Baker Bob"})

    def test_date_range_overrides_the_today_default_for_all_students(self):
        response = self.client.get(f"/api/app/attendance/logs/students/?start_date={self.yesterday}&end_date={self.yesterday}")
        self.assertEqual(response.status_code, 200)
        names = {row["student_name"] for row in response.data["results"]}
        self.assertEqual(names, {"Able Alice"})
        self.assertEqual(response.data["results"][0]["status"], "late")

    def test_picking_one_student_still_returns_full_history_not_just_today(self):
        response = self.client.get(f"/api/app/attendance/logs/students/?student_id={self.alice.id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 2)

    def test_a_teacher_cannot_view_the_all_students_log(self):
        teacher = User.objects.create_user(
            email="teacher@allstudentslog.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=teacher)
        response = self.client.get("/api/app/attendance/logs/students/")
        self.assertEqual(response.status_code, 403)


class InactiveStudentsAPITests(TestCase):
    """Flags active students with no present/late attendance in the last 14
    days, so an admin can review them for suspension - see
    users.app_views.inactive_students."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Inactive Students School",
            schema_name="inactive_students_school",
            is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(
            name="Inactive Students School Legacy",
            slug="inactive_students_school",
        )
        self.classroom = Class.objects.create(name="Grade 4", section="A", tenant=self.legacy_tenant)

        self.admin_user = User.objects.create_user(
            email="admin@inactivestudents.edu",
            password="AdminPass123",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        self.today = timezone.localdate()
        self.long_admitted = self.today - timedelta(days=60)

        def _make_student(email, first_name, last_name, student_id):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name=first_name, last_name=last_name,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            profile = StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=self.long_admitted, guardian_name="Guardian", guardian_phone="+15550003333",
                guardian_relation="Parent", current_class=self.classroom,
            )
            return user, profile

        self.stale_student, self.stale_profile = _make_student(
            "stale@inactivestudents.edu", "Stale", "Student", "STU-INACT-1"
        )
        self.never_seen_student, self.never_seen_profile = _make_student(
            "neverseen@inactivestudents.edu", "Never", "Seen", "STU-INACT-2"
        )
        self.recent_student, self.recent_profile = _make_student(
            "recent@inactivestudents.edu", "Recent", "Student", "STU-INACT-3"
        )

        AttendanceRecord.objects.create(
            student=self.stale_student, class_group=self.classroom,
            date=self.today - timedelta(days=20), status="present", tenant=self.legacy_tenant,
        )
        # Still inactive overall despite a recent "absent" mark - absent days
        # don't count as being active.
        AttendanceRecord.objects.create(
            student=self.stale_student, class_group=self.classroom,
            date=self.today - timedelta(days=1), status="absent", tenant=self.legacy_tenant,
        )
        AttendanceRecord.objects.create(
            student=self.recent_student, class_group=self.classroom,
            date=self.today - timedelta(days=2), status="present", tenant=self.legacy_tenant,
        )

        self.client.force_authenticate(user=self.admin_user)

    def test_lists_students_with_no_recent_present_or_late_record(self):
        response = self.client.get("/api/app/students/inactive/")
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))
        ids = {row["id"] for row in response.data["students"]}
        self.assertEqual(ids, {str(self.stale_profile.id), str(self.never_seen_profile.id)})

    @patch("users.app_views.send_automatic_inactivity_follow_up_sms")
    def test_loading_the_list_opportunistically_runs_the_automatic_follow_up_job(self, mock_run):
        # No confirmed Celery worker in production - this view load is what
        # actually guarantees the automatic follow-up SMS job runs.
        response = self.client.get("/api/app/students/inactive/")
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))
        mock_run.assert_called_once_with(self.school)

    @patch("users.app_views.send_automatic_inactivity_follow_up_sms")
    def test_a_failure_in_the_automatic_job_does_not_break_the_list(self, mock_run):
        mock_run.side_effect = RuntimeError("boom")
        response = self.client.get("/api/app/students/inactive/")
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))

    def test_never_seen_student_has_no_last_active_date(self):
        response = self.client.get("/api/app/students/inactive/")
        row = next(r for r in response.data["students"] if r["id"] == str(self.never_seen_profile.id))
        self.assertIsNone(row["last_active_date"])
        self.assertIsNone(row["days_inactive"])

    def test_recently_present_student_is_excluded(self):
        response = self.client.get("/api/app/students/inactive/")
        ids = {row["id"] for row in response.data["students"]}
        self.assertNotIn(str(self.recent_profile.id), ids)

    def test_newly_admitted_student_is_excluded_even_with_no_attendance(self):
        newly_admitted_user = User.objects.create_user(
            email="newbie@inactivestudents.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=newly_admitted_user, student_id="STU-INACT-4", admission_number="ADM-STU-INACT-4",
            admission_date=self.today - timedelta(days=3), guardian_name="Guardian",
            guardian_phone="+15550003334", guardian_relation="Parent", current_class=self.classroom,
        )
        response = self.client.get("/api/app/students/inactive/")
        names = {row["name"] for row in response.data["students"]}
        self.assertNotIn("Newbie", " ".join(names))

    def test_suspended_student_is_excluded(self):
        self.stale_student.is_active = False
        self.stale_student.save(update_fields=["is_active"])
        response = self.client.get("/api/app/students/inactive/")
        ids = {row["id"] for row in response.data["students"]}
        self.assertNotIn(str(self.stale_profile.id), ids)

    def test_a_teacher_cannot_view_inactive_students(self):
        teacher = User.objects.create_user(
            email="teacher@inactivestudents.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=teacher)
        response = self.client.get("/api/app/students/inactive/")
        self.assertEqual(response.status_code, 403)

    def test_admin_can_suspend_a_flagged_student_through_student_detail(self):
        response = self.client.patch(
            f"/api/app/students/{self.stale_profile.id}/", {"is_active": False}, format="json"
        )
        self.assertEqual(response.status_code, 200, getattr(response, "data", response))
        self.stale_student.refresh_from_db()
        self.assertFalse(self.stale_student.is_active)

    @patch("finance.services._dispatch_wallet_sms")
    def test_admin_can_send_a_follow_up_sms_to_an_inactive_students_guardian(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        wallet = get_or_create_sms_wallet(self.school)
        starting_balance = wallet.balance

        response = self.client.post(f"/api/app/students/inactive/{self.stale_profile.id}/follow-up-sms/")
        self.assertEqual(response.status_code, 201, getattr(response, "data", response))
        mock_send.assert_called_once()
        self.assertEqual(mock_send.call_args[0][0], normalize_phone_number(self.stale_profile.guardian_phone))
        self.assertIn(self.stale_student.get_full_name(), mock_send.call_args[0][1])
        wallet.refresh_from_db()
        self.assertEqual(wallet.balance, starting_balance - 1)
        log = SmsMessageLog.objects.get(category=SmsMessageLog.PARENT_ALERT)
        self.assertEqual(log.delivery_status, SmsMessageLog.SENT)
        self.assertEqual(log.created_by, self.admin_user)

    def test_follow_up_sms_fails_without_a_guardian_phone_on_file(self):
        self.stale_profile.guardian_phone = ""
        self.stale_profile.save(update_fields=["guardian_phone"])
        response = self.client.post(f"/api/app/students/inactive/{self.stale_profile.id}/follow-up-sms/")
        self.assertEqual(response.status_code, 400)

    def test_follow_up_sms_for_a_student_in_another_school_is_not_found(self):
        other_school = SchoolTenant.objects.create(name="Other School", schema_name="other_inactive_school")
        other_user = User.objects.create_user(
            email="other@inactivestudents.edu", password="StudentPass123", role="student",
            tenant=other_school, is_active=True, is_verified=True,
        )
        other_profile = StudentProfile.objects.create(
            user=other_user, student_id="STU-OTHER-1", admission_number="ADM-STU-OTHER-1",
            admission_date=self.long_admitted, guardian_name="Guardian", guardian_phone="+15550009999",
            guardian_relation="Parent",
        )
        response = self.client.post(f"/api/app/students/inactive/{other_profile.id}/follow-up-sms/")
        self.assertEqual(response.status_code, 404)

    def test_a_teacher_cannot_send_a_follow_up_sms(self):
        teacher = User.objects.create_user(
            email="teacher2@inactivestudents.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=teacher)
        response = self.client.post(f"/api/app/students/inactive/{self.stale_profile.id}/follow-up-sms/")
        self.assertEqual(response.status_code, 403)


class AutomaticInactivityFollowUpSmsTests(TestCase):
    """The daily job (users.app_views.send_automatic_inactivity_follow_up_sms,
    run via `manage.py send_inactive_student_follow_up_sms`) texts a guardian
    once a student has gone INACTIVITY_FOLLOW_UP_SMS_DAYS (14) with no
    present/late attendance, unless the admin has already suspended the
    account - and sends at most one SMS per inactivity streak."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Auto Follow Up School", schema_name="auto_follow_up_school", is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.classroom = Class.objects.create(name="Grade 5", section="A", tenant=self.legacy_tenant)
        self.today = timezone.localdate()
        self.long_admitted = self.today - timedelta(days=60)

        def _make_student(email, student_id, guardian_phone, *, active=True):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name="Auto", last_name="Student",
                role="student", tenant=self.school, is_active=active, is_verified=True,
            )
            profile = StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=self.long_admitted, guardian_name="Guardian", guardian_phone=guardian_phone,
                guardian_relation="Parent", current_class=self.classroom,
            )
            return user, profile

        self.stale_student, self.stale_profile = _make_student(
            "autostale@school.edu", "STU-AUTO-1", "+15550004441"
        )
        self.recent_student, self.recent_profile = _make_student(
            "autorecent@school.edu", "STU-AUTO-2", "+15550004442"
        )
        self.suspended_student, self.suspended_profile = _make_student(
            "autosuspended@school.edu", "STU-AUTO-3", "+15550004443", active=False
        )

        AttendanceRecord.objects.create(
            student=self.stale_student, class_group=self.classroom,
            date=self.today - timedelta(days=20), status="present", tenant=self.legacy_tenant,
        )
        AttendanceRecord.objects.create(
            student=self.recent_student, class_group=self.classroom,
            date=self.today - timedelta(days=13), status="present", tenant=self.legacy_tenant,
        )
        AttendanceRecord.objects.create(
            student=self.suspended_student, class_group=self.classroom,
            date=self.today - timedelta(days=20), status="present", tenant=self.legacy_tenant,
        )

    @patch("finance.services._dispatch_wallet_sms")
    def test_sends_sms_for_a_student_inactive_two_weeks_or_more(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_automatic_inactivity_follow_up_sms

        get_or_create_sms_wallet(self.school)
        sent = send_automatic_inactivity_follow_up_sms(self.school)
        self.assertEqual(sent, 1)
        mock_send.assert_called_once()
        self.assertEqual(mock_send.call_args[0][0], normalize_phone_number(self.stale_profile.guardian_phone))
        message = mock_send.call_args[0][1]
        self.assertIn("we hope all is well", message)
        self.assertIn("We are concerned. Kindly check in. Thank you.", message)
        self.assertIn(self.stale_student.get_full_name(), message)
        log = SmsMessageLog.objects.get(category=SmsMessageLog.PARENT_ALERT)
        self.assertEqual(log.delivery_status, SmsMessageLog.SENT)
        self.stale_profile.refresh_from_db()
        self.assertEqual(
            self.stale_profile.inactivity_follow_up_sms_sent_for, self.today - timedelta(days=20)
        )

    @patch("finance.services._dispatch_wallet_sms")
    def test_does_not_text_a_student_inactive_for_under_two_weeks(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_automatic_inactivity_follow_up_sms

        get_or_create_sms_wallet(self.school)
        sent = send_automatic_inactivity_follow_up_sms(self.school)
        recipients = [call.args[0] for call in mock_send.call_args_list]
        self.assertNotIn(normalize_phone_number(self.recent_profile.guardian_phone), recipients)

    @patch("finance.services._dispatch_wallet_sms")
    def test_does_not_text_a_suspended_students_guardian(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_automatic_inactivity_follow_up_sms

        get_or_create_sms_wallet(self.school)
        send_automatic_inactivity_follow_up_sms(self.school)
        recipients = [call.args[0] for call in mock_send.call_args_list]
        self.assertNotIn(normalize_phone_number(self.suspended_profile.guardian_phone), recipients)

    @patch("finance.services._dispatch_wallet_sms")
    def test_does_not_resend_within_the_same_inactivity_streak(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_automatic_inactivity_follow_up_sms

        get_or_create_sms_wallet(self.school)
        self.assertEqual(send_automatic_inactivity_follow_up_sms(self.school), 1)
        mock_send.reset_mock()
        self.assertEqual(send_automatic_inactivity_follow_up_sms(self.school), 0)
        mock_send.assert_not_called()

    @patch("finance.services._dispatch_wallet_sms")
    def test_sends_again_after_a_fresh_inactivity_streak(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_automatic_inactivity_follow_up_sms

        get_or_create_sms_wallet(self.school)
        self.assertEqual(send_automatic_inactivity_follow_up_sms(self.school), 1)
        mock_send.reset_mock()

        # The student shows up again, then goes quiet for a fresh stretch -
        # still past the two-week cutoff, but a different (more recent) last
        # attendance date, so it counts as a new streak.
        AttendanceRecord.objects.create(
            student=self.stale_student, class_group=self.classroom,
            date=self.today - timedelta(days=15), status="present", tenant=self.legacy_tenant,
        )
        self.stale_profile.refresh_from_db()
        self.assertEqual(send_automatic_inactivity_follow_up_sms(self.school), 1)
        mock_send.assert_called_once()

    @patch("finance.services._dispatch_wallet_sms")
    def test_sends_once_for_a_student_who_has_never_attended(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_automatic_inactivity_follow_up_sms

        AttendanceRecord.objects.filter(student=self.stale_student).delete()
        get_or_create_sms_wallet(self.school)
        self.assertEqual(send_automatic_inactivity_follow_up_sms(self.school), 1)
        message = mock_send.call_args[0][1]
        self.assertIn("this term", message)
        mock_send.reset_mock()
        self.assertEqual(send_automatic_inactivity_follow_up_sms(self.school), 0)
        mock_send.assert_not_called()

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_manual_follow_up_sms_also_counts_toward_the_same_streak(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_automatic_inactivity_follow_up_sms

        admin_user = User.objects.create_user(
            email="autoadmin@school.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        client = APIClient()
        client.force_authenticate(user=admin_user)
        get_or_create_sms_wallet(self.school)

        response = client.post(f"/api/app/students/inactive/{self.stale_profile.id}/follow-up-sms/")
        self.assertEqual(response.status_code, 201, getattr(response, "data", response))
        mock_send.reset_mock()

        self.assertEqual(send_automatic_inactivity_follow_up_sms(self.school), 0)
        mock_send.assert_not_called()


class ActivityDayParentReminderSmsTests(TestCase):
    """The daily job (users.app_views.send_activity_day_parent_reminders, run
    via `manage.py send_activity_day_reminders`) texts every distinct guardian
    phone once per school activity whose date (or date range) covers today -
    never twice for siblings sharing a phone, and never twice for the same
    activity even if the job runs again later that day."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Activity Reminder School", schema_name="activity_reminder_school", is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.classroom = Class.objects.create(name="Grade 4", section="A", tenant=self.legacy_tenant)
        self.today = timezone.localdate()

        def _make_student(email, student_id, guardian_phone, guardian_name="Guardian"):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name="Activity", last_name="Student",
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            return StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=self.today - timedelta(days=60), guardian_name=guardian_name,
                guardian_phone=guardian_phone, guardian_relation="Parent", current_class=self.classroom,
            )

        self.profile_a = _make_student("actparentA@school.edu", "STU-ACT-1", "+15550005551", "Mrs A")
        # Sibling sharing the same guardian phone as profile_a - must only be texted once.
        self.profile_b = _make_student("actparentB@school.edu", "STU-ACT-2", "+15550005551", "Mrs A")
        self.profile_c = _make_student("actparentC@school.edu", "STU-ACT-3", "+15550005553", "Mr C")

        from academic.models import SchoolActivityCalendar

        self.todays_activity = SchoolActivityCalendar.objects.create(
            tenant=self.legacy_tenant, title="Sports Day", month=self.today.month, year=self.today.year,
            activity_date=self.today,
        )
        self.future_activity = SchoolActivityCalendar.objects.create(
            tenant=self.legacy_tenant, title="Future Fair", month=self.today.month, year=self.today.year,
            activity_date=self.today + timedelta(days=5),
        )

    @patch("finance.services._dispatch_wallet_sms")
    def test_texts_each_distinct_guardian_once_for_todays_activity(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_activity_day_parent_reminders

        get_or_create_sms_wallet(self.school)
        sent = send_activity_day_parent_reminders(self.school)

        self.assertEqual(sent, 2)
        self.assertEqual(mock_send.call_count, 2)
        called_phones = {call_args[0][0] for call_args in mock_send.call_args_list}
        self.assertEqual(
            called_phones,
            {normalize_phone_number("+15550005551"), normalize_phone_number("+15550005553")},
        )
        sent_message = next(
            call_args[0][1] for call_args in mock_send.call_args_list
            if call_args[0][0] == normalize_phone_number("+15550005553")
        )
        self.assertIn("Sports Day", sent_message)
        self.assertIn(self.school.name, sent_message)
        self.assertIn("Mr C", sent_message)

    @patch("finance.services._dispatch_wallet_sms")
    def test_does_not_text_about_an_activity_that_has_not_started_yet(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_activity_day_parent_reminders

        get_or_create_sms_wallet(self.school)
        send_activity_day_parent_reminders(self.school)

        sent_messages = [call_args[0][1] for call_args in mock_send.call_args_list]
        self.assertFalse(any("Future Fair" in message for message in sent_messages))

    @patch("finance.services._dispatch_wallet_sms")
    def test_running_again_the_same_day_does_not_double_text(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from users.app_views import send_activity_day_parent_reminders

        get_or_create_sms_wallet(self.school)
        self.assertEqual(send_activity_day_parent_reminders(self.school), 2)
        mock_send.reset_mock()

        self.assertEqual(send_activity_day_parent_reminders(self.school), 0)
        mock_send.assert_not_called()

    @patch("finance.services._dispatch_wallet_sms")
    def test_a_oneoff_broadcast_sharing_the_reminder_log_blocks_the_daily_job_too(self, mock_send):
        """A one-off send (e.g. the Christmas broadcast) that logs its own
        ActivityReminderLog row for the same (tenant, title, date) must stop
        this daily job from texting parents about that same activity again."""
        from academic.models import ActivityReminderLog
        from users.app_views import send_activity_day_parent_reminders

        get_or_create_sms_wallet(self.school)
        ActivityReminderLog.objects.create(
            tenant=self.legacy_tenant, title="Sports Day", activity_date=self.today, recipients_sent=2,
        )

        sent = send_activity_day_parent_reminders(self.school)
        self.assertEqual(sent, 0)
        mock_send.assert_not_called()


class ActivitiesTodayDashboardBadgeTests(TestCase):
    """The admin and teacher dashboards surface a "happening today" badge
    for any SchoolActivityCalendar entry whose date (or date range) covers
    today (_activities_today_for_user) - the visual counterpart to the
    parent SMS sent by send_activity_day_parent_reminders. The student
    dashboard intentionally does not get this field."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Activity Badge School", schema_name="activity_badge_school", is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.today = timezone.localdate()

        self.admin_user = User.objects.create_user(
            email="admin@activity-badge.edu", password="AdminPass123", first_name="Alex", last_name="Admin",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@activity-badge.edu", password="TeacherPass123", first_name="Taylor", last_name="Teacher",
            role="teacher", tenant=self.school, is_active=True, is_verified=True,
        )
        TeacherProfile.objects.create(
            user=self.teacher_user, employee_id="TCH-BADGE-1", qualification="B.Ed",
            specialization="General", years_of_experience=3, hire_date=self.today,
            employment_type="full_time", emergency_contact_name="Guardian Contact",
            emergency_contact_phone="+15554443322", emergency_contact_relation="Sibling",
        )
        self.student_user = User.objects.create_user(
            email="student@activity-badge.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=self.student_user, student_id="STU-BADGE-1", admission_number="ADM-BADGE-1",
            admission_date=self.today - timedelta(days=60), guardian_name="Guardian",
            guardian_phone="+15550009999", guardian_relation="Parent",
        )

        from academic.models import SchoolActivityCalendar

        self.todays_activity = SchoolActivityCalendar.objects.create(
            tenant=self.legacy_tenant, title="Sports Day", month=self.today.month, year=self.today.year,
            activity_date=self.today, description="Annual inter-house sports competition.",
        )
        SchoolActivityCalendar.objects.create(
            tenant=self.legacy_tenant, title="Future Fair", month=self.today.month, year=self.today.year,
            activity_date=self.today + timedelta(days=5),
        )

    def test_admin_dashboard_lists_todays_activity(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/dashboard/")

        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in response.data["activities_today"]]
        self.assertEqual(titles, ["Sports Day"])
        self.assertEqual(response.data["activities_today"][0]["description"], "Annual inter-house sports competition.")

    def test_teacher_dashboard_lists_todays_activity(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/teacher/dashboard/")

        self.assertEqual(response.status_code, 200)
        titles = [item["title"] for item in response.data["activities_today"]]
        self.assertEqual(titles, ["Sports Day"])

    def test_activities_today_excludes_an_activity_that_has_not_started_yet(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/dashboard/")

        titles = [item["title"] for item in response.data["activities_today"]]
        self.assertNotIn("Future Fair", titles)

    def test_student_dashboard_has_no_activities_today_field(self):
        self.client.force_authenticate(user=self.student_user)
        response = self.client.get("/api/app/student/dashboard/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("activities_today", response.data)


class TeacherClassSubjectEligibilityTests(TestCase):
    """Lesson planning and grading must agree on which (class, subject)
    pairs a teacher can actually touch - assigned to the class AND teaching
    the subject, not either alone. Covers the fix for two real gaps: lesson
    planning used to offer classes/subjects as two unrelated dropdowns, and
    grading's eligibility check skipped the class-assignment check entirely
    once a teacher taught the subject anywhere in the school."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Eligibility School", schema_name="eligibility_school_20260909", is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)
        self.math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        self.english = Subject.objects.create(tenant=self.legacy_tenant, name="English", code="ENG")

        # class_a: teacher is assigned and it takes Math - fully eligible.
        self.class_a = Class.objects.create(name="Grade 8", section="A", tenant=self.legacy_tenant)
        self.class_a.subjects.set([self.math, self.english])
        # class_b: teacher teaches Math (elsewhere) but is NOT assigned here -
        # this is exactly the case the old grading check let through.
        self.class_b = Class.objects.create(name="Grade 9", section="A", tenant=self.legacy_tenant)
        self.class_b.subjects.set([self.math])
        # class_c: teacher IS assigned, but it only takes English, not Math.
        self.class_c = Class.objects.create(name="Grade 10", section="A", tenant=self.legacy_tenant)
        self.class_c.subjects.set([self.english])
        # class_d: teacher IS assigned, but no subjects configured on it yet -
        # must still be treated as eligible (the empty-Class.subjects fallback).
        self.class_d = Class.objects.create(name="Grade 11", section="A", tenant=self.legacy_tenant)

        self.teacher_user = User.objects.create_user(
            email="teacher@eligibility.edu", password="TeacherPass123", first_name="Tea", last_name="Cher",
            role="teacher", tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher_profile = TeacherProfile.objects.create(
            user=self.teacher_user, employee_id="TCH-ELIG-1", qualification="B.Ed", specialization="Mathematics",
            years_of_experience=4, hire_date=timezone.now().date(),
            emergency_contact_name="Contact", emergency_contact_phone="+15550001111", emergency_contact_relation="Sibling",
        )
        self.teacher_profile.subjects.set([self.math])
        self.teacher_profile.assigned_classes.set([self.class_a, self.class_c, self.class_d])

        self.student_user = User.objects.create_user(
            email="student@eligibility.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="STU-ELIG-1", admission_number="ADM-ELIG-1",
            admission_date=timezone.now().date(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.class_a,
        )
        self.student.subjects.set([self.math, self.english])

        self.client = APIClient()
        self.client.force_authenticate(user=self.teacher_user)

    # --- lesson planning: options are now a real intersection, not two lists ---

    def test_lesson_planning_class_options_exclude_class_missing_the_subject(self):
        response = self.client.get("/api/app/academic/planning/")
        self.assertEqual(response.status_code, 200)
        class_ids = {item["id"] for item in response.data["options"]["classes"]}
        # class_a (has Math) and class_d (no subjects configured yet, so
        # assignment alone is enough) should show; class_c (assigned but
        # English-only) should not, since the teacher only teaches Math.
        self.assertIn(self.class_a.id, class_ids)
        self.assertIn(self.class_d.id, class_ids)
        self.assertNotIn(self.class_c.id, class_ids)
        self.assertNotIn(self.class_b.id, class_ids)  # not assigned at all

    def test_lesson_planning_returns_students_for_a_valid_class_subject_pair(self):
        response = self.client.get(
            f"/api/app/academic/planning/?class_id={self.class_a.id}&subject_id={self.math.id}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([s["student_id"] for s in response.data["students"]], ["STU-ELIG-1"])

    def test_lesson_planning_returns_no_students_for_an_ineligible_pair(self):
        # Assigned to class_c, but doesn't teach Math there (class_c has no Math).
        response = self.client.get(
            f"/api/app/academic/planning/?class_id={self.class_c.id}&subject_id={self.math.id}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["students"], [])

    def test_lesson_plan_file_upload_and_preserved_on_text_only_resave(self):
        upload = SimpleUploadedFile("scheme.pdf", b"%PDF-1.4 fake content", content_type="application/pdf")
        create_response = self.client.post(
            "/api/app/academic/planning/",
            {
                "class_id": self.class_a.id, "subject_id": self.math.id, "week_number": 1,
                "title": "Fractions", "attachment": upload,
            },
        )
        self.assertEqual(create_response.status_code, 201)
        self.assertTrue(create_response.data["lesson_plan"]["attachment_url"])
        # Django's storage backend appends a random suffix when a same-named
        # file already exists (e.g. left over from an earlier test run) -
        # assert the shape rather than an exact name.
        attachment_name = create_response.data["lesson_plan"]["attachment_name"]
        self.assertTrue(attachment_name.startswith("scheme") and attachment_name.endswith(".pdf"), attachment_name)

        # Re-saving the same week with no new file must not wipe it out.
        update_response = self.client.post(
            "/api/app/academic/planning/",
            {"class_id": self.class_a.id, "subject_id": self.math.id, "week_number": 1, "title": "Fractions (updated)"},
        )
        self.assertEqual(update_response.status_code, 201)
        self.assertTrue(update_response.data["lesson_plan"]["attachment_url"])

        plan = LessonPlan.objects.get(class_group=self.class_a, subject=self.math, week_number=1)
        self.assertTrue(plan.attachment)

    # --- grading: closing the "teaches subject somewhere -> any class" bypass ---

    def test_teacher_cannot_pull_roster_for_a_class_they_are_not_assigned_to(self):
        response = self.client.get(
            f"/api/app/attendance/class-students/?context=results&class_id={self.class_b.id}&subject_id={self.math.id}"
        )
        self.assertEqual(response.status_code, 403)

    def test_teacher_can_pull_roster_for_an_assigned_class_they_teach(self):
        response = self.client.get(
            f"/api/app/attendance/class-students/?context=results&class_id={self.class_a.id}&subject_id={self.math.id}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([s["student_id"] for s in response.data["students"]], ["STU-ELIG-1"])

    def test_teacher_cannot_submit_a_score_for_a_class_they_are_not_assigned_to(self):
        other_student_user = User.objects.create_user(
            email="other@eligibility.edu", password="StudentPass123", first_name="Other", last_name="Student",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=other_student_user, student_id="STU-ELIG-2", admission_number="ADM-ELIG-2",
            admission_date=timezone.now().date(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.class_b,
        )
        response = self.client.post(
            "/api/app/results/submit/",
            {"student_id": "STU-ELIG-2", "subject_id": self.math.id, "class_id": self.class_b.id, "score": 80, "max_score": 100},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(StudentSubjectScore.objects.filter(student__student_id="STU-ELIG-2").exists())

    def test_teacher_can_submit_a_score_for_an_assigned_class_they_teach(self):
        response = self.client.post(
            "/api/app/results/submit/",
            {"student_id": "STU-ELIG-1", "subject_id": self.math.id, "class_id": self.class_a.id, "score": 80, "max_score": 100},
        )
        self.assertEqual(response.status_code, 201)
        self.assertTrue(StudentSubjectScore.objects.filter(student=self.student, subject=self.math).exists())


class TeachersAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Teacher Smoke School",
            schema_name="teacher_smoke_202603060812",
            is_active=True,
        )
        self.admin_user = User.objects.create_user(
            email="admin@teacher-smoke.edu",
            password="AdminPass123",
            first_name="Taylor",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.client.force_authenticate(user=self.admin_user)

    def test_create_teacher_api_creates_user_and_profile(self):
        response = self.client.post(
            "/api/app/teachers/create/",
            data={
                "teacher_email": "new.teacher@teacher-smoke.edu",
                "first_name": "Nora",
                "last_name": "Teacher",
                "employee_id": "TCH-SMOKE-001",
                "specialization": "Mathematics",
                "qualification": "B.Ed",
                "employment_type": "full_time",
                "years_of_experience": 4,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])

        profile = TeacherProfile.objects.get(user__email="new.teacher@teacher-smoke.edu")
        self.assertEqual(profile.employee_id, "TCH-SMOKE-001")
        self.assertEqual(profile.specialization, "Mathematics")
        self.assertEqual(profile.qualification, "B.Ed")
        self.assertEqual(profile.years_of_experience, 4)
        self.assertEqual(profile.user.tenant, self.school)

    def test_create_teacher_api_also_creates_an_hr_staff_record(self):
        """A teacher used to get no HR record at all until they happened to
        visit their own staff self-service page (most never do), so they
        simply never showed up in Admin > HR. Every new teacher gets one now,
        immediately, without needing to log in first."""
        from hr.models import StaffProfile

        response = self.client.post(
            "/api/app/teachers/create/",
            data={
                "teacher_email": "hr.teacher@teacher-smoke.edu",
                "first_name": "Hr",
                "last_name": "Teacher",
                "specialization": "Physics",
                "qualification": "B.Sc",
                "employment_type": "full_time",
                "years_of_experience": 3,
                "monthly_salary": "150000",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)

        teacher_user = TeacherProfile.objects.get(user__email="hr.teacher@teacher-smoke.edu").user
        staff = StaffProfile.objects.get(user=teacher_user)
        self.assertEqual(staff.tenant, self.school)
        self.assertEqual(staff.staff_type, StaffProfile.TEACHING)
        self.assertEqual(staff.base_salary, Decimal("150000.00"))
        self.assertEqual(staff.first_name, "Hr")

        hr_response = self.client.get("/api/hr/overview/")
        self.assertEqual(hr_response.status_code, 200)
        self.assertTrue(any(item["id"] == str(staff.id) for item in hr_response.data["staff"]))

    def test_a_staff_record_created_under_the_same_email_is_linked_not_duplicated(self):
        """A staff record can already exist under a teacher's email (e.g. they
        were entered into HR by hand before their teacher login existed) -
        creating the teacher must link that one, not make a second."""
        from hr.models import StaffProfile

        StaffProfile.objects.create(
            tenant=self.school, staff_code="PRELINKED1", first_name="Pre", last_name="Linked",
            email="prelinked@teacher-smoke.edu", staff_type=StaffProfile.NON_TEACHING,
            role="Teacher", department="Teaching", employment_type="full_time", hire_date=timezone.localdate(),
        )

        response = self.client.post(
            "/api/app/teachers/create/",
            data={
                "teacher_email": "prelinked@teacher-smoke.edu",
                "first_name": "Pre", "last_name": "Linked",
                "specialization": "Chemistry", "qualification": "B.Sc", "employment_type": "full_time",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)

        self.assertEqual(StaffProfile.objects.filter(email__iexact="prelinked@teacher-smoke.edu").count(), 1)
        staff = StaffProfile.objects.get(email__iexact="prelinked@teacher-smoke.edu")
        self.assertEqual(staff.staff_code, "PRELINKED1")
        self.assertEqual(staff.user.email, "prelinked@teacher-smoke.edu")

    def test_create_teacher_api_auto_generates_employee_id(self):
        response = self.client.post(
            "/api/app/teachers/create/",
            data={
                "teacher_email": "autogen.teacher@teacher-smoke.edu",
                "first_name": "Auto",
                "last_name": "Generate",
                "specialization": "English",
                "qualification": "B.A",
                "employment_type": "full_time",
                "years_of_experience": 2,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])

        profile = TeacherProfile.objects.get(user__email="autogen.teacher@teacher-smoke.edu")
        self.assertTrue(profile.employee_id)
        self.assertRegex(profile.employee_id, r"^TC[A-Z]{2}\d{3}$")
        self.assertEqual(profile.user.tenant, self.school)

    def test_teachers_snapshot_returns_summary_and_options(self):
        teacher_user = User.objects.create_user(
            email="existing.teacher@teacher-smoke.edu",
            password="TeacherPass123",
            first_name="Existing",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        TeacherProfile.objects.create(
            user=teacher_user,
            employee_id="TCH-SMOKE-EXISTING",
            qualification="M.Ed",
            specialization="Science",
            years_of_experience=7,
            hire_date=timezone.now().date(),
            emergency_contact_name="Emergency Contact",
            emergency_contact_phone="+15550004444",
            emergency_contact_relation="Sibling",
        )

        response = self.client.get("/api/app/teachers/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertGreaterEqual(response.data["summary"]["total_teachers"], 1)
        self.assertGreaterEqual(len(response.data["teachers"]), 1)
        employment_values = [item["value"] for item in response.data["options"]["employment_types"]]
        self.assertIn("full_time", employment_values)

    def test_create_teacher_api_accepts_profile_picture(self):
        photo = SimpleUploadedFile("teacher.jpg", b"teacher-photo-bytes", content_type="image/jpeg")
        response = self.client.post(
            "/api/app/teachers/create/",
            data={
                "teacher_email": "photo.teacher@teacher-smoke.edu",
                "first_name": "Photo",
                "last_name": "Teacher",
                "profile_picture": photo,
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        profile = TeacherProfile.objects.get(user__email="photo.teacher@teacher-smoke.edu")
        self.assertTrue(bool(profile.user.profile_picture))
        self.assertIn("profiles/", profile.user.profile_picture.name)

    def test_create_teacher_with_a_photo_still_assigns_every_selected_subject(self):
        """A multipart body (anything with a file attached) is backed by a
        QueryDict, whose plain request.data.get() silently returns only the
        LAST of several same-named subject_ids fields - sending a photo
        alongside more than one subject must not quietly drop all but one."""
        math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        english = Subject.objects.create(tenant=self.legacy_tenant, name="English", code="ENG")
        photo = SimpleUploadedFile("teacher.jpg", b"teacher-photo-bytes", content_type="image/jpeg")

        response = self.client.post(
            "/api/app/teachers/create/",
            data={
                "teacher_email": "multi.subject.teacher@teacher-smoke.edu",
                "first_name": "Multi",
                "last_name": "Subject",
                "profile_picture": photo,
                "subject_ids": [str(math.id), str(english.id)],
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 201, response.data)
        profile = TeacherProfile.objects.get(user__email="multi.subject.teacher@teacher-smoke.edu")
        self.assertEqual(set(profile.subjects.values_list("id", flat=True)), {math.id, english.id})

    def test_update_teacher_profile_api_updates_user_and_profile(self):
        teacher_user = User.objects.create_user(
            email="update.teacher@teacher-smoke.edu",
            password="TeacherPass123",
            first_name="Old",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = TeacherProfile.objects.create(
            user=teacher_user,
            employee_id="TCH-UPD-1",
            qualification="Old Qual",
            specialization="Old Spec",
            years_of_experience=1,
            hire_date=timezone.now().date(),
            employment_type="full_time",
            emergency_contact_name="Old Contact",
            emergency_contact_phone="+15550009999",
            emergency_contact_relation="Sibling",
        )

        response = self.client.patch(
            f"/api/app/teachers/{profile.id}/",
            data={
                "first_name": "Updated",
                "last_name": "Teacher",
                "phone": "+15558889999",
                "employee_id": "TCH-UPD-2",
                "specialization": "Mathematics",
                "qualification": "B.Ed",
                "employment_type": "part_time",
                "years_of_experience": 6,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        profile.refresh_from_db()
        teacher_user.refresh_from_db()
        self.assertEqual(teacher_user.first_name, "Updated")
        self.assertEqual(teacher_user.last_name, "Teacher")
        self.assertEqual(teacher_user.phone, "+15558889999")
        self.assertEqual(profile.employee_id, "TCH-UPD-2")
        self.assertEqual(profile.specialization, "Mathematics")
        self.assertEqual(profile.qualification, "B.Ed")
        self.assertEqual(profile.employment_type, "part_time")
        self.assertEqual(profile.years_of_experience, 6)

    def test_updating_a_teachers_photo_still_assigns_every_selected_subject(self):
        """Same QueryDict/.get()-vs-.getlist() hazard as the create path -
        a PATCH that includes a new photo must not silently truncate
        subject_ids to just the last one selected."""
        teacher_user = User.objects.create_user(
            email="multi.subject.update@teacher-smoke.edu",
            password="TeacherPass123",
            first_name="Multi",
            last_name="Update",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = TeacherProfile.objects.create(
            user=teacher_user,
            employee_id="TCH-UPD-MULTI",
            hire_date=timezone.now().date(),
            employment_type="full_time",
        )
        math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        english = Subject.objects.create(tenant=self.legacy_tenant, name="English", code="ENG")
        photo = SimpleUploadedFile("teacher.jpg", b"teacher-photo-bytes", content_type="image/jpeg")

        response = self.client.patch(
            f"/api/app/teachers/{profile.id}/",
            data={
                "profile_picture": photo,
                "subject_ids": [str(math.id), str(english.id)],
            },
            format="multipart",
        )

        self.assertEqual(response.status_code, 200, response.data)
        profile.refresh_from_db()
        teacher_user.refresh_from_db()
        self.assertTrue(bool(teacher_user.profile_picture))
        self.assertEqual(set(profile.subjects.values_list("id", flat=True)), {math.id, english.id})

    def test_update_teacher_profile_api_can_reset_password(self):
        teacher_user = User.objects.create_user(
            email="password.teacher@teacher-smoke.edu",
            password="OldPass123",
            first_name="Password",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = TeacherProfile.objects.create(
            user=teacher_user,
            employee_id="TCH-PASS-1",
            qualification="M.Ed",
            specialization="Science",
            years_of_experience=3,
            hire_date=timezone.now().date(),
            employment_type="full_time",
            emergency_contact_name="Password Contact",
            emergency_contact_phone="+15557770000",
            emergency_contact_relation="Sibling",
        )

        response = self.client.patch(
            f"/api/app/teachers/{profile.id}/",
            data={
                "teacher_password": "NewPass123",
                "confirm_teacher_password": "NewPass123",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        teacher_user.refresh_from_db()
        self.assertTrue(teacher_user.check_password("NewPass123"))

    def test_id_card_verify_requires_email_and_id_challenge(self):
        student_user = User.objects.create_user(
            email="privacy.student@teacher-smoke.edu",
            password="StudentPass123",
            first_name="Private",
            last_name="Student",
            role="student",
            tenant=self.school,
            phone="+15551112222",
            is_active=True,
            is_verified=True,
        )
        profile = StudentProfile.objects.create(
            user=student_user,
            student_id="STU-PRIVATE-1",
            admission_number="ADM-PRIVATE-1",
            admission_date=timezone.now().date(),
            guardian_name="Private Guardian",
            guardian_phone="+15553334444",
            guardian_relation="Parent",
        )
        token = signing.dumps(
            {
                "tenant_id": str(self.school.id),
                "person_type": "student",
                "person_id": str(profile.id),
                "unique_id": profile.student_id,
            },
            salt=ID_CARD_SIGNING_SALT,
            compress=True,
        )

        response = self.client.get(f"/api/app/id-cards/verify/?token={token}")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["challenge_required"])
        self.assertNotIn("person", response.data)

        blocked = self.client.post(
            "/api/app/id-cards/verify/",
            data={"token": token, "email": "wrong@student.edu", "unique_id": "STU-PRIVATE-1"},
            format="json",
        )
        self.assertEqual(blocked.status_code, 403)

        response = self.client.post(
            "/api/app/id-cards/verify/",
            data={"token": token, "email": "privacy.student@teacher-smoke.edu", "unique_id": "STU-PRIVATE-1"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["verified"])
        person = response.data["person"]
        self.assertEqual(person["name"], "Student Private")
        self.assertEqual(person["unique_id"], "STU-PRIVATE-1")
        self.assertEqual(person["email"], "privacy.student@teacher-smoke.edu")
        self.assertNotIn("guardian_name", person)
        self.assertNotIn("phone", person)
        self.assertNotIn("date_of_birth", person)

    def test_delete_teacher_api_removes_profile_and_user(self):
        teacher_user = User.objects.create_user(
            email="delete.teacher@teacher-smoke.edu",
            password="TeacherPass123",
            first_name="Delete",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = TeacherProfile.objects.create(
            user=teacher_user,
            employee_id="TCH-DEL-1",
            qualification="M.Ed",
            specialization="Science",
            years_of_experience=3,
            hire_date=timezone.now().date(),
            employment_type="full_time",
            emergency_contact_name="Delete Contact",
            emergency_contact_phone="+15557776666",
            emergency_contact_relation="Sibling",
        )

        response = self.client.delete(f"/api/app/teachers/{profile.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertFalse(TeacherProfile.objects.filter(id=profile.id).exists())
        self.assertFalse(User.objects.filter(id=teacher_user.id).exists())


class AdminIdCardTests(TestCase):
    """The ID Cards screen used to only ever list students/teachers/other
    staff - a school_admin/principal had no profile model of their own, so
    they never appeared there at all and could never generate their own
    card, even after uploading their own photo via Settings/Compliance."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Admin Card School", schema_name="admin_card_school", is_active=True,
        )
        self.admin = User.objects.create_user(
            email="admin@admin-card.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=self.admin)

    def test_the_signed_in_admin_appears_in_the_id_cards_list_with_their_photo(self):
        self.admin.profile_picture = SimpleUploadedFile("admin.jpg", b"admin-photo-bytes", content_type="image/jpeg")
        self.admin.save(update_fields=["profile_picture"])

        response = self.client.get("/api/app/id-cards/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["summary"]["admins"], 1)
        admin_entries = [p for p in response.data["people"] if p["person_type"] == "admin"]
        self.assertEqual(len(admin_entries), 1)
        entry = admin_entries[0]
        self.assertEqual(entry["name"], self.admin.get_full_name())
        self.assertEqual(entry["display_type"], "Administrator")
        self.assertTrue(entry["profile_picture"])

    def test_admin_can_download_their_own_id_card(self):
        response = self.client.get(
            f"/api/app/id-cards/qr/?person_type=admin&person_id={self.admin.id}&download=true"
        )
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))

    def test_a_principal_is_labelled_distinctly_from_a_school_admin(self):
        principal = User.objects.create_user(
            email="principal@admin-card.edu", password="AdminPass123", first_name="Pat", last_name="Principal",
            role="principal", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=principal)

        response = self.client.get("/api/app/id-cards/")
        self.assertEqual(response.status_code, 200, response.data)
        principal_entry = next(p for p in response.data["people"] if p["email"] == "principal@admin-card.edu")
        self.assertEqual(principal_entry["display_type"], "Principal")

    def test_student_card_availability_reflects_an_active_card_assignment(self):
        with_card_user = User.objects.create_user(
            email="withcard@admin-card.edu", password="StudentPass123", first_name="Has", last_name="Card",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        with_card = StudentProfile.objects.create(
            user=with_card_user, student_id="CARD-001", admission_number="CARDADM-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            guardian_phone="08010000002",
        )
        without_card_user = User.objects.create_user(
            email="nocard@admin-card.edu", password="StudentPass123", first_name="No", last_name="Card",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=without_card_user, student_id="CARD-002", admission_number="CARDADM-002",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            guardian_phone="08010000003",
        )
        CardAssignment.objects.create(tenant=self.school, holder=with_card_user, card_uid="UID-0001", status="active")
        # A revoked assignment must not count as a currently available card.
        revoked_user = User.objects.create_user(
            email="revoked@admin-card.edu", password="StudentPass123", first_name="Was", last_name="Card",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=revoked_user, student_id="CARD-003", admission_number="CARDADM-003",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            guardian_phone="08010000004",
        )
        CardAssignment.objects.create(
            tenant=self.school, holder=revoked_user, card_uid="UID-0002", status="revoked",
        )

        response = self.client.get("/api/app/id-cards/")
        self.assertEqual(response.status_code, 200, response.data)
        students_by_id = {p["unique_id"]: p for p in response.data["people"] if p["person_type"] == "student"}
        self.assertTrue(students_by_id["CARD-001"]["physical_card_assigned"])
        self.assertFalse(students_by_id["CARD-002"]["physical_card_assigned"])
        self.assertFalse(students_by_id["CARD-003"]["physical_card_assigned"])

    def test_admin_from_another_school_cannot_be_resolved_through_this_tenants_id_card_lookup(self):
        other_school = SchoolTenant.objects.create(name="Other Card School", schema_name="other_card_school", is_active=True)
        other_admin = User.objects.create_user(
            email="other.admin@admin-card.edu", password="AdminPass123", first_name="Other", last_name="Admin",
            role="school_admin", tenant=other_school, is_active=True, is_verified=True,
        )

        response = self.client.get(
            f"/api/app/id-cards/qr/?person_type=admin&person_id={other_admin.id}&download=true"
        )
        self.assertEqual(response.status_code, 404, response.data)


class IdCardBulkExportPdfTests(TestCase):
    """AdminIdCardsScreen's "Export selected as zip" - renders each person's
    card to a real PDF via a headless browser (see users/id_card_pdf.py) and
    zips them up. generate_id_cards_zip itself launches a real Chromium, so
    every test here except the one real end-to-end smoke test mocks it out -
    these only need to prove the view's own request/response contract."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Bulk Export School", schema_name="bulk_export_school", is_active=True,
        )
        self.admin = User.objects.create_user(
            email="admin@bulk-export.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=self.admin)
        student_user = User.objects.create_user(
            email="student@bulk-export.edu", password="StudentPass123", first_name="Jane", last_name="Doe",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="BLK-001", admission_number="BLKADM-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            guardian_phone="08010000001",
        )

    def _post(self, people):
        return self.client.post("/api/app/id-cards/bulk-export-pdf/", data={"people": people}, format="json")

    def test_non_admin_is_forbidden(self):
        teacher_user = User.objects.create_user(
            email="teacher@bulk-export.edu", password="TeacherPass123", first_name="Tom", last_name="Teach",
            role="teacher", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=teacher_user)

        response = self._post([{"person_type": "student", "person_id": str(self.student.id)}])
        self.assertEqual(response.status_code, 403, response.data)

    def test_empty_selection_is_rejected(self):
        response = self._post([])
        self.assertEqual(response.status_code, 400, response.data)

    def test_more_than_the_batch_limit_is_rejected(self):
        from users import id_card_pdf

        too_many = [{"person_type": "student", "person_id": str(self.student.id)}] * (id_card_pdf.BULK_EXPORT_LIMIT + 1)
        response = self._post(too_many)
        self.assertEqual(response.status_code, 400, response.data)

    def test_every_entry_unresolvable_is_a_404(self):
        response = self._post([{"person_type": "student", "person_id": "00000000-0000-0000-0000-000000000000"}])
        self.assertEqual(response.status_code, 404, response.data)

    @patch("users.app_views.id_card_pdf.generate_id_cards_zip")
    def test_successful_export_returns_a_zip_and_marks_the_student_card_generated(self, mock_generate):
        mock_generate.return_value = (b"PK\x03\x04fake-zip-bytes", 1)
        self.assertIsNone(self.student.id_card_generated_at)

        response = self._post([{"person_type": "student", "person_id": str(self.student.id)}])

        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response.content, b"PK\x03\x04fake-zip-bytes")
        self.student.refresh_from_db()
        self.assertIsNotNone(self.student.id_card_generated_at)

        # The resolved person payload (not just the raw request body) must
        # reach the renderer - it needs the full profile (name, photo, etc.),
        # not just a type/id pair.
        people_arg = mock_generate.call_args.args[0]
        self.assertEqual(people_arg[0]["unique_id"], "BLK-001")

    @patch("users.app_views.id_card_pdf.generate_id_cards_zip")
    def test_an_unresolvable_entry_is_skipped_not_fatal_when_others_resolve(self, mock_generate):
        mock_generate.return_value = (b"PK\x03\x04fake-zip-bytes", 1)

        response = self._post([
            {"person_type": "student", "person_id": str(self.student.id)},
            {"person_type": "student", "person_id": "00000000-0000-0000-0000-000000000000"},
        ])

        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        people_arg = mock_generate.call_args.args[0]
        self.assertEqual(len(people_arg), 1)

    @patch("users.app_views.id_card_pdf.generate_id_cards_zip")
    def test_a_renderer_failure_is_a_clean_500_not_a_crash(self, mock_generate):
        mock_generate.side_effect = RuntimeError("browser crashed")

        response = self._post([{"person_type": "student", "person_id": str(self.student.id)}])

        self.assertEqual(response.status_code, 500, response.data)
        self.assertIn("message", response.data)

    def test_real_render_produces_a_two_page_pdf_with_genuine_selectable_text(self):
        """The one real (non-mocked) end-to-end test - actually launches
        Chromium via Playwright, same as production. Needs
        `playwright install chromium` to have been run locally; skip this
        one test if that hasn't happened yet rather than chasing an
        unrelated-looking failure."""
        import io
        import zipfile

        from pypdf import PdfReader

        response = self._post([{"person_type": "student", "person_id": str(self.student.id)}])
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))

        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 1)
            info = zf.getinfo(names[0])
            self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED, "cards must be compressed inside the zip")
            pdf_bytes = zf.read(names[0])

        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 2, "one page for the front, one for the back")
        front_text = reader.pages[0].extract_text()
        # get_full_name() is surname-first in this app (see
        # test_full_name_is_surname_first_then_first_name_then_middle_name).
        self.assertIn("Doe Jane", front_text)
        self.assertIn("BLK-001", front_text)


class AuthSchoolScopeTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Scope School",
            schema_name="scope_school_20260306",
            is_active=True,
        )
        self.other_school = SchoolTenant.objects.create(
            name="Other Scope School",
            schema_name="other_scope_20260306",
            is_active=True,
        )

    def test_register_student_requires_school_code(self):
        response = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "Scope",
                "last_name": "Student",
                "email": "scope.student@school.edu",
                "password": "StudentPass123",
                "confirm_password": "StudentPass123",
                "role": "student",
                "guardian_name": "Guardian One",
                "terms_accepted": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_code", response.data["errors"])

    def test_register_teacher_requires_school_code(self):
        response = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "Scope",
                "last_name": "Teacher",
                "email": "scope.teacher@school.edu",
                "password": "TeacherPass123",
                "confirm_password": "TeacherPass123",
                "role": "teacher",
                "terms_accepted": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_code", response.data["errors"])

    def test_register_school_admin_requires_school_code(self):
        response = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "Scope",
                "last_name": "Admin",
                "email": "scope.admin@school.edu",
                "password": "AdminPass123",
                "confirm_password": "AdminPass123",
                "role": "school_admin",
                "terms_accepted": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_code", response.data["errors"])

    def test_register_student_with_school_code_is_allowed(self):
        # Student self-registration is Non-K12-only (see NonK12StudentSelfRegistrationTests);
        # self.school defaults to K12, so this needs its own Non-K12 tenant with credits.
        non_k12_school = SchoolTenant.objects.create(
            name="Scoped Non-K12 School",
            schema_name="scoped_non_k12_20260306",
            school_type=SchoolTenant.NON_K12,
            is_active=True,
        )
        pool = get_or_create_activation_credit_pool(non_k12_school)
        pool.balance = 5
        pool.save(update_fields=["balance", "updated_at"])

        response = self.client.post(
            "/api/auth/register/",
            data={
                "first_name": "Scoped",
                "last_name": "Learner",
                "email": "scoped.learner@school.edu",
                "password": "StudentPass123",
                "confirm_password": "StudentPass123",
                "role": "student",
                "guardian_name": "Guardian Scoped",
                "school_code": non_k12_school.schema_name,
                "terms_accepted": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        user = User.objects.get(email="scoped.learner@school.edu")
        self.assertEqual(user.tenant_id, non_k12_school.id)

    def test_student_login_requires_school_code(self):
        student = User.objects.create_user(
            email="login.student@school.edu",
            password="StudentPass123",
            first_name="Login",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        StudentProfile.objects.create(
            user=student,
            student_id="STU-LOGIN-1",
            admission_number="ADM-LOGIN-1",
            admission_date=timezone.now().date(),
            guardian_name="Guardian Login",
            guardian_phone="+15550007777",
            guardian_relation="Parent",
        )

        response = self.client.post(
            "/api/auth/login/",
            data={
                "email": "login.student@school.edu",
                "password": "StudentPass123",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school code is required", str(response.data["errors"]).lower())

    def _student_with_login_token(self, email):
        student = User.objects.create_user(
            email=email,
            password="StudentPass123",
            first_name="Token",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        profile = StudentProfile.objects.create(
            user=student,
            student_id=f"STU-{email.split('@')[0][:8].upper()}",
            admission_number=f"ADM-{email.split('@')[0][:8].upper()}",
            admission_date=timezone.now().date(),
            guardian_name="Guardian",
            guardian_phone="+15550003333",
            guardian_relation="Parent",
        )
        credit = get_or_create_student_activation_credit(profile)
        credit.active_until = timezone.localdate() + timedelta(days=30)
        credit.save(update_fields=["active_until", "updated_at"])
        return student

    def _login(self, email, password):
        return self.client.post(
            "/api/auth/login/",
            data={"email": email, "password": password, "school_code": self.school.schema_name},
            format="json",
        )

    def test_repeated_wrong_passwords_never_lock_a_student_out(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        student = self._student_with_login_token("many.wrong@school.edu")

        for _ in range(6):
            response = self._login(student.email, "WrongPass999")
            self.assertEqual(response.status_code, 400)
            self.assertIn("invalid credentials", str(response.data["errors"]).lower())

        student.refresh_from_db()
        self.assertFalse(student.is_locked)

        response = self._login(student.email, "StudentPass123")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["success"])

    def test_student_left_locked_by_the_old_lockout_can_now_log_in(self):
        # Accounts locked before lockout was removed must not need a data fix.
        from django.core.cache import cache as django_cache
        django_cache.clear()
        student = self._student_with_login_token("legacy.locked@school.edu")
        student.is_locked = True
        student.login_attempts = 5
        student.save(update_fields=["is_locked", "login_attempts"])

        response = self._login(student.email, "StudentPass123")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["success"])
        student.refresh_from_db()
        self.assertFalse(student.is_locked)
        self.assertEqual(student.login_attempts, 0)

    @patch("users.views.ADMIN_OTP_ENABLED", True)
    def test_admin_otp_limits_guesses_per_code_without_locking_the_account(self):
        from django.core.cache import cache as django_cache
        from users.views import ADMIN_OTP_MAX_ATTEMPTS, send_admin_otp
        django_cache.clear()
        admin = User.objects.create_user(
            email="otp.limit@school.edu", password="AdminPass123", first_name="Otp", last_name="Limit",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        challenge = send_admin_otp(admin)
        code = admin._admin_otp_debug_code
        wrong = "111111" if code != "111111" else "222222"

        def verify(candidate, chal):
            return self.client.post(
                "/api/auth/admin/verify-otp/",
                data={"email": admin.email, "code": candidate, "challenge": chal},
                format="json",
            )

        for attempt in range(1, ADMIN_OTP_MAX_ATTEMPTS):
            response = verify(wrong, challenge)
            self.assertEqual(response.status_code, 400)
            self.assertIn("attempt", response.data["message"].lower())
        # The last allowed guess is refused as "too many"...
        self.assertEqual(verify(wrong, challenge).status_code, 429)
        # ...and the code is then dead for good, even with the right digits.
        self.assertEqual(verify(code, challenge).status_code, 429)

        admin.refresh_from_db()
        self.assertFalse(admin.is_locked)

        # Signing in again issues a fresh code, which works.
        new_challenge = send_admin_otp(admin)
        response = verify(admin._admin_otp_debug_code, new_challenge)
        self.assertEqual(response.status_code, 200, response.data)

    def test_teacher_login_requires_matching_school_code(self):
        teacher = User.objects.create_user(
            email="login.teacher@school.edu",
            password="TeacherPass123",
            first_name="Login",
            last_name="Teacher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        TeacherProfile.objects.create(
            user=teacher,
            employee_id="TCH-LOGIN-1",
            qualification="M.Ed",
            specialization="Science",
            years_of_experience=5,
            hire_date=timezone.now().date(),
            emergency_contact_name="Emergency",
            emergency_contact_phone="+15550008888",
            emergency_contact_relation="Sibling",
        )

        wrong_response = self.client.post(
            "/api/auth/login/",
            data={
                "email": "login.teacher@school.edu",
                "password": "TeacherPass123",
                "school_code": self.other_school.schema_name,
            },
            format="json",
        )
        self.assertEqual(wrong_response.status_code, 400)
        self.assertFalse(wrong_response.data["success"])

        ok_response = self.client.post(
            "/api/auth/login/",
            data={
                "email": "login.teacher@school.edu",
                "password": "TeacherPass123",
                "school_code": self.school.schema_name,
            },
            format="json",
        )
        self.assertEqual(ok_response.status_code, 200)
        self.assertTrue(ok_response.data["success"])

    def test_school_admin_without_tenant_must_provide_school_code(self):
        User.objects.create_user(
            email="orphan.admin@school.edu",
            password="AdminPass123",
            first_name="Orphan",
            last_name="Admin",
            role="school_admin",
            tenant=None,
            is_active=True,
            is_verified=True,
        )

        response = self.client.post(
            "/api/auth/login/",
            data={
                "email": "orphan.admin@school.edu",
                "password": "AdminPass123",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school code is required", str(response.data["errors"]).lower())

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_school_admin_login_with_school_code_backfills_tenant(self):
        user = User.objects.create_user(
            email="backfill.admin@school.edu",
            password="AdminPass123",
            first_name="Backfill",
            last_name="Admin",
            role="school_admin",
            tenant=None,
            is_active=True,
            is_verified=True,
        )

        response = self.client.post(
            "/api/auth/login/",
            data={
                "email": "backfill.admin@school.edu",
                "password": "AdminPass123",
                "school_code": self.school.schema_name,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        user.refresh_from_db()
        self.assertEqual(user.tenant_id, self.school.id)

    @override_settings(DEBUG=True, ADMIN_OTP_EMAIL_FAILURE_CONSOLE_FALLBACK=True)
    @patch("users.views.ADMIN_OTP_ENABLED", True)
    @patch("users.views.send_mail", side_effect=Exception("SMTP rejected credentials"))
    @patch("users.views.render_to_string", return_value="<p>OTP</p>")
    def test_admin_otp_login_uses_console_fallback_when_email_fails_in_debug(self, _render_to_string, _send_mail):
        user = User.objects.create_user(
            email="otp.fallback.admin@school.edu",
            password="AdminPass123",
            first_name="Otp",
            last_name="Fallback",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        response = self.client.post(
            "/api/auth/login/",
            data={
                "email": user.email,
                "password": "AdminPass123",
                "school_code": self.school.schema_name,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertTrue(response.data["requires_otp"])
        self.assertTrue(response.data["otp_challenge"])

    @patch("users.views.ADMIN_OTP_ENABLED", True)
    def test_admin_otp_is_skipped_for_exempt_email(self):
        user = User.objects.create_user(
            email="icon01@gmail.com",
            password="AdminPass123",
            first_name="Icon",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        response = self.client.post(
            "/api/auth/login/",
            data={
                "email": user.email,
                "password": "AdminPass123",
                "school_code": self.school.schema_name,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertNotIn("requires_otp", response.data)
        self.assertIn("access", response.data)

    @override_settings(DEBUG=True, ADMIN_OTP_EMAIL_FAILURE_CONSOLE_FALLBACK=True)
    @patch("users.views.ADMIN_OTP_ENABLED", True)
    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>OTP</p>")
    def test_admin_otp_resend_accepts_matching_expired_challenge(self, _render_to_string, _send_mail):
        user = User.objects.create_user(
            email="otp.expired.admin@school.edu",
            password="AdminPass123",
            first_name="Otp",
            last_name="Expired",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=False,
        )
        user.admin_otp_hash = "old-hash"
        user.admin_otp_challenge = "expired-challenge"
        user.admin_otp_sent_at = timezone.now() - timedelta(minutes=30)
        user.admin_otp_purpose = "signup"
        user.save(update_fields=[
            "admin_otp_hash",
            "admin_otp_challenge",
            "admin_otp_sent_at",
            "admin_otp_purpose",
        ])

        response = self.client.post(
            "/api/auth/admin/resend-otp/",
            data={
                "email": user.email,
                "challenge": "expired-challenge",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["success"])
        self.assertEqual(response.data["otp_purpose"], "signup")
        self.assertTrue(response.data["otp_challenge"])
        self.assertNotEqual(response.data["otp_challenge"], "expired-challenge")

    def test_create_class_accepts_school_code_when_user_tenant_missing(self):
        user = User.objects.create_user(
            email="class.admin@school.edu",
            password="AdminPass123",
            first_name="Class",
            last_name="Admin",
            role="school_admin",
            tenant=None,
            is_active=True,
            is_verified=True,
        )
        self.client.force_authenticate(user=user)

        response = self.client.post(
            "/api/app/classes/create/",
            data={
                "name": "Grade 11",
                "section": "A",
                "school_code": self.school.schema_name,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        user.refresh_from_db()
        self.assertEqual(user.tenant_id, self.school.id)
        self.assertTrue(Tenant.objects.filter(slug=self.school.schema_name).exists())

    def test_create_class_assigns_selected_subjects(self):
        user = User.objects.create_user(
            email="subject.class.admin@school.edu",
            password="AdminPass123",
            first_name="Subject",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        legacy_tenant = Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)
        math = Subject.objects.create(name="Mathematics", code="MATH", tenant=legacy_tenant)
        physics = Subject.objects.create(name="Physics", code="PHY", tenant=legacy_tenant)
        self.client.force_authenticate(user=user)

        response = self.client.post(
            "/api/app/classes/create/",
            data={
                "name": "Science Department",
                "section": "Senior",
                "subject_ids": [math.id, physics.id],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["success"])
        self.assertEqual({item["id"] for item in response.data["class"]["subjects"]}, {math.id, physics.id})
        class_obj = Class.objects.get(name="Science Department")
        self.assertEqual(set(class_obj.subjects.values_list("id", flat=True)), {math.id, physics.id})

    def test_bulk_class_promotion_preview_and_apply_updates_students(self):
        user = User.objects.create_user(
            email="promotion.admin@school.edu",
            password="AdminPass123",
            first_name="Promotion",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        legacy_tenant = Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)
        term_one = Term.objects.create(
            name="2026 Term 1",
            start_date=timezone.now().date(),
            end_date=timezone.now().date() + timedelta(days=90),
            is_active=True,
            tenant=legacy_tenant,
        )
        source_class = Class.objects.create(name="Grade 9", section="A", tenant=legacy_tenant)
        target_class = Class.objects.create(name="Grade 10", section="A", tenant=legacy_tenant)
        student_user = User.objects.create_user(
            email="promote.student@school.edu",
            password="StudentPass123",
            first_name="Promote",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="ST-PROMO-1",
            admission_number="ADM-PROMO-1",
            admission_date=timezone.now().date(),
            guardian_name="Guardian",
            guardian_phone="08000000000",
            guardian_relation="Parent",
            current_class=source_class,
            current_term=term_one,
        )
        self.client.force_authenticate(user=user)

        preview_response = self.client.post(
            "/api/app/classes/promotions/",
            data={
                "action": "preview",
                "scope": "class",
                "source_class_id": source_class.id,
                "source_term_id": term_one.id,
                "target_class_id": target_class.id,
                "target_term_id": term_one.id,
            },
            format="json",
        )

        self.assertEqual(preview_response.status_code, 200)
        self.assertEqual(preview_response.data["preview"]["summary"]["eligible_students"], 1)

        apply_response = self.client.post(
            "/api/app/classes/promotions/",
            data={
                "action": "apply",
                "scope": "class",
                "source_class_id": source_class.id,
                "source_term_id": term_one.id,
                "target_class_id": target_class.id,
                "target_term_id": term_one.id,
                "confirm": True,
            },
            format="json",
        )

        self.assertEqual(apply_response.status_code, 200)
        student.refresh_from_db()
        self.assertEqual(student.current_class, target_class)
        self.assertEqual(StudentClassPromotion.objects.filter(student=student, to_class=target_class).count(), 1)

    def test_bulk_class_promotion_blocks_duplicate_preview(self):
        user = User.objects.create_user(
            email="promotion.duplicate.admin@school.edu",
            password="AdminPass123",
            first_name="Promotion",
            last_name="Duplicate",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        legacy_tenant = Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)
        source_class = Class.objects.create(name="Grade 8", section="B", tenant=legacy_tenant)
        target_class = Class.objects.create(name="Grade 9", section="B", tenant=legacy_tenant)
        student_user = User.objects.create_user(
            email="duplicate.promotion.student@school.edu",
            password="StudentPass123",
            first_name="Duplicate",
            last_name="Student",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        student = StudentProfile.objects.create(
            user=student_user,
            student_id="ST-PROMO-2",
            admission_number="ADM-PROMO-2",
            admission_date=timezone.now().date(),
            guardian_name="Guardian",
            guardian_phone="08000000001",
            guardian_relation="Parent",
            current_class=source_class,
        )
        StudentClassPromotion.objects.create(
            tenant=legacy_tenant,
            student=student,
            from_class=source_class,
            to_class=target_class,
            scope="class",
            scope_value="Grade 8 - B",
            batch_reference="TEST-BATCH",
            promoted_by=user,
        )
        self.client.force_authenticate(user=user)

        response = self.client.post(
            "/api/app/classes/promotions/",
            data={
                "action": "preview",
                "scope": "class",
                "source_class_id": source_class.id,
                "target_class_id": target_class.id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["preview"]["summary"]["eligible_students"], 0)
        self.assertEqual(response.data["preview"]["summary"]["duplicate_promotions"], 1)

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_refresh_token_endpoint_allows_refresh_without_access_token(self):
        user = User.objects.create_user(
            email="refresh.admin@school.edu",
            password="AdminPass123",
            first_name="Refresh",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        login_response = self.client.post(
            "/api/auth/login/",
            data={
                "email": user.email,
                "password": "AdminPass123",
            },
            format="json",
        )
        self.assertEqual(login_response.status_code, 200)
        self.assertTrue(login_response.data["success"])
        self.assertIn("refresh", login_response.data)

        # Simulate browser state after access token expiry by omitting Authorization header.
        self.client.credentials()
        refresh_response = self.client.post(
            "/api/auth/refresh/",
            data={"refresh": login_response.data["refresh"]},
            format="json",
        )

        self.assertEqual(refresh_response.status_code, 200)
        self.assertIn("access", refresh_response.data)

    @patch("users.views.ADMIN_OTP_ENABLED", False)
    def test_refresh_token_rejected_once_school_is_suspended(self):
        """Suspension must end an already-open session too, not just block
        new logins - a user signed in before their school got suspended
        shouldn't be able to keep refreshing forever."""
        user = User.objects.create_user(
            email="suspend.admin@school.edu",
            password="AdminPass123",
            first_name="Suspend",
            last_name="Admin",
            role="school_admin",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )

        login_response = self.client.post(
            "/api/auth/login/",
            data={"email": user.email, "password": "AdminPass123"},
            format="json",
        )
        self.assertEqual(login_response.status_code, 200)
        refresh_value = login_response.data["refresh"]

        self.school.is_active = False
        self.school.save(update_fields=["is_active"])

        self.client.credentials()
        refresh_response = self.client.post(
            "/api/auth/refresh/",
            data={"refresh": refresh_value},
            format="json",
        )

        self.assertEqual(refresh_response.status_code, 401)
        self.assertFalse(refresh_response.data["success"])
        self.assertIn("suspended", refresh_response.data["message"].lower())


class NonK12StudentSelfRegistrationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.non_k12_school = SchoolTenant.objects.create(
            name="Vocational Academy",
            schema_name="vocational_academy_20260306",
            school_type=SchoolTenant.NON_K12,
            is_active=True,
        )
        self.k12_school = SchoolTenant.objects.create(
            name="Primary School",
            schema_name="primary_school_20260306",
            school_type=SchoolTenant.K12,
            is_active=True,
        )
        self.inactive_non_k12_school = SchoolTenant.objects.create(
            name="Closed Vocational Academy",
            schema_name="closed_vocational_20260306",
            school_type=SchoolTenant.NON_K12,
            is_active=False,
        )

    def _register_payload(self, school_code, email=None):
        # Unique-per-test email: the IdempotencyMiddleware dedupes identical
        # (anon user, method, path, body) requests for 10s, so a fixed email
        # + fixed school_code across test methods would replay a stale response.
        return {
            "first_name": "New",
            "last_name": "Student",
            "email": email or f"{self._testMethodName}@school.edu",
            "password": "StudentPass123",
            "confirm_password": "StudentPass123",
            "role": "student",
            "guardian_name": "Guardian Person",
            "phone": "+15550001111",
            "school_code": school_code,
            "terms_accepted": True,
        }

    def test_self_registration_succeeds_for_active_non_k12_school_with_credits(self):
        pool = get_or_create_activation_credit_pool(self.non_k12_school)
        pool.balance = 3
        pool.save(update_fields=["balance", "updated_at"])

        response = self.client.post(
            "/api/auth/register/",
            data=self._register_payload(self.non_k12_school.schema_name),
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data["success"])
        self.assertIn("access", response.data)

        user = User.objects.get(email=f"{self._testMethodName}@school.edu")
        self.assertEqual(user.role, "student")
        self.assertEqual(user.tenant_id, self.non_k12_school.id)

        profile = StudentProfile.objects.get(user=user)
        self.assertTrue(profile.student_id)
        self.assertTrue(profile.admission_number)
        self.assertTrue(hasattr(user, "wallet"))

        # One credit was actually consumed from the school's pool, and the
        # student can log in immediately (mirrors an admin manually assigning one).
        pool.refresh_from_db()
        self.assertEqual(pool.balance, 2)
        credit = get_or_create_student_activation_credit(profile)
        self.assertTrue(credit.has_login_credit)

    def test_self_registration_with_guardian_phone_creates_and_links_parent_account(self):
        pool = get_or_create_activation_credit_pool(self.non_k12_school)
        pool.balance = 3
        pool.save(update_fields=["balance", "updated_at"])

        payload = self._register_payload(self.non_k12_school.schema_name)
        payload["guardian_phone"] = "+2348030001122"

        response = self.client.post("/api/auth/register/", data=payload, format="json")

        self.assertEqual(response.status_code, 201, response.data)
        student = User.objects.get(email=f"{self._testMethodName}@school.edu")
        profile = StudentProfile.objects.get(user=student)
        self.assertEqual(profile.guardian_phone, "+2348030001122")

        parent_user = User.objects.get(role="parent", tenant=self.non_k12_school, phone="+2348030001122")
        self.assertEqual(parent_user.first_name, "Guardian")
        parent_profile = ParentProfile.objects.get(user=parent_user)
        self.assertIn(profile, parent_profile.children.all())

    def test_self_registration_without_guardian_phone_creates_no_parent_account(self):
        pool = get_or_create_activation_credit_pool(self.non_k12_school)
        pool.balance = 3
        pool.save(update_fields=["balance", "updated_at"])

        # _register_payload() never sets guardian_phone - matches the
        # pre-existing behavior this test guards: no phone means no
        # de-dup key, so _sync_guardian_parent must not create a parent.
        response = self.client.post(
            "/api/auth/register/",
            data=self._register_payload(self.non_k12_school.schema_name),
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(User.objects.filter(role="parent", tenant=self.non_k12_school).exists())

    def test_self_registration_rejected_for_k12_school(self):
        response = self.client.post(
            "/api/auth/register/",
            data=self._register_payload(self.k12_school.schema_name),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_code", response.data["errors"])
        self.assertIn("non-k12", str(response.data["errors"]).lower())
        self.assertFalse(User.objects.filter(email=f"{self._testMethodName}@school.edu").exists())

    def test_self_registration_rejected_when_pool_has_no_credits(self):
        # Fresh pool defaults to a zero balance.
        response = self.client.post(
            "/api/auth/register/",
            data=self._register_payload(self.non_k12_school.schema_name),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_code", response.data["errors"])
        self.assertIn("activation credit", str(response.data["errors"]).lower())
        # No half-created account left behind.
        self.assertFalse(User.objects.filter(email=f"{self._testMethodName}@school.edu").exists())

    def test_self_registration_rejected_for_inactive_non_k12_school(self):
        response = self.client.post(
            "/api/auth/register/",
            data=self._register_payload(self.inactive_non_k12_school.schema_name),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_code", response.data["errors"])
        self.assertFalse(User.objects.filter(email=f"{self._testMethodName}@school.edu").exists())

    def test_self_registration_rejected_for_nonexistent_school_code(self):
        response = self.client.post(
            "/api/auth/register/",
            data=self._register_payload("does_not_exist_anywhere"),
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("school_code", response.data["errors"])
        self.assertFalse(User.objects.filter(email=f"{self._testMethodName}@school.edu").exists())

    def test_self_registration_never_links_to_a_different_school_via_race(self):
        """A student can never end up linked to a school other than the one whose code they supplied."""
        pool = get_or_create_activation_credit_pool(self.non_k12_school)
        pool.balance = 1
        pool.save(update_fields=["balance", "updated_at"])
        other_pool = get_or_create_activation_credit_pool(self.k12_school)
        other_pool.balance = 10
        other_pool.save(update_fields=["balance", "updated_at"])

        response = self.client.post(
            "/api/auth/register/",
            data=self._register_payload(self.non_k12_school.schema_name),
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        user = User.objects.get(email=f"{self._testMethodName}@school.edu")
        self.assertEqual(user.tenant_id, self.non_k12_school.id)
        self.assertNotEqual(user.tenant_id, self.k12_school.id)


class MessageGroupChatTests(TestCase):
    """Groups are admin-managed (Messaging module): admins create/edit/
    archive/delete groups and manage membership; students only ever view
    and chat in groups they've been assigned to, never create/manage them."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Vocational Academy", schema_name="msggroup_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name="Vocational Academy Legacy", slug="msggroup_school")
        self.other_school = SchoolTenant.objects.create(name="Other Academy", schema_name="msggroup_other_school", is_active=True)

        self.admin = User.objects.create_user(
            email="admin@msggroup.edu", password="AdminPass123", first_name="Admin", last_name="Boss",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.classroom = Class.objects.create(name="Grade 9", section="A", tenant=self.legacy_tenant)
        self.other_classroom = Class.objects.create(name="Grade 10", section="A", tenant=self.legacy_tenant)

        def make_student(email, first_name, classroom=None):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name=first_name, last_name="Learner",
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            profile = StudentProfile.objects.create(
                user=user, student_id=f"STU-{first_name.upper()}", admission_number=f"ADM-{first_name.upper()}",
                admission_date=timezone.now().date(), current_class=classroom,
                guardian_name="Guardian", guardian_phone="+15550001111", guardian_relation="Parent",
            )
            return user, profile

        self.alice, self.alice_profile = make_student("alice@msggroup.edu", "Alice", self.classroom)
        self.bob, self.bob_profile = make_student("bob@msggroup.edu", "Bob", self.classroom)
        self.carol, self.carol_profile = make_student("carol@msggroup.edu", "Carol", self.other_classroom)
        self.teacher = User.objects.create_user(
            email="teacher@msggroup.edu", password="TeacherPass123", first_name="Teacher", last_name="Staff",
            role="teacher", tenant=self.school, is_active=True, is_verified=True,
        )
        self.outsider_admin = User.objects.create_user(
            email="outsider@msggroup.edu", password="AdminPass123", first_name="Outsider", last_name="Admin",
            role="school_admin", tenant=self.other_school, is_active=True, is_verified=True,
        )

    def _create_group(self, name="Study Squad", class_id=None, student_profile_ids=None):
        self.client.force_authenticate(user=self.admin)
        return self.client.post(
            "/api/app/messages/groups/",
            data={
                "name": f"{name} [{self._testMethodName}]",
                "class_id": str(class_id) if class_id else "",
                "student_profile_ids": [str(i) for i in (student_profile_ids or [])],
            },
            format="json",
        )

    def test_admin_can_create_group_tied_to_a_class(self):
        response = self._create_group(class_id=self.classroom.id)

        self.assertEqual(response.status_code, 201, response.data)
        group = response.data["group"]
        self.assertEqual(group["member_count"], 2)  # alice + bob, both in self.classroom
        self.assertEqual(group["status"], "active")
        member_emails = {m["email"] for m in group["members"]}
        self.assertEqual(member_emails, {self.alice.email, self.bob.email})

    def test_admin_can_create_custom_group_from_individual_students(self):
        response = self._create_group(student_profile_ids=[self.alice_profile.id, self.carol_profile.id])

        self.assertEqual(response.status_code, 201, response.data)
        group = response.data["group"]
        self.assertIsNone(group["school_class"])
        self.assertEqual(group["member_count"], 2)

    def test_student_cannot_create_group(self):
        self.client.force_authenticate(user=self.alice)
        response = self.client.post("/api/app/messages/groups/", data={"name": "Nope"}, format="json")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(MessageGroup.objects.exists())

    def test_teacher_cannot_create_group(self):
        self.client.force_authenticate(user=self.teacher)
        response = self.client.post("/api/app/messages/groups/", data={"name": "Nope"}, format="json")

        self.assertEqual(response.status_code, 403)
        self.assertFalse(MessageGroup.objects.exists())

    def test_admin_can_edit_archive_and_reactivate_group(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id]).data["group"]["id"]

        rename = self.client.patch(f"/api/app/messages/groups/{group_id}/", data={"name": "Renamed"}, format="json")
        self.assertEqual(rename.status_code, 200)
        self.assertEqual(rename.data["group"]["name"], "Renamed")

        archive = self.client.patch(f"/api/app/messages/groups/{group_id}/", data={"is_active": False}, format="json")
        self.assertEqual(archive.data["group"]["status"], "inactive")

        reactivate = self.client.patch(f"/api/app/messages/groups/{group_id}/", data={"is_active": True}, format="json")
        self.assertEqual(reactivate.data["group"]["status"], "active")

    def test_admin_can_add_and_remove_individual_member(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id]).data["group"]["id"]

        add = self.client.post(
            f"/api/app/messages/groups/{group_id}/members/",
            data={"student_profile_ids": [str(self.carol_profile.id)]},
            format="json",
        )
        self.assertEqual(add.status_code, 200, add.data)
        self.assertEqual(add.data["group"]["member_count"], 2)

        remove = self.client.delete(f"/api/app/messages/groups/{group_id}/members/{self.carol.id}/")
        self.assertEqual(remove.status_code, 200)
        self.assertEqual(remove.data["group"]["member_count"], 1)

    def test_admin_can_add_entire_class_in_one_click(self):
        group_id = self._create_group(student_profile_ids=[self.carol_profile.id]).data["group"]["id"]

        response = self.client.post(
            f"/api/app/messages/groups/{group_id}/add-class/", data={"class_id": str(self.classroom.id)}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["group"]["member_count"], 3)  # carol + alice + bob

    def test_admin_can_delete_group(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id]).data["group"]["id"]
        response = self.client.delete(f"/api/app/messages/groups/{group_id}/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MessageGroup.objects.filter(id=group_id).exists())

    def test_admin_can_message_any_group_without_being_a_member(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id]).data["group"]["id"]

        response = self.client.post(
            f"/api/app/messages/groups/{group_id}/messages/",
            data={"body": "Welcome everyone!", "is_announcement": True},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data["group_message"]["is_announcement"])

    def test_member_can_read_and_reply_but_non_member_cannot(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id, self.bob_profile.id]).data["group"]["id"]

        self.client.force_authenticate(user=self.alice)
        send = self.client.post(f"/api/app/messages/groups/{group_id}/messages/", data={"body": "Hi Bob"}, format="json")
        self.assertEqual(send.status_code, 201, send.data)

        self.client.force_authenticate(user=self.bob)
        detail = self.client.get(f"/api/app/messages/groups/{group_id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(len(detail.data["group"]["messages"]), 1)
        self.assertEqual(detail.data["group"]["unread"], 1)

        mark_read = self.client.post(f"/api/app/messages/groups/{group_id}/read/")
        self.assertEqual(mark_read.status_code, 200)

        self.client.force_authenticate(user=self.carol)
        forbidden = self.client.get(f"/api/app/messages/groups/{group_id}/")
        self.assertEqual(forbidden.status_code, 404)

    def test_students_only_see_their_own_assigned_groups(self):
        self._create_group(name="Alice Group", student_profile_ids=[self.alice_profile.id])
        self._create_group(name="Carol Group", student_profile_ids=[self.carol_profile.id])

        self.client.force_authenticate(user=self.alice)
        response = self.client.get("/api/app/messages/groups/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["groups"]), 1)
        self.assertTrue(response.data["groups"][0]["name"].startswith("Alice Group"))

    def test_admin_list_shows_every_tenant_group_regardless_of_membership(self):
        self._create_group(name="Alice Group", student_profile_ids=[self.alice_profile.id])
        self._create_group(name="Carol Group", student_profile_ids=[self.carol_profile.id])

        response = self.client.get("/api/app/messages/groups/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["groups"]), 2)

    def test_cross_tenant_admin_cannot_access_group(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id]).data["group"]["id"]

        self.client.force_authenticate(user=self.outsider_admin)
        response = self.client.get(f"/api/app/messages/groups/{group_id}/")
        self.assertEqual(response.status_code, 404)

    def test_messages_snapshot_reports_can_manage_groups_flag(self):
        self.client.force_authenticate(user=self.admin)
        admin_response = self.client.get("/api/app/messages/")
        self.assertTrue(admin_response.data["can_manage_groups"])
        self.assertTrue(len(admin_response.data["class_options"]) >= 1)

        self.client.force_authenticate(user=self.alice)
        student_response = self.client.get("/api/app/messages/")
        self.assertFalse(student_response.data["can_manage_groups"])

    def test_member_can_send_meeting_invite_in_group(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id, self.bob_profile.id]).data["group"]["id"]

        self.client.force_authenticate(user=self.alice)
        response = self.client.post(
            f"/api/app/messages/groups/{group_id}/messages/",
            data={"body": "Let's meet now", "meet_link": "https://meet.google.com/abc-defg-hij"},
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.data)
        attachment = response.data["group_message"]["attachments"][-1]
        self.assertEqual(attachment["url"], "https://meet.google.com/abc-defg-hij")
        self.assertEqual(attachment["content_type"], "meeting/google-meet")

        message_id = response.data["group_message"]["id"]
        notification = Notification.objects.get(user=self.bob, reference_id=message_id)
        self.assertEqual(notification.action_url, "https://meet.google.com/abc-defg-hij")
        self.assertEqual(notification.action_text, "Join Meeting")
        self.assertIn("Meeting invite", notification.title)

        admin_notification = Notification.objects.get(
            user=self.admin, event_type="meeting_invite", action_url="https://meet.google.com/abc-defg-hij",
        )
        self.assertEqual(admin_notification.action_text, "Join Meeting")

    def test_group_meeting_invite_rejects_a_non_meet_link(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id]).data["group"]["id"]

        self.client.force_authenticate(user=self.alice)
        response = self.client.post(
            f"/api/app/messages/groups/{group_id}/messages/",
            data={"body": "Let's meet now", "meet_link": "https://evil.example.com/not-meet"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)

    def test_non_member_cannot_send_meeting_invite_in_group(self):
        group_id = self._create_group(student_profile_ids=[self.alice_profile.id]).data["group"]["id"]

        self.client.force_authenticate(user=self.carol)
        response = self.client.post(
            f"/api/app/messages/groups/{group_id}/messages/",
            data={"body": "Let's meet now", "meet_link": "https://meet.google.com/abc-defg-hij"},
            format="json",
        )

        self.assertEqual(response.status_code, 404)


class KidsMonitorExpiryTests(TestCase):
    """Non-K12 Child Monitor subscriptions renew monthly, like activation credits;
    K12 stays indefinite until an admin manually deactivates it."""

    def setUp(self):
        self.non_k12_school = SchoolTenant.objects.create(
            name="Vocational Academy",
            schema_name="km_non_k12_20260306",
            school_type=SchoolTenant.NON_K12,
            is_active=True,
        )
        self.k12_school = SchoolTenant.objects.create(
            name="Primary School",
            schema_name="km_k12_20260306",
            school_type=SchoolTenant.K12,
            is_active=True,
        )
        self.admin = User.objects.create_user(
            email="km.admin@school.edu",
            password="AdminPass123",
            first_name="KM",
            last_name="Admin",
            role="school_admin",
            tenant=self.non_k12_school,
            is_active=True,
            is_verified=True,
        )
        parent_user = User.objects.create_user(
            email="km.parent@school.edu",
            password="ParentPass123",
            first_name="KM",
            last_name="Parent",
            role="parent",
            tenant=self.non_k12_school,
            is_active=True,
            is_verified=True,
        )
        self.parent_profile = ParentProfile.objects.create(user=parent_user)
        self.client = APIClient()

    def test_activation_sets_one_month_expiry_for_non_k12(self):
        sub = activate_kids_monitor_subscription(self.parent_profile, self.non_k12_school, reference="km-test-1")
        self.assertTrue(sub.is_active)
        self.assertIsNotNone(sub.expires_at)
        self.assertTrue(sub.is_currently_active)
        self.assertLess(sub.expires_at, timezone.now() + timedelta(days=32))
        self.assertGreater(sub.expires_at, timezone.now() + timedelta(days=27))

    def test_activation_leaves_no_expiry_for_k12(self):
        k12_parent_user = User.objects.create_user(
            email="km.k12.parent@school.edu",
            password="ParentPass123",
            first_name="KM",
            last_name="K12Parent",
            role="parent",
            tenant=self.k12_school,
            is_active=True,
            is_verified=True,
        )
        k12_parent_profile = ParentProfile.objects.create(user=k12_parent_user)
        sub = activate_kids_monitor_subscription(k12_parent_profile, self.k12_school, reference="km-test-2")
        self.assertTrue(sub.is_active)
        self.assertIsNone(sub.expires_at)
        self.assertTrue(sub.is_currently_active)

    def test_is_currently_active_respects_expiry(self):
        sub = KidsMonitorSubscription.objects.create(
            parent=self.parent_profile,
            school=self.non_k12_school,
            is_active=True,
            activated_at=timezone.now(),
            expires_at=timezone.now() - timedelta(days=1),
        )
        self.assertFalse(sub.is_currently_active)

    def test_kids_monitor_verify_endpoint_sets_expiry_for_non_k12(self):
        self.client.force_authenticate(user=self.admin)
        with patch("finance.services.verify_paystack_transaction", return_value={"status": "success"}):
            response = self.client.post(
                f"/api/app/kids-monitor/{self.parent_profile.id}/verify/",
                data={"reference": "km-endpoint-test"},
                format="json",
            )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["success"])
        self.assertIsNotNone(response.data.get("expires_at"))
        sub = KidsMonitorSubscription.objects.get(parent=self.parent_profile)
        self.assertTrue(sub.is_active)
        self.assertIsNotNone(sub.expires_at)

    def test_kids_monitor_initiate_blocks_active_but_allows_renewal_after_expiry(self):
        self.client.force_authenticate(user=self.admin)
        activate_kids_monitor_subscription(self.parent_profile, self.non_k12_school, reference="km-active")

        blocked = self.client.post(f"/api/app/kids-monitor/{self.parent_profile.id}/initiate/", format="json")
        self.assertEqual(blocked.status_code, 400)
        self.assertFalse(blocked.data["success"])

        sub = self.parent_profile.kids_monitor
        sub.expires_at = timezone.now() - timedelta(days=1)
        sub.save(update_fields=["expires_at"])

        with patch("finance.services.verify_paystack_transaction", return_value={"status": "success"}):
            renewed = self.client.post(f"/api/app/kids-monitor/{self.parent_profile.id}/initiate/", format="json")
        self.assertEqual(renewed.status_code, 200, renewed.data)
        self.assertTrue(renewed.data["success"])
        self.assertTrue(renewed.data.get("already_paid"))
        sub.refresh_from_db()
        self.assertTrue(sub.is_currently_active)

    @patch("requests.post")
    def test_fresh_initiate_does_not_call_paystack_initialize_itself(self, mock_post):
        """Regression: kids_monitor_initiate used to call Paystack's
        /transaction/initialize server-side, then hand the same reference to
        the frontend's PaystackPop.setup({ref, ...}), which performs its own
        initialize/charge - Paystack rejects re-initializing the same
        reference, so the popup failed with "Duplicate transaction
        reference" on every attempt."""
        self.client.force_authenticate(user=self.admin)

        response = self.client.post(f"/api/app/kids-monitor/{self.parent_profile.id}/initiate/", format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["success"])
        self.assertTrue(response.data["reference"].startswith("km-"))
        mock_post.assert_not_called()

        sub = KidsMonitorSubscription.objects.get(parent=self.parent_profile)
        self.assertFalse(sub.is_active)
        self.assertEqual(sub.paystack_ref, response.data["reference"])


@override_settings(ADMIN_OTP_DEBUG_CODE_ENABLED=True)
class PasswordResetOtpTests(TestCase):
    def setUp(self):
        # This class calls password-reset endpoints many times across its
        # methods, all sharing the same per-IP 'auth' throttle scope (see
        # users.views.AuthRateThrottle) - clear it so one method's calls
        # don't push a later method over the limit.
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()
        # Unique-per-test email: the IdempotencyMiddleware dedupes identical
        # (anon user, method, path, body) requests for 10s, so reusing the
        # same email across test methods would replay a stale cached response.
        # role="parent" avoids the strict school_code-at-login requirement that
        # applies to teacher/student/staff/accountant roles — irrelevant here
        # since password reset itself is role-agnostic.
        self.user = User.objects.create_user(
            email=f"reset.{self._testMethodName}@school.edu",
            password="OldPass123",
            first_name="Reset",
            last_name="Me",
            role="parent",
            is_active=True,
            is_verified=True,
        )

    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>code</p>")
    def _request_otp(self, _render_to_string, _send_mail):
        response = self.client.post(
            "/api/auth/password-reset/",
            data={"email": self.user.email},
            format="json",
        )
        return response

    def test_request_reset_sends_otp_and_matches_shape_for_unknown_email(self):
        real_response = self._request_otp()
        self.assertEqual(real_response.status_code, 200)
        self.assertTrue(real_response.data["success"])
        self.assertTrue(real_response.data["requires_otp"])
        self.assertTrue(real_response.data["otp_challenge"])
        self.assertIn("debug_otp", real_response.data)

        fake_response = self.client.post(
            "/api/auth/password-reset/",
            data={"email": "no.such.user@school.edu"},
            format="json",
        )
        self.assertEqual(fake_response.status_code, 200)
        self.assertTrue(fake_response.data["success"])
        self.assertTrue(fake_response.data["requires_otp"])
        self.assertTrue(fake_response.data["otp_challenge"])
        # Anti-enumeration: identical message regardless of whether the account exists.
        self.assertEqual(fake_response.data["message"], real_response.data["message"])
        self.assertNotIn("debug_otp", fake_response.data)

    def test_confirm_with_correct_code_resets_password(self):
        otp_response = self._request_otp()
        code = otp_response.data["debug_otp"]
        challenge = otp_response.data["otp_challenge"]

        confirm_response = self.client.post(
            "/api/auth/password-reset/confirm/",
            data={
                "email": self.user.email,
                "code": code,
                "challenge": challenge,
                "password": "BrandNewPass123",
                "confirm_password": "BrandNewPass123",
            },
            format="json",
        )
        self.assertEqual(confirm_response.status_code, 200)
        self.assertTrue(confirm_response.data["success"])

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("BrandNewPass123"))
        self.assertIsNone(self.user.password_reset_token)
        self.assertIsNone(self.user.password_reset_challenge)

    def test_confirm_with_wrong_code_decrements_attempts_and_eventually_locks_code(self):
        otp_response = self._request_otp()
        challenge = otp_response.data["otp_challenge"]

        last_response = None
        for _ in range(5):
            last_response = self.client.post(
                "/api/auth/password-reset/confirm/",
                data={
                    "email": self.user.email,
                    "code": "000000",
                    "challenge": challenge,
                    "password": "BrandNewPass123",
                    "confirm_password": "BrandNewPass123",
                },
                format="json",
            )
            self.assertEqual(last_response.status_code, 400)
            self.assertFalse(last_response.data["success"])

        self.assertIn("too many", last_response.data["message"].lower())

        self.user.refresh_from_db()
        self.assertIsNone(self.user.password_reset_token)

        # Old password must still work — nothing was actually reset.
        self.assertTrue(self.user.check_password("OldPass123"))

    def test_confirm_rejects_expired_code(self):
        otp_response = self._request_otp()
        code = otp_response.data["debug_otp"]
        challenge = otp_response.data["otp_challenge"]

        self.user.refresh_from_db()
        self.user.password_reset_sent_at = timezone.now() - timedelta(minutes=11)
        self.user.save(update_fields=["password_reset_sent_at"])

        response = self.client.post(
            "/api/auth/password-reset/confirm/",
            data={
                "email": self.user.email,
                "code": code,
                "challenge": challenge,
                "password": "BrandNewPass123",
                "confirm_password": "BrandNewPass123",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertIn("expired", response.data["message"].lower())

    def test_confirm_rejects_mismatched_challenge(self):
        otp_response = self._request_otp()
        code = otp_response.data["debug_otp"]

        response = self.client.post(
            "/api/auth/password-reset/confirm/",
            data={
                "email": self.user.email,
                "code": code,
                "challenge": "not-the-right-challenge",
                "password": "BrandNewPass123",
                "confirm_password": "BrandNewPass123",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])

    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>code</p>")
    def test_resend_issues_a_new_challenge(self, _render_to_string, _send_mail):
        otp_response = self._request_otp()
        first_challenge = otp_response.data["otp_challenge"]

        resend_response = self.client.post(
            "/api/auth/password-reset/resend/",
            data={"email": self.user.email, "challenge": first_challenge},
            format="json",
        )
        self.assertEqual(resend_response.status_code, 200)
        self.assertTrue(resend_response.data["success"])
        self.assertTrue(resend_response.data["otp_challenge"])
        self.assertNotEqual(resend_response.data["otp_challenge"], first_challenge)


class SchoolActivitiesOnTimetableTests(TestCase):
    """Admin-set school activities should surface to students, teachers, and
    non-teaching staff via the shared timetables endpoint."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Activities School",
            schema_name="activities_school_20260716",
            is_active=True,
        )
        self.tenant = Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)
        self.student_user = User.objects.create_user(
            email="student@activities.edu",
            password="StudentPass123",
            first_name="Stu",
            last_name="Dent",
            role="student",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@activities.edu",
            password="TeacherPass123",
            first_name="Tea",
            last_name="Cher",
            role="teacher",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        self.staff_user = User.objects.create_user(
            email="staff@activities.edu",
            password="StaffPass123",
            first_name="Non",
            last_name="Teaching",
            role="staff",
            tenant=self.school,
            is_active=True,
            is_verified=True,
        )
        today = timezone.localdate()
        self.upcoming_activity = SchoolActivityCalendar.objects.create(
            tenant=self.tenant,
            month=today.month,
            year=today.year,
            title="Inter-House Sports",
            activity_date=today + timedelta(days=5),
            description="Annual sports day",
            color="#22C55E",
        )
        self.past_activity = SchoolActivityCalendar.objects.create(
            tenant=self.tenant,
            month=1,
            year=2020,
            title="Old Assembly",
            activity_date=date(2020, 1, 10),
        )

    def _activity_titles(self, response):
        return [item["title"] for item in response.data["school_activities"]]

    def test_student_sees_upcoming_school_activity_not_past_one(self):
        self.client.force_authenticate(user=self.student_user)
        response = self.client.get("/api/app/timetables/")

        self.assertEqual(response.status_code, 200)
        titles = self._activity_titles(response)
        self.assertIn("Inter-House Sports", titles)
        self.assertNotIn("Old Assembly", titles)

    def test_teacher_sees_upcoming_school_activity(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get("/api/app/timetables/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("Inter-House Sports", self._activity_titles(response))

    def test_non_teaching_staff_sees_upcoming_school_activity(self):
        self.client.force_authenticate(user=self.staff_user)
        response = self.client.get("/api/app/timetables/")

        self.assertEqual(response.status_code, 200)
        # Staff have no class assigned, so no timetable entries - but they
        # should still see tenant-wide school activities.
        self.assertEqual(response.data["entries"], [])
        self.assertIn("Inter-House Sports", self._activity_titles(response))


class TimetableSettingsAndGeneratorTests(TestCase):
    """The generator's one hard rule: it may only ever fill an empty slot,
    never touch/overwrite an existing TimetableEntry - so it's always safe
    to press again after an admin has hand-edited part of the timetable."""

    def setUp(self):
        # The project-wide IdempotencyMiddleware caches successful POST
        # responses by (user id, method, path, body) for 10s - a stale entry
        # from a previous test's identical request would otherwise get
        # replayed here instead of actually reaching the view.
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Timetable School", schema_name="timetable_school_20260828", is_active=True,
        )
        self.legacy_tenant = Tenant.objects.create(slug=self.school.schema_name, name=self.school.name)
        self.admin_user = User.objects.create_user(
            email="admin@timetable.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@timetable.edu", password="TeacherPass123", first_name="Tea", last_name="Cher",
            role="teacher", tenant=self.school, is_active=True, is_verified=True,
        )
        TeacherProfile.objects.create(
            user=self.teacher_user, employee_id="TCH-TT-1", qualification="B.Ed",
            specialization="Mathematics", hire_date=date(2020, 1, 1),
        )
        self.math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        self.english = Subject.objects.create(tenant=self.legacy_tenant, name="English", code="ENG")
        self.class_a = Class.objects.create(name="Grade 8", section="A", tenant=self.legacy_tenant)
        self.class_a.subjects.set([self.math, self.english])
        self.class_b = Class.objects.create(name="Grade 9", section="A", tenant=self.legacy_tenant)
        self.class_b.subjects.set([self.math])
        self.teacher_user.teacher_profile.subjects.set([self.math])
        self.teacher_user.teacher_profile.assigned_classes.set([self.class_a, self.class_b])

    def tearDown(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()

    def test_settings_get_returns_sensible_defaults_without_creating_a_row(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.get("/api/app/timetables/settings/")

        self.assertEqual(response.status_code, 200)
        settings_data = response.data["settings"]
        self.assertEqual(settings_data["periods_per_day"], 8)
        self.assertEqual(settings_data["period_duration_minutes"], 40)
        self.assertEqual(settings_data["school_days"], [0, 1, 2, 3, 4])
        self.assertEqual(len(settings_data["time_slots"]), 8)
        self.assertFalse(TimetableSettings.objects.filter(tenant=self.legacy_tenant).exists())

    def test_settings_patch_saves_and_persists(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch(
            "/api/app/timetables/settings/",
            {"periods_per_day": 6, "period_duration_minutes": 45, "day_start_time": "09:00", "school_days": [0, 1, 2, 3, 4, 5]},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        saved = TimetableSettings.objects.get(tenant=self.legacy_tenant)
        self.assertEqual(saved.periods_per_day, 6)
        self.assertEqual(saved.period_duration_minutes, 45)
        self.assertEqual(saved.day_start_time.strftime("%H:%M"), "09:00")
        self.assertEqual(saved.school_days, [0, 1, 2, 3, 4, 5])

    def test_settings_patch_rejects_invalid_values(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch("/api/app/timetables/settings/", {"periods_per_day": 0}, format="json")
        self.assertEqual(response.status_code, 400)
        response = self.client.patch("/api/app/timetables/settings/", {"school_days": []}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_non_admin_cannot_reach_settings_or_generate(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self.client.get("/api/app/timetables/settings/").status_code, 403)
        self.assertEqual(self.client.post("/api/app/timetables/generate/").status_code, 403)

    def test_generate_fills_every_configured_slot_for_each_class(self):
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post("/api/app/timetables/generate/", {}, format="json")

        self.assertEqual(response.status_code, 200)
        # 8 periods x 5 days = 40 slots per class, 2 classes with subjects assigned.
        self.assertEqual(response.data["created_count"], 80)
        self.assertEqual(TimetableEntry.objects.filter(class_group=self.class_a).count(), 40)
        self.assertEqual(TimetableEntry.objects.filter(class_group=self.class_b).count(), 40)

    def test_generate_never_touches_an_existing_entry(self):
        manual_entry = TimetableEntry.objects.create(
            tenant=self.legacy_tenant, class_group=self.class_a, subject=self.english,
            title="", teacher=None, day_of_week=TimetableEntry.MONDAY,
            start_time=time(8, 0), end_time=time(8, 40), room="Hand-picked room",
        )

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post("/api/app/timetables/generate/", {"class_ids": [self.class_a.id]}, format="json")
        self.assertEqual(response.status_code, 200)

        manual_entry.refresh_from_db()
        self.assertEqual(manual_entry.subject_id, self.english.id)
        self.assertEqual(manual_entry.room, "Hand-picked room")
        self.assertIsNone(manual_entry.teacher_id)
        # The generator's own count of skipped slots should reflect the one
        # slot the manual entry already occupies.
        self.assertGreaterEqual(response.data["skipped_existing_count"], 1)

    def test_generate_is_idempotent_second_call_creates_nothing_new(self):
        self.client.force_authenticate(user=self.admin_user)
        first = self.client.post("/api/app/timetables/generate/", {}, format="json")
        self.assertGreater(first.data["created_count"], 0)
        total_after_first = TimetableEntry.objects.count()

        # A byte-identical second request would be replayed by the project's
        # IdempotencyMiddleware (10s window) rather than actually reaching the
        # view again - passing a harmless extra field defeats that fingerprint
        # so this genuinely re-runs generate_timetable and proves its own
        # "skip anything already filled" logic, not just the cache replay.
        second = self.client.post("/api/app/timetables/generate/", {"_retry": "second-call"}, format="json")
        self.assertEqual(second.data["created_count"], 0)
        self.assertEqual(TimetableEntry.objects.count(), total_after_first)

    def test_generate_never_double_books_a_teacher_across_classes(self):
        self.client.force_authenticate(user=self.admin_user)
        self.client.post("/api/app/timetables/generate/", {}, format="json")

        teacher_bookings = TimetableEntry.objects.filter(teacher=self.teacher_user).values_list(
            "day_of_week", "start_time"
        )
        # Same (day, start_time) pair must never appear twice for this teacher,
        # even though they're eligible for Mathematics in both classes.
        self.assertEqual(len(teacher_bookings), len(set(teacher_bookings)))

    def test_generate_skips_a_class_with_no_subjects_assigned(self):
        empty_class = Class.objects.create(name="Grade 10", section="A", tenant=self.legacy_tenant)
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.post("/api/app/timetables/generate/", {"class_ids": [empty_class.id]}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["created_count"], 0)

    def test_editing_an_entry_into_a_clash_is_rejected(self):
        first = TimetableEntry.objects.create(
            tenant=self.legacy_tenant, class_group=self.class_a, subject=self.math,
            teacher=self.teacher_user, day_of_week=TimetableEntry.MONDAY,
            start_time=time(8, 0), end_time=time(8, 40),
        )
        second = TimetableEntry.objects.create(
            tenant=self.legacy_tenant, class_group=self.class_a, subject=self.english,
            teacher=None, day_of_week=TimetableEntry.MONDAY,
            start_time=time(8, 40), end_time=time(9, 20),
        )

        self.client.force_authenticate(user=self.admin_user)
        response = self.client.patch(
            f"/api/app/timetables/{second.id}/", {"start_time": "08:00", "end_time": "08:40"}, format="json",
        )
        self.assertEqual(response.status_code, 400)
        second.refresh_from_db()
        self.assertEqual(second.start_time.strftime("%H:%M"), "08:40")


class AuthRateThrottleTests(TestCase):
    """Login/register/create-school/password-reset used to have zero rate
    limiting - a script could brute-force credentials with no server-side
    slowdown at all."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()

    def tearDown(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()

    def test_login_gets_throttled_after_too_many_attempts_from_same_ip(self):
        for _ in range(20):
            response = self.client.post(
                "/api/auth/login/",
                {"email": "nobody@nowhere.test", "password": "wrong"},
                format="json",
            )
            self.assertNotEqual(response.status_code, 429)

        throttled = self.client.post(
            "/api/auth/login/",
            {"email": "nobody@nowhere.test", "password": "wrong"},
            format="json",
        )
        self.assertEqual(throttled.status_code, 429)

    def test_throttle_bucket_is_shared_across_the_auth_endpoints(self):
        """login and create-school share the same 'auth' scope/IP bucket -
        a script can't dodge the limit by rotating which endpoint it hits."""
        for _ in range(20):
            self.client.post(
                "/api/auth/login/",
                {"email": "nobody@nowhere.test", "password": "wrong"},
                format="json",
            )

        throttled = self.client.post(
            "/api/auth/create-school/",
            {"school_name": "Throttle Test Academy", "email": "throttle@test.edu"},
            format="json",
        )
        self.assertEqual(throttled.status_code, 429)


class StudentActivityTitleNonK12Tests(TestCase):
    """Student activity titles (leadership/extracurricular roles) are a
    K-12-only feature - Non-K12 schools must not be able to see, manage, or
    assign them at all."""

    def setUp(self):
        self.client = APIClient()
        self.k12_school = SchoolTenant.objects.create(
            name="K12 Activity School", schema_name="k12_activity_school", school_type=SchoolTenant.K12, is_active=True,
        )
        self.non_k12_school = SchoolTenant.objects.create(
            name="Non-K12 Activity School", schema_name="non_k12_activity_school", school_type=SchoolTenant.NON_K12, is_active=True,
        )
        self.k12_admin = User.objects.create_user(
            email="k12.admin@activity.edu", password="AdminPass123", first_name="K12", last_name="Admin",
            role="school_admin", tenant=self.k12_school, is_active=True, is_verified=True,
        )
        self.non_k12_admin = User.objects.create_user(
            email="nonk12.admin@activity.edu", password="AdminPass123", first_name="NonK12", last_name="Admin",
            role="school_admin", tenant=self.non_k12_school, is_active=True, is_verified=True,
        )
        self.k12_legacy_tenant = Tenant.objects.create(name=self.k12_school.name, slug=self.k12_school.schema_name)
        self.non_k12_legacy_tenant = Tenant.objects.create(name=self.non_k12_school.name, slug=self.non_k12_school.schema_name)
        self.k12_class = Class.objects.create(name="Grade 5", section="A", tenant=self.k12_legacy_tenant)
        self.non_k12_class = Class.objects.create(name="Cohort 1", section="A", tenant=self.non_k12_legacy_tenant)

    def test_k12_admin_can_list_and_create_activity_titles(self):
        self.client.force_authenticate(user=self.k12_admin)

        listed = self.client.get("/api/app/students/activity-titles/")
        self.assertEqual(listed.status_code, 200)

        created = self.client.post(
            "/api/app/students/activity-titles/",
            {"name": "Head Boy", "star_rating": "5"},
            format="json",
        )
        self.assertEqual(created.status_code, 201, created.data)

    def test_non_k12_admin_cannot_list_activity_titles(self):
        self.client.force_authenticate(user=self.non_k12_admin)
        response = self.client.get("/api/app/students/activity-titles/")
        self.assertEqual(response.status_code, 403)

    def test_non_k12_admin_cannot_create_activity_title(self):
        self.client.force_authenticate(user=self.non_k12_admin)
        response = self.client.post(
            "/api/app/students/activity-titles/",
            {"name": "Cohort Lead", "star_rating": "3"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(StudentActivityTitle.objects.filter(tenant=self.non_k12_school, name="Cohort Lead").exists())

    def test_non_k12_admin_cannot_update_or_delete_existing_activity_title(self):
        title = StudentActivityTitle.objects.create(tenant=self.non_k12_school, name="Leftover Title", star_rating=2)
        self.client.force_authenticate(user=self.non_k12_admin)

        patched = self.client.patch(
            f"/api/app/students/activity-titles/{title.id}/",
            {"name": "Renamed"},
            format="json",
        )
        self.assertEqual(patched.status_code, 403)

        deleted = self.client.delete(f"/api/app/students/activity-titles/{title.id}/")
        self.assertEqual(deleted.status_code, 403)

    def test_creating_student_with_activity_title_id_is_ignored_for_non_k12(self):
        title = StudentActivityTitle.objects.create(tenant=self.non_k12_school, name="Ignored Title", star_rating=1)
        self.client.force_authenticate(user=self.non_k12_admin)

        response = self.client.post(
            "/api/app/students/create/",
            {
                "student_email": "nonk12.student@activity.edu",
                "first_name": "NonK12",
                "last_name": "Student",
                "guardian_name": "Guardian",
                "guardian_phone": "+15550001111",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "class_id": self.non_k12_class.id,
                "extra_curricular_activity_title_id": str(title.id),
            },
        )

        self.assertEqual(response.status_code, 201, response.data)
        profile = StudentProfile.objects.get(user__email="nonk12.student@activity.edu")
        self.assertIsNone(profile.extra_curricular_activity_title)

    def test_creating_student_with_activity_title_id_still_works_for_k12(self):
        title = StudentActivityTitle.objects.create(tenant=self.k12_school, name="Class Prefect", star_rating=4)
        self.client.force_authenticate(user=self.k12_admin)

        response = self.client.post(
            "/api/app/students/create/",
            {
                "student_email": "k12.student@activity.edu",
                "first_name": "K12",
                "last_name": "Student",
                "guardian_name": "Guardian",
                "guardian_phone": "+15550002222",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "class_id": self.k12_class.id,
                "extra_curricular_activity_title_id": str(title.id),
            },
        )

        self.assertEqual(response.status_code, 201, response.data)
        profile = StudentProfile.objects.get(user__email="k12.student@activity.edu")
        self.assertEqual(profile.extra_curricular_activity_title_id, title.id)

    def test_editing_student_with_activity_title_id_is_ignored_for_non_k12(self):
        title = StudentActivityTitle.objects.create(tenant=self.non_k12_school, name="Ignored Edit Title", star_rating=1)
        self.client.force_authenticate(user=self.non_k12_admin)

        created = self.client.post(
            "/api/app/students/create/",
            {
                "student_email": "nonk12.edit@activity.edu",
                "first_name": "NonK12",
                "last_name": "Edit",
                "guardian_name": "Guardian",
                "guardian_phone": "+15550003333",
                "student_password": "StudentPass123",
                "confirm_student_password": "StudentPass123",
                "class_id": self.non_k12_class.id,
            },
        )
        self.assertEqual(created.status_code, 201, created.data)
        student_id = created.data["student"]["id"]

        response = self.client.patch(
            f"/api/app/students/{student_id}/",
            {"extra_curricular_activity_title_id": str(title.id)},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        profile = StudentProfile.objects.get(user__email="nonk12.edit@activity.edu")
        self.assertIsNone(profile.extra_curricular_activity_title)


class ProprietorDashboardAPITests(TestCase):
    """school_superadmin (proprietor) accounts have no single tenant - they
    manage several schools under one SchoolGroup instead. See
    users/proprietor_views.py."""

    def setUp(self):
        self.client = APIClient()
        self.proprietor = User.objects.create_user(
            email="owner@xcelgroup.edu",
            password="OwnerPass123",
            first_name="Xcel",
            last_name="Owner",
            role="school_superadmin",
            is_active=True,
            is_verified=True,
        )
        self.group = SchoolGroup.objects.create(name="Xcel Schools Group", owner=self.proprietor)
        self.proprietor.school_group = self.group
        self.proprietor.save(update_fields=["school_group"])
        self.client.force_authenticate(user=self.proprietor)

    def test_overview_returns_group_name_and_empty_schools_list(self):
        response = self.client.get("/api/app/proprietor/overview/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["school_group"]["name"], "Xcel Schools Group")
        self.assertEqual(response.data["schools"], [])
        self.assertEqual(response.data["totals"]["students"], 0)

    def test_create_school_creates_real_tenant_linked_to_group(self):
        response = self.client.post(
            "/api/app/proprietor/schools/",
            {"name": "Xcel Academy - Lekki", "address": "12 Admiralty Way", "email": "lekki@xcelgroup.edu"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        school = SchoolTenant.objects.get(name="Xcel Academy - Lekki")
        self.assertEqual(school.school_group_id, self.group.id)
        self.assertTrue(school.schema_name)

        overview = self.client.get("/api/app/proprietor/overview/")
        self.assertEqual(len(overview.data["schools"]), 1)
        self.assertEqual(overview.data["schools"][0]["name"], "Xcel Academy - Lekki")

    def test_create_school_requires_a_name(self):
        response = self.client.post("/api/app/proprietor/schools/", {"name": "  "}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_add_school_admin_creates_user_sends_email_and_hides_password(self):
        school = SchoolTenant.objects.create(
            name="Xcel Academy - Ikeja",
            schema_name="xcel_ikeja",
            school_group=self.group,
        )
        mail.outbox = []
        response = self.client.post(
            f"/api/app/proprietor/schools/{school.id}/admins/",
            {"name": "Jane Doe", "email": "jane@xcelgroup.edu", "role": "principal"},
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data["invited"])
        self.assertNotIn("password", str(response.data).lower())

        new_admin = User.objects.get(email="jane@xcelgroup.edu")
        self.assertEqual(new_admin.role, "principal")
        self.assertEqual(new_admin.tenant_id, school.id)
        self.assertEqual(new_admin.school_group_id, self.group.id)

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("jane@xcelgroup.edu", mail.outbox[0].to)
        self.assertIn(school.schema_name, mail.outbox[0].body)

    def test_add_school_admin_rejects_school_outside_group(self):
        other_school = SchoolTenant.objects.create(name="Rival School", schema_name="rival_school")
        response = self.client.post(
            f"/api/app/proprietor/schools/{other_school.id}/admins/",
            {"name": "Jane Doe", "email": "jane@rival.edu", "role": "school_admin"},
            format="json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(User.objects.filter(email="jane@rival.edu").exists())

    def test_add_school_admin_rejects_duplicate_email(self):
        school = SchoolTenant.objects.create(name="Xcel Academy - Yaba", schema_name="xcel_yaba", school_group=self.group)
        User.objects.create_user(email="taken@xcelgroup.edu", password="Pass1234", role="teacher", is_active=True)
        response = self.client.post(
            f"/api/app/proprietor/schools/{school.id}/admins/",
            {"name": "Jane Doe", "email": "taken@xcelgroup.edu", "role": "school_admin"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_finance_rollup_aggregates_across_schools(self):
        SchoolTenant.objects.create(name="Xcel A", schema_name="xcel_a", school_group=self.group)
        SchoolTenant.objects.create(name="Xcel B", schema_name="xcel_b", school_group=self.group)
        response = self.client.get("/api/app/proprietor/finance/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data["schools"]), 2)
        self.assertIn("top_defaulters", response.data)

    def test_finance_export_returns_csv(self):
        response = self.client.get("/api/app/proprietor/finance/export/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv")

    def test_non_proprietor_gets_403_on_proprietor_routes(self):
        school = SchoolTenant.objects.create(name="Some School", schema_name="some_school")
        admin_user = User.objects.create_user(
            email="admin@someschool.edu",
            password="AdminPass123",
            role="school_admin",
            tenant=school,
            is_active=True,
            is_verified=True,
        )
        self.client.force_authenticate(user=admin_user)

        self.assertEqual(self.client.get("/api/app/proprietor/overview/").status_code, 403)
        self.assertEqual(self.client.post("/api/app/proprietor/schools/", {"name": "X"}, format="json").status_code, 403)
        self.assertEqual(self.client.get("/api/app/proprietor/finance/").status_code, 403)

    def test_registration_creates_group_but_no_tenant(self):
        """Regression test for the original bug report: signing up as
        school_superadmin must create a SchoolGroup and leave tenant unset -
        schools are added afterwards from the dashboard, not at signup."""
        response = self.client.post(
            "/api/auth/register/",
            {
                "first_name": "New",
                "last_name": "Owner",
                "email": "newowner@group.edu",
                "password": "OwnerPass123",
                "confirm_password": "OwnerPass123",
                "role": "school_superadmin",
                "school_group_name": "New Owner Group",
                "phone": "+15550009999",
                "terms_accepted": True,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        new_user = User.objects.get(email="newowner@group.edu")
        self.assertIsNone(new_user.tenant)
        self.assertIsNotNone(new_user.school_group)
        self.assertEqual(new_user.school_group.name, "New Owner Group")


class ClassBroadsheetFeatureTests(TestCase):
    """Student search + class broadsheet aggregation + parent resolution +
    SMS-sharing, all sharing one rich fixture: two classes, a term, students
    with/without scores, and parents covering every edge case the feature
    needs to get right (sibling in another class, twins in the same class,
    a parent with no child in the class at all, a parent with no phone)."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Broadsheet School", schema_name="broadsheet_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.admin = User.objects.create_user(
            email="admin@broadsheet.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )

        self.class_a = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.class_b = Class.objects.create(tenant=self.legacy_tenant, name="Basic 2", section="A")
        self.term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term",
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=90),
        )
        self.other_term = Term.objects.create(
            tenant=self.legacy_tenant, name="Second Term",
            start_date=timezone.localdate() + timedelta(days=91), end_date=timezone.localdate() + timedelta(days=180),
        )

        self.math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        self.english = Subject.objects.create(tenant=self.legacy_tenant, name="English Language", code="ENG")
        self.science = Subject.objects.create(tenant=self.legacy_tenant, name="Basic Science", code="SCI")

        def make_student(email, first, last, student_id, class_group):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name=first, last_name=last,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            return StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
                current_class=class_group,
            )

        self.student1 = make_student("s1@broadsheet.edu", "Ada", "Okoro", "BS001", self.class_a)
        self.student2 = make_student("s2@broadsheet.edu", "Bola", "Okoro", "BS002", self.class_a)
        self.student3 = make_student("s3@broadsheet.edu", "Chidi", "Eze", "BS003", self.class_a)  # no scores
        self.twin1 = make_student("twin1@broadsheet.edu", "Tayo", "Twin", "BS004", self.class_a)
        self.twin2 = make_student("twin2@broadsheet.edu", "Kehinde", "Twin", "BS005", self.class_a)
        self.student_b = make_student("sb@broadsheet.edu", "Dami", "Lawal", "BS010", self.class_b)

        StudentSubjectScore.objects.create(student=self.student1, subject=self.math, class_group=self.class_a, term=self.term, score=Decimal("90"), max_score=Decimal("100"), grade="A", approval_status=ResultBatch.PUBLISHED)
        StudentSubjectScore.objects.create(student=self.student1, subject=self.english, class_group=self.class_a, term=self.term, score=Decimal("80"), max_score=Decimal("100"), grade="B", approval_status=ResultBatch.PUBLISHED)
        StudentSubjectScore.objects.create(student=self.student2, subject=self.math, class_group=self.class_a, term=self.term, score=Decimal("60"), max_score=Decimal("100"), grade="C", approval_status=ResultBatch.PUBLISHED)
        StudentSubjectScore.objects.create(student=self.student2, subject=self.english, class_group=self.class_a, term=self.term, score=Decimal("55"), max_score=Decimal("100"), grade="C", approval_status=ResultBatch.PUBLISHED)
        # Unpublished - must not count unless include_unpublished=True.
        StudentSubjectScore.objects.create(student=self.student1, subject=self.science, class_group=self.class_a, term=self.term, score=Decimal("100"), max_score=Decimal("100"), grade="A", approval_status=ResultBatch.PENDING)
        # A different term entirely - must never leak into this term's broadsheet.
        StudentSubjectScore.objects.create(student=self.student1, subject=self.math, class_group=self.class_a, term=self.other_term, score=Decimal("1"), max_score=Decimal("100"), grade="F", approval_status=ResultBatch.PUBLISHED)

        def make_parent(email, phone=""):
            user = User.objects.create_user(
                email=email, password="ParentPass123", role="parent",
                tenant=self.school, is_active=True, is_verified=True, phone=phone,
            )
            return ParentProfile.objects.create(user=user)

        self.parent1 = make_parent("parent1@broadsheet.edu", "08010000001")  # student1 only
        self.parent1.children.add(self.student1)

        self.parent2 = make_parent("parent2@broadsheet.edu", "08010000002")  # student2 (class_a) + student_b (class_b)
        self.parent2.children.add(self.student2, self.student_b)

        self.parent3 = make_parent("parent3@broadsheet.edu", "08010000003")  # student_b only - not in class_a at all
        self.parent3.children.add(self.student_b)

        self.parent4 = make_parent("parent4@broadsheet.edu", "08010000004")  # twins, both in class_a
        self.parent4.children.add(self.twin1, self.twin2)

        self.parent5 = make_parent("parent5@broadsheet.edu", "")  # student3, but no phone on file
        self.parent5.children.add(self.student3)

    # ── Student search ──────────────────────────────────────────────────────

    def test_search_ranks_exact_match_first(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/students/search/?q=Okoro")
        self.assertEqual(response.status_code, 200)
        names = [row["name"] for row in response.data["results"]]
        self.assertIn("Okoro Ada", names)
        self.assertIn("Okoro Bola", names)

    def test_search_matches_exact_student_id(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/students/search/?q=BS002")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["results"][0]["student_id"], "BS002")

    def test_search_filters_by_class(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/students/search/?q=BS&class_id={self.class_b.id}")
        self.assertEqual(response.status_code, 200)
        student_ids = {row["student_id"] for row in response.data["results"]}
        self.assertEqual(student_ids, {"BS010"})

    def test_search_short_query_returns_empty(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/students/search/?q=B")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["results"], [])

    def test_search_requires_admin_role(self):
        teacher = User.objects.create_user(email="teacher@broadsheet.edu", password="TeacherPass123", role="teacher", tenant=self.school, is_active=True, is_verified=True)
        self.client.force_authenticate(user=teacher)
        response = self.client.get("/api/app/students/search/?q=Okoro")
        self.assertEqual(response.status_code, 403)

    # ── Broadsheet aggregation ──────────────────────────────────────────────

    def test_broadsheet_is_roster_complete_and_ranked(self):
        sheet = _class_broadsheet(self.class_a, self.term, self.admin, include_unpublished=False)
        self.assertEqual(sheet["class_size"], 5)
        self.assertEqual(sheet["subjects"], ["Basic Science", "English Language", "Mathematics"])

        by_id = {row["student_id"]: row for row in sheet["rows"]}
        self.assertEqual(by_id["BS001"]["total_score"], 170.0)
        self.assertEqual(by_id["BS001"]["rank"], 1)
        self.assertEqual(by_id["BS002"]["total_score"], 115.0)
        self.assertEqual(by_id["BS002"]["rank"], 2)
        # Zero-score student still appears (roster-first), tied at 0, tie-broken by student_id.
        self.assertEqual(by_id["BS003"]["total_score"], 0.0)
        self.assertEqual(by_id["BS004"]["total_score"], 0.0)
        self.assertEqual(by_id["BS005"]["total_score"], 0.0)
        self.assertLess(by_id["BS003"]["rank"], by_id["BS004"]["rank"])
        self.assertLess(by_id["BS004"]["rank"], by_id["BS005"]["rank"])

    def test_broadsheet_excludes_unpublished_scores_unless_included(self):
        sheet = _class_broadsheet(self.class_a, self.term, self.admin, include_unpublished=False)
        by_id = {row["student_id"]: row for row in sheet["rows"]}
        self.assertEqual(by_id["BS001"]["total_score"], 170.0)
        self.assertNotIn("Basic Science", by_id["BS001"]["scores"])

        sheet_all = _class_broadsheet(self.class_a, self.term, self.admin, include_unpublished=True)
        by_id_all = {row["student_id"]: row for row in sheet_all["rows"]}
        self.assertEqual(by_id_all["BS001"]["total_score"], 270.0)
        self.assertIn("Basic Science", by_id_all["BS001"]["scores"])

    def test_broadsheet_is_isolated_to_its_own_class_and_term(self):
        sheet = _class_broadsheet(self.class_a, self.term, self.admin, include_unpublished=False)
        student_ids = {row["student_id"] for row in sheet["rows"]}
        self.assertNotIn("BS010", student_ids)  # student_b is in class_b, must not appear

        by_id = {row["student_id"]: row for row in sheet["rows"]}
        self.assertEqual(by_id["BS001"]["total_score"], 170.0)  # the other_term score (1) must not leak in

    def test_results_snapshot_adds_class_broadsheet_only_when_class_and_term_given(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/?class_id={self.class_a.id}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("class_broadsheet", response.data)

        response = self.client.get(f"/api/app/results/?class_id={self.class_a.id}&term_id={self.term.id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("class_broadsheet", response.data)
        self.assertEqual(response.data["class_broadsheet"]["class_size"], 5)

    # ── Parent resolution ───────────────────────────────────────────────────

    def test_parents_list_excludes_parents_with_no_child_in_class(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/broadsheet/parents/?class_id={self.class_a.id}")
        self.assertEqual(response.status_code, 200)
        parent_ids = {row["user_id"] for row in response.data["parents"]}
        self.assertIn(str(self.parent1.user_id), parent_ids)
        self.assertNotIn(str(self.parent3.user_id), parent_ids)  # only has a child in class_b

    def test_parents_list_scopes_siblings_to_only_the_selected_class(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/broadsheet/parents/?class_id={self.class_a.id}")
        parent2_row = next(row for row in response.data["parents"] if row["user_id"] == str(self.parent2.user_id))
        child_names = {child["name"] for child in parent2_row["children_in_class"]}
        self.assertEqual(child_names, {"Okoro Bola"})  # not Lawal Dami (class_b sibling)

    def test_parents_list_includes_both_twins(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/broadsheet/parents/?class_id={self.class_a.id}")
        parent4_row = next(row for row in response.data["parents"] if row["user_id"] == str(self.parent4.user_id))
        self.assertEqual(len(parent4_row["children_in_class"]), 2)

    def test_parents_list_still_includes_parent_with_no_phone(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/broadsheet/parents/?class_id={self.class_a.id}")
        parent5_row = next(row for row in response.data["parents"] if row["user_id"] == str(self.parent5.user_id))
        self.assertEqual(parent5_row["phone"], "")

    # ── Sending ──────────────────────────────────────────────────────────────

    @patch("finance.services._dispatch_wallet_sms")
    def test_send_creates_one_link_per_parent_with_correct_highlight(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        self.client.force_authenticate(user=self.admin)
        response = self.client.post("/api/app/results/broadsheet/send/", {
            "class_id": self.class_a.id, "term_id": self.term.id,
            "parent_ids": [str(self.parent1.user_id), str(self.parent2.user_id), str(self.parent4.user_id), str(self.parent5.user_id)],
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["sent"], 3)
        self.assertEqual(response.data["skipped"], 1)  # parent5 has no phone
        self.assertEqual(response.data["failed"], 0)

        links = PaymentReceiptLink.objects.filter(receipt_type="class_broadsheet")
        self.assertEqual(links.count(), 3)

        link1 = links.get(phone="08010000001")
        self.assertEqual(link1.data["highlight_student_ids"], [str(self.student1.id)])

        link2 = links.get(phone="08010000002")
        self.assertEqual(link2.data["highlight_student_ids"], [str(self.student2.id)])  # not student_b

        link4 = links.get(phone="08010000004")
        self.assertEqual(set(link4.data["highlight_student_ids"]), {str(self.twin1.id), str(self.twin2.id)})

    @patch("finance.services.send_ebulksms")
    def test_send_never_creates_a_link_for_a_deselected_parent(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        self.client.force_authenticate(user=self.admin)
        self.client.post("/api/app/results/broadsheet/send/", {
            "class_id": self.class_a.id, "term_id": self.term.id,
            "parent_ids": [str(self.parent1.user_id)],
        }, format="json")
        self.assertFalse(PaymentReceiptLink.objects.filter(phone="08010000002").exists())

    @patch("finance.services._dispatch_wallet_sms")
    def test_send_ignores_a_parent_id_not_actually_in_the_class(self, mock_send):
        """A manipulated request selecting parent3 (no child in class_a) must
        not be trusted - re-filtered server-side, so no link/SMS goes out."""
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        self.client.force_authenticate(user=self.admin)
        response = self.client.post("/api/app/results/broadsheet/send/", {
            "class_id": self.class_a.id, "term_id": self.term.id,
            "parent_ids": [str(self.parent1.user_id), str(self.parent3.user_id)],
        }, format="json")
        self.assertEqual(response.data["sent"], 1)
        self.assertFalse(PaymentReceiptLink.objects.filter(phone="08010000003").exists())

    @patch("finance.services._dispatch_wallet_sms")
    def test_send_insufficient_credit_on_one_recipient_does_not_abort_batch(self, mock_send):
        mock_send.return_value = {"response": {"status": "SUCCESS", "totalsent": 1, "cost": 4}}
        from finance.services import get_or_create_sms_wallet
        wallet = get_or_create_sms_wallet(self.school)
        wallet.balance = 1
        wallet.save(update_fields=["balance", "updated_at"])

        self.client.force_authenticate(user=self.admin)
        response = self.client.post("/api/app/results/broadsheet/send/", {
            "class_id": self.class_a.id, "term_id": self.term.id,
            "parent_ids": [str(self.parent1.user_id), str(self.parent2.user_id)],
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["sent"], 1)
        self.assertEqual(response.data["failed"], 1)

    def test_send_requires_no_empty_parent_list(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.post("/api/app/results/broadsheet/send/", {
            "class_id": self.class_a.id, "term_id": self.term.id, "parent_ids": [],
        }, format="json")
        self.assertEqual(response.status_code, 400)

    def test_send_requires_admin_role_not_accountant(self):
        accountant = User.objects.create_user(email="accountant@broadsheet.edu", password="AccountantPass123", role="accountant", tenant=self.school, is_active=True, is_verified=True)
        self.client.force_authenticate(user=accountant)
        response = self.client.post("/api/app/results/broadsheet/send/", {
            "class_id": self.class_a.id, "term_id": self.term.id, "parent_ids": [str(self.parent1.user_id)],
        }, format="json")
        self.assertEqual(response.status_code, 403)

    def test_send_requires_admin_role_not_teacher_or_parent(self):
        for role, email in (("teacher", "t@broadsheet.edu"), ("parent", "p@broadsheet.edu")):
            user = User.objects.create_user(email=email, password="Pass12345", role=role, tenant=self.school, is_active=True, is_verified=True)
            self.client.force_authenticate(user=user)
            response = self.client.post("/api/app/results/broadsheet/send/", {
                "class_id": self.class_a.id, "term_id": self.term.id, "parent_ids": [str(self.parent1.user_id)],
            }, format="json")
            self.assertEqual(response.status_code, 403, f"role={role}")


class ClassResultSnapshotTests(TestCase):
    """The admin Results screen's "Class Results" filter (Year + Class) reads
    a saved ClassResultSnapshot rather than recomputing the broadsheet on
    every view - these confirm generate/save/read/regenerate all behave, and
    that a fresh score doesn't silently show up until explicitly regenerated."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Snapshot School", schema_name="snapshot_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.admin = User.objects.create_user(
            email="admin@snapshot.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher = User.objects.create_user(
            email="teacher@snapshot.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )

        self.class_a = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.year = AcademicYear.objects.create(
            tenant=self.legacy_tenant, name="2025/2026",
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=270), is_active=True,
        )
        self.term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=90),
        )
        self.math = Subject.objects.create(tenant=self.legacy_tenant, name="Mathematics", code="MATH")
        self.english = Subject.objects.create(tenant=self.legacy_tenant, name="English Language", code="ENG")

        def make_student(email, first, last, student_id):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name=first, last_name=last,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            return StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
                current_class=self.class_a,
            )

        self.student1 = make_student("s1@snapshot.edu", "Ada", "Okoro", "SN001")
        self.student2 = make_student("s2@snapshot.edu", "Bola", "Okoro", "SN002")
        StudentSubjectScore.objects.create(student=self.student1, subject=self.math, class_group=self.class_a, term=self.term, score=Decimal("90"), max_score=Decimal("100"), grade="A", approval_status=ResultBatch.PUBLISHED)
        StudentSubjectScore.objects.create(student=self.student2, subject=self.math, class_group=self.class_a, term=self.term, score=Decimal("60"), max_score=Decimal("100"), grade="C", approval_status=ResultBatch.PUBLISHED)

    def test_read_before_generating_reports_not_exists(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/class-snapshot/?class_id={self.class_a.id}&academic_year_id={self.year.id}")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["exists"])
        self.assertEqual(ClassResultSnapshot.objects.count(), 0)

    def test_generate_saves_ranked_rows_and_read_returns_the_saved_copy(self):
        self.client.force_authenticate(user=self.admin)
        generate_response = self.client.post("/api/app/results/class-snapshot/generate/", {
            "class_id": self.class_a.id, "academic_year_id": self.year.id,
        }, format="json")
        self.assertEqual(generate_response.status_code, 200, generate_response.data)
        self.assertTrue(generate_response.data["exists"])
        self.assertEqual(generate_response.data["class_size"], 2)
        ranked = generate_response.data["rows"]
        self.assertEqual(ranked[0]["student_id"], "SN001")
        self.assertEqual(ranked[0]["rank"], 1)
        self.assertEqual(ranked[1]["rank"], 2)
        self.assertEqual(ClassResultSnapshot.objects.count(), 1)

        # A fresh score after generation must not appear until regenerated -
        # this is the whole point of saving rather than always live-computing.
        StudentSubjectScore.objects.create(student=self.student2, subject=self.english, class_group=self.class_a, term=self.term, score=Decimal("5"), max_score=Decimal("10"), grade="F", approval_status=ResultBatch.PUBLISHED)
        read_response = self.client.get(f"/api/app/results/class-snapshot/?class_id={self.class_a.id}&academic_year_id={self.year.id}")
        self.assertEqual(read_response.status_code, 200, read_response.data)
        self.assertTrue(read_response.data["exists"])
        self.assertEqual(read_response.data["class_size"], 2)
        self.assertEqual(read_response.data["rows"][0]["student_id"], "SN001")

    def test_regenerate_overwrites_the_same_row_instead_of_duplicating(self):
        self.client.force_authenticate(user=self.admin)
        payload = {"class_id": self.class_a.id, "academic_year_id": self.year.id}
        self.client.post("/api/app/results/class-snapshot/generate/", payload, format="json")
        StudentSubjectScore.objects.create(student=self.student2, subject=self.english, class_group=self.class_a, term=self.term, score=Decimal("50"), max_score=Decimal("50"), grade="A", approval_status=ResultBatch.PUBLISHED)
        # Byte-identical body to the first POST - clear IdempotencyMiddleware's
        # cache so this second call actually reaches the view instead of
        # replaying the first response (matches the pattern used elsewhere
        # in this file for repeated-body requests in tests).
        from django.core.cache import cache as django_cache
        django_cache.clear()
        second = self.client.post("/api/app/results/class-snapshot/generate/", payload, format="json")

        self.assertEqual(second.status_code, 200, second.data)
        self.assertEqual(ClassResultSnapshot.objects.count(), 1)
        student2_row = next(r for r in second.data["rows"] if r["student_id"] == "SN002")
        self.assertEqual(student2_row["total_score"], 110)

    def test_generate_requires_admin_role(self):
        self.client.force_authenticate(user=self.teacher)
        response = self.client.post("/api/app/results/class-snapshot/generate/", {
            "class_id": self.class_a.id, "academic_year_id": self.year.id,
        }, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ClassResultSnapshot.objects.count(), 0)

    def test_generate_requires_class_and_year(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.post("/api/app/results/class-snapshot/generate/", {"class_id": self.class_a.id}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_generate_rejects_a_year_with_no_term_set_up(self):
        empty_year = AcademicYear.objects.create(
            tenant=self.legacy_tenant, name="2030/2031",
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=270),
        )
        self.client.force_authenticate(user=self.admin)
        response = self.client.post("/api/app/results/class-snapshot/generate/", {
            "class_id": self.class_a.id, "academic_year_id": empty_year.id,
        }, format="json")
        self.assertEqual(response.status_code, 400)


class StudentTraitRecordTests(TestCase):
    """The report card's Affective Traits / Psychomotor Skills tables - a
    class teacher flags which of the two fixed catalogs apply to a student
    for the active term, each with an optional free-text rating, and the
    single report card (_student_result_report) prints whichever were
    flagged, alongside their rating."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Traits School", schema_name="traits_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)

        self.admin = User.objects.create_user(
            email="admin@traits.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.teacher_user = User.objects.create_user(
            email="teacher@traits.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.other_teacher_user = User.objects.create_user(
            email="other-teacher@traits.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )

        self.class_a = Class.objects.create(tenant=self.legacy_tenant, name="Basic 1", section="A")
        self.class_b = Class.objects.create(tenant=self.legacy_tenant, name="Basic 2", section="A")

        self.teacher_profile = TeacherProfile.objects.create(
            user=self.teacher_user, employee_id="EMP-TR-1", qualification="B.Ed", specialization="General",
            hire_date=timezone.localdate(),
            emergency_contact_name="Contact", emergency_contact_phone="+15550001111", emergency_contact_relation="Sibling",
        )
        self.teacher_profile.assigned_classes.set([self.class_a])

        self.year = AcademicYear.objects.create(
            tenant=self.legacy_tenant, name="2025/2026",
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=270), is_active=True,
        )
        self.term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=90),
        )

        student_user = User.objects.create_user(
            email="student@traits.edu", password="StudentPass123", first_name="Stu", last_name="Dent",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="STU-TR-1", admission_number="ADM-TR-1",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.class_a,
        )

        other_student_user = User.objects.create_user(
            email="other-student@traits.edu", password="StudentPass123", first_name="Oth", last_name="Er",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.other_class_student = StudentProfile.objects.create(
            user=other_student_user, student_id="STU-TR-2", admission_number="ADM-TR-2",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.class_b,
        )

    def test_catalog_and_selection_start_empty(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.get(f"/api/app/results/traits/?student_id={self.student.student_id}")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("Time Management & Punctuality", response.data["catalog"]["affective"])
        self.assertIn("Calligraphy & Script Legibility", response.data["catalog"]["psychomotor"])
        self.assertEqual(response.data["selected"], {"affective": [], "psychomotor": []})
        self.assertEqual(response.data["term"]["id"], self.term.id)

    def test_falls_back_to_the_latest_term_when_none_is_currently_active(self):
        # A term ending and the next one not being configured yet (an
        # unresolved TermTransitionState) shouldn't block finishing up
        # trait entries for the term that just ended.
        self.term.is_active = False
        self.term.save(update_fields=["is_active"])
        self.client.force_authenticate(user=self.teacher_user)

        save_response = self.client.post(
            "/api/app/results/traits/save/",
            {"student_id": self.student.student_id, "affective": [], "psychomotor": [{"name": "Calligraphy & Script Legibility", "rating": "A"}]},
            format="json",
        )
        self.assertEqual(save_response.status_code, 200, save_response.data)

        read_response = self.client.get(f"/api/app/results/traits/?student_id={self.student.student_id}")
        self.assertEqual(read_response.status_code, 200)
        self.assertEqual(read_response.data["term"]["id"], self.term.id)
        self.assertEqual(
            read_response.data["selected"]["psychomotor"],
            [{"name": "Calligraphy & Script Legibility", "rating": "A"}],
        )

    def test_teacher_can_save_and_read_back_traits_for_an_assigned_class(self):
        self.client.force_authenticate(user=self.teacher_user)
        save_response = self.client.post(
            "/api/app/results/traits/save/",
            {
                "student_id": self.student.student_id,
                "affective": [
                    {"name": "Time Management & Punctuality", "rating": "Excellent"},
                    {"name": "Emotional Regulation", "rating": "5"},
                ],
                "psychomotor": [{"name": "Calligraphy & Script Legibility", "rating": ""}],
            },
            format="json",
        )
        self.assertEqual(save_response.status_code, 200, save_response.data)
        self.assertEqual(
            StudentTraitRecord.objects.filter(student=self.student, term=self.term).count(), 3
        )

        read_response = self.client.get(f"/api/app/results/traits/?student_id={self.student.student_id}")
        self.assertEqual(read_response.status_code, 200)
        # Printed in catalog order, not the order they were submitted in.
        self.assertEqual(
            read_response.data["selected"]["affective"],
            [
                {"name": "Time Management & Punctuality", "rating": "Excellent"},
                {"name": "Emotional Regulation", "rating": "5"},
            ],
        )
        self.assertEqual(
            read_response.data["selected"]["psychomotor"],
            [{"name": "Calligraphy & Script Legibility", "rating": ""}],
        )

    def test_a_bare_trait_name_with_no_rating_is_still_accepted(self):
        # An older cached frontend bundle mid-reload right after this
        # feature deploys might still post plain strings - must not break.
        self.client.force_authenticate(user=self.teacher_user)
        save_response = self.client.post(
            "/api/app/results/traits/save/",
            {"student_id": self.student.student_id, "affective": ["Emotional Regulation"], "psychomotor": []},
            format="json",
        )
        self.assertEqual(save_response.status_code, 200, save_response.data)
        record = StudentTraitRecord.objects.get(student=self.student, term=self.term)
        self.assertEqual(record.trait_name, "Emotional Regulation")
        self.assertEqual(record.rating, "")

    def test_resaving_replaces_the_previous_selection_rather_than_appending(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.client.post(
            "/api/app/results/traits/save/",
            {"student_id": self.student.student_id, "affective": ["Time Management & Punctuality"], "psychomotor": []},
            format="json",
        )
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client.post(
            "/api/app/results/traits/save/",
            {"student_id": self.student.student_id, "affective": ["Emotional Regulation"], "psychomotor": []},
            format="json",
        )
        records = StudentTraitRecord.objects.filter(student=self.student, term=self.term)
        self.assertEqual(records.count(), 1)
        self.assertEqual(records.first().trait_name, "Emotional Regulation")

    def test_teacher_cannot_set_traits_for_a_student_outside_their_assigned_classes(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/results/traits/save/",
            {"student_id": self.other_class_student.student_id, "affective": ["Emotional Regulation"], "psychomotor": []},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(StudentTraitRecord.objects.count(), 0)

    def test_a_different_teacher_not_assigned_to_the_class_is_forbidden(self):
        self.client.force_authenticate(user=self.other_teacher_user)
        response = self.client.get(f"/api/app/results/traits/?student_id={self.student.student_id}")
        self.assertEqual(response.status_code, 403)

    def test_admin_can_set_traits_for_any_student_in_the_school(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.post(
            "/api/app/results/traits/save/",
            {"student_id": self.other_class_student.student_id, "affective": ["Emotional Regulation"], "psychomotor": []},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(StudentTraitRecord.objects.filter(student=self.other_class_student).count(), 1)

    def test_unknown_trait_names_are_silently_dropped(self):
        self.client.force_authenticate(user=self.teacher_user)
        response = self.client.post(
            "/api/app/results/traits/save/",
            {"student_id": self.student.student_id, "affective": ["Not A Real Trait"], "psychomotor": ["Also Fake"]},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(StudentTraitRecord.objects.filter(student=self.student).count(), 0)

    def test_flagged_traits_appear_on_the_single_report_card_in_catalog_order(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.client.post(
            "/api/app/results/traits/save/",
            {
                "student_id": self.student.student_id,
                "affective": [
                    {"name": "Emotional Regulation", "rating": "Good"},
                    {"name": "Time Management & Punctuality", "rating": "Excellent"},
                ],
                "psychomotor": [{"name": "Calligraphy & Script Legibility", "rating": "4"}],
            },
            format="json",
        )
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/?student_id={self.student.student_id}&term_id={self.term.id}")
        self.assertEqual(response.status_code, 200, response.data)
        report = response.data["report_card"]
        self.assertEqual(
            report["affective_traits"],
            [
                {"name": "Time Management & Punctuality", "rating": "Excellent"},
                {"name": "Emotional Regulation", "rating": "Good"},
            ],
        )
        self.assertEqual(
            report["psychomotor_skills"],
            [{"name": "Calligraphy & Script Legibility", "rating": "4"}],
        )

    def test_report_card_traits_are_empty_when_none_flagged(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f"/api/app/results/?student_id={self.student.student_id}&term_id={self.term.id}")
        self.assertEqual(response.status_code, 200, response.data)
        report = response.data["report_card"]
        self.assertEqual(report["affective_traits"], [])
        self.assertEqual(report["psychomotor_skills"], [])


class TermTransitionAutoCheckTests(TestCase):
    """The term-ended popup (TermTransitionState) used to depend entirely on
    a nightly Celery task that isn't reliably running in production, so a
    school could sail past its term's end_date and the popup would simply
    never appear. dashboard_snapshot now runs the same check synchronously
    for an admin on every dashboard load - these confirm that actually
    creates the TermTransitionState (and surfaces it in the payload) the
    moment an admin logs in after the term has ended, with no Celery
    involved at all."""

    def setUp(self):
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(name="Transition School", schema_name="transition_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@transition.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.year = AcademicYear.objects.create(
            tenant=self.legacy_tenant, name="2025/2026",
            start_date=timezone.localdate() - timedelta(days=200), end_date=timezone.localdate() + timedelta(days=165), is_active=True,
        )

    def test_dashboard_load_creates_a_transition_state_for_an_ended_term_with_no_successor(self):
        ended_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate() - timedelta(days=100), end_date=timezone.localdate() - timedelta(days=1),
        )
        self.assertEqual(TermTransitionState.objects.count(), 0)

        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/dashboard/")
        self.assertEqual(response.status_code, 200, response.data)

        self.assertEqual(TermTransitionState.objects.count(), 1)
        state = TermTransitionState.objects.get(tenant=self.legacy_tenant)
        self.assertEqual(state.ended_term_id, ended_term.id)
        self.assertTrue(state.next_term_missing)
        self.assertFalse(state.is_resolved)

        self.assertIsNotNone(response.data["term_transition"])
        self.assertEqual(response.data["term_transition"]["next_term_missing"], True)

        ended_term.refresh_from_db()
        self.assertFalse(ended_term.is_active)

    def test_dashboard_load_auto_advances_to_an_existing_successor_term(self):
        ended_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate() - timedelta(days=100), end_date=timezone.localdate() - timedelta(days=1),
        )
        next_term = Term.objects.create(
            tenant=self.legacy_tenant, name="Second Term", academic_year=self.year, is_active=False,
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=89),
        )

        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/dashboard/")
        self.assertEqual(response.status_code, 200, response.data)

        ended_term.refresh_from_db()
        next_term.refresh_from_db()
        self.assertFalse(ended_term.is_active)
        self.assertTrue(next_term.is_active)

        state = TermTransitionState.objects.get(tenant=self.legacy_tenant)
        self.assertFalse(state.next_term_missing)
        self.assertFalse(state.session_also_ended)

    def test_a_term_that_has_not_ended_yet_creates_nothing(self):
        Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate() - timedelta(days=10), end_date=timezone.localdate() + timedelta(days=80),
        )
        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/dashboard/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data["term_transition"])
        self.assertEqual(TermTransitionState.objects.count(), 0)

    def test_an_already_unresolved_transition_is_not_recreated_or_duplicated(self):
        ended_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=False,
            start_date=timezone.localdate() - timedelta(days=100), end_date=timezone.localdate() - timedelta(days=1),
        )
        TermTransitionState.objects.create(tenant=self.legacy_tenant, ended_term=ended_term, next_term_missing=True, is_resolved=False)

        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/dashboard/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(TermTransitionState.objects.count(), 1)
        self.assertIsNotNone(response.data["term_transition"])

    def test_resolving_clears_it_and_a_later_dashboard_load_does_not_recreate_it(self):
        ended_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate() - timedelta(days=100), end_date=timezone.localdate() - timedelta(days=1),
        )
        self.client.force_authenticate(user=self.admin)
        self.client.get("/api/app/dashboard/")
        state = TermTransitionState.objects.get(tenant=self.legacy_tenant)

        resolve_response = self.client.post("/api/app/term-transition/resolve/", {}, format="json")
        self.assertEqual(resolve_response.status_code, 200, resolve_response.data)
        state.refresh_from_db()
        self.assertTrue(state.is_resolved)

        # ended_term is still the (now inactive) Term row with the same
        # end_date in the past - re-running the check must not treat it as
        # a fresh transition just because nothing moved into is_active yet.
        second_response = self.client.get("/api/app/dashboard/")
        self.assertEqual(second_response.status_code, 200, second_response.data)
        self.assertIsNone(second_response.data["term_transition"])
        self.assertEqual(TermTransitionState.objects.count(), 1)

    def test_a_stale_next_term_missing_state_self_heals_once_an_active_term_exists(self):
        """Regression: an admin who fixed "no next term configured" by going
        straight to Settings (not the popup's own button) used to keep seeing
        the popup forever, since nothing told the old TermTransitionState a
        new term now exists."""
        ended_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=False,
            start_date=timezone.localdate() - timedelta(days=100), end_date=timezone.localdate() - timedelta(days=1),
        )
        TermTransitionState.objects.create(tenant=self.legacy_tenant, ended_term=ended_term, next_term_missing=True, is_resolved=False)
        # Simulates an admin manually configuring the next term in Settings,
        # independent of the popup/this test's dashboard-load path.
        Term.objects.create(
            tenant=self.legacy_tenant, name="Second Term", academic_year=self.year, is_active=True,
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=89),
        )

        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/app/dashboard/")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data["term_transition"])
        state = TermTransitionState.objects.get(tenant=self.legacy_tenant)
        self.assertTrue(state.is_resolved)

    def test_saving_a_term_in_settings_clears_a_pending_transition(self):
        """End-to-end via the real settings-save endpoint, not just the
        model-level self-heal above."""
        ended_term = Term.objects.create(
            tenant=self.legacy_tenant, name="First Term", academic_year=self.year, is_active=False,
            start_date=timezone.localdate() - timedelta(days=100), end_date=timezone.localdate() - timedelta(days=1),
        )
        TermTransitionState.objects.create(tenant=self.legacy_tenant, ended_term=ended_term, next_term_missing=True, is_resolved=False)

        self.client.force_authenticate(user=self.admin)
        response = self.client.patch("/api/app/school/settings/", {
            "term_name": "Second Term",
            "term_start_date": timezone.localdate().isoformat(),
            "term_end_date": (timezone.localdate() + timedelta(days=89)).isoformat(),
        }, format="json")
        self.assertEqual(response.status_code, 200, response.data)

        dashboard_response = self.client.get("/api/app/dashboard/")
        self.assertIsNone(dashboard_response.data["term_transition"])


class StudentDirectoryPagingTests(TestCase):
    """The admin Student Directory loads students a page at a time. Choosing a
    class must list only that class's students, in a stable order, so paging - and
    a refresh that re-asks for everything already opened via ?limit= - never
    repeats, skips or mixes in another class."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Directory School", schema_name="directory_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin = User.objects.create_user(
            email="admin@directory.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.big_class = Class.objects.create(tenant=self.legacy_tenant, name="SSS 1", section="Science")
        self.small_class = Class.objects.create(tenant=self.legacy_tenant, name="SSS 2", section="Art")
        for index in range(20):
            self._student(index, self.big_class)
        for index in range(20, 25):
            self._student(index, self.small_class)
        # A bulk import stamps many students with exactly the same created_at.
        StudentProfile.objects.update(created_at=timezone.now() - timedelta(days=1))
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _student(self, index, school_class, tenant=None):
        user = User.objects.create_user(
            email=f"pupil{index}@directory.edu", password=None, first_name=f"Pupil{index}", last_name="Test",
            role="student", tenant=tenant or self.school, is_active=True, is_verified=True,
        )
        return StudentProfile.objects.create(
            user=user, student_id=f"DIR{index:03d}", admission_number=f"DIRADM{index:03d}",
            admission_date=date(2025, 9, 1), current_class=school_class,
            guardian_name="Guardian", guardian_phone="08010000001", guardian_relation="Parent",
        )

    def _list(self, **params):
        response = self.client.get("/api/app/students/", params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def _all_pages(self, **params):
        ids, offset = [], 0
        while True:
            page = self._list(offset=offset, **params)
            ids += [row["id"] for row in page["students"]]
            if not page["has_more"]:
                return ids
            offset += len(page["students"])

    def test_class_filter_lists_every_student_of_that_class_and_nobody_else(self):
        first_page = self._list(class_id=self.big_class.id)
        self.assertEqual(len(first_page["students"]), 15)
        self.assertTrue(first_page["has_more"])
        self.assertEqual({row["class_id"] for row in first_page["students"]}, {self.big_class.id})

        wanted = {str(pk) for pk in StudentProfile.objects.filter(current_class=self.big_class).values_list("id", flat=True)}
        listed = [str(pk) for pk in self._all_pages(class_id=self.big_class.id)]
        self.assertEqual(len(listed), 20)
        self.assertEqual(set(listed), wanted)

    def test_paging_never_repeats_or_skips_students_that_share_a_created_at(self):
        listed = self._all_pages()
        self.assertEqual(len(listed), 25)
        self.assertEqual(len(set(listed)), 25)

    def test_the_summary_still_counts_the_whole_school_when_a_class_is_chosen(self):
        self.assertEqual(self._list(class_id=self.small_class.id)["summary"]["total_students"], 25)

    def test_limit_refetches_everything_already_opened_in_one_request(self):
        paged = self._all_pages(class_id=self.big_class.id)
        everything = self._list(class_id=self.big_class.id, limit=len(paged))
        self.assertEqual([row["id"] for row in everything["students"]], paged)
        self.assertFalse(everything["has_more"])

        partial = self._list(class_id=self.big_class.id, limit=18)
        self.assertEqual(len(partial["students"]), 18)
        self.assertTrue(partial["has_more"])

    def test_limit_and_offset_ignore_bad_values(self):
        self.assertEqual(len(self._list(limit="abc")["students"]), 15)
        self.assertEqual(len(self._list(offset="x")["students"]), 15)
        self.assertEqual(len(self._list(limit="0")["students"]), 1)
        self.assertEqual(len(self._list(limit="99999")["students"]), 25)

    def test_another_schools_students_are_never_listed(self):
        other = SchoolTenant.objects.create(name="Other Directory School", schema_name="other_directory_school", is_active=True)
        other_legacy = Tenant.objects.create(name=other.name, slug=other.schema_name)
        other_class = Class.objects.create(tenant=other_legacy, name="SSS 1", section="Science")
        self._student(99, other_class, tenant=other)

        self.assertEqual(len(self._all_pages()), 25)
        self.assertEqual(self._all_pages(class_id=other_class.id), [])

    def test_search_finds_a_student_regardless_of_which_page_they_would_fall_on(self):
        """?q= searches the whole school before paging, not the page already
        loaded - every student here shares the same created_at (a bulk
        import), so which ones happen to land on a small first page is
        unpredictable; the search must find one of them anyway."""
        target = StudentProfile.objects.get(student_id="DIR019")
        found = self._list(q="DIR019", limit=5)["students"]
        self.assertEqual([row["id"] for row in found], [str(target.id)])

        found_by_name = self._list(q="Pupil19", limit=5)["students"]
        self.assertEqual([row["id"] for row in found_by_name], [str(target.id)])

        found_by_email = self._list(q="pupil19@directory.edu", limit=5)["students"]
        self.assertEqual([row["id"] for row in found_by_email], [str(target.id)])

    def test_search_combines_with_the_class_filter(self):
        # Every fixture student's first name starts with "Pupil".
        self.assertEqual(len(self._all_pages(q="Pupil")), 25)
        self.assertEqual(len(self._all_pages(q="Pupil", class_id=self.big_class.id)), 20)
        self.assertEqual(len(self._all_pages(q="Pupil", class_id=self.small_class.id)), 5)

    def test_search_matching_nobody_returns_an_empty_page_not_an_error(self):
        result = self._list(q="Nobody With This Name")
        self.assertEqual(result["students"], [])
        self.assertFalse(result["has_more"])

    def test_search_never_reaches_into_another_school(self):
        other = SchoolTenant.objects.create(name="Other Search School", schema_name="other_search_school", is_active=True)
        other_legacy = Tenant.objects.create(name=other.name, slug=other.schema_name)
        other_class = Class.objects.create(tenant=other_legacy, name="SSS 1", section="Science")
        self._student(99, other_class, tenant=other)

        self.assertEqual(self._list(q="Pupil99")["students"], [])


class StudentBulkImportTests(TestCase):
    """Importing a class list from a spreadsheet instead of typing each student.
    All names, numbers and addresses here are made up."""

    HEADER = "First name,Middle name,Surname,Class,Gender,Date of Birth,Phone number,Home address\n"

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Bulk Import School", schema_name="bulk_import_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.jss1 = Class.objects.create(tenant=self.legacy_tenant, name="JSS 1", section="")
        self.pry3 = Class.objects.create(tenant=self.legacy_tenant, name="Primary 3", section="")
        self.ss2 = Class.objects.create(tenant=self.legacy_tenant, name="SS 2", section="Science")
        self.admin = User.objects.create_user(
            email="admin@bulkimport.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _csv(self, body, header=None):
        return SimpleUploadedFile("students.csv", ((header or self.HEADER) + body).encode("utf-8"), content_type="text/csv")

    def _preview(self, body, header=None, **extra):
        response = self.client.post(
            "/api/app/students/import/preview/", {"file": self._csv(body, header), **extra}, format="multipart"
        )
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def _commit(self, rows, **extra):
        response = self.client.post("/api/app/students/import/commit/", {"rows": rows, **extra}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_preview_saves_nothing_and_reads_messy_class_names(self):
        result = self._preview(
            "ada,,OKAFOR,jss1,female,14/05/2013,08011112222,1 Test Street\n"
            "Bola,Tunde,Bello,PRIMARY THREE,M,,08033334444,\n"
            "Chidi,,Eze,SSS 2 / SCIENCE DEPARTMENT,,,,\n"
        )
        self.assertEqual(result["counts"], {"create": 3, "skip": 0, "error": 0})
        self.assertEqual([row["class_id"] for row in result["rows"]], [str(self.jss1.id), str(self.pry3.id), str(self.ss2.id)])
        self.assertEqual(result["rows"][0]["last_name"], "Okafor")  # ALL CAPS is tidied
        self.assertEqual(result["rows"][0]["date_of_birth"], "2013-05-14")
        self.assertEqual(StudentProfile.objects.count(), 0)
        self.assertFalse(User.objects.filter(role="student").exists())

    def test_generated_email_is_one_of_the_names_and_never_a_taken_address(self):
        User.objects.create_user(
            email="ada@gmail.com", password="x", role="student", tenant=self.school, is_active=True, is_verified=True
        )
        result = self._preview(
            "Ada,Grace,Okafor,JSS 1,F,,,\n"
            "Ada,,Nwosu,JSS 1,F,,,\n"
            "Ada,,Okoye,JSS 1,F,,,\n"
        )
        emails = [row["email"] for row in result["rows"]]
        self.assertEqual(emails[0], "grace@gmail.com")  # first name is taken, the next name is used
        self.assertEqual(emails[1], "nwosu@gmail.com")
        self.assertEqual(emails[2], "okoye@gmail.com")
        self.assertEqual(len(set(emails)), 3)

    def test_two_students_with_the_same_only_name_get_different_emails(self):
        result = self._preview("Ada,,Ada,JSS 1,F,,,\nAda,,Ada,PRIMARY 3,F,,,\n")
        first, second = (row["email"] for row in result["rows"])
        self.assertEqual(first, "ada@gmail.com")
        self.assertNotEqual(second, first)
        self.assertTrue(second.endswith("@gmail.com"))

    def test_the_email_domain_can_be_changed(self):
        result = self._preview("Ada,,Okafor,JSS 1,F,,,\n", email_domain="@school.example")
        self.assertEqual(result["rows"][0]["email"], "ada@school.example")

    def test_guardian_is_named_after_the_surname_and_two_numbers_read_as_mr_and_mrs(self):
        result = self._preview(
            "Ada,,Okafor,JSS 1,F,,08011112222,\n"
            "Bola,,Bello,JSS 1,M,,08033334444 / 0805 555 6666,\n"
        )
        one, two = result["rows"]
        self.assertEqual((one["guardian_name"], one["guardian_phone"], one["second_guardian_name"]), ("Okafor", "+2348011112222", ""))
        self.assertEqual(
            (two["guardian_name"], two["guardian_phone"], two["second_guardian_name"], two["second_guardian_phone"]),
            ("Mr Bello", "+2348033334444", "Mrs Bello", "+2348055556666"),
        )

    def test_a_second_phone_column_counts_as_the_second_number(self):
        result = self._preview(
            "Ada,,Okafor,JSS 1,F,08011112222,08033334444\n",
            header="First name,Middle name,Surname,Class,Gender,Father number,Mother number\n".replace(",Middle name", ",Middle name"),
        )
        row = result["rows"][0]
        self.assertEqual((row["guardian_name"], row["second_guardian_name"]), ("Mr Okafor", "Mrs Okafor"))

    def test_a_bad_phone_or_date_is_a_warning_not_a_failure(self):
        result = self._preview("Ada,,Okafor,JSS 1,F,31/31/2013,12345,\n")
        row = result["rows"][0]
        self.assertEqual(row["status"], "create")
        self.assertEqual(row["guardian_phone"], "")
        self.assertEqual(row["date_of_birth"], "")
        self.assertEqual(len(row["warnings"]), 2)

    def test_an_unknown_class_is_reported_and_can_be_mapped(self):
        body = "Ada,,Okafor,Reception,F,,,\nBola,,Bello,JSS 1,M,,,\n"
        result = self._preview(body)
        self.assertEqual(result["counts"], {"create": 1, "skip": 0, "error": 1})
        self.assertIn("Reception", result["rows"][0]["message"])
        self.assertIn(
            {"id": str(self.jss1.id), "label": "JSS 1"}, result["available_classes"],
        )
        unmatched = [item for item in result["classes"] if not item["class_id"]]
        self.assertEqual([item["source"] for item in unmatched], ["Reception"])

        again = self.client.post(
            "/api/app/students/import/preview/",
            {"rows": result["source_rows"], "class_map": {"Reception": str(self.pry3.id)}},
            format="json",
        )
        self.assertEqual(again.data["counts"], {"create": 2, "skip": 0, "error": 0})
        self.assertEqual(again.data["rows"][0]["class_id"], str(self.pry3.id))

    def test_a_class_for_the_whole_file_fills_in_a_missing_class_column(self):
        result = self._preview(
            "Ada,,Okafor,,F,,,\n", default_class_id=str(self.jss1.id),
        )
        self.assertEqual(result["rows"][0]["class_id"], str(self.jss1.id))
        without = self._preview("Ada,,Okafor,,F,,,\n")
        self.assertEqual(without["counts"]["error"], 1)

    def test_a_class_name_shared_by_two_sections_is_ambiguous(self):
        Class.objects.create(tenant=self.legacy_tenant, name="SS 2", section="Art")
        result = self._preview("Ada,,Okafor,SS 2,F,,,\nBola,,Bello,SS 2 Art,M,,,\n")
        self.assertEqual(result["rows"][0]["status"], "error")
        self.assertIn("more than one class", result["rows"][0]["message"])
        self.assertEqual(result["rows"][1]["status"], "create")

    def test_the_same_student_twice_in_a_file_is_only_created_once(self):
        result = self._preview("Ada,,Okafor,JSS 1,F,,,\nADA,,OKAFOR,jss1,F,,,\n")
        self.assertEqual([row["status"] for row in result["rows"]], ["create", "skip"])

    def test_a_file_without_name_columns_is_refused(self):
        response = self.client.post(
            "/api/app/students/import/preview/",
            {"file": self._csv("JSS 1,08011112222\n", header="Class,Phone\n")},
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("first name", response.data["message"])

    def test_commit_creates_students_who_can_sign_in_with_the_password_returned(self):
        preview = self._preview(
            "Ada,,Okafor,JSS 1,F,14/05/2013,08011112222,1 Test Street\n"
            "Bola,,Okafor,PRIMARY 3,M,,08011112222,1 Test Street\n"
            "Chidi,,Eze,JSS 1,,,08033334444 / 08055556666,\n"
        )
        result = self._commit(preview["source_rows"])

        self.assertEqual(len(result["created"]), 3, result)
        self.assertEqual(result["failed"], [])
        ada = StudentProfile.objects.get(user__email="ada@gmail.com")
        self.assertEqual(ada.current_class, self.jss1)
        self.assertEqual(ada.user.get_full_name(), "Okafor Ada")
        self.assertEqual(ada.user.gender, "F")
        self.assertEqual(str(ada.user.date_of_birth), "2013-05-14")
        self.assertEqual((ada.guardian_name, ada.guardian_phone, ada.home_address), ("Okafor", "+2348011112222", "1 Test Street"))
        self.assertTrue(ada.student_id.startswith("STBI"), ada.student_id)  # ST + initials of the first two words of the school name

        passwords = {item["email"]: item["password"] for item in result["created"]}
        self.assertEqual(len(set(passwords.values())), 3)  # one each, not shared
        for email, password in passwords.items():
            self.assertGreaterEqual(len(password), 8)
            self.assertTrue(User.objects.get(email=email).check_password(password))

        chidi = StudentProfile.objects.get(user__first_name="Chidi")
        self.assertEqual((chidi.guardian_name, chidi.second_guardian_name), ("Mr Eze", "Mrs Eze"))

    def test_siblings_sharing_a_phone_end_up_under_one_parent(self):
        preview = self._preview(
            "Ada,,Okafor,JSS 1,F,,08011112222,\nBola,,Okafor,PRIMARY 3,M,,08011112222,\n"
        )
        self._commit(preview["source_rows"])
        parents = ParentProfile.objects.filter(user__tenant=self.school)
        self.assertEqual(parents.count(), 1)
        self.assertEqual(parents.first().children.count(), 2)

    def test_importing_the_same_file_again_creates_nobody_new(self):
        body = "Ada,,Okafor,JSS 1,F,,08011112222,\nBola,,Bello,PRIMARY 3,M,,08033334444,\n"
        self._commit(self._preview(body)["source_rows"])
        self.assertEqual(StudentProfile.objects.count(), 2)

        from django.core.cache import cache as django_cache
        django_cache.clear()  # IdempotencyMiddleware replays an identical POST made within 10 seconds
        again = self._commit(self._preview(body)["source_rows"])
        self.assertEqual(again["created"], [])
        self.assertEqual(len(again["skipped"]), 2)
        self.assertEqual(StudentProfile.objects.count(), 2)

    def test_one_bad_row_does_not_stop_the_rest(self):
        rows = self._preview("Ada,,Okafor,JSS 1,F,,,\nBola,,Bello,Nowhere,M,,,\nChidi,,Eze,JSS 1,M,,,\n")["source_rows"]
        result = self._commit(rows)
        self.assertEqual([item["name"] for item in result["created"]], ["Ada Okafor", "Chidi Eze"])
        self.assertEqual([item["name"] for item in result["failed"]], ["Bola Bello"])

    def test_imported_students_get_the_fees_of_their_class(self):
        from finance.models import Bill, BillItem, SchoolFee

        bill = Bill.objects.create(
            tenant=self.school, title="Term Fee", status=Bill.STATUS_PUBLISHED, created_by=self.admin,
            published_at=timezone.now(), due_date=timezone.localdate(),
        )
        bill.classes.set([self.jss1])
        BillItem.objects.create(bill=bill, description="Tuition", amount=Decimal("48000.00"))

        rows = self._preview("Ada,,Okafor,JSS 1,F,,,\nBola,,Bello,PRIMARY 3,M,,,\n")["source_rows"]
        self._commit(rows)

        ada = StudentProfile.objects.get(user__first_name="Ada")
        bola = StudentProfile.objects.get(user__first_name="Bola")
        self.assertEqual(SchoolFee.objects.get(student=ada, bill=bill).amount, Decimal("48000.00"))
        self.assertFalse(SchoolFee.objects.filter(student=bola, bill=bill).exists())

    def test_activation_tokens_are_only_spent_when_asked_for(self):
        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 5
        pool.save(update_fields=["balance", "updated_at"])
        rows = self._preview("Ada,,Okafor,JSS 1,F,,,\nBola,,Bello,JSS 1,M,,,\n")["source_rows"]

        preview = self._preview("Chidi,,Eze,JSS 1,M,,,\n")
        self.assertEqual(preview["activation_tokens"], {"available": 5, "needed": 1})

        self._commit(rows)
        pool.refresh_from_db()
        self.assertEqual(pool.balance, 5)

        result = self._commit(
            self._preview("Chidi,,Eze,JSS 1,M,,,\nDayo,,Alli,JSS 1,M,,,\n")["source_rows"], assign_tokens=True
        )
        pool.refresh_from_db()
        self.assertEqual(pool.balance, 3)
        self.assertEqual(result["tokens_assigned"], 2)

    def test_running_out_of_tokens_still_creates_the_students(self):
        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 0
        pool.save(update_fields=["balance", "updated_at"])
        result = self._commit(self._preview("Ada,,Okafor,JSS 1,F,,,\n")["source_rows"], assign_tokens=True)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(result["tokens_assigned"], 0)
        self.assertIn("Insufficient", result["token_message"])

    def test_a_password_column_is_used_when_given(self):
        header = self.HEADER.strip() + ",Password\n"
        preview = self._preview("Ada,,Okafor,JSS 1,F,,,,Sunshine9\n", header=header)
        self.assertNotIn("password", preview["rows"][0])  # never sent back to the browser
        result = self._commit(preview["source_rows"])
        self.assertEqual(result["created"][0]["password"], "Sunshine9")

    def test_an_email_column_is_used_and_must_be_free(self):
        header = self.HEADER.strip() + ",Email\n"
        User.objects.create_user(
            email="taken@example.com", password="x", role="teacher", tenant=self.school, is_active=True, is_verified=True
        )
        result = self._preview(
            "Ada,,Okafor,JSS 1,F,,,,ada.okafor@example.com\nBola,,Bello,JSS 1,M,,,,taken@example.com\n", header=header
        )
        self.assertEqual(result["rows"][0]["email"], "ada.okafor@example.com")
        self.assertEqual(result["rows"][1]["status"], "error")
        self.assertIn("already used", result["rows"][1]["message"])

    def test_students_are_created_in_the_admins_own_school_only(self):
        other = SchoolTenant.objects.create(name="Other Import School", schema_name="other_import_school", is_active=True)
        other_legacy = Tenant.objects.create(name=other.name, slug=other.schema_name)
        Class.objects.create(tenant=other_legacy, name="JSS 1", section="")
        Class.objects.create(tenant=other_legacy, name="Nursery 1", section="")
        result = self._preview("Ada,,Okafor,Nursery 1,F,,,\n")
        self.assertEqual(result["rows"][0]["status"], "error")  # another school's class is invisible

        self._commit(self._preview("Ada,,Okafor,JSS 1,F,,,\n")["source_rows"])
        student = StudentProfile.objects.get(user__first_name="Ada")
        self.assertEqual(student.user.tenant, self.school)
        self.assertEqual(student.current_class, self.jss1)

    def test_only_school_admins_may_import(self):
        teacher = User.objects.create_user(
            email="teacher@bulkimport.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(user=teacher)
        response = self.client.post(
            "/api/app/students/import/preview/", {"file": self._csv("Ada,,Okafor,JSS 1,F,,,\n")}, format="multipart"
        )
        self.assertEqual(response.status_code, 403)
        response = self.client.post(
            "/api/app/students/import/commit/", {"rows": [{"first_name": "A", "last_name": "B"}]}, format="json"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(StudentProfile.objects.count(), 0)

    def test_a_commit_batch_has_a_size_limit(self):
        rows = [{"line": n, "first_name": f"Kid{n}", "last_name": "Test", "class": "JSS 1"} for n in range(30)]
        response = self.client.post("/api/app/students/import/commit/", {"rows": rows}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(StudentProfile.objects.count(), 0)

    def test_a_repeated_preview_is_never_a_stale_replay(self):
        rows = self._preview("Ada,,Okafor,JSS 1,F,,,\n")["source_rows"]
        body = {"rows": rows}
        first = self.client.post("/api/app/students/import/preview/", body, format="json")
        self.assertEqual(first.data["counts"]["create"], 1)

        self._commit(rows)

        # Same body, seconds later: the idempotency middleware would replay the
        # first answer for any other endpoint.
        second = self.client.post("/api/app/students/import/preview/", body, format="json")
        self.assertEqual(second.data["counts"], {"create": 0, "skip": 1, "error": 0})

    def test_birth_dates_are_read_in_the_formats_schools_write_them(self):
        from users.student_import import parse_birth_date

        expected = date(2012, 5, 14)
        for text in ("2012-05-14", "14/05/2012", "14-05-2012", "14.05.2012", "14 May 2012", "14th May, 2012",
                     "May 14, 2012", "14 may 2012", "14TH MAY 2012"):
            self.assertEqual(parse_birth_date(text), expected, text)
        self.assertEqual(parse_birth_date("3rd Sept. 2011"), date(2011, 9, 3))
        self.assertIsNone(parse_birth_date("5th May"))  # no year
        self.assertIsNone(parse_birth_date("31/31/2012"))
        self.assertIsNone(parse_birth_date(""))

    def test_numbers_missing_a_digit_are_not_accepted(self):
        from users.student_import import canonical_phone, split_phone_numbers

        def phones(cell):
            return [canonical_phone(intl, digits) for intl, digits in split_phone_numbers(cell)]

        self.assertEqual(phones("08011112222"), ["+2348011112222"])
        self.assertEqual(phones("8011112222"), ["+2348011112222"])
        self.assertEqual(phones("+2348011112222"), ["+2348011112222"])
        self.assertEqual(phones("0801111222"), [""])  # one digit short
        self.assertEqual(phones("08011112222, 09033334444"), ["+2348011112222", "+2349033334444"])

    def test_excel_style_files_are_read(self):
        """Excel writes a BOM, and in some regions semicolons instead of commas."""
        raw = "\ufeffFirst name;Surname;Class\nAda;Okafor;JSS 1\n".encode("utf-8")
        response = self.client.post(
            "/api/app/students/import/preview/",
            {"file": SimpleUploadedFile("students.csv", raw, content_type="text/csv")},
            format="multipart",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["counts"]["create"], 1)


class ImportStudentsCommandTests(TestCase):
    """`manage.py import_students`: the same import as the Students screen, run
    from the server. All names and numbers here are made up."""

    HEADER = "First name,Surname,Class,Phone number\n"

    def setUp(self):
        import tempfile

        self.school = SchoolTenant.objects.create(name="Command Import School", schema_name="command_import_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.jss1 = Class.objects.create(tenant=self.legacy_tenant, name="JSS 1", section="")
        self.ss2_art = Class.objects.create(tenant=self.legacy_tenant, name="SS 2", section="Art")
        self.admin = User.objects.create_user(
            email="admin@commandimport.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def _file(self, body, header=None):
        import os

        path = os.path.join(self.folder, "students.csv")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write((header or self.HEADER) + body)
        return path

    def _run(self, body, header=None, **options):
        import os
        from io import StringIO
        from django.core.management import call_command

        options.setdefault("login_sheet", os.path.join(self.folder, "logins.csv"))
        out, err = StringIO(), StringIO()
        call_command("import_students", school=self.school.schema_name, file=self._file(body, header), stdout=out, stderr=err, **options)
        return out.getvalue(), err.getvalue()

    def _run_single(self, **options):
        import os
        from io import StringIO
        from django.core.management import call_command

        options.setdefault("login_sheet", os.path.join(self.folder, "logins.csv"))
        out, err = StringIO(), StringIO()
        call_command("import_student", school=self.school.schema_name, stdout=out, stderr=err, **options)
        return out.getvalue(), err.getvalue()

    def _sheet(self):
        import csv
        import os

        with open(os.path.join(self.folder, "logins.csv"), encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_without_commit_nothing_is_saved(self):
        out, _ = self._run("Ada,Okafor,JSS 1,08011112222\nBola,Bello,jss1,08033334444\n")
        self.assertIn("2 to add", out)
        self.assertIn("Dry run", out)
        self.assertEqual(StudentProfile.objects.count(), 0)

    def test_commit_creates_the_students_and_writes_a_login_sheet_that_works(self):
        import os

        out, err = self._run("Ada,Okafor,JSS 1,08011112222\nBola,Bello,jss1,08033334444 / 08055556666\n", commit=True)
        self.assertEqual(err, "")
        self.assertIn("Added 2 student(s)", out)
        ada = StudentProfile.objects.get(user__first_name="Ada")
        self.assertEqual(ada.user.tenant, self.school)
        self.assertEqual(ada.current_class, self.jss1)
        self.assertEqual(ada.user.email, "ada@gmail.com")
        bola = StudentProfile.objects.get(user__first_name="Bola")
        self.assertEqual((bola.guardian_name, bola.second_guardian_name), ("Mr Bello", "Mrs Bello"))

        sheet = self._sheet()
        self.assertEqual(len(sheet), 2)
        for line in sheet:
            self.assertTrue(User.objects.get(email=line["Login email"]).check_password(line["Password"]))
        if os.name == "posix":
            self.assertEqual(os.stat(os.path.join(self.folder, "logins.csv")).st_mode & 0o077, 0)  # private

    def test_more_than_one_batch_is_imported(self):
        body = "".join(f"Kid{chr(65 + n % 26)}{n},Test,JSS 1,\n" for n in range(60))
        out, _ = self._run(body, commit=True)
        self.assertIn("Added 60 student(s)", out)
        self.assertEqual(StudentProfile.objects.filter(current_class=self.jss1).count(), 60)
        self.assertEqual(len(self._sheet()), 60)

    def test_running_it_again_creates_nobody_new(self):
        body = "Ada,Okafor,JSS 1,08011112222\n"
        self._run(body, commit=True)
        out, _ = self._run(body, commit=True)
        self.assertIn("Nobody new to add", out)
        self.assertEqual(StudentProfile.objects.count(), 1)

    def test_single_student_command_previews_then_imports_details(self):
        details = {
            "first_name": "Jide",
            "last_name": "Okafor",
            "class_name": "JSS 1",
            "date_of_birth": "2013-05-14",
            "guardian_name": "Parent Example",
            "guardian_phone": "08011112222",
        }
        out, _ = self._run_single(**details)
        self.assertIn("Dry run", out)
        self.assertEqual(StudentProfile.objects.count(), 0)

        out, err = self._run_single(**details, commit=True)
        self.assertEqual(err, "")
        self.assertIn("Added 1 student(s)", out)
        profile = StudentProfile.objects.get(user__first_name="Jide")
        self.assertEqual(profile.current_class, self.jss1)
        self.assertEqual(profile.guardian_name, "Parent Example")
        self.assertEqual(profile.guardian_phone, "+2348011112222")
        self.assertEqual(profile.user.date_of_birth.isoformat(), "2013-05-14")

    def test_an_unmatched_class_stops_a_commit_until_it_is_mapped(self):
        from django.core.management.base import CommandError

        body = "Ada,Okafor,JSS 1,\nBola,Bello,SS2/ART DEPARTMENT,\nChidi,Eze,Reception,\n"
        with self.assertRaises(CommandError) as raised:
            self._run(body, commit=True)
        self.assertIn("--skip-errors", str(raised.exception))
        self.assertEqual(StudentProfile.objects.count(), 0)  # not even the good rows

        # "SS2/ART DEPARTMENT" already matches SS 2 - Art; Reception is sent to JSS 1.
        out, _ = self._run(body, commit=True, class_map=["Reception=JSS 1"])
        self.assertIn("Added 3 student(s)", out)
        self.assertEqual(StudentProfile.objects.get(user__first_name="Bola").current_class, self.ss2_art)
        self.assertEqual(StudentProfile.objects.get(user__first_name="Chidi").current_class, self.jss1)

    def test_skip_errors_imports_the_good_rows_only(self):
        out, _ = self._run("Ada,Okafor,JSS 1,\nChidi,Eze,Reception,\n", commit=True, skip_errors=True)
        self.assertIn("Added 1 student(s)", out)
        self.assertFalse(StudentProfile.objects.filter(user__first_name="Chidi").exists())

    def test_a_class_for_the_whole_file(self):
        out, _ = self._run("Ada,Okafor,,\n", header="First name,Surname,Class,Phone number\n", commit=True, default_class="JSS 1")
        self.assertIn("Added 1 student(s)", out)
        self.assertEqual(StudentProfile.objects.get().current_class, self.jss1)

    def test_a_class_map_target_that_does_not_exist_is_refused(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self._run("Ada,Okafor,Reception,\n", commit=True, class_map=["Reception=Primary 9"])

    def test_activation_tokens_are_only_spent_on_request(self):
        pool = get_or_create_activation_credit_pool(self.school)
        pool.balance = 3
        pool.save(update_fields=["balance", "updated_at"])
        self._run("Ada,Okafor,JSS 1,\n", commit=True)
        pool.refresh_from_db()
        self.assertEqual(pool.balance, 3)
        self._run("Bola,Bello,JSS 1,\n", commit=True, assign_tokens=True)
        pool.refresh_from_db()
        self.assertEqual(pool.balance, 2)

    def test_an_unknown_school_or_a_school_without_an_admin_is_refused(self):
        from io import StringIO
        from django.core.management import call_command
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            call_command("import_students", school="no_such_school", file=self._file("Ada,Okafor,JSS 1,\n"), stdout=StringIO())
        User.objects.filter(pk=self.admin.pk).update(is_active=False)
        with self.assertRaises(CommandError):
            self._run("Ada,Okafor,JSS 1,\n", commit=True)

    def test_students_land_in_the_named_school_not_another(self):
        other = SchoolTenant.objects.create(name="Other Command School", schema_name="other_command_school", is_active=True)
        other_legacy = Tenant.objects.create(name=other.name, slug=other.schema_name)
        Class.objects.create(tenant=other_legacy, name="JSS 1", section="")
        User.objects.create_user(
            email="admin@othercommand.edu", password="AdminPass123", role="school_admin",
            tenant=other, is_active=True, is_verified=True,
        )
        self._run("Ada,Okafor,JSS 1,\n", commit=True)
        student = StudentProfile.objects.get()
        self.assertEqual(student.user.tenant, self.school)
        self.assertEqual(student.current_class, self.jss1)


class ResetStudentPasswordsCommandTests(TestCase):
    """`manage.py reset_student_passwords`: a new password and login sheet for the
    students of an imported CSV when the original sheet was lost. All names and
    numbers here are made up."""

    HEADER = "First name,Surname,Class,Phone number\n"

    def setUp(self):
        import tempfile

        self.school = SchoolTenant.objects.create(name="Reset Password School", schema_name="reset_password_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.jss1 = Class.objects.create(tenant=self.legacy_tenant, name="JSS 1", section="")
        User.objects.create_user(
            email="admin@resetpw.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.csv_body = "Ada,Okafor,JSS 1,08011112222\nBola,Bello,JSS 1,08033334444\n"
        self.first_sheet = self._import()

    def _path(self, name):
        import os

        return os.path.join(self.folder, name)

    def _csv(self, body=None):
        path = self._path("students.csv")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(self.HEADER + (self.csv_body if body is None else body))
        return path

    def _sheet(self, path):
        import csv

        with open(path, encoding="utf-8-sig", newline="") as handle:
            return {line["Login email"]: line["Password"] for line in csv.DictReader(handle)}

    def _import(self):
        from io import StringIO
        from django.core.management import call_command

        sheet = self._path("first-logins.csv")
        call_command(
            "import_students", school=self.school.schema_name, file=self._csv(), commit=True,
            login_sheet=sheet, stdout=StringIO(), stderr=StringIO(),
        )
        return self._sheet(sheet)

    def _reset(self, body=None, **options):
        from io import StringIO
        from django.core.management import call_command

        options.setdefault("login_sheet", self._path("reset-logins.csv"))
        out = StringIO()
        call_command(
            "reset_student_passwords", school=options.pop("school", self.school.schema_name),
            file=self._csv(body), stdout=out, stderr=StringIO(), **options,
        )
        return out.getvalue()

    def _works(self, email, password):
        return User.objects.get(email=email).check_password(password)

    def test_without_commit_no_password_changes(self):
        out = self._reset()
        self.assertIn("2 to reset", out)
        self.assertIn("Dry run", out)
        for email, password in self.first_sheet.items():
            self.assertTrue(self._works(email, password))

    def test_commit_gives_each_student_a_new_working_password_and_the_old_one_stops_working(self):
        out = self._reset(commit=True)
        self.assertIn("New passwords set for 2 student(s)", out)

        new_sheet = self._sheet(self._path("reset-logins.csv"))
        self.assertEqual(set(new_sheet), set(self.first_sheet))  # same logins, new passwords
        for email, password in new_sheet.items():
            self.assertTrue(self._works(email, password))
            self.assertNotEqual(password, self.first_sheet[email])
            self.assertFalse(self._works(email, self.first_sheet[email]))

    def test_students_who_are_not_in_the_csv_are_not_touched(self):
        other = User.objects.create_user(
            email="other.pupil@resetpw.edu", password="KeepThis123", first_name="Chidi", last_name="Eze",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=other, student_id="RSTOTHER", admission_number="RSTADM", admission_date=date(2025, 9, 1),
            current_class=self.jss1, guardian_name="Eze", guardian_relation="Guardian",
        )
        self._reset(commit=True)
        self.assertTrue(self._works("other.pupil@resetpw.edu", "KeepThis123"))

    def test_a_student_who_has_already_signed_in_is_left_alone_unless_asked(self):
        from users.models import LoginHistory

        ada = User.objects.get(first_name="Ada")
        LoginHistory.objects.create(user=ada, ip_address="127.0.0.1", status="success")

        out = self._reset(commit=True)

        self.assertIn("1 to reset", out)
        self.assertIn("1 already signed in", out)
        self.assertTrue(self._works(ada.email, self.first_sheet[ada.email]))
        self.assertEqual(set(self._sheet(self._path("reset-logins.csv"))), {User.objects.get(first_name="Bola").email})

        self._reset(commit=True, include_signed_in=True, login_sheet=self._path("second-reset.csv"))
        self.assertFalse(self._works(ada.email, self.first_sheet[ada.email]))

    def test_a_failed_login_attempt_does_not_count_as_signing_in(self):
        from users.models import LoginHistory

        ada = User.objects.get(first_name="Ada")
        LoginHistory.objects.create(user=ada, ip_address="127.0.0.1", status="failed")
        self.assertIn("2 to reset", self._reset())

    def test_rows_that_match_nobody_or_no_class_are_reported_not_guessed(self):
        out = self._reset(body=self.csv_body + "Dayo,Alli,JSS 1,\nEmeka,Obi,Reception,\n")
        self.assertIn("2 to reset", out)
        self.assertIn("1 not found", out)
        self.assertIn("1 with an unknown class", out)
        self.assertIn("Dayo Alli", out)

    def test_another_schools_student_with_the_same_name_is_not_touched(self):
        other = SchoolTenant.objects.create(name="Other Reset School", schema_name="other_reset_school", is_active=True)
        other_legacy = Tenant.objects.create(name=other.name, slug=other.schema_name)
        other_class = Class.objects.create(tenant=other_legacy, name="JSS 1", section="")
        stranger = User.objects.create_user(
            email="ada.elsewhere@example.com", password="KeepThis123", first_name="Ada", last_name="Okafor",
            role="student", tenant=other, is_active=True, is_verified=True,
        )
        StudentProfile.objects.create(
            user=stranger, student_id="RSTELSE", admission_number="RSTELSEADM", admission_date=date(2025, 9, 1),
            current_class=other_class, guardian_name="Okafor", guardian_relation="Guardian",
        )
        self._reset(commit=True)
        self.assertTrue(self._works("ada.elsewhere@example.com", "KeepThis123"))

    def test_an_unknown_school_is_refused(self):
        from django.core.management.base import CommandError

        with self.assertRaises(CommandError):
            self._reset(school="no_such_school")


class GuardianReassignmentRevokesOldParentAccessTests(TestCase):
    """Editing a student's guardian phone/name/email to a DIFFERENT, already-
    known parent account (e.g. a custody change) used to only ever ADD the
    new parent as a link - _sync_guardian_parent never removed the old one,
    so a de-authorized guardian kept full dashboard visibility and virtual-
    account payment routing to a child that was no longer theirs."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Guardian Swap School", schema_name="guardian_swap_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@guardianswap.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        student_user = User.objects.create_user(
            email="child@guardianswap.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=student_user, student_id="GSW001", admission_number="ADM-GSW-001",
            admission_date=timezone.localdate(), current_class=self.school_class,
            guardian_name="Old Guardian", guardian_phone="2348011110000", guardian_relation="Father",
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

        # Establish the primary guardian as a real, already-known parent -
        # mirrors what student creation/first edit already does in production.
        from users.app_views import _sync_student_guardians_to_parent_directory

        _sync_student_guardians_to_parent_directory(self.student)
        self.old_parent_profile = ParentProfile.objects.get(children=self.student)

        # A second, already-known parent account the student will be
        # reassigned to - created the same way (so "already known" is real,
        # not just a coincidence of this test's setup).
        other_student_user = User.objects.create_user(
            email="other.child@guardianswap.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.other_student = StudentProfile.objects.create(
            user=other_student_user, student_id="GSW002", admission_number="ADM-GSW-002",
            admission_date=timezone.localdate(), current_class=self.school_class,
            guardian_name="New Guardian", guardian_phone="2348022220000", guardian_relation="Mother",
        )
        _sync_student_guardians_to_parent_directory(self.other_student)
        self.new_parent_profile = ParentProfile.objects.get(children=self.other_student)

    def test_reassigning_to_a_different_known_parent_revokes_the_old_ones_access(self):
        response = self.client.patch(
            f"/api/app/students/{self.student.id}/",
            {"guardian_name": "New Guardian", "guardian_phone": "2348022220000", "guardian_relation": "Mother"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

        self.assertFalse(self.old_parent_profile.children.filter(id=self.student.id).exists())
        self.assertTrue(self.new_parent_profile.children.filter(id=self.student.id).exists())

    def test_a_phone_typo_fix_does_not_revoke_the_existing_guardian(self):
        """No existing account matches the corrected number, so a fresh one
        is created and the original (correct) guardian is left untouched -
        this is a pre-existing, separate quirk of phone-based matching, not
        something this fix should make worse by also revoking access."""
        response = self.client.patch(
            f"/api/app/students/{self.student.id}/",
            {"guardian_name": "Old Guardian", "guardian_phone": "2348011119999", "guardian_relation": "Father"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)

        self.old_parent_profile.refresh_from_db()
        self.assertTrue(self.old_parent_profile.children.filter(id=self.student.id).exists())

    def test_editing_an_unrelated_field_does_not_touch_guardian_links(self):
        response = self.client.patch(
            f"/api/app/students/{self.student.id}/",
            {"admission_date": "2026-01-15"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self.old_parent_profile.children.filter(id=self.student.id).exists())


class StudentDeletionWalletGuardTests(TestCase):
    """Wallet.user is CASCADE - deleting a student used to silently destroy
    any credit balance (overpayment, etc.) sitting in their wallet, with no
    refund, no alert, and nothing anywhere to show it ever existed."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Wallet Guard School", schema_name="wallet_guard_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@walletguard.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS", section="1")
        self.student_user = User.objects.create_user(
            email="pupil@walletguard.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="WGT001", admission_number="ADM-WGT-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def _credit_wallet(self, amount):
        from finance.services import credit_wallet, ensure_student_wallet, generate_reference
        from finance.models import Transaction

        wallet = ensure_student_wallet(self.student_user)
        credit_wallet(wallet, Decimal(amount), Transaction.ADJUSTMENT_CREDIT, generate_reference("TEST"), "test credit")
        return wallet

    def test_deleting_a_student_with_a_wallet_balance_is_blocked(self):
        self._credit_wallet("5000.00")

        response = self.client.delete(f"/api/app/students/{self.student.id}/")

        self.assertEqual(response.status_code, 400, response.data)
        self.assertTrue(StudentProfile.objects.filter(id=self.student.id).exists())

    def test_deleting_a_student_with_zero_balance_proceeds_normally(self):
        response = self.client.delete(f"/api/app/students/{self.student.id}/")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(StudentProfile.objects.filter(id=self.student.id).exists())

    def test_confirm_wallet_forfeit_allows_the_deletion_to_proceed(self):
        self._credit_wallet("5000.00")

        response = self.client.delete(
            f"/api/app/students/{self.student.id}/", {"confirm_wallet_forfeit": True}, format="json"
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(StudentProfile.objects.filter(id=self.student.id).exists())

    def test_the_archive_captures_the_wallet_balance_at_deletion(self):
        from alumni.models import ArchivedStudentRecord

        self._credit_wallet("5000.00")
        self.client.delete(f"/api/app/students/{self.student.id}/", {"confirm_wallet_forfeit": True}, format="json")

        archived = ArchivedStudentRecord.objects.get(student_id="WGT001")
        self.assertEqual(
            archived.snapshot["finance"]["summary"]["wallet_balance_at_archive"], 5000.0
        )


class GraduatedStudentsExcludedFromActiveFinanceReportingTests(TestCase):
    """A graduated/withdrawn student's unpaid fee is deliberately never
    cleaned up (that money may still legitimately be owed), but their
    guardian must not keep getting dunned forever, and the Finance
    Dashboard's totals must not keep counting a departed student forever
    either - graduate_student_to_alumni deactivates the user precisely to
    mark "no longer active", and both reporting paths now respect that."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Grad Reporting School", schema_name="grad_reporting_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.admin_user = User.objects.create_user(
            email="admin@gradreporting.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="SS", section="3")
        self.student_user = User.objects.create_user(
            email="grad@gradreporting.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="GRD001", admission_number="ADM-GRD-001",
            admission_date=timezone.localdate(), current_class=self.school_class,
            guardian_name="Guardian", guardian_relation="Parent", guardian_email="guardian@gradreporting.edu",
        )
        from finance.models import SchoolFee

        self.fee = SchoolFee.objects.create(
            student=self.student, title="Term Fee", amount=Decimal("20000.00"),
            due_date=timezone.localdate(), status=SchoolFee.STATUS_PENDING,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin_user)

    def _graduate(self):
        from alumni.services import graduate_student_to_alumni

        graduate_student_to_alumni(self.student, actor=self.admin_user)
        self.student_user.refresh_from_db()

    def test_a_graduates_unpaid_fee_still_exists_untouched(self):
        from finance.models import SchoolFee

        self._graduate()
        self.assertTrue(SchoolFee.objects.filter(id=self.fee.id, status=SchoolFee.STATUS_PENDING).exists())

    def test_a_graduate_is_excluded_from_fee_reminders(self):
        from finance.services import send_fee_reminders

        self._graduate()
        sent = send_fee_reminders()
        self.assertEqual(sent, [])

    def test_a_currently_enrolled_student_still_gets_reminded(self):
        from finance.services import send_fee_reminders

        sent = send_fee_reminders()
        self.assertEqual(len(sent), 1)

    def test_a_graduate_is_excluded_from_the_finance_dashboard_totals(self):
        before = self.client.get("/api/finance/admin/overview/").data
        self.assertEqual(before["expected_fee_amount"], Decimal("20000.00"))

        self._graduate()

        after = self.client.get("/api/finance/admin/overview/").data
        self.assertEqual(after["expected_fee_amount"], Decimal("0.00"))


KUDISMS_SENT = {"status": "success", "error_code": "000", "route": "corporate"}
KUDISMS_FAILED = {"status": "error", "reason": "KudiSMS credentials not configured."}


@override_settings(ADMIN_OTP_ENABLED=True, ADMIN_OTP_DEBUG_CODE_ENABLED=True)
class SignupPhoneVerificationTests(TestCase):
    """Admin signup/login must confirm both email and phone before the
    account is usable - the phone side mirrors the existing email-OTP
    mechanism (see users.views.send_admin_otp) but over SMS via
    send_kudisms. New signups block on a failed SMS the same way they
    already block on a failed signup email; an *existing* account's one-time
    backfill prompt does not, so a low SMS balance can never lock an admin
    out of a working account."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.client = APIClient()
        self.school = SchoolTenant.objects.create(
            name="Phone Verify School", schema_name="phoneverifyschool", is_active=True,
        )

    def _register_payload(self, **overrides):
        payload = {
            "email": f"admin.{self._testMethodName}@school.edu",
            "password": "AdminPass123",
            "confirm_password": "AdminPass123",
            "first_name": "New",
            "last_name": "Admin",
            "phone": "08031234567",
            "role": "school_admin",
            "school_code": self.school.schema_name,
            "terms_accepted": True,
        }
        payload.update(overrides)
        return payload

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>code</p>")
    def test_signup_without_phone_is_rejected(self, _render, _mail, _sms):
        response = self.client.post(
            "/api/auth/register/", self._register_payload(phone=""), format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("phone", response.data.get("errors", {}))

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>code</p>")
    def test_signup_with_invalid_phone_is_rejected(self, _render, _mail, _sms):
        response = self.client.post(
            "/api/auth/register/", self._register_payload(phone="123"), format="json",
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("phone", response.data.get("errors", {}))

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>code</p>")
    def test_signup_sends_both_email_and_phone_codes(self, _render, _mail, _sms):
        response = self.client.post(
            "/api/auth/register/", self._register_payload(), format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.data["requires_otp"])
        self.assertTrue(response.data["requires_phone_otp"])
        self.assertTrue(response.data["otp_challenge"])
        self.assertTrue(response.data["phone_otp_challenge"])
        self.assertIn("debug_otp", response.data)
        self.assertIn("debug_phone_otp", response.data)

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>code</p>")
    def test_full_signup_needs_both_codes_before_tokens_issue(self, _render, _mail, _sms):
        signup = self.client.post(
            "/api/auth/register/", self._register_payload(), format="json",
        ).data
        email = self._register_payload()["email"]

        email_step = self.client.post("/api/auth/admin/verify-otp/", {
            "email": email, "code": signup["debug_otp"], "challenge": signup["otp_challenge"],
        }, format="json")
        self.assertEqual(email_step.status_code, 200, email_step.data)
        # Email alone must not issue tokens - phone is still unverified.
        self.assertTrue(email_step.data.get("requires_phone_otp"))
        self.assertNotIn("access", email_step.data)
        user = User.objects.get(email__iexact=email)
        self.assertIsNone(user.phone_verified_at)

        phone_step = self.client.post("/api/auth/admin/verify-phone-otp/", {
            "email": email,
            "code": signup["debug_phone_otp"],
            "challenge": email_step.data["phone_otp_challenge"],
        }, format="json")
        self.assertEqual(phone_step.status_code, 200, phone_step.data)
        self.assertIn("access", phone_step.data)
        user.refresh_from_db()
        self.assertIsNotNone(user.phone_verified_at)

    @patch("users.views.send_kudisms", return_value=KUDISMS_FAILED)
    @patch("users.views.send_mail", return_value=1)
    @patch("users.views.render_to_string", return_value="<p>code</p>")
    def test_signup_blocks_when_sms_fails(self, _render, _mail, _sms):
        response = self.client.post(
            "/api/auth/register/", self._register_payload(), format="json",
        )
        self.assertEqual(response.status_code, 500, response.data)
        self.assertFalse(response.data["success"])

    def _existing_admin(self, **overrides):
        defaults = {
            "email": f"existing.{self._testMethodName}@school.edu",
            "password": "AdminPass123",
            "first_name": "Existing",
            "last_name": "Admin",
            "role": "school_admin",
            "tenant": self.school,
            "is_active": True,
            "is_verified": True,
        }
        defaults.update(overrides)
        return User.objects.create_user(**defaults)

    def _login_to_email_otp(self, user, password="AdminPass123"):
        with patch("users.views.send_mail", return_value=1), \
             patch("users.views.render_to_string", return_value="<p>code</p>"):
            return self.client.post(
                "/api/auth/login/", {"email": user.email, "password": password}, format="json",
            )

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    def test_existing_admin_without_phone_is_prompted_then_can_complete_login(self, _sms):
        user = self._existing_admin(phone="")
        login = self._login_to_email_otp(user)
        self.assertEqual(login.status_code, 200, login.data)

        email_step = self.client.post("/api/auth/admin/verify-otp/", {
            "email": user.email, "code": login.data["debug_otp"], "challenge": login.data["otp_challenge"],
        }, format="json")
        self.assertEqual(email_step.status_code, 200, email_step.data)
        self.assertTrue(email_step.data.get("requires_phone_number"))
        self.assertNotIn("access", email_step.data)

        set_phone = self.client.post("/api/auth/admin/set-phone/", {
            "email": user.email, "password": "AdminPass123", "phone": "08031234567",
        }, format="json")
        self.assertEqual(set_phone.status_code, 200, set_phone.data)
        self.assertTrue(set_phone.data["requires_phone_otp"])

        phone_step = self.client.post("/api/auth/admin/verify-phone-otp/", {
            "email": user.email, "code": set_phone.data["debug_phone_otp"], "challenge": set_phone.data["phone_otp_challenge"],
        }, format="json")
        self.assertEqual(phone_step.status_code, 200, phone_step.data)
        self.assertIn("access", phone_step.data)
        user.refresh_from_db()
        self.assertEqual(user.phone, "08031234567")
        self.assertIsNotNone(user.phone_verified_at)

    @patch("users.views.send_kudisms", return_value=KUDISMS_FAILED)
    def test_existing_admin_is_not_locked_out_when_sms_fails(self, _sms):
        """fail-open: a working account must never be blocked by a dead SMS
        provider, unlike a fresh signup (see test_signup_blocks_when_sms_fails)."""
        user = self._existing_admin(phone="08031234567")
        login = self._login_to_email_otp(user)
        self.assertEqual(login.status_code, 200, login.data)

        email_step = self.client.post("/api/auth/admin/verify-otp/", {
            "email": user.email, "code": login.data["debug_otp"], "challenge": login.data["otp_challenge"],
        }, format="json")
        self.assertEqual(email_step.status_code, 200, email_step.data)
        # SMS send failed, but this is an existing, already-working account -
        # it must be let through rather than locked out.
        self.assertIn("access", email_step.data)
        self.assertFalse(email_step.data.get("requires_phone_otp"))

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    def test_already_verified_phone_is_never_asked_again(self, _sms):
        user = self._existing_admin(phone="08031234567", phone_verified_at=timezone.now())
        login = self._login_to_email_otp(user)
        self.assertEqual(login.status_code, 200, login.data)

        email_step = self.client.post("/api/auth/admin/verify-otp/", {
            "email": user.email, "code": login.data["debug_otp"], "challenge": login.data["otp_challenge"],
        }, format="json")
        self.assertEqual(email_step.status_code, 200, email_step.data)
        self.assertIn("access", email_step.data)
        self.assertFalse(email_step.data.get("requires_phone_otp"))
        _sms.assert_not_called()


@override_settings(ADMIN_OTP_ENABLED=True, ADMIN_OTP_DEBUG_CODE_ENABLED=True)
class AccountPhoneVerificationEndpointTests(TestCase):
    """The authenticated /api/app/phone/* pair - used from Settings by an
    admin who is already signed in, as opposed to the pre-session
    /api/auth/admin/* phone endpoints used during login/signup."""

    def setUp(self):
        from django.core.cache import cache as django_cache
        django_cache.clear()
        self.school = SchoolTenant.objects.create(name="Acct Phone School", schema_name="acctphoneschool", is_active=True)
        self.admin = User.objects.create_user(
            email="admin@acctphone.edu", password="AdminPass123", first_name="Ada", last_name="Min",
            role="school_admin", tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    def test_send_otp_saves_phone_and_sends_code(self, _sms):
        response = self.client.post("/api/app/phone/send-otp/", {"phone": "08031234567"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["phone_otp_challenge"])
        self.assertIn("debug_phone_otp", response.data)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.phone, "08031234567")
        self.assertIsNone(self.admin.phone_verified_at)

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    def test_send_otp_with_invalid_phone_is_rejected(self, _sms):
        response = self.client.post("/api/app/phone/send-otp/", {"phone": "123"}, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        _sms.assert_not_called()

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    def test_verify_otp_completes_verification(self, _sms):
        send = self.client.post("/api/app/phone/send-otp/", {"phone": "08031234567"}, format="json")
        verify = self.client.post("/api/app/phone/verify-otp/", {
            "code": send.data["debug_phone_otp"], "challenge": send.data["phone_otp_challenge"],
        }, format="json")
        self.assertEqual(verify.status_code, 200, verify.data)
        self.admin.refresh_from_db()
        self.assertIsNotNone(self.admin.phone_verified_at)

    @patch("users.views.send_kudisms", return_value=KUDISMS_SENT)
    def test_already_verified_account_cannot_resend(self, _sms):
        self.admin.phone = "08031234567"
        self.admin.phone_verified_at = timezone.now()
        self.admin.save(update_fields=["phone", "phone_verified_at"])
        response = self.client.post("/api/app/phone/send-otp/", {}, format="json")
        self.assertEqual(response.status_code, 400, response.data)
        _sms.assert_not_called()

    def test_endpoints_require_authentication(self):
        anon = APIClient()
        response = anon.post("/api/app/phone/send-otp/", {"phone": "08031234567"}, format="json")
        self.assertEqual(response.status_code, 401)


class ExchangeImpersonationCodeTests(TestCase):
    """The frontend half of Control Panel impersonation - trades a one-time
    code (minted only by config.control_panel.ControlPanelSchoolTenantAdmin.
    login_as_view - see config.tests.LoginAsLinkFromControlPanelTests) for a
    real signed-in session, with no password and no OTP for the target
    account, but a permanent core.AuditLog entry every time."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

        self.school = SchoolTenant.objects.create(
            name="Exchange School", schema_name="exchange_school", is_active=True,
        )
        self.target_user = User.objects.create_user(
            email="target@exchange-school.edu", password="TargetPass123", first_name="Tar", last_name="Get",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.actor = User.objects.create_user(
            email="actor@schooldom.test", password="ActorPass123", first_name="Act", last_name="Or",
            role="super_admin", is_active=True, is_staff=True, is_superuser=True,
        )
        self.client = APIClient()

    def _stash_code(self, code="test-impersonation-code", user_id=None):
        from django.core.cache import cache
        cache.set(
            f"impersonation_code:{code}",
            {"user_id": user_id or str(self.target_user.id), "actor_id": str(self.actor.id)},
            timeout=60,
        )
        return code

    def test_a_valid_code_signs_in_as_the_target_with_no_password(self):
        code = self._stash_code()

        response = self.client.post("/api/auth/exchange-impersonation/", {"code": code}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["success"])
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)
        self.assertEqual(response.data["user"]["email"], self.target_user.email)

    def test_the_access_token_actually_authenticates_as_the_target_user(self):
        code = self._stash_code()
        exchange = self.client.post("/api/auth/exchange-impersonation/", {"code": code}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {exchange.data['access']}")

        me = self.client.get("/api/auth/me/")

        self.assertEqual(me.status_code, 200, me.data)
        self.assertEqual(me.data["email"], self.target_user.email)

    def test_a_code_can_only_be_used_once(self):
        from django.core.cache import cache as django_cache

        code = self._stash_code()
        first = self.client.post("/api/auth/exchange-impersonation/", {"code": code}, format="json")
        self.assertEqual(first.status_code, 200, first.data)

        # Two back-to-back identical POSTs would otherwise just replay the
        # first response from IdempotencyMiddleware's own (separate) cache
        # entry - clear it so this actually exercises the real re-use
        # rejection, not the unrelated idempotency cache.
        django_cache.clear()
        second = self.client.post("/api/auth/exchange-impersonation/", {"code": code}, format="json")
        self.assertEqual(second.status_code, 400, second.data)

    def test_an_unknown_code_is_rejected(self):
        response = self.client.post("/api/auth/exchange-impersonation/", {"code": "not-a-real-code"}, format="json")
        self.assertEqual(response.status_code, 400, response.data)

    def test_a_successful_exchange_writes_an_audit_log_entry(self):
        from core.models import AuditLog

        code = self._stash_code()
        self.client.post("/api/auth/exchange-impersonation/", {"code": code}, format="json")

        entry = AuditLog.objects.get(tenant=self.school, action="LOGIN", object_id=str(self.target_user.id))
        self.assertEqual(entry.user_id, self.actor.id)
        self.assertTrue(entry.metadata.get("impersonation"))
        self.assertEqual(entry.metadata.get("target_email"), self.target_user.email)

    def test_no_password_is_required_anywhere_in_this_flow(self):
        """The entire point of this endpoint - confirms the request body
        the control panel actually sends (just a code) is sufficient, with
        no password/OTP field accepted or required anywhere."""
        code = self._stash_code()
        response = self.client.post("/api/auth/exchange-impersonation/", {"code": code}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
