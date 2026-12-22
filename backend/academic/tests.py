import datetime

from django.test import TestCase

from .models import Term, attendance_window_open


class AttendanceWindowOpenTests(TestCase):
    """attendance_window_open - the K-12-only gate that stops attendance
    marking (the mark_absentees cron, RFID/FaceGate clock-ins, manual
    teacher marking) once a term has ended and nothing covers the date yet.
    See [[project-k12-term-attendance-gate]]."""

    TODAY = datetime.date(2024, 9, 2)

    def _legacy_tenant(self, schema_name="k12_term_gate_school"):
        from tenants.models import Tenant

        return Tenant.objects.create(slug=schema_name, name="K12 Term Gate School")

    def _k12_school(self, schema_name="k12_term_gate_school"):
        from core.tenant import SchoolTenant

        return SchoolTenant.objects.create(name="K12 Term Gate School", schema_name=schema_name)

    def test_no_legacy_tenant_is_open(self):
        self.assertTrue(attendance_window_open(None, self.TODAY))

    def test_k12_school_with_no_terms_at_all_is_open(self):
        self._k12_school()
        legacy_tenant = self._legacy_tenant()

        self.assertTrue(attendance_window_open(legacy_tenant, self.TODAY))

    def test_k12_school_with_a_term_covering_today_is_open(self):
        self._k12_school()
        legacy_tenant = self._legacy_tenant()
        Term.objects.create(
            tenant=legacy_tenant, name="First Term",
            start_date=datetime.date(2024, 8, 1), end_date=datetime.date(2024, 12, 1), is_active=True,
        )

        self.assertTrue(attendance_window_open(legacy_tenant, self.TODAY))

    def test_k12_school_in_the_gap_after_its_term_ended_is_closed(self):
        self._k12_school()
        legacy_tenant = self._legacy_tenant()
        Term.objects.create(
            tenant=legacy_tenant, name="First Term",
            start_date=datetime.date(2024, 1, 1), end_date=datetime.date(2024, 8, 30), is_active=True,
        )

        self.assertFalse(attendance_window_open(legacy_tenant, self.TODAY))

    def test_non_k12_school_stays_open_even_in_the_same_gap(self):
        from core.tenant import SchoolTenant

        SchoolTenant.objects.create(
            name="Non K12 Term Gate School", schema_name="non_k12_term_gate_school",
            school_type=SchoolTenant.NON_K12,
        )
        legacy_tenant = self._legacy_tenant(schema_name="non_k12_term_gate_school")
        Term.objects.create(
            tenant=legacy_tenant, name="Ended Session",
            start_date=datetime.date(2024, 1, 1), end_date=datetime.date(2024, 8, 30), is_active=True,
        )

        self.assertTrue(attendance_window_open(legacy_tenant, self.TODAY))
