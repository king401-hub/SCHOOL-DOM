import datetime
from decimal import Decimal

from django.db import models
from django.core.validators import MinValueValidator
from core.models import TenantAwareModel, TimeStampedModel

class Term(TenantAwareModel, TimeStampedModel):
    name = models.CharField(max_length=100)
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=False)
    academic_year = models.ForeignKey(
        "academic.AcademicYear",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="terms",
    )
    
    def __str__(self):
        return self.name


class AcademicYear(TenantAwareModel):
    name = models.CharField(max_length=20)
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["-start_date", "name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        sync_implicit_term_for_non_k12_year(self)


def _is_non_k12_legacy_tenant(legacy_tenant):
    """AcademicYear/Term key off the legacy tenants.Tenant (see
    TenantAwareModel), but school_type only lives on core.SchoolTenant -
    bridge via the shared slug/schema_name value, same bridge documented in
    licensing/services.py:_as_school_tenant (run in reverse of
    users.models.resolve_legacy_tenant_for_school)."""
    if not legacy_tenant:
        return False
    from core.tenant import SchoolTenant

    school = SchoolTenant.objects.filter(schema_name__iexact=legacy_tenant.slug).first()
    return bool(school and school.school_type == SchoolTenant.NON_K12)


def sync_implicit_term_for_non_k12_year(academic_year):
    """Non-K12 schools never manage terms directly (session IS the only
    period, per spec) - but every term-FK'd model (results, bills, exams,
    attendance, promotion) still needs a real Term row to point at. Ensures
    exactly one Term mirrors this AcademicYear's name/dates/active-state.
    A no-op for K12 schools. Called on every AcademicYear.save(), and
    defensively from academic.tasks.advance_terms so years created before
    this existed (or outside the app, e.g. via Django admin) self-heal."""
    if not _is_non_k12_legacy_tenant(academic_year.tenant):
        return None
    term, created = Term.objects.get_or_create(
        tenant=academic_year.tenant,
        academic_year=academic_year,
        defaults={
            "name": f"{academic_year.name} Session",
            "start_date": academic_year.start_date,
            "end_date": academic_year.end_date,
            "is_active": academic_year.is_active,
        },
    )
    if not created and (
        term.start_date != academic_year.start_date
        or term.end_date != academic_year.end_date
        or term.is_active != academic_year.is_active
    ):
        term.start_date = academic_year.start_date
        term.end_date = academic_year.end_date
        term.is_active = academic_year.is_active
        term.save(update_fields=["start_date", "end_date", "is_active", "updated_at"])
    return term


def attendance_window_open(legacy_tenant, date):
    """False only when `legacy_tenant` is a K-12 school and `date` falls in
    a gap between terms - its most recent term already ended and the next
    one (if any) hasn't started yet, e.g. a holiday nobody has set up a
    Term for. Used to stop attendance marking (the mark_absentees cron,
    RFID/FaceGate clock-ins, and manual teacher marking) from running
    during that gap - see users.app_views._record_attendance_clock,
    users.app_views.teacher_mark_student_attendance and
    rfid_attendance.services.mark_schoolgate_absentees.

    Checked by each Term's own date range rather than Term.is_active, which
    only flips when check_and_advance_term_transition runs (an admin
    dashboard load, or the nightly Celery sweep academic.tasks.advance_terms
    - not confirmed to actually run in production, see
    [[project-no-celery-in-production]]) and so can stay stale for however
    long nobody has opened the dashboard; a term that ended overnight would
    otherwise still look "active" to the early-morning attendance cron.

    Always True for a non-K12 school (its one Term per AcademicYear IS the
    whole session - see sync_implicit_term_for_non_k12_year) and for a K12
    school with no Term rows at all yet (onboarding, not a holiday - not
    this function's job to enforce setup order)."""
    if not legacy_tenant:
        return True
    if _is_non_k12_legacy_tenant(legacy_tenant):
        return True
    if not Term.objects.filter(tenant=legacy_tenant).exists():
        return True
    return Term.objects.filter(tenant=legacy_tenant, start_date__lte=date, end_date__gte=date).exists()


class TermTransitionState(TenantAwareModel, TimeStampedModel):
    """One row per school, tracking a term/session boundary the nightly
    advance_terms task just crossed. School-wide (not per-admin-user):
    whichever admin logs in first sees the confirmation popup and resolves
    it, clearing it for every other admin at that school. See
    academic/tasks.py:advance_terms for what creates/updates this."""

    ended_term = models.ForeignKey(
        Term,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transitions_ended",
    )
    # True once this term's academic year has no further term to advance
    # into (or, for a non-K12 school, always - their one implicit term per
    # year IS the session) - drives whether the popup also offers the
    # student-promotion step.
    session_also_ended = models.BooleanField(default=False)
    # True when the nightly task found the term had ended but no successor
    # Term row exists yet for the school to move into - the popup then asks
    # the admin to set up the next term/session instead of just confirming.
    next_term_missing = models.BooleanField(default=False)
    is_resolved = models.BooleanField(default=False)
    resolved_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_term_transitions",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant"], name="unique_term_transition_state_per_tenant"),
        ]

    def __str__(self):
        return f"TermTransitionState({self.tenant}) resolved={self.is_resolved}"


def check_and_advance_term_transition(legacy_tenant):
    """If `legacy_tenant`'s active Term has passed its end_date and no
    unresolved TermTransitionState is already queued, advance to the next
    Term if one exists (never auto-creates one - that's an admin decision)
    and queue a TermTransitionState + admin notifications for the popup.

    Cheap no-op in the common case (term still running, or already queued).
    Shares its per-tenant body with academic.tasks.advance_terms (the
    nightly sweep, for schools nobody has logged into in a while) but is
    also called synchronously from the admin dashboard endpoint on every
    load - this project has no confirmed Celery worker in production (see
    core/background.py), so a nightly-only check could mean the popup never
    appears at all. Calling this on login/dashboard-load guarantees it
    fires the moment an admin is actually there to see it, regardless of
    whether the Celery sweep ever runs."""
    from django.utils import timezone

    today = timezone.localdate()
    term = (
        Term.objects.filter(tenant=legacy_tenant, is_active=True, end_date__lt=today)
        .select_related("academic_year")
        .first()
    )
    if not term:
        return None
    if TermTransitionState.objects.filter(tenant=legacy_tenant, is_resolved=False).exists():
        return None

    is_non_k12 = _is_non_k12_legacy_tenant(legacy_tenant)

    next_term = (
        Term.objects.filter(tenant=legacy_tenant, academic_year=term.academic_year, start_date__gt=term.start_date)
        .order_by("start_date")
        .first()
    )
    session_also_ended = is_non_k12
    if not next_term and term.academic_year_id:
        next_year = (
            AcademicYear.objects.filter(tenant=legacy_tenant, start_date__gt=term.academic_year.start_date)
            .order_by("start_date")
            .first()
        )
        if next_year:
            # Self-heal: a non-K12 school's next year might already exist
            # without its implicit term yet (e.g. created via Django admin
            # before this feature shipped).
            sync_implicit_term_for_non_k12_year(next_year)
            next_term = Term.objects.filter(tenant=legacy_tenant, academic_year=next_year).order_by("start_date").first()
        session_also_ended = True

    term.is_active = False
    term.save(update_fields=["is_active", "updated_at"])

    next_term_missing = next_term is None
    if next_term:
        next_term.is_active = True
        next_term.save(update_fields=["is_active", "updated_at"])
        if next_term.academic_year_id and next_term.academic_year_id != term.academic_year_id:
            AcademicYear.objects.filter(tenant=legacy_tenant, id=term.academic_year_id).update(is_active=False)
            AcademicYear.objects.filter(tenant=legacy_tenant, id=next_term.academic_year_id).update(is_active=True)

    state, _ = TermTransitionState.objects.update_or_create(
        tenant=legacy_tenant,
        defaults={
            "ended_term": term,
            "session_also_ended": session_also_ended,
            "next_term_missing": next_term_missing,
            "is_resolved": False,
            "resolved_by": None,
            "resolved_at": None,
        },
    )

    from core.tenant import SchoolTenant
    from notifications.models import Notification
    from users.models import User

    school = SchoolTenant.objects.filter(schema_name__iexact=legacy_tenant.slug).first()

    if next_term:
        # Only once a next term actually exists - closing a term's finance
        # before anyone knows which term its arrears move into isn't
        # possible, and matches this function's own "never auto-creates a
        # next term, that's an admin decision" rule: finance just stays open
        # on the ended term until the admin configures the next one
        # (next_term_missing above already tells them to, via the
        # notification below).
        from finance.services import close_term_finance

        try:
            close_term_finance(term, next_term, school=school)
        except Exception:
            # A finance-side failure must never block the academic
            # transition itself - the popup/notification below still needs
            # to fire so the admin isn't left in the dark either way.
            import logging

            logging.getLogger(__name__).exception(
                "close_term_finance failed for %s -> %s (tenant %s)", term, next_term, legacy_tenant,
            )

    if school:
        if next_term_missing:
            message = f"{term.name} has ended and no next term is set up yet. Please configure the next term/session."
        elif session_also_ended:
            message = f"{term.name} has ended, moving into {next_term.name}. The academic session has also ended - student promotion is ready to review."
        else:
            message = f"{term.name} has ended. You're now in {next_term.name}."
        admins = User.objects.filter(
            tenant=school, role__in=["school_admin", "principal", "school_superadmin"], is_active=True
        )
        for admin in admins:
            try:
                Notification.objects.create(
                    tenant=school,
                    user=admin,
                    title="Term ended" if not session_also_ended else "Academic session ended",
                    message=message,
                    notification_type="reminder",
                    priority=2,
                    channel="in_app",
                    event_type="term_transition",
                    action_text="Review",
                    deep_link="/dashboard",
                    is_delivered=True,
                    delivered_at=timezone.now(),
                )
            except Exception:
                pass

    return state


class SchoolActivityCalendar(TenantAwareModel, TimeStampedModel):
    month = models.PositiveSmallIntegerField()
    year = models.PositiveIntegerField(null=True, blank=True)
    title = models.CharField(max_length=200)
    activity_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    description = models.TextField(blank=True)
    color = models.CharField(max_length=7, default="#2563EB")
    # Lets an admin flag a specific dated entry (a public holiday, a school
    # closure) as a non-school day, so attendance_analytics.services.closed_dates
    # can exclude it from expected-working-days calculations. Only meaningful
    # when activity_date is set - a month/year-only placeholder entry has no
    # single concrete day to exclude.
    is_non_school_day = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_school_activities",
    )

    class Meta:
        ordering = ["year", "month", "activity_date", "title"]
        indexes = [
            models.Index(fields=["tenant", "year", "month"]),
            models.Index(fields=["tenant", "activity_date"]),
        ]

    def __str__(self):
        return f"{self.title} - {self.month}/{self.year or ''}"


class ActivityReminderLog(TenantAwareModel, TimeStampedModel):
    """Marks that the day-of parent SMS for a specific school activity has
    already gone out. Keyed by the activity's natural identity (tenant,
    title, activity_date) rather than a flag on SchoolActivityCalendar
    itself, because saving the activity calendar (see app_views's
    activity_calendar handling) deletes and bulk_creates every row for the
    tenant - including ones that did not change - so a flag on that model
    would get silently wiped and risk a duplicate same-day send. Shared by
    both the daily reminder cron and any one-off broadcast for the same
    activity (e.g. a manually sent Christmas message), so the cron does not
    also re-text parents who already got the one-off version that day."""
    title = models.CharField(max_length=200)
    activity_date = models.DateField()
    recipients_sent = models.PositiveIntegerField(default=0)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("tenant", "title", "activity_date")

    def __str__(self):
        return f"{self.title} @ {self.activity_date} ({self.tenant})"


class Subject(TenantAwareModel, TimeStampedModel):
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20)
    
    def __str__(self):
        return self.name

class Class(TenantAwareModel, TimeStampedModel):
    name = models.CharField(max_length=100)
    section = models.CharField(max_length=50, null=True, blank=True)
    subjects = models.ManyToManyField(Subject, related_name="classes", blank=True)
    
    def __str__(self):
        return f"{self.name} - {self.section}"


class StudentClassPromotion(TenantAwareModel, TimeStampedModel):
    SCOPE_CLASS = "class"
    SCOPE_DEPARTMENT = "department"
    SCOPE_LEVEL = "level"
    SCOPE_SESSION = "session"
    SCOPE_CHOICES = [
        (SCOPE_CLASS, "Class"),
        (SCOPE_DEPARTMENT, "Department"),
        (SCOPE_LEVEL, "Academic level"),
        (SCOPE_SESSION, "Academic session"),
    ]

    student = models.ForeignKey(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="class_promotions",
    )
    from_class = models.ForeignKey(
        Class,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_from",
    )
    to_class = models.ForeignKey(
        Class,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_to",
    )
    from_term = models.ForeignKey(
        Term,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_from",
    )
    to_term = models.ForeignKey(
        Term,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_to",
    )
    from_academic_year = models.ForeignKey(
        AcademicYear,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_from",
    )
    to_academic_year = models.ForeignKey(
        AcademicYear,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="promotions_to",
    )
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default=SCOPE_CLASS)
    scope_value = models.CharField(max_length=120, blank=True)
    batch_reference = models.CharField(max_length=64, db_index=True)
    promoted_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="class_promotions_performed",
    )
    note = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = (
            "student",
            "from_class",
            "to_class",
            "from_term",
            "to_term",
            "from_academic_year",
            "to_academic_year",
        )
        indexes = [
            models.Index(fields=["tenant", "batch_reference"]),
            models.Index(fields=["tenant", "scope", "scope_value"]),
        ]

    def __str__(self):
        return f"{self.student} promoted to {self.to_class}"


class GradeScale(TenantAwareModel, TimeStampedModel):
    letter = models.CharField(max_length=5)
    min_percentage = models.DecimalField(max_digits=5, decimal_places=2)
    max_percentage = models.DecimalField(max_digits=5, decimal_places=2)
    remark = models.CharField(max_length=120, blank=True)
    grade_point = models.DecimalField(max_digits=3, decimal_places=2, default=Decimal("0.00"))
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-min_percentage", "letter"]
        unique_together = ("tenant", "letter")

    def __str__(self):
        return f"{self.letter}: {self.min_percentage}-{self.max_percentage}"


class ResultBatch(TenantAwareModel, TimeStampedModel):
    DRAFT = "draft"
    PENDING = "pending"
    APPROVED = "approved"
    PUBLISHED = "published"
    REJECTED = "rejected"
    STATUS_CHOICES = [
        (DRAFT, "Draft"),
        (PENDING, "Pending admin review"),
        (APPROVED, "Approved"),
        (PUBLISHED, "Published"),
        (REJECTED, "Rejected"),
    ]

    title = models.CharField(max_length=200)
    class_group = models.ForeignKey(Class, on_delete=models.SET_NULL, null=True, blank=True, related_name="result_batches")
    term = models.ForeignKey("academic.Term", on_delete=models.SET_NULL, null=True, blank=True, related_name="result_batches")
    teacher = models.ForeignKey("users.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="result_batches")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=DRAFT)
    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey("users.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="reviewed_result_batches")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    admin_note = models.TextField(blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.title


class ClassResultSnapshot(TenantAwareModel):
    """A saved, point-in-time class result list (same shape the live
    broadsheet computation produces from StudentSubjectScore rows), so an
    admin re-checking a class's results for a given term doesn't force a
    fresh aggregation of every score row on every visit. An admin explicitly
    (re)generates this via the Class Results filter; until they do, viewing
    it again is just reading this saved row - not recomputing anything."""
    class_group = models.ForeignKey(Class, on_delete=models.CASCADE, related_name="result_snapshots")
    term = models.ForeignKey("academic.Term", on_delete=models.CASCADE, related_name="result_snapshots")
    subjects = models.JSONField(default=list, blank=True)
    rows = models.JSONField(default=list, blank=True)
    class_size = models.PositiveIntegerField(default=0)
    generated_by = models.ForeignKey(
        "users.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="generated_class_result_snapshots",
    )

    class Meta:
        ordering = ["-updated_at"]
        unique_together = ("tenant", "class_group", "term")

    def __str__(self):
        return f"{self.class_group} results - {self.term}"


class StudentSubjectScore(TenantAwareModel, TimeStampedModel):
    """
    A per-subject score submitted by a teacher for a student.
    Stored per class/term to allow class-wide ranking.
    """
    student = models.ForeignKey(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="subject_scores",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
        related_name="student_scores",
    )
    class_group = models.ForeignKey(
        Class,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subject_scores",
    )
    term = models.ForeignKey(
        Term,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subject_scores",
    )
    teacher = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_scores",
    )
    score = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    max_score = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=100,
        validators=[MinValueValidator(1)],
    )
    remarks = models.TextField(blank=True)
    theory_score = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    cbt_score = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    assessment_score = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    assignment_score = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    attendance_score = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    other_score = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    grade = models.CharField(max_length=5, blank=True)
    performance_remark = models.CharField(max_length=120, blank=True)
    approval_status = models.CharField(max_length=20, choices=ResultBatch.STATUS_CHOICES, default=ResultBatch.DRAFT)
    result_batch = models.ForeignKey(ResultBatch, on_delete=models.SET_NULL, null=True, blank=True, related_name="scores")
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_subject_scores",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ("student", "subject", "term", "class_group")
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.student.student_id} - {self.subject.name} ({self.score})"

    @property
    def percentage(self):
        if not self.max_score:
            return None
        try:
            return round((float(self.score) / float(self.max_score)) * 100, 2)
        except Exception:
            return None


# Fixed report-card catalogs for StudentTraitRecord. A class teacher flags
# which of these apply to a student for the term (each with its own optional
# free-text rating - see StudentTraitRecord.rating), and the report card
# prints whichever were flagged, in this order, under "Affective Traits" /
# "Psychomotor Skills".
AFFECTIVE_TRAITS = [
    "Time Management & Punctuality",
    "Cognitive Engagement & Focus",
    "Conduct and Discipline",
    "Dependability & Responsibility",
    "Classroom Attention Span",
    "Respect for Authority & Peers",
    "Personal Grooming & Organization",
    "Interpersonal Etiquette",
    "Academic Integrity & Truthfulness",
    "Faculty Interaction & Rapport",
    "Peer Interaction & Social Skills",
    "Institutional Engagement",
    "Emotional Regulation",
    "Collaborative Skills & Teamwork",
    "Proactive Initiative & Enterprise",
    "Organizational Competencies",
]

PSYCHOMOTOR_SKILLS = [
    "Calligraphy & Script Legibility",
    "Reading Fluency & Comprehension",
    "Spoken Language & Articulation",
    "Musical Proficiency & Appreciation",
    "Artistic & Visual Literacy",
    "Physical Fitness & Motor Skills",
    "Logical & Analytical Reasoning",
]


class StudentTraitRecord(TenantAwareModel, TimeStampedModel):
    """A single affective trait or psychomotor skill (from AFFECTIVE_TRAITS /
    PSYCHOMOTOR_SKILLS above) flagged by a class teacher as applicable to a
    student for a term, with an optional free-text rating (see `rating`
    below). The report card lists whichever traits have a record, alongside
    their rating if one was given - the same plain-list format the school's
    existing paper report card already uses."""
    AFFECTIVE = "affective"
    PSYCHOMOTOR = "psychomotor"
    CATEGORY_CHOICES = [(AFFECTIVE, "Affective Trait"), (PSYCHOMOTOR, "Psychomotor Skill")]

    student = models.ForeignKey(
        "users.StudentProfile",
        on_delete=models.CASCADE,
        related_name="trait_records",
    )
    term = models.ForeignKey(
        "academic.Term",
        on_delete=models.CASCADE,
        related_name="trait_records",
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    trait_name = models.CharField(max_length=120)
    # Free-text, not a fixed scale - schools already use their own convention
    # on their paper report card (a number, a letter, a word like "Good").
    # Blank still means "flagged with no figure given", same as before this
    # field existed.
    rating = models.CharField(max_length=20, blank=True, default="")
    teacher = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_trait_records",
    )

    class Meta:
        unique_together = ("student", "term", "category", "trait_name")
        ordering = ["category", "trait_name"]

    def __str__(self):
        return f"{self.student.student_id} - {self.trait_name}"


class AttendanceRecord(TenantAwareModel, TimeStampedModel):
    STATUS_CHOICES = [
        ("present", "Present"),
        ("absent", "Absent"),
        ("late", "Late"),
        ("excused", "Excused"),
    ]

    student = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="attendance_records",
    )
    class_group = models.ForeignKey(
        "academic.Class",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_records",
    )
    # Set once, at creation, from whichever term/year is active that day -
    # never touched again on a later same-day status correction, so a record
    # can't silently jump to a different term just because it was edited
    # after a term rollover. Lets attendance be filtered/reported per term
    # the same way results and bills already are.
    term = models.ForeignKey(
        "academic.Term",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_records",
    )
    academic_year = models.ForeignKey(
        "academic.AcademicYear",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="attendance_records",
    )
    date = models.DateField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default="present")
    noted_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="noted_attendance",
    )
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    location_accuracy_meters = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    location_address = models.TextField(blank=True, default="")
    device_info = models.TextField(blank=True, default="")

    # Arrival/departure times. The existing latitude/longitude/address columns
    # above describe the clock-IN, matching what they already held before
    # clock-out existed; the clock_out_* columns below mirror them for the
    # departure. Same split TeacherAttendance already uses for staff
    # (attendance/models.py check_in_*/check_out_*).
    clock_in_at = models.DateTimeField(null=True, blank=True)
    clock_out_at = models.DateTimeField(null=True, blank=True)
    clock_out_latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    clock_out_longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    clock_out_accuracy_meters = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    clock_out_address = models.TextField(blank=True, default="")
    clock_out_device_info = models.TextField(blank=True, default="")
    clock_out_recorded_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="clocked_out_attendance",
    )
    remarks = models.TextField(blank=True, default="")

    # Set only when this record was created/updated by an RFID scan (see
    # rfid_attendance.views.attendance_scan_create) - card_uid is for audit
    # ("which physical card produced this row"), idempotency_key is what makes
    # a retried sync POST from the desktop app's offline queue safe: a repeat
    # request with the same key returns the existing row instead of toggling
    # clock_in -> clock_out a second time.
    card_uid = models.CharField(max_length=64, blank=True, default="")
    idempotency_key = models.CharField(max_length=64, blank=True, null=True, unique=True)

    class Meta:
        unique_together = ("student", "date")
        verbose_name = "Attendance Record"
        verbose_name_plural = "Attendance Records"

    @property
    def is_clocked_in(self):
        return self.clock_in_at is not None

    @property
    def is_clocked_out(self):
        return self.clock_out_at is not None

    @property
    def hours_on_site(self):
        """Time between clock-in and clock-out, or None while still on site."""
        if not self.clock_in_at or not self.clock_out_at:
            return None
        seconds = (self.clock_out_at - self.clock_in_at).total_seconds()
        return round(seconds / 3600, 2) if seconds > 0 else 0.0


class QuestionPrompt(TenantAwareModel, TimeStampedModel):
    title = models.CharField(max_length=200)
    body = models.TextField()
    class_group = models.ForeignKey(
        "academic.Class",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="question_prompts",
    )
    due_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="created_prompts",
    )
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.title


class QuestionResponse(TenantAwareModel, TimeStampedModel):
    prompt = models.ForeignKey(
        QuestionPrompt,
        on_delete=models.CASCADE,
        related_name="responses",
    )
    student = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="question_responses",
    )
    response_text = models.TextField()

    class Meta:
        unique_together = ("prompt", "student")


class LessonPlan(TenantAwareModel):
    DRAFT = "draft"
    PLANNED = "planned"
    COMPLETED = "completed"
    STATUS_CHOICES = [
        (DRAFT, "Draft"),
        (PLANNED, "Planned"),
        (COMPLETED, "Completed"),
    ]

    teacher = models.ForeignKey("users.User", on_delete=models.CASCADE, related_name="lesson_plans")
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.SET_NULL, null=True, blank=True, related_name="lesson_plans")
    term = models.ForeignKey(Term, on_delete=models.SET_NULL, null=True, blank=True, related_name="lesson_plans")
    class_group = models.ForeignKey(Class, on_delete=models.CASCADE, related_name="lesson_plans")
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="lesson_plans")
    week_number = models.PositiveIntegerField(default=1)
    title = models.CharField(max_length=200)
    objectives = models.TextField(blank=True)
    activities = models.TextField(blank=True)
    resources = models.TextField(blank=True)
    assessment = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    attachment = models.FileField(upload_to="lesson_plans/%Y/%m/", null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PLANNED)

    class Meta:
        ordering = ["week_number", "subject__name", "class_group__name"]
        unique_together = ("tenant", "academic_year", "term", "class_group", "subject", "week_number", "teacher")

    def __str__(self):
        return f"Week {self.week_number}: {self.subject} - {self.class_group}"


class LessonPlanResource(TenantAwareModel, TimeStampedModel):
    """Platform-curated lesson plan / scheme-of-work templates a teacher can pick
    as a starting point for their own LessonPlan. Lives under a dedicated
    non-school Tenant (see academic/bulk_import.py) - never a real school's
    tenant, and never visible to or editable by school admins or teachers in
    the app; only added by the SchoolDom team via the import_lesson_resources
    management command, same pattern as exams.QuestionBank's central banks."""

    title = models.CharField(max_length=200)
    subject = models.ForeignKey("academic.Subject", on_delete=models.CASCADE, related_name="lesson_resources")
    grade_level = models.CharField(max_length=100, blank=True, default="")
    description = models.TextField(blank=True, default="")
    objectives = models.TextField(blank=True, default="")
    activities = models.TextField(blank=True, default="")
    resources = models.TextField(blank=True, default="")
    assessment = models.TextField(blank=True, default="")
    attachment = models.FileField(upload_to="lesson_resources/%Y/%m/", null=True, blank=True)

    class Meta:
        ordering = ["subject__name", "title"]

    def __str__(self):
        return self.title


class TeacherNote(TenantAwareModel):
    teacher = models.ForeignKey("users.User", on_delete=models.CASCADE, related_name="academic_notes")
    academic_year = models.ForeignKey(AcademicYear, on_delete=models.SET_NULL, null=True, blank=True, related_name="teacher_notes")
    term = models.ForeignKey(Term, on_delete=models.SET_NULL, null=True, blank=True, related_name="teacher_notes")
    title = models.CharField(max_length=200, default="Quick note")
    body = models.TextField(blank=True)
    pinned = models.BooleanField(default=False)

    class Meta:
        ordering = ["-pinned", "-updated_at"]


class TimetableEntry(TenantAwareModel, TimeStampedModel):
    MONDAY = 0
    TUESDAY = 1
    WEDNESDAY = 2
    THURSDAY = 3
    FRIDAY = 4
    SATURDAY = 5
    DAY_CHOICES = [
        (MONDAY, "Monday"),
        (TUESDAY, "Tuesday"),
        (WEDNESDAY, "Wednesday"),
        (THURSDAY, "Thursday"),
        (FRIDAY, "Friday"),
        (SATURDAY, "Saturday"),
    ]

    academic_year = models.ForeignKey(AcademicYear, on_delete=models.SET_NULL, null=True, blank=True, related_name="timetable_entries")
    term = models.ForeignKey(Term, on_delete=models.SET_NULL, null=True, blank=True, related_name="timetable_entries")
    class_group = models.ForeignKey(Class, on_delete=models.CASCADE, related_name="timetable_entries")
    subject = models.ForeignKey(Subject, on_delete=models.SET_NULL, null=True, blank=True, related_name="timetable_entries")
    title = models.CharField(max_length=150, blank=True, default="")
    teacher = models.ForeignKey("users.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="timetable_entries")
    day_of_week = models.PositiveSmallIntegerField(choices=DAY_CHOICES)
    start_time = models.TimeField()
    end_time = models.TimeField()
    room = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["day_of_week", "start_time"]
        indexes = [
            models.Index(fields=["tenant", "class_group", "day_of_week"]),
            models.Index(fields=["tenant", "teacher", "day_of_week"]),
        ]

    @property
    def display_label(self):
        return self.title or (self.subject.name if self.subject_id else "")

    def __str__(self):
        return f"{self.get_day_of_week_display()} {self.start_time}-{self.end_time}: {self.display_label} ({self.class_group})"


def _default_school_days():
    return [
        TimetableEntry.MONDAY, TimetableEntry.TUESDAY, TimetableEntry.WEDNESDAY,
        TimetableEntry.THURSDAY, TimetableEntry.FRIDAY,
    ]


class TimetableSettings(TenantAwareModel, TimeStampedModel):
    """Per-tenant configuration for the weekly timetable grid and the
    auto-generator: how many periods a day has, how long each is, which time
    the day starts, and which days count as school days. One row per tenant,
    lazily created on first access - the generator and the grid both read the
    same computed period boundaries from here so they can never disagree."""

    periods_per_day = models.PositiveSmallIntegerField(default=8)
    period_duration_minutes = models.PositiveSmallIntegerField(default=40)
    day_start_time = models.TimeField(default=datetime.time(8, 0))
    school_days = models.JSONField(default=_default_school_days, blank=True)
    # 1-based period indices (matching compute_periods()'s "index") that are
    # non-teaching breaks - e.g. [4] for a mid-morning break at period 4.
    # Applies uniformly across every class and day, so it needs no per-class
    # TimetableEntry rows: the generator just skips these indices, and the
    # grid renders them as "Break" straight from this list.
    break_periods = models.JSONField(default=list, blank=True)

    class Meta:
        indexes = [models.Index(fields=["tenant"])]

    def __str__(self):
        return f"TimetableSettings({self.tenant})"

    def compute_periods(self):
        """Return the fixed list of periods for one school day, as
        [{"index": 1, "start_time": time, "end_time": time}, ...] - purely
        computed from settings, never stored per-period."""
        periods = []
        cursor = datetime.datetime.combine(datetime.date.today(), self.day_start_time)
        for index in range(1, self.periods_per_day + 1):
            period_end = cursor + datetime.timedelta(minutes=self.period_duration_minutes)
            periods.append({"index": index, "start_time": cursor.time(), "end_time": period_end.time()})
            cursor = period_end
        return periods
