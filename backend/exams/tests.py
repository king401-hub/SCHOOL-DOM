from datetime import timedelta
from unittest.mock import Mock, patch

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from academic.models import Class, GradeScale, ResultBatch, StudentSubjectScore, Subject
from core.models import SchoolTenant
from licensing.services import create_license
from notifications.models import Notification
from tenants.models import Tenant
from users.models import StudentProfile, User
from .models import Exam, ExamAttempt, ExamPin, Question, QuestionBank, StudentAnswer, Topic


class FlagExamQuestionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.student = User.objects.create_user(
            email="student@example.com",
            password="password",
            first_name="Test",
            last_name="Student",
            role="student",
        )
        self.teacher = User.objects.create_user(
            email="teacher@example.com",
            password="password",
            first_name="Test",
            last_name="Teacher",
            role="teacher",
        )
        self.exam = Exam.objects.create(
            title="English Mock",
            teacher=self.teacher,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60,
            is_published=True,
        )
        self.question = Question.objects.create(
            question_type="mcq",
            text="Choose the offensive phrase.",
            options=["Safe option", "Bad option", "Another option", "Final option"],
            correct_answer="Bad option",
            points=1,
        )
        self.exam.questions.add(self.question)
        self.attempt = ExamAttempt.objects.create(exam=self.exam, student=self.student)
        StudentAnswer.objects.create(
            attempt=self.attempt,
            question=self.question,
            selected_options=1,
        )
        self.client.force_authenticate(self.student)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        INAPPROPRIATE_QUESTION_REPORT_EMAIL="owner@example.com",
        DEFAULT_FROM_EMAIL="SchoolDom <noreply@example.com>",
    )
    def test_student_can_flag_question_and_email_contains_full_context(self):
        response = self.client.post(
            reverse("exams:flag_question", args=[self.attempt.id]),
            {
                "question_id": self.question.id,
                "reason": "This question contains inappropriate wording.",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["owner@example.com", "teacher@example.com"])
        self.assertIn("English Mock", message.subject)
        self.assertIn("Choose the offensive phrase.", message.body)
        self.assertIn("A. Safe option", message.body)
        self.assertIn("B. Bad option", message.body)
        self.assertIn("Correct answer: Bad option", message.body)
        self.assertIn("Student selected answer: B. Bad option", message.body)
        self.assertIn("This question contains inappropriate wording.", message.body)

    def test_auto_submission_reason_and_logs_are_stored(self):
        response = self.client.post(
            reverse("exams:submit_exam", args=[self.attempt.id]),
            {
                "auto_submitted": True,
                "auto_submit_reason": "tab_switch_limit",
                "auto_submit_reason_display": "Exceeded tab-switching warnings",
                "auto_submit_details": "Opening another tab or window was attempted.",
                "warning_history": [
                    {"type": "warning", "message": "Opening another tab was detected.", "time": timezone.now().isoformat()}
                ],
                "activity_logs": [
                    {"type": "security_violation", "message": "Second tab switch detected.", "time": timezone.now().isoformat()}
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.attempt.refresh_from_db()
        self.assertTrue(self.attempt.is_submitted)
        self.assertTrue(self.attempt.auto_submitted)
        self.assertEqual(self.attempt.auto_submit_reason, "tab_switch_limit")
        self.assertEqual(self.attempt.auto_submit_reason_display, "Exceeded tab-switching warnings")
        self.assertEqual(len(self.attempt.auto_submit_warning_history), 1)
        self.assertEqual(len(self.attempt.auto_submit_activity_logs), 1)


class ExamResultGradingTests(TestCase):
    """The CBT result page must resolve grades through the same admin-
    configured GradeScale as manual score entry, report cards, and
    transcripts - it used to have its own private, hardcoded 90/80/70/60
    scale independent of whatever the admin actually configured.

    Note: ExamResultView.get() only reaches the score/grade calculation for
    the *teacher* role - a student hitting this same endpoint currently gets
    an early-return "Exam Completed" message with no score/grade at all
    (exam_views.py:974-981, pre-existing behavior, unrelated to grading and
    out of scope here). These tests authenticate as the teacher to exercise
    the code path that actually computes a grade."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Grading CBT School", schema_name="grading_cbt_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.teacher = User.objects.create_user(
            email="teacher@grading-cbt.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = User.objects.create_user(
            email="student@grading-cbt.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        # A custom "A" starting at 65% - deliberately below both the old
        # hardcoded CBT scale's >=90 threshold AND the auto-seeded default
        # GradeScale's own 70% threshold, so a score of 68% only comes out
        # "A" if the admin's actual customization is honored (any leftover
        # letters this tenant doesn't define, like F, get auto-seeded with
        # the standard defaults - see grade_scale_for_percentage).
        GradeScale.objects.create(
            tenant=self.legacy_tenant, letter="A", min_percentage=65, max_percentage=100, remark="Excellent"
        )

        self.exam = Exam.objects.create(
            title="Grading Consistency Exam",
            teacher=self.teacher,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60,
            is_published=True,
        )
        self.attempt = ExamAttempt.objects.create(
            exam=self.exam, student=self.student, is_submitted=True,
            score=68, total_points=100, end_time=timezone.now(),
        )
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)

    def test_cbt_result_grade_uses_admin_configured_grading_scale(self):
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["percentage"], 68.0)
        self.assertEqual(response.data["grade"], "A")
        self.assertTrue(response.data["is_passed"])

    def test_cbt_result_reports_failing_grade_as_not_passed(self):
        # 10% falls well within the auto-seeded default "F" band (0-39.99),
        # regardless of the custom "A" override above.
        self.attempt.score = 10
        self.attempt.save(update_fields=["score"])
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["grade"], "F")
        self.assertFalse(response.data["is_passed"])


class ExamResultStudentPrivacyTests(TestCase):
    """Students must never see their own CBT score, percentage, or grade -
    only admins and teachers can view a completed attempt's result."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Privacy CBT School", schema_name="privacy_cbt_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.other_school = SchoolTenant.objects.create(name="Other CBT School", schema_name="other_cbt_school", is_active=True)
        self.other_legacy_tenant = Tenant.objects.create(name=self.other_school.name, slug=self.other_school.schema_name)

        self.teacher = User.objects.create_user(
            email="teacher@privacy-cbt.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.admin = User.objects.create_user(
            email="admin@privacy-cbt.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.other_school_admin = User.objects.create_user(
            email="admin@other-cbt.edu", password="AdminPass123", role="school_admin",
            tenant=self.other_school, is_active=True, is_verified=True,
        )
        self.student = User.objects.create_user(
            email="student@privacy-cbt.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.exam = Exam.objects.create(
            title="Privacy Exam", teacher=self.teacher, tenant=self.legacy_tenant,
            start_date=timezone.now() - timedelta(minutes=5), end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, is_published=True,
        )
        self.attempt = ExamAttempt.objects.create(
            exam=self.exam, student=self.student, is_submitted=True,
            score=80, total_points=100, end_time=timezone.now(),
        )
        self.client = APIClient()

    def test_student_never_sees_own_score_or_grade(self):
        self.client.force_authenticate(self.student)
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("score", response.data)
        self.assertNotIn("percentage", response.data)
        self.assertNotIn("grade", response.data)
        self.assertNotIn("is_passed", response.data)
        self.assertNotIn("answers_review", response.data)
        self.assertEqual(response.data["message"], "Exam Completed")

    def test_admin_can_view_result_in_their_own_tenant(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["score"], 80)
        self.assertEqual(response.data["percentage"], 80.0)
        self.assertIn("grade", response.data)

    def test_admin_from_another_tenant_cannot_view_result(self):
        self.client.force_authenticate(self.other_school_admin)
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")

        self.assertEqual(response.status_code, 404)

    def test_offline_sync_response_never_includes_score(self):
        question = Question.objects.create(
            tenant=self.legacy_tenant, question_type="mcq", text="2 + 2?",
            options=["3", "4"], correct_answer="4", points=1,
        )
        self.exam.questions.add(question)
        self.client.force_authenticate(self.student)

        response = self.client.post(
            reverse("exams:sync_offline_exam_attempt"),
            {
                "exam_id": self.exam.id,
                "answers": {str(question.id): "4"},
                "offline_attempt_id": "offline-privacy-check",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertNotIn("score", response.data)
        self.assertNotIn("percentage", response.data)
        self.assertNotIn("total_points", response.data)

    def test_student_cannot_import_cbt_results_package(self):
        self.client.force_authenticate(self.student)
        response = self.client.post(
            reverse("exams:cbt_results_package_import"),
            {"results": []},
            format="json",
        )
        self.assertEqual(response.status_code, 403)


class ExamTenantIsolationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.school_a = SchoolTenant.objects.create(name="Alpha School", schema_name="alpha", is_active=True)
        self.school_b = SchoolTenant.objects.create(name="Beta School", schema_name="beta", is_active=True)
        self.legacy_a = Tenant.objects.create(name="Alpha School", slug="alpha")
        self.legacy_b = Tenant.objects.create(name="Beta School", slug="beta")
        self.student_a = User.objects.create_user(
            email="student.alpha@example.com",
            password="password",
            role="student",
            tenant=self.school_a,
        )
        self.teacher_b = User.objects.create_user(
            email="teacher.beta@example.com",
            password="password",
            role="teacher",
            tenant=self.school_b,
        )
        self.exam_b = Exam.objects.create(
            tenant=self.legacy_b,
            title="Beta Only Exam",
            teacher=self.teacher_b,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60,
            is_published=True,
        )
        self.question_b = Question.objects.create(
            tenant=self.legacy_b,
            question_type="mcq",
            text="Beta-only question",
            options=["A", "B"],
            correct_answer="A",
            points=1,
        )
        self.exam_b.questions.add(self.question_b)
        self.client.force_authenticate(self.student_a)

    def test_student_cannot_start_exam_from_another_tenant(self):
        response = self.client.post(reverse("exams:start_exam", args=[self.exam_b.id]), {}, format="json")

        self.assertEqual(response.status_code, 404)
        self.assertFalse(ExamAttempt.objects.filter(exam=self.exam_b, student=self.student_a).exists())

    def test_offline_sync_rejects_exam_from_another_tenant(self):
        response = self.client.post(
            reverse("exams:sync_offline_exam_attempt"),
            {
                "exam_id": self.exam_b.id,
                "answers": {str(self.question_b.id): "A"},
                "offline_attempt_id": "offline-cross-tenant",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(ExamAttempt.objects.filter(exam=self.exam_b, student=self.student_a).exists())


class StudentCbtEntryCollisionTests(TestCase):
    """
    student_id and admission_number are each unique individually, but the CBT entry
    identifier is matched with student_id OR admission_number OR email - so a value
    that happens to equal one student's student_id AND a *different* student's
    admission_number (a cross-field collision, entirely possible since each field's
    uniqueness is enforced independently) must still never let a PIN from one school
    log a CBT terminal into the wrong school's student record.
    """

    def setUp(self):
        self.client = APIClient()
        self.school_a = SchoolTenant.objects.create(name="Alpha CBT School", schema_name="alpha_cbt", is_active=True)
        self.school_b = SchoolTenant.objects.create(name="Beta CBT School", schema_name="beta_cbt", is_active=True)
        self.legacy_a = Tenant.objects.create(name="Alpha CBT School", slug="alpha_cbt")
        self.legacy_b = Tenant.objects.create(name="Beta CBT School", slug="beta_cbt")
        create_license(school=self.school_a, activate=True)
        create_license(school=self.school_b, activate=True)

        self.student_user_a = User.objects.create_user(
            email="student.a@cbt.test", password="password", role="student", tenant=self.school_a,
        )
        self.student_profile_a = StudentProfile.objects.create(
            user=self.student_user_a, student_id="STU001", admission_number="ADM-A-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
        )
        self.student_user_b = User.objects.create_user(
            email="student.b@cbt.test", password="password", role="student", tenant=self.school_b,
        )
        self.student_profile_b = StudentProfile.objects.create(
            # Collides with school A's student_id via a different field (admission_number)
            # - each field is individually unique, but the OR-based lookup still matches both.
            user=self.student_user_b, student_id="ADM-B-001", admission_number="STU001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
        )

        teacher_b = User.objects.create_user(
            email="teacher.b@cbt.test", password="password", role="teacher", tenant=self.school_b,
        )
        self.exam_b = Exam.objects.create(
            tenant=self.legacy_b,
            title="Beta CBT Exam",
            teacher=teacher_b,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60,
            is_published=True,
        )
        self.pin_b = ExamPin(exam=self.exam_b, tenant=self.legacy_b)
        self.pin_b.set_pin("654321")
        self.pin_b.save()

    def test_colliding_student_id_resolves_to_the_school_with_an_open_exam(self):
        # No PIN at all - only school B's colliding candidate has anything
        # open right now (school A's never got an exam in setUp), so that's
        # enough on its own to resolve the collision correctly.
        response = self.client.post(
            reverse("exams:student_cbt_entry"),
            {"student_id": "STU001"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["student"]["id"], str(self.student_user_b.id))
        self.assertEqual(response.data["session"]["school_code"], self.school_b.schema_name)

    def test_student_id_with_no_open_exam_anywhere_is_not_found(self):
        # student_profile_a's own admission_number - unique to school A,
        # which never got an exam in setUp.
        response = self.client.post(
            reverse("exams:student_cbt_entry"),
            {"student_id": "ADM-A-001"},
            format="json",
        )

        self.assertEqual(response.status_code, 404)


class OfflineSyncClassNameTests(TestCase):
    """cbt_offline_sync_package feeds the Win7 LAN server, whose Login()
    hides an exam from a student unless exam.ClassName is blank (meaning
    "every class") or equals the student's own ClassName exactly (see
    LanServerService.cs). A student's class_name here must come out in the
    exact same shape as an exam's, or every exam silently disappears for
    every student regardless of which class it's actually for."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Sync Class School", schema_name="sync_class_school", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        create_license(school=self.school, activate=True)

        self.admin = User.objects.create_user(
            email="admin@sync-class-school.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.jss1a = Class.objects.create(tenant=self.legacy_tenant, name="JSS1", section="A")

        student_user = User.objects.create_user(
            email="student@sync-class-school.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student_profile = StudentProfile.objects.create(
            user=student_user, student_id="SCS001", admission_number="ADM-SCS-001",
            admission_date=timezone.localdate(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.jss1a,
        )

        teacher = User.objects.create_user(
            email="teacher@sync-class-school.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.exam_for_class = Exam.objects.create(
            tenant=self.legacy_tenant, title="JSS1A Exam", teacher=teacher, class_group=self.jss1a,
            start_date=timezone.now() - timedelta(minutes=5), end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, is_published=True,
        )
        self.exam_for_everyone = Exam.objects.create(
            tenant=self.legacy_tenant, title="Whole-School Exam", teacher=teacher, class_group=None,
            start_date=timezone.now() - timedelta(minutes=5), end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, is_published=True,
        )

        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_an_exam_with_no_class_is_blank_not_the_literal_string_all_classes(self):
        response = self.client.get(reverse("exams:cbt_offline_sync_package"))
        self.assertEqual(response.status_code, 200, response.data)
        rows_by_title = {row["title"]: row for row in response.data["exams"]}
        self.assertEqual(rows_by_title["Whole-School Exam"]["class_name"], "")

    def test_a_class_specific_exams_class_name_matches_the_students_own_format_exactly(self):
        response = self.client.get(reverse("exams:cbt_offline_sync_package"))
        self.assertEqual(response.status_code, 200, response.data)

        rows_by_title = {row["title"]: row for row in response.data["exams"]}
        exam_class_name = rows_by_title["JSS1A Exam"]["class_name"]

        student_row = next(row for row in response.data["students"] if row["student_id"] == "SCS001")
        student_class_name = student_row["class_name"]

        # The actual bug: exam_views.py used to send getattr(class_group, "name")
        # ("JSS1", dropping the section) while a student's class_name always
        # used str(current_class) ("JSS1 - A") - never equal, so the Win7 LAN
        # server's exact-match visibility check hid every class-specific exam.
        self.assertEqual(exam_class_name, student_class_name)
        self.assertEqual(exam_class_name, "JSS1 - A")

    def test_shuffle_questions_flag_is_included_in_the_offline_package(self):
        self.exam_for_everyone.shuffle_questions = True
        self.exam_for_everyone.save(update_fields=["shuffle_questions"])

        response = self.client.get(reverse("exams:cbt_offline_sync_package"))
        self.assertEqual(response.status_code, 200, response.data)
        rows_by_title = {row["title"]: row for row in response.data["exams"]}

        # The actual bug: this field was missing from the offline package entirely, so
        # the Win7 admin/student apps had no way to know an exam was meant to be
        # shuffled - "Shuffle the questions for each student" silently did nothing for
        # every exam taken through the offline/LAN CBT system.
        self.assertTrue(rows_by_title["Whole-School Exam"]["shuffle_questions"])
        self.assertFalse(rows_by_title["JSS1A Exam"]["shuffle_questions"])


class CbtAdminAppVersionEndpointTests(TestCase):
    """GET /api/exams/cbt/version/ - what the Win7 Admin Sync app's
    auto-updater polls on every launch. version/file_size_bytes must always
    come from the real shipped installer (apps.app.views.admin_app_version/
    admin_app_installer_path), never a value someone has to remember to
    bump by hand - that static default (0.2.12) is exactly what let two
    real releases (0.3.0, 0.3.1) go out with no admin ever prompted to
    update, because nobody edited it."""

    def setUp(self):
        self.client = APIClient()

    def test_version_comes_from_the_real_installer_not_a_hardcoded_default(self):
        with patch("apps.app.views.admin_app_version", return_value="9.9.9"), \
             patch("apps.app.views.admin_app_installer_path", return_value=None):
            response = self.client.get(reverse("exams:cbt_app_version"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["version"], "9.9.9")

    def test_file_size_matches_the_real_installer_on_disk(self):
        fake_installer = Mock()
        fake_installer.stat.return_value.st_size = 123456
        with patch("apps.app.views.admin_app_version", return_value="1.2.3"), \
             patch("apps.app.views.admin_app_installer_path", return_value=fake_installer):
            response = self.client.get(reverse("exams:cbt_app_version"))

        self.assertEqual(response.data["file_size_bytes"], 123456)

    def test_no_installer_present_reports_no_file_size_without_erroring(self):
        with patch("apps.app.views.admin_app_version", return_value="1.2.3"), \
             patch("apps.app.views.admin_app_installer_path", return_value=None):
            response = self.client.get(reverse("exams:cbt_app_version"))

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data["file_size_bytes"])

    def test_release_notes_and_date_still_come_from_settings(self):
        custom_version_info = {
            "release_notes": "Test notes",
            "release_date": "2026-01-01",
            "download_url": "https://example.com/x.exe",
            "is_mandatory": True,
        }
        with override_settings(CBT_ADMIN_APP_VERSION=custom_version_info), \
             patch("apps.app.views.admin_app_version", return_value="1.0.0"), \
             patch("apps.app.views.admin_app_installer_path", return_value=None):
            response = self.client.get(reverse("exams:cbt_app_version"))

        self.assertEqual(response.data["release_notes"], "Test notes")
        self.assertEqual(response.data["release_date"], "2026-01-01")
        self.assertEqual(response.data["download_url"], "https://example.com/x.exe")
        self.assertTrue(response.data["is_mandatory"])
        # version still comes from the real installer even when the rest of
        # the settings dict is overridden - never from a "version" key an
        # admin might still have lying around in their own settings/.env.
        self.assertEqual(response.data["version"], "1.0.0")


class TheoryExamAuthoringTests(TestCase):
    """Objective exams keep working exactly as before; Theory/Mixed exams
    relax the options/correct-answer requirement for theory-typed questions
    and reject a question whose type doesn't match the exam's format."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Theory Authoring School", schema_name="theory_authoring", is_active=True)
        self.teacher = User.objects.create_user(
            email="teacher@theory-authoring.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)

    def _payload(self, exam_format, questions):
        now = timezone.now()
        return {
            "title": f"{exam_format} exam",
            "exam_format": exam_format,
            "start_date": (now + timedelta(minutes=5)).isoformat(),
            "end_date": (now + timedelta(hours=1)).isoformat(),
            "duration_minutes": 30,
            "questions": questions,
        }

    def test_objective_exam_unaffected_still_requires_options(self):
        response = self.client.post(
            "/api/app/exams/create/",
            self._payload("objective", [{"text": "2 + 2?", "options": ["3", "4"], "correct_answer": "4"}]),
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        exam = Exam.objects.get(id=response.data["exam"]["id"])
        self.assertEqual(exam.exam_format, "objective")
        self.assertEqual(exam.questions.get().question_type, "mcq")

    def test_theory_exam_accepts_question_with_no_options(self):
        response = self.client.post(
            "/api/app/exams/create/",
            self._payload("theory", [{"text": "Explain photosynthesis.", "question_type": "essay", "points": 10}]),
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        exam = Exam.objects.get(id=response.data["exam"]["id"])
        question = exam.questions.get()
        self.assertEqual(question.question_type, "essay")
        self.assertEqual(question.options, [])

    def test_theory_exam_rejects_empty_question_text(self):
        response = self.client.post(
            "/api/app/exams/create/",
            self._payload("theory", [{"text": "", "question_type": "essay"}]),
            format="json",
        )
        self.assertEqual(response.status_code, 400)

    def test_theory_exam_rejects_an_mcq_question(self):
        response = self.client.post(
            "/api/app/exams/create/",
            self._payload("theory", [{"text": "2 + 2?", "options": ["3", "4"], "correct_answer": "4"}]),
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Objective/Theory/Mixed", response.data["message"])

    def test_mixed_exam_accepts_both_mcq_and_theory_questions(self):
        response = self.client.post(
            "/api/app/exams/create/",
            self._payload("mixed", [
                {"text": "2 + 2?", "options": ["3", "4"], "correct_answer": "4"},
                {"text": "Explain photosynthesis.", "question_type": "essay", "points": 10},
            ]),
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.data)
        exam = Exam.objects.get(id=response.data["exam"]["id"])
        types = sorted(exam.questions.values_list("question_type", flat=True))
        self.assertEqual(types, ["essay", "mcq"])


class ExamDraftSaveTests(TestCase):
    """Repeated saves of an in-progress exam draft: the upsert-by-id question
    sync (no duplicate Question rows across repeated saves, no data loss for
    questions shared via a QuestionBank), and notify_admin gating (a plain
    content save must never notify admins by itself).

    The background auto-save mechanism these tests used to cover (a lenient
    draft-create endpoint plus a periodic PATCH tick) was removed - it created
    duplicate Exam rows in production (race conditions between the periodic
    sync and manual Save/Publish, and across multiple open tabs). Exam
    creation now always goes through create_exam; what's still worth testing
    here is that repeatedly PATCHing the same exam's questions updates them
    in place rather than duplicating."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Draft Save School", schema_name="draft_save_school", is_active=True)
        self.teacher = User.objects.create_user(
            email="teacher@draftsave.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.admin = User.objects.create_user(
            email="admin@draftsave.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)

    def _create_payload(self, title, questions):
        now = timezone.now()
        return {
            "title": title,
            "exam_format": "objective",
            "start_date": (now + timedelta(minutes=5)).isoformat(),
            "end_date": (now + timedelta(hours=1)).isoformat(),
            "duration_minutes": 30,
            "questions": questions,
        }

    def test_repeated_save_updates_existing_question_instead_of_duplicating(self):
        create_response = self.client.post(
            "/api/app/exams/create/",
            self._create_payload(
                "Repeated save exam",
                [{"text": "2 + 2?", "options": ["3", "4"], "correct_answer": "4", "points": 1}],
            ),
            format="json",
        )
        self.assertEqual(create_response.status_code, 201, create_response.data)
        # create_exam's response only carries a question_count, not full
        # question objects (unlike the removed autosave endpoint) - fetch the
        # real id from the DB instead.
        exam_id = create_response.data["exam"]["id"]
        question_id = Exam.objects.get(id=exam_id).questions.get().id
        self.assertEqual(Question.objects.count(), 1)

        # Each save's payload differs slightly (like a teacher's real edits
        # would) so this also isn't just exercising the unrelated
        # request-idempotency middleware's duplicate-body cache.
        for tick, points in enumerate([2, 3, 4], start=1):
            patch_response = self.client.patch(
                f"/api/app/exams/{exam_id}/",
                {
                    "questions": [
                        {"id": question_id, "text": f"2 + 2 = ? (save {tick})", "options": ["3", "4"], "correct_answer": "4", "points": points},
                    ],
                },
                format="json",
            )
            self.assertEqual(patch_response.status_code, 200, patch_response.json())

        # Same question row updated in place three times, not recreated.
        self.assertEqual(Question.objects.count(), 1)
        question = Question.objects.get(id=question_id)
        self.assertEqual(question.text, "2 + 2 = ? (save 3)")
        self.assertEqual(question.points, 4)

    def test_manual_patch_only_notifies_admins_when_notify_admin_is_requested(self):
        """Save Draft vs Send to Admin, distinguished only by the notify_admin
        flag - a plain content save must never notify by itself (that was the
        old, overly-eager behavior; a teacher's "Save Draft" click used to
        spam admins on every edit)."""
        create_response = self.client.post(
            "/api/app/exams/create/",
            self._create_payload(
                "Notify test exam",
                [{"text": "2 + 2?", "options": ["3", "4"], "correct_answer": "4"}],
            ),
            format="json",
        )
        self.assertEqual(create_response.status_code, 201, create_response.data)
        exam_id = create_response.data["exam"]["id"]
        before = Notification.objects.filter(event_type="exam_ready_for_publishing").count()

        # Manual "Save Draft" (no notify_admin) - must not notify.
        self.client.patch(f"/api/app/exams/{exam_id}/", {"instructions": "Final instructions."}, format="json")
        after_manual_save = Notification.objects.filter(event_type="exam_ready_for_publishing").count()
        self.assertEqual(after_manual_save, before)

        # Manual "Send to Admin" (notify_admin: true) - this is the one that must notify.
        self.client.patch(f"/api/app/exams/{exam_id}/", {"notify_admin": True}, format="json")
        after_send = Notification.objects.filter(event_type="exam_ready_for_publishing").count()
        self.assertGreater(after_send, before)

    def test_removing_a_question_deletes_it_unless_shared_with_a_question_bank(self):
        create_response = self.client.post(
            "/api/app/exams/create/",
            self._create_payload(
                "Cleanup exam",
                [
                    {"text": "Orphan question", "options": ["A", "B"], "correct_answer": "A"},
                    {"text": "Bank-shared question", "options": ["A", "B"], "correct_answer": "B"},
                ],
            ),
            format="json",
        )
        self.assertEqual(create_response.status_code, 201, create_response.data)
        exam = Exam.objects.get(id=create_response.data["exam"]["id"])
        # create_exam's response only carries a question_count, not full
        # question objects (unlike the removed autosave endpoint) - look the
        # real ids up from the DB by their known text instead.
        orphan_id = exam.questions.get(text="Orphan question").id
        shared_id = exam.questions.get(text="Bank-shared question").id
        shared_question = Question.objects.get(id=shared_id)
        # get_or_create - _tenant_for_model may have already auto-vivified a
        # legacy Tenant row matching this schema_name from an earlier call in this test.
        legacy_tenant, _ = Tenant.objects.get_or_create(slug=self.school.schema_name, defaults={"name": self.school.name})
        subject = Subject.objects.create(tenant=legacy_tenant, name="General Studies", code="GST")
        bank = QuestionBank.objects.create(tenant=legacy_tenant, name="Shared bank", subject=subject, teacher=self.teacher)
        bank.questions.add(shared_question)

        # A manual save always requires at least one question left (the old
        # "allow zero questions" leniency only ever applied to autosave
        # ticks, which no longer exist) - so drop the orphan by omitting it
        # while keeping the shared question in the payload, rather than
        # saving down to zero questions.
        response = self.client.patch(
            f"/api/app/exams/{exam.id}/",
            {"questions": [{"id": shared_id, "text": "Bank-shared question", "options": ["A", "B"], "correct_answer": "B"}]},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(Question.objects.filter(id=orphan_id).exists())
        self.assertTrue(Question.objects.filter(id=shared_id).exists())
        self.assertEqual(exam.questions.count(), 1)


class TheoryGradingFlowTests(TestCase):
    """End-to-end: submitting a Mixed attempt auto-grades only the MCQ
    portion; the essay stays pending until a teacher scores and publishes
    it, which then folds both portions into the final combined score."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Theory Grading School", schema_name="theory_grading", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.teacher = User.objects.create_user(
            email="teacher@theory-grading.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = User.objects.create_user(
            email="student@theory-grading.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.exam = Exam.objects.create(
            title="Mixed Midterm", teacher=self.teacher, tenant=self.legacy_tenant, exam_format="mixed",
            start_date=timezone.now() - timedelta(minutes=5), end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, is_published=True,
        )
        self.mcq_question = Question.objects.create(
            tenant=self.legacy_tenant, question_type="mcq", text="2 + 2?",
            options=["3", "4"], correct_answer="4", points=10,
        )
        self.essay_question = Question.objects.create(
            tenant=self.legacy_tenant, question_type="essay", text="Explain photosynthesis.", points=20,
        )
        self.exam.questions.add(self.mcq_question, self.essay_question)
        self.client = APIClient()

    def _submit_attempt(self):
        # Every test in this class posts byte-identical answer/submit
        # bodies against the same URLs - IdempotencyMiddleware's response
        # cache (process-level, not per-test-transaction) would otherwise
        # serve a stale cached response from a previous test instead of
        # actually processing this one.
        from django.core.cache import cache as django_cache
        django_cache.clear()

        self.client.force_authenticate(self.student)
        attempt = ExamAttempt.objects.create(exam=self.exam, student=self.student, tenant=self.legacy_tenant)
        self.client.post(
            reverse("exams:save_answer", args=[attempt.id]),
            {"question_id": self.mcq_question.id, "selected_options": 1},
            format="json",
        )
        self.client.post(
            reverse("exams:save_answer", args=[attempt.id]),
            {"question_id": self.essay_question.id, "answer_text": "Plants convert light into energy."},
            format="json",
        )
        self.client.post(reverse("exams:submit_exam", args=[attempt.id]))
        attempt.refresh_from_db()
        return attempt

    def test_submit_auto_grades_mcq_only_leaves_essay_pending(self):
        attempt = self._submit_attempt()

        mcq_answer = StudentAnswer.objects.get(attempt=attempt, question=self.mcq_question)
        essay_answer = StudentAnswer.objects.get(attempt=attempt, question=self.essay_question)
        self.assertTrue(mcq_answer.is_correct)
        self.assertEqual(mcq_answer.score, 10)
        self.assertIsNone(essay_answer.score)
        self.assertIsNone(essay_answer.is_correct)
        # Partial score reflects only the auto-graded MCQ portion so far.
        self.assertEqual(attempt.score, 10)
        self.assertEqual(attempt.total_points, 30)

    def test_grading_queue_lists_attempt_until_published(self):
        attempt = self._submit_attempt()
        self.client.force_authenticate(self.teacher)

        queue_response = self.client.get(reverse("exams:theory_grading_queue"))
        self.assertEqual(queue_response.status_code, 200)
        self.assertIn(attempt.id, [row["attempt_id"] for row in queue_response.data["attempts"]])

        answers_response = self.client.get(reverse("exams:attempt_theory_answers", args=[attempt.id]))
        self.assertEqual(answers_response.status_code, 200)
        self.assertEqual(len(answers_response.data["answers"]), 1)
        essay_answer_id = answers_response.data["answers"][0]["answer_id"]
        self.assertEqual(answers_response.data["answers"][0]["answer_text"], "Plants convert light into energy.")

        publish_too_early = self.client.post(reverse("exams:publish_theory_grades", args=[attempt.id]))
        self.assertEqual(publish_too_early.status_code, 400)

        grade_response = self.client.post(
            reverse("exams:grade_theory_answer", args=[attempt.id, essay_answer_id]),
            {"score": 15, "feedback": "Good explanation, missing chlorophyll detail."},
            format="json",
        )
        self.assertEqual(grade_response.status_code, 200, grade_response.data)
        self.assertFalse(grade_response.data["attempt_needs_grading"])

        queue_after_grading = self.client.get(reverse("exams:theory_grading_queue"))
        self.assertNotIn(attempt.id, [row["attempt_id"] for row in queue_after_grading.data["attempts"]])

        publish_response = self.client.post(reverse("exams:publish_theory_grades", args=[attempt.id]))
        self.assertEqual(publish_response.status_code, 200, publish_response.data)
        self.assertEqual(publish_response.data["score"], 25)  # 10 (mcq) + 15 (essay)
        self.assertEqual(publish_response.data["total_points"], 30)

        attempt.refresh_from_db()
        self.assertEqual(attempt.score, 25)
        self.assertAlmostEqual(attempt.percentage, 25 / 30 * 100)
        essay_answer = StudentAnswer.objects.get(id=essay_answer_id)
        self.assertEqual(essay_answer.teacher_feedback, "Good explanation, missing chlorophyll detail.")

    def test_grade_rejects_score_above_question_points(self):
        attempt = self._submit_attempt()
        essay_answer = StudentAnswer.objects.get(attempt=attempt, question=self.essay_question)
        self.client.force_authenticate(self.teacher)

        response = self.client.post(
            reverse("exams:grade_theory_answer", args=[attempt.id, essay_answer.id]),
            {"score": 999, "feedback": ""},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        essay_answer.refresh_from_db()
        self.assertIsNone(essay_answer.score)


class TheoryGradingPermissionTests(TestCase):
    """Teachers only grade their own exams; admins grade within their own
    tenant; students and other tenants' admins are blocked."""

    def setUp(self):
        self.school = SchoolTenant.objects.create(name="Grading Perm School", schema_name="grading_perm", is_active=True)
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        self.other_school = SchoolTenant.objects.create(name="Other Grading Perm School", schema_name="other_grading_perm", is_active=True)
        self.other_legacy_tenant = Tenant.objects.create(name=self.other_school.name, slug=self.other_school.schema_name)

        self.owning_teacher = User.objects.create_user(
            email="owner@grading-perm.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.other_teacher = User.objects.create_user(
            email="other@grading-perm.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.admin = User.objects.create_user(
            email="admin@grading-perm.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.other_school_admin = User.objects.create_user(
            email="admin@other-grading-perm.edu", password="AdminPass123", role="school_admin",
            tenant=self.other_school, is_active=True, is_verified=True,
        )
        self.student = User.objects.create_user(
            email="student@grading-perm.edu", password="StudentPass123", role="student",
            tenant=self.school, is_active=True, is_verified=True,
        )

        self.exam = Exam.objects.create(
            title="Perm Exam", teacher=self.owning_teacher, tenant=self.legacy_tenant, exam_format="theory",
            start_date=timezone.now() - timedelta(minutes=5), end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, is_published=True,
        )
        self.essay_question = Question.objects.create(
            tenant=self.legacy_tenant, question_type="essay", text="Explain photosynthesis.", points=20,
        )
        self.exam.questions.add(self.essay_question)
        self.attempt = ExamAttempt.objects.create(
            exam=self.exam, student=self.student, tenant=self.legacy_tenant,
            is_submitted=True, total_points=20, end_time=timezone.now(),
        )
        self.answer = StudentAnswer.objects.create(
            attempt=self.attempt, question=self.essay_question, tenant=self.legacy_tenant,
            answer_text="Plants convert light into energy.",
        )
        self.client = APIClient()

    def test_other_teacher_cannot_grade_a_colleagues_exam(self):
        self.client.force_authenticate(self.other_teacher)
        response = self.client.get(reverse("exams:attempt_theory_answers", args=[self.attempt.id]))
        self.assertEqual(response.status_code, 404)

    def test_owning_teacher_can_grade(self):
        self.client.force_authenticate(self.owning_teacher)
        response = self.client.get(reverse("exams:attempt_theory_answers", args=[self.attempt.id]))
        self.assertEqual(response.status_code, 200)

    def test_admin_in_same_tenant_can_grade(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(reverse("exams:attempt_theory_answers", args=[self.attempt.id]))
        self.assertEqual(response.status_code, 200)

    def test_admin_from_other_tenant_cannot_grade(self):
        self.client.force_authenticate(self.other_school_admin)
        response = self.client.get(reverse("exams:attempt_theory_answers", args=[self.attempt.id]))
        self.assertEqual(response.status_code, 404)

    def test_student_cannot_access_grading_queue(self):
        self.client.force_authenticate(self.student)
        response = self.client.get(reverse("exams:theory_grading_queue"))
        self.assertEqual(response.status_code, 403)


class AttemptSubmissionReviewTests(TestCase):
    """The submission popup's summary has to reconcile with the rows under it.

    ExamAttempt.score holds the objective-only subtotal until theory grades are
    published, so a mixed paper reviewed off that field shows a total that does
    not match the marks printed beside each question. These tests pin the sum,
    and pin that an ungraded theory answer is reported as pending rather than
    quietly counted as a zero the student earned.
    """

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Review School", schema_name="review_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        GradeScale.objects.create(
            tenant=self.legacy_tenant, letter="A", min_percentage=60, max_percentage=100, remark="Excellent"
        )
        self.teacher = User.objects.create_user(
            email="teacher@review.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student = User.objects.create_user(
            email="pupil@review.edu", password="StudentPass123", first_name="Ada", last_name="Pupil",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.exam = Exam.objects.create(
            title="Mixed Paper", teacher=self.teacher,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, exam_format="mixed", is_published=True,
            tenant=self.legacy_tenant,
        )
        self.right = Question.objects.create(
            question_type="mcq", text="2 + 2?", points=10,
            options=["3", "4", "5", "6"], correct_answer="4", tenant=self.legacy_tenant,
        )
        self.wrong = Question.objects.create(
            question_type="mcq", text="Capital of France?", points=10,
            options=["Lagos", "Paris", "Rome", "Madrid"], correct_answer="Paris", tenant=self.legacy_tenant,
        )
        self.skipped = Question.objects.create(
            question_type="mcq", text="Largest planet?", points=10,
            options=["Mars", "Jupiter", "Venus", "Earth"], correct_answer="Jupiter", tenant=self.legacy_tenant,
        )
        self.theory = Question.objects.create(
            question_type="essay", text="Discuss photosynthesis.", points=20, tenant=self.legacy_tenant,
        )
        self.exam.questions.set([self.right, self.wrong, self.skipped, self.theory])

        self.attempt = ExamAttempt.objects.create(
            exam=self.exam, student=self.student, is_submitted=True,
            end_time=timezone.now(), tenant=self.legacy_tenant,
        )
        StudentAnswer.objects.create(
            attempt=self.attempt, question=self.right, selected_options=1,
            is_correct=True, score=10, tenant=self.legacy_tenant,
        )
        StudentAnswer.objects.create(
            attempt=self.attempt, question=self.wrong, selected_options=0,
            is_correct=False, score=0, tenant=self.legacy_tenant,
        )
        # self.skipped deliberately has no StudentAnswer row at all.
        StudentAnswer.objects.create(
            attempt=self.attempt, question=self.theory, answer_text="Plants use sunlight...",
            is_correct=None, score=None, tenant=self.legacy_tenant,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)

    def _review(self):
        response = self.client.get(f"/api/exams/attempt/{self.attempt.id}/review/")
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_summary_total_equals_the_sum_of_the_question_rows(self):
        data = self._review()
        row_total = sum(row["marks_awarded"] for row in data["questions"])
        self.assertEqual(data["score"], row_total)
        self.assertEqual(data["score"], 10)          # only the correct MCQ has been awarded
        self.assertEqual(data["total_marks"], 50)    # 10 + 10 + 10 + 20 across the whole paper
        self.assertEqual(sum(row["marks_possible"] for row in data["questions"]), 50)

    def test_ungraded_theory_is_pending_not_a_zero(self):
        data = self._review()
        theory_row = next(row for row in data["questions"] if row["question_id"] == self.theory.id)
        self.assertEqual(theory_row["status"], "pending")
        self.assertEqual(theory_row["marks_awarded"], 0)
        self.assertEqual(theory_row["marks_possible"], 20)
        self.assertEqual(data["pending_questions"], 1)
        # Pending marks are excluded from what has actually been graded, so an
        # admin can see the total only covers 30 of the paper's 50 marks.
        self.assertEqual(data["graded_marks"], 30)
        self.assertEqual(data["incorrect_questions"], 1)

    def test_each_question_status_and_counts(self):
        data = self._review()
        by_id = {row["question_id"]: row for row in data["questions"]}
        self.assertEqual(by_id[self.right.id]["status"], "correct")
        self.assertEqual(by_id[self.right.id]["student_answer"], "B. 4")
        self.assertEqual(by_id[self.right.id]["correct_answer"], "B. 4")
        self.assertEqual(by_id[self.wrong.id]["status"], "incorrect")
        self.assertEqual(by_id[self.wrong.id]["student_answer"], "A. Lagos")
        self.assertEqual(by_id[self.wrong.id]["correct_answer"], "B. Paris")
        self.assertEqual(by_id[self.skipped.id]["status"], "unanswered")
        self.assertEqual(by_id[self.skipped.id]["student_answer"], "")
        self.assertEqual(data["total_questions"], 4)
        self.assertEqual(data["answered_questions"], 3)
        self.assertEqual(data["unanswered_questions"], 1)
        self.assertEqual(data["correct_questions"], 1)

    def test_graded_theory_counts_toward_the_total_and_the_grade(self):
        answer = StudentAnswer.objects.get(attempt=self.attempt, question=self.theory)
        answer.score = 20
        answer.save(update_fields=["score"])

        data = self._review()
        theory_row = next(row for row in data["questions"] if row["question_id"] == self.theory.id)
        self.assertEqual(theory_row["status"], "correct")
        self.assertEqual(data["score"], 30)
        self.assertEqual(data["graded_marks"], 50)
        self.assertEqual(data["pending_questions"], 0)
        self.assertEqual(data["percentage"], 60.0)
        # Resolved through the school's own GradeScale, not a private scale.
        self.assertEqual(data["grade"], "A")

    def test_partially_credited_theory_is_neither_correct_nor_incorrect(self):
        answer = StudentAnswer.objects.get(attempt=self.attempt, question=self.theory)
        answer.score = 12
        answer.save(update_fields=["score"])

        data = self._review()
        theory_row = next(row for row in data["questions"] if row["question_id"] == self.theory.id)
        self.assertEqual(theory_row["status"], "partial")
        self.assertEqual(theory_row["marks_awarded"], 12)
        self.assertEqual(data["score"], 22)
        self.assertEqual(data["partial_questions"], 1)

    def test_students_cannot_read_a_submission_review(self):
        self.client.force_authenticate(self.student)
        response = self.client.get(f"/api/exams/attempt/{self.attempt.id}/review/")
        self.assertEqual(response.status_code, 403)

    def test_a_teacher_from_another_school_cannot_read_it(self):
        other_school = SchoolTenant.objects.create(
            name="Other School", schema_name="other_review_school", is_active=True
        )
        outsider = User.objects.create_user(
            email="outsider@other.edu", password="TeacherPass123", role="teacher",
            tenant=other_school, is_active=True, is_verified=True,
        )
        self.client.force_authenticate(outsider)
        response = self.client.get(f"/api/exams/attempt/{self.attempt.id}/review/")
        self.assertEqual(response.status_code, 404)


class PublishAttemptResultTests(TestCase):
    """Publishing does two separate things - releases the score to the student,
    and pushes it into StudentSubjectScore so report cards and the broadsheet
    pick it up. These pin both, and pin that it cannot happen while theory is
    still ungraded or quietly wipe a teacher's other marks for the subject.
    """

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Publish School", schema_name="publish_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        GradeScale.objects.create(
            tenant=self.legacy_tenant, letter="A", min_percentage=60, max_percentage=100, remark="Excellent"
        )
        self.teacher = User.objects.create_user(
            email="teacher@publish.edu", password="TeacherPass123", role="teacher",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.student_user = User.objects.create_user(
            email="pupil@publish.edu", password="StudentPass123", first_name="Ada", last_name="Pupil",
            role="student", tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS 1", section="A")
        self.student = StudentProfile.objects.create(
            user=self.student_user, student_id="PUB001", admission_number="ADM-PUB-001",
            admission_date=timezone.now().date(), guardian_name="Guardian", guardian_relation="Parent",
            current_class=self.school_class,
        )
        self.subject = Subject.objects.create(name="Mathematics", code="MTH", tenant=self.legacy_tenant)
        self.exam = Exam.objects.create(
            title="Mid Term", teacher=self.teacher, subject=self.subject, class_group=self.school_class,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, exam_format="mixed", is_published=True, tenant=self.legacy_tenant,
        )
        self.objective = Question.objects.create(
            question_type="mcq", text="2 + 2?", points=30,
            options=["3", "4", "5", "6"], correct_answer="4", tenant=self.legacy_tenant,
        )
        self.theory = Question.objects.create(
            question_type="essay", text="Explain addition.", points=20, tenant=self.legacy_tenant,
        )
        self.exam.questions.set([self.objective, self.theory])
        self.attempt = ExamAttempt.objects.create(
            exam=self.exam, student=self.student_user, is_submitted=True,
            score=30, total_points=50, end_time=timezone.now(), tenant=self.legacy_tenant,
        )
        StudentAnswer.objects.create(
            attempt=self.attempt, question=self.objective, selected_options=1,
            is_correct=True, score=30, tenant=self.legacy_tenant,
        )
        self.theory_answer = StudentAnswer.objects.create(
            attempt=self.attempt, question=self.theory, answer_text="You add them.",
            is_correct=None, score=None, tenant=self.legacy_tenant,
        )
        # Rolled-back test DBs reuse primary keys, so a cached idempotency
        # entry from an earlier test can match this one request-for-request.
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)

    def _grade_the_theory(self, score=20):
        self.theory_answer.score = score
        self.theory_answer.save(update_fields=["score"])

    def test_cannot_publish_while_theory_is_still_ungraded(self):
        response = self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-result/")
        self.assertEqual(response.status_code, 400)
        self.attempt.refresh_from_db()
        self.assertIsNone(self.attempt.results_published_at)

    def test_publishing_releases_the_score_and_writes_the_subject_score(self):
        self._grade_the_theory()
        response = self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-result/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["added_to_report"])

        self.attempt.refresh_from_db()
        self.assertIsNotNone(self.attempt.results_published_at)
        self.assertEqual(self.attempt.results_published_by, self.teacher)
        self.assertEqual(self.attempt.score, 50)

        score_obj = StudentSubjectScore.objects.get(student=self.student, subject=self.subject)
        # Raw marks awarded, not a percentage.
        self.assertEqual(float(score_obj.cbt_score), 50.0)
        self.assertEqual(float(score_obj.score), 50.0)
        # Enters the results pipeline as a draft, like a teacher-entered score.
        self.assertEqual(score_obj.approval_status, ResultBatch.DRAFT)

    def test_publishing_never_wipes_a_teachers_other_component_marks(self):
        """The other components are the teacher's own marks for theory,
        assessment and so on - a blanket overwrite would silently destroy
        them."""
        existing = StudentSubjectScore.objects.create(
            student=self.student, subject=self.subject, class_group=self.school_class,
            tenant=self.legacy_tenant, score=25, max_score=100,
            theory_score=15, assessment_score=10, approval_status=ResultBatch.APPROVED,
        )
        self._grade_the_theory()
        self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-result/")

        existing.refresh_from_db()
        self.assertEqual(float(existing.theory_score), 15.0)
        self.assertEqual(float(existing.assessment_score), 10.0)
        self.assertEqual(float(existing.cbt_score), 50.0)
        self.assertEqual(float(existing.score), 75.0)  # 15 + 10 + 50
        # An already-approved row is not quietly knocked back to draft.
        self.assertEqual(existing.approval_status, ResultBatch.APPROVED)

    def test_student_sees_nothing_until_it_is_published(self):
        self._grade_the_theory()
        self.client.force_authenticate(self.student_user)
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["is_published"])
        self.assertNotIn("score", response.data)
        self.assertEqual(response.data["message"], "Exam Completed")

    def test_student_sees_the_score_once_published(self):
        self._grade_the_theory()
        self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-result/")

        self.client.force_authenticate(self.student_user)
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["is_published"])
        self.assertEqual(response.data["score"], 50)
        self.assertEqual(response.data["total_points"], 50)
        self.assertEqual(response.data["percentage"], 100.0)
        self.assertEqual(response.data["grade"], "A")

    def test_publish_theory_grades_endpoint_also_releases_the_score_to_the_student(self):
        """The Theory Grading panel's own "Publish result" button hits
        publish-theory-grades, a separate endpoint from publish-result above
        (the one ExamSubmissionModal uses). It used to recompute the score
        and report success without ever setting results_published_at, so a
        teacher who graded theory from that panel and clicked Publish saw a
        success message while the student's portal kept showing "Exam
        Completed" forever - no error, just a result that could never be
        seen."""
        self._grade_the_theory()
        response = self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-theory-grades/")
        self.assertEqual(response.status_code, 200)

        self.attempt.refresh_from_db()
        self.assertIsNotNone(self.attempt.results_published_at)
        self.assertEqual(self.attempt.results_published_by, self.teacher)
        self.assertTrue(
            StudentSubjectScore.objects.filter(student=self.student, subject=self.subject).exists()
        )

        self.client.force_authenticate(self.student_user)
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")
        self.assertTrue(response.data["is_published"])
        self.assertEqual(response.data["score"], 50)

    def test_unpublishing_hides_it_again_without_touching_the_subject_score(self):
        self._grade_the_theory()
        self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-result/")
        response = self.client.post(f"/api/exams/attempt/{self.attempt.id}/unpublish-result/")
        self.assertEqual(response.status_code, 200)

        self.attempt.refresh_from_db()
        self.assertIsNone(self.attempt.results_published_at)
        # The score is a draft in the school's results pipeline by now and may
        # already have been approved, so it is left where it is.
        self.assertTrue(StudentSubjectScore.objects.filter(student=self.student, subject=self.subject).exists())

        self.client.force_authenticate(self.student_user)
        response = self.client.get(f"/api/exams/result/{self.attempt.id}/")
        self.assertFalse(response.data["is_published"])

    def test_students_cannot_publish_their_own_result(self):
        self._grade_the_theory()
        self.client.force_authenticate(self.student_user)
        response = self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-result/")
        self.assertEqual(response.status_code, 403)
        self.attempt.refresh_from_db()
        self.assertIsNone(self.attempt.results_published_at)

    def test_publishing_still_reaches_the_student_when_there_is_no_subject(self):
        """A missing subject only blocks the report-card half. Failing the whole
        action would leave the student unable to see a result that is ready."""
        self.exam.subject = None
        self.exam.save(update_fields=["subject"])
        self._grade_the_theory()

        response = self.client.post(f"/api/exams/attempt/{self.attempt.id}/publish-result/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["added_to_report"])
        self.assertTrue(response.data["report_warning"])
        self.attempt.refresh_from_db()
        self.assertIsNotNone(self.attempt.results_published_at)


class PublishAllResultsTests(TestCase):
    """The bulk "Publish All" action a school uses to release a pile of
    submitted results at once instead of opening every submission one by
    one. It must behave exactly like publish-result per attempt - skip
    anything still needing theory grading rather than failing the whole
    batch - and stay scoped to what the caller can see.
    """

    def setUp(self):
        self.school = SchoolTenant.objects.create(
            name="Publish All School", schema_name="publish_all_school", is_active=True
        )
        self.legacy_tenant = Tenant.objects.create(name=self.school.name, slug=self.school.schema_name)
        GradeScale.objects.create(
            tenant=self.legacy_tenant, letter="A", min_percentage=60, max_percentage=100, remark="Excellent"
        )
        self.admin = User.objects.create_user(
            email="admin@publishall.edu", password="AdminPass123", role="school_admin",
            tenant=self.school, is_active=True, is_verified=True,
        )
        self.school_class = Class.objects.create(tenant=self.legacy_tenant, name="JSS 1", section="A")
        self.subject = Subject.objects.create(name="Mathematics", code="MTH", tenant=self.legacy_tenant)

        self.exam_a = Exam.objects.create(
            title="Exam A", teacher=self.admin, subject=self.subject, class_group=self.school_class,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, exam_format="objective", is_published=True, tenant=self.legacy_tenant,
        )
        self.exam_b = Exam.objects.create(
            title="Exam B", teacher=self.admin, subject=self.subject, class_group=self.school_class,
            start_date=timezone.now() - timedelta(minutes=5),
            end_date=timezone.now() + timedelta(hours=1),
            duration_minutes=60, exam_format="mixed", is_published=True, tenant=self.legacy_tenant,
        )
        self.objective_a = Question.objects.create(
            question_type="mcq", text="2 + 2?", points=50,
            options=["3", "4", "5", "6"], correct_answer="4", tenant=self.legacy_tenant,
        )
        self.exam_a.questions.set([self.objective_a])
        self.objective_b = Question.objects.create(
            question_type="mcq", text="3 + 3?", points=30,
            options=["5", "6", "7", "8"], correct_answer="6", tenant=self.legacy_tenant,
        )
        self.theory_b = Question.objects.create(
            question_type="essay", text="Explain addition.", points=20, tenant=self.legacy_tenant,
        )
        self.exam_b.questions.set([self.objective_b, self.theory_b])

        def make_student(student_id, email):
            user = User.objects.create_user(
                email=email, password="StudentPass123", first_name="Student", last_name=student_id,
                role="student", tenant=self.school, is_active=True, is_verified=True,
            )
            StudentProfile.objects.create(
                user=user, student_id=student_id, admission_number=f"ADM-{student_id}",
                admission_date=timezone.now().date(), guardian_name="Guardian", guardian_relation="Parent",
                current_class=self.school_class,
            )
            return user

        self.student_ready = make_student("PUB-A", "ready@publishall.edu")
        self.student_pending = make_student("PUB-B", "pending@publishall.edu")

        self.attempt_ready = ExamAttempt.objects.create(
            exam=self.exam_a, student=self.student_ready, is_submitted=True,
            score=50, total_points=50, end_time=timezone.now(), tenant=self.legacy_tenant,
        )
        StudentAnswer.objects.create(
            attempt=self.attempt_ready, question=self.objective_a, selected_options=1,
            is_correct=True, score=50, tenant=self.legacy_tenant,
        )

        self.attempt_pending = ExamAttempt.objects.create(
            exam=self.exam_b, student=self.student_pending, is_submitted=True,
            score=30, total_points=50, end_time=timezone.now(), tenant=self.legacy_tenant,
        )
        StudentAnswer.objects.create(
            attempt=self.attempt_pending, question=self.objective_b, selected_options=1,
            is_correct=True, score=30, tenant=self.legacy_tenant,
        )
        StudentAnswer.objects.create(
            attempt=self.attempt_pending, question=self.theory_b, answer_text="You add them.",
            is_correct=None, score=None, tenant=self.legacy_tenant,
        )

        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_preview_counts_ready_and_needs_grading_separately(self):
        response = self.client.get("/api/exams/attempt/publish-all/preview/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["total_unpublished"], 2)
        self.assertEqual(response.data["ready_to_publish"], 1)
        self.assertEqual(response.data["needs_theory_grading"], 1)

        breakdown = {row["exam_title"]: row for row in response.data["breakdown"]}
        self.assertEqual(breakdown["Exam A"]["class_name"], "JSS 1")
        self.assertEqual(breakdown["Exam A"]["ready_to_publish"], 1)
        self.assertEqual(breakdown["Exam B"]["needs_theory_grading"], 1)

    def test_publish_all_releases_ready_attempts_and_skips_ungraded_theory(self):
        response = self.client.post("/api/exams/attempt/publish-all/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["published_count"], 1)
        self.assertEqual(response.data["skipped_needs_grading"], 1)

        self.attempt_ready.refresh_from_db()
        self.attempt_pending.refresh_from_db()
        self.assertIsNotNone(self.attempt_ready.results_published_at)
        self.assertIsNone(self.attempt_pending.results_published_at)

        self.client.force_authenticate(self.student_ready)
        response = self.client.get(f"/api/exams/result/{self.attempt_ready.id}/")
        self.assertTrue(response.data["is_published"])

    def test_publish_all_can_be_scoped_to_one_exam(self):
        response = self.client.post("/api/exams/attempt/publish-all/", {"exam_id": self.exam_b.id})
        self.assertEqual(response.status_code, 200)
        # Exam B's only attempt still needs grading, so nothing there is publishable.
        self.assertEqual(response.data["published_count"], 0)
        self.assertEqual(response.data["skipped_needs_grading"], 1)

        self.attempt_ready.refresh_from_db()
        self.assertIsNone(self.attempt_ready.results_published_at)

    def test_students_cannot_bulk_publish(self):
        self.client.force_authenticate(self.student_ready)
        response = self.client.post("/api/exams/attempt/publish-all/")
        self.assertEqual(response.status_code, 403)


class CentralQuestionBankImportTests(TestCase):
    """Covers the JAMB/WAEC/NECO central-bank random-import endpoint: hides the real
    count, rejects requests bigger than what's available, and never repeats a question
    the caller already has."""

    def setUp(self):
        self.client = APIClient()
        self.teacher = User.objects.create_user(
            email="teacher-central@example.com",
            password="password",
            first_name="Central",
            last_name="Teacher",
            role="teacher",
        )
        self.client.force_authenticate(self.teacher)

        self.global_tenant, _ = Tenant.objects.get_or_create(
            slug="schooldom-global-question-bank",
            defaults={"name": "SchoolDom Global Question Bank"},
        )
        self.subject = Subject.objects.create(name="Mathematics", code="MTH", tenant=self.global_tenant)
        self.bank = QuestionBank.objects.create(
            name="JAMB Mathematics Question Bank",
            board="JAMB",
            subject=self.subject,
            teacher=self.teacher,
            tenant=self.global_tenant,
            is_shared=True,
        )
        self.topic = Topic.objects.create(name="Algebra", bank=self.bank, tenant=self.global_tenant)
        self.questions = [
            Question.objects.create(
                question_type="mcq",
                text=f"Algebra question {index}",
                options=["A", "B", "C", "D"],
                correct_answer="A",
                points=1,
                topic=self.topic,
                tenant=self.global_tenant,
            )
            for index in range(3)
        ]

    def test_sections_lists_boards_with_content(self):
        response = self.client.get("/api/app/exams/question-bank/sections/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["boards"], ["JAMB"])

    def test_section_subjects_and_topics(self):
        response = self.client.get("/api/app/exams/question-bank/sections/subjects/?board=JAMB")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["subjects"], ["Mathematics"])

        response = self.client.get(
            "/api/app/exams/question-bank/sections/topics/?board=JAMB&subject=Mathematics"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["topics"], [{"id": self.topic.id, "name": "Algebra"}])
        # The count of questions in the topic must never leak through this endpoint.
        self.assertNotIn("question_count", response.data["topics"][0])
        self.assertNotIn("count", str(response.data))

    def test_import_rejects_more_than_available_without_revealing_the_count(self):
        response = self.client.post(
            "/api/app/exams/question-bank/import/",
            {"board": "JAMB", "subject": "Mathematics", "topic_id": self.topic.id, "count": 10},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data["success"])
        self.assertNotIn("3", response.data["message"])

    def test_import_returns_requested_count(self):
        response = self.client.post(
            "/api/app/exams/question-bank/import/",
            {"board": "JAMB", "subject": "Mathematics", "topic_id": self.topic.id, "count": 2},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["questions"]), 2)
        returned_ids = {row["id"] for row in response.data["questions"]}
        self.assertTrue(returned_ids.issubset({q.id for q in self.questions}))

    def test_import_excludes_already_held_questions(self):
        already_have = [self.questions[0].id, self.questions[1].id]
        response = self.client.post(
            "/api/app/exams/question-bank/import/",
            {
                "board": "JAMB",
                "subject": "Mathematics",
                "topic_id": self.topic.id,
                "count": 1,
                "exclude_ids": already_have,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["questions"][0]["id"], self.questions[2].id)

        # Now every question is excluded - even count=1 must be rejected, not silently
        # returned with a duplicate.
        response = self.client.post(
            "/api/app/exams/question-bank/import/",
            {
                "board": "JAMB",
                "subject": "Mathematics",
                "topic_id": self.topic.id,
                "count": 1,
                "exclude_ids": [q.id for q in self.questions],
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
