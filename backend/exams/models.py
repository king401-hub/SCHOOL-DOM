# exams/models.py
import hashlib
import hmac
import secrets
import string

import django
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone
from core.models import TimeStampedModel, TenantAwareModel

# CheckConstraint's `check` kwarg was renamed to `condition` in Django 5.1
# and removed in 6.0 - this repo's requirements.txt pins Django 6.0.8 (needs
# `condition`), but production has historically lagged on older Django
# (4.2, which only understands `check`). Resolving the kwarg name at import
# time keeps a single model definition working on whichever is installed,
# instead of the two sides silently drifting out of sync again.
_CHECK_CONSTRAINT_KWARG = "condition" if django.VERSION >= (5, 1) else "check"


class ExamType(TenantAwareModel, TimeStampedModel):
    name = models.CharField(max_length=100)  # MCQ, Essay, Mixed
    
    def __str__(self):
        return self.name

class QuestionBank(TenantAwareModel, TimeStampedModel):
    # Blank for every ordinary teacher-owned bank; set only on the platform-admin-curated
    # central banks (see Topic below) that group JAMB/WAEC/NECO content by board.
    BOARD_CHOICES = [
        ("JAMB", "JAMB"),
        ("WAEC", "WAEC"),
        ("NECO", "NECO"),
    ]

    name = models.CharField(max_length=200)
    subject = models.ForeignKey('academic.Subject', on_delete=models.CASCADE)
    # Blank for a central (board-scoped) bank, and for any ordinary bank
    # saved before this field existed - those keep mixing every class
    # together under one subject, same as always. A teacher's own banks
    # saved from now on get a fresh bank per (subject, class) pair instead
    # (see _save_questions_to_teacher_bank), so a JSS1 Mathematics question
    # and an SS3 Mathematics question never end up offered interchangeably.
    school_class = models.ForeignKey('academic.Class', on_delete=models.SET_NULL, null=True, blank=True)
    teacher = models.ForeignKey('users.User', on_delete=models.CASCADE)
    questions = models.ManyToManyField('Question', related_name='question_banks')
    # Shares this bank with colleagues AT THE SAME SCHOOL - cbt_question_bank's
    # own query already scopes by tenant first, so this never crosses schools;
    # it only ever widens visibility within one school's own teachers. Not to
    # be confused with a central (board-scoped) bank, which lives under a
    # completely separate, non-school Tenant and is never reached through this
    # flag at all.
    is_shared = models.BooleanField(default=False)
    board = models.CharField(max_length=10, choices=BOARD_CHOICES, blank=True, default="")
    # A teacher's own opt-in signal that this bank's content is good enough to
    # suggest for the real platform-wide central bank. Never promotes
    # anything automatically - the SchoolDom team reviews nominated banks
    # (filterable in Django admin) and, if the content holds up, runs the
    # same manual import tooling that already populates JAMB/WAEC/NECO banks
    # (see exams/bulk_import.py) to bring it in under the platform's own
    # editorial control, the same quality bar every other central-bank
    # question already went through.
    nominated_for_central_bank = models.BooleanField(default=False)
    nominated_at = models.DateTimeField(null=True, blank=True)


class Topic(TenantAwareModel, TimeStampedModel):
    """A subject subdivision within a central (board-scoped) QuestionBank, e.g.
    "JAMB Mathematics" -> "Algebra". Only meaningful for central banks (board set);
    ordinary teacher banks have no topics."""

    name = models.CharField(max_length=200)
    bank = models.ForeignKey(QuestionBank, on_delete=models.CASCADE, related_name="topics")
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self):
        return self.name


class QuestionGroup(TenantAwareModel, TimeStampedModel):
    GROUP_TYPES = [
        ("comprehension", "Comprehension"),
        ("register", "Register"),
        ("passage", "Passage"),
        ("diagram", "Diagram / Chart"),
        ("other", "Other"),
    ]

    title = models.CharField(max_length=200, blank=True, default="")
    group_type = models.CharField(max_length=30, choices=GROUP_TYPES, default="passage")
    passage_text = models.TextField(blank=True, default="")
    image = models.ImageField(upload_to="question_passages/", null=True, blank=True)
    teacher = models.ForeignKey("users.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="question_groups")

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self):
        return self.title or f"{self.get_group_type_display()} {self.pk}"


class Question(TenantAwareModel, TimeStampedModel):
    QUESTION_TYPES = [
        ('mcq', 'Multiple Choice'),
        ('true_false', 'True/False'),
        ('short_answer', 'Short Answer'),
        ('paragraph', 'Paragraph'),
        ('essay', 'Essay'),
    ]
    # Auto-gradable via options/correct_answer index-matching.
    OBJECTIVE_TYPES = ('mcq', 'true_false')
    # Free-text, manually graded by a teacher/admin.
    THEORY_TYPES = ('short_answer', 'paragraph', 'essay')

    question_type = models.CharField(max_length=20, choices=QUESTION_TYPES)
    text = models.TextField()
    image = models.ImageField(upload_to='question_images/', null=True, blank=True)
    attachment = models.FileField(upload_to='question_attachments/', null=True, blank=True)
    points = models.IntegerField(default=1)
    options = models.JSONField(null=True, blank=True)  # For MCQ
    correct_answer = models.TextField(null=True, blank=True)
    explanation = models.TextField(null=True, blank=True)
    group = models.ForeignKey(QuestionGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="questions")
    group_order = models.PositiveIntegerField(default=0)
    # Only set for questions living in a central (board-scoped) QuestionBank's Topic -
    # this is what the random-import-by-topic endpoint filters/samples on.
    topic = models.ForeignKey(Topic, on_delete=models.SET_NULL, null=True, blank=True, related_name="topic_questions")

class ExamGroup(TenantAwareModel, TimeStampedModel):
    """A bundle of subject-Exams sharing one Exam PIN and one availability window.
    Each subject is still a fully normal, independently-functional Exam row (see
    Exam.group below) - this model exists purely so admins can configure/PIN them
    together; grading, results, and the exam-taking flow itself never reference it."""

    TIMING_GENERAL = "general"
    TIMING_PER_SUBJECT = "per_subject"
    TIMING_CHOICES = [
        (TIMING_GENERAL, "One duration for all subjects"),
        (TIMING_PER_SUBJECT, "Individual duration per subject"),
    ]

    INTERFACE_CLASSIC = "classic"
    INTERFACE_JAMB = "jamb"
    INTERFACE_WAEC = "waec"
    INTERFACE_STYLE_CHOICES = [
        (INTERFACE_CLASSIC, "SchoolDom Classic"),
        (INTERFACE_JAMB, "JAMB-style (shared timer, subject tabs)"),
        (INTERFACE_WAEC, "WAEC-style (per-subject, mark for review)"),
    ]

    title = models.CharField(max_length=200)
    class_group = models.ForeignKey('academic.Class', on_delete=models.CASCADE, null=True, blank=True)
    teacher = models.ForeignKey('users.User', on_delete=models.CASCADE, null=True, blank=True)
    timing_mode = models.CharField(max_length=20, choices=TIMING_CHOICES, default=TIMING_GENERAL)
    # Only meaningful when timing_mode=general - cascades onto every member
    # Exam.duration_minutes at create/update time. In per_subject mode each member
    # keeps its own submitted duration and this stays null.
    duration_minutes = models.IntegerField(null=True, blank=True)
    start_date = models.DateTimeField()
    end_date = models.DateTimeField()
    instructions = models.TextField(blank=True)
    shuffle_questions = models.BooleanField(default=False)
    # Cascades onto every member Exam.is_published - that field is the real access
    # gate everywhere (StudentCbtEntryView, ExamListView, offline sync all filter on
    # Exam.is_published directly and know nothing about ExamGroup), this is bookkeeping.
    is_published = models.BooleanField(default=False)
    # Cascades onto every member Exam.interface_style at create/update time, same as
    # is_published above - only a Non K-12 school may set this to anything but
    # "classic" (see _is_non_k12_school in users/app_views.py).
    interface_style = models.CharField(max_length=20, choices=INTERFACE_STYLE_CHOICES, default=INTERFACE_CLASSIC)

    def __str__(self):
        return self.title


class Exam(TenantAwareModel, TimeStampedModel):
    EXAM_FORMATS = [
        ('objective', 'Objective (MCQ)'),
        ('theory', 'Theory'),
        ('mixed', 'Mixed (Objective + Theory)'),
    ]

    INTERFACE_CLASSIC = ExamGroup.INTERFACE_CLASSIC
    INTERFACE_JAMB = ExamGroup.INTERFACE_JAMB
    INTERFACE_WAEC = ExamGroup.INTERFACE_WAEC
    INTERFACE_STYLE_CHOICES = ExamGroup.INTERFACE_STYLE_CHOICES

    title = models.CharField(max_length=200)
    subject = models.ForeignKey('academic.Subject', on_delete=models.CASCADE, null=True, blank=True)
    class_group = models.ForeignKey('academic.Class', on_delete=models.CASCADE, null=True, blank=True)
    teacher = models.ForeignKey('users.User', on_delete=models.CASCADE, null=True, blank=True)
    exam_type = models.ForeignKey(ExamType, on_delete=models.CASCADE, null=True, blank=True)
    exam_format = models.CharField(max_length=10, choices=EXAM_FORMATS, default='objective')
    questions = models.ManyToManyField(Question, related_name="exams", blank=True)
    instructions = models.TextField(blank=True)
    # Set when this exam is one subject within an Exam Group (see ExamGroup above) -
    # null for an ordinary standalone exam. SET_NULL (not CASCADE) so deleting a
    # group never destroys member exams' attempt history; it just detaches them.
    group = models.ForeignKey(ExamGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="group_exams")

    # Auto-tagged from whichever term/year is active at creation - lets exams
    # be filtered and archived per term the same way results and bills
    # already are (see academic.Term/AcademicYear).
    term = models.ForeignKey("academic.Term", on_delete=models.SET_NULL, null=True, blank=True, related_name="exams")
    academic_year = models.ForeignKey("academic.AcademicYear", on_delete=models.SET_NULL, null=True, blank=True, related_name="exams")

    # Scheduling
    start_date = models.DateTimeField()
    end_date = models.DateTimeField()
    duration_minutes = models.IntegerField()
    
    # Settings
    shuffle_questions = models.BooleanField(default=False)
    show_results_immediately = models.BooleanField(default=False)
    allow_retake = models.BooleanField(default=False)
    max_attempts = models.IntegerField(default=1)
    
    # Offline support
    offline_package_id = models.UUIDField(null=True, blank=True)
    last_sync = models.DateTimeField(null=True, blank=True)
    is_published = models.BooleanField(default=False)

    # Which simulated CBT interface the offline student client should render for
    # this exam - only a Non K-12 school may set this to anything but "classic"
    # (see _is_non_k12_school). Cascaded from ExamGroup.interface_style when this
    # exam belongs to a group, same as is_published/duration_minutes.
    interface_style = models.CharField(max_length=20, choices=INTERFACE_STYLE_CHOICES, default=INTERFACE_CLASSIC)

    # Exam Builder auto-save bookkeeping only - not used for access control or
    # CBT sync decisions (those still key off is_published exclusively).
    last_autosaved_at = models.DateTimeField(null=True, blank=True)


class ExamPin(TenantAwareModel, TimeStampedModel):
    USE_ONE_TIME = "one_time"
    USE_REUSABLE = "reusable"
    USE_CHOICES = [
        (USE_ONE_TIME, "One-time use"),
        (USE_REUSABLE, "Reusable"),
    ]

    # Exactly one of exam/group is set (enforced by the exampin_requires_exam_xor_group
    # constraint below) - a PIN belongs either to one standalone Exam or to one
    # ExamGroup (whose member exams it then unlocks all at once).
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="pins", null=True, blank=True)
    group = models.ForeignKey(ExamGroup, on_delete=models.CASCADE, related_name="pins", null=True, blank=True)
    pin_digest = models.CharField(max_length=64, unique=True, db_index=True)
    pin_hash = models.CharField(max_length=128)
    pin_preview = models.CharField(max_length=8, blank=True, default="")
    plain_pin = models.CharField(max_length=16, blank=True, default="")
    usage_policy = models.CharField(max_length=20, choices=USE_CHOICES, default=USE_ONE_TIME)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_exam_pins",
    )
    deactivated_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="deactivated_exam_pins",
    )
    deactivated_at = models.DateTimeField(null=True, blank=True)
    reset_at = models.DateTimeField(null=True, blank=True)
    reset_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reset_exam_pins",
    )
    last_regenerated_at = models.DateTimeField(null=True, blank=True)
    last_regenerated_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="regenerated_exam_pins",
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["exam", "is_active", "expires_at"]),
            models.Index(fields=["group", "is_active", "expires_at"]),
            models.Index(fields=["tenant", "created_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                **{
                    _CHECK_CONSTRAINT_KWARG: (
                        models.Q(exam__isnull=False, group__isnull=True)
                        | models.Q(exam__isnull=True, group__isnull=False)
                    )
                },
                name="exampin_requires_exam_xor_group",
            ),
        ]

    @staticmethod
    def normalize_pin(pin):
        return "".join(str(pin or "").upper().split())

    @classmethod
    def digest_pin(cls, pin):
        normalized = cls.normalize_pin(pin)
        secret = str(getattr(settings, "SECRET_KEY", "schooldom-exam-pin-secret")).encode("utf-8")
        return hmac.new(secret, normalized.encode("utf-8"), hashlib.sha256).hexdigest()

    @classmethod
    def generate_plain_pin(cls, length=6):
        length = max(4, min(int(length or 6), 12))
        first_digit = secrets.choice("123456789")
        remaining = "".join(secrets.choice(string.digits) for _ in range(length - 1))
        return first_digit + remaining

    def set_pin(self, plain_pin):
        normalized = self.normalize_pin(plain_pin)
        self.pin_digest = self.digest_pin(normalized)
        self.pin_hash = make_password(normalized)
        self.pin_preview = normalized[-4:]
        self.plain_pin = normalized

    def check_pin(self, plain_pin):
        return check_password(self.normalize_pin(plain_pin), self.pin_hash)

    @property
    def is_expired(self):
        return bool(self.expires_at and self.expires_at <= timezone.now())

    def successful_usage_queryset(self):
        queryset = self.usages.filter(status=ExamPinUsage.STATUS_ACCEPTED)
        if self.reset_at:
            queryset = queryset.filter(created_at__gte=self.reset_at)
        return queryset

    def can_be_used(self):
        if not self.is_active:
            return False, "PIN has been deactivated."
        if self.is_expired:
            return False, "PIN has expired."
        if self.usage_policy == self.USE_ONE_TIME and self.successful_usage_queryset().exists():
            return False, "PIN has already been used."
        return True, ""

    def __str__(self):
        owner = self.exam.title if self.exam_id else (self.group.title if self.group_id else "orphaned")
        return f"{owner} PIN ending {self.pin_preview or 'hidden'}"


class ExamPinUsage(TenantAwareModel, TimeStampedModel):
    STATUS_ACCEPTED = "accepted"
    STATUS_REJECTED = "rejected"
    STATUS_RESET = "reset"
    STATUS_REGENERATED = "regenerated"
    STATUS_DEACTIVATED = "deactivated"
    STATUS_CHOICES = [
        (STATUS_ACCEPTED, "Accepted"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_RESET, "Reset"),
        (STATUS_REGENERATED, "Regenerated"),
        (STATUS_DEACTIVATED, "Deactivated"),
    ]

    pin = models.ForeignKey(ExamPin, on_delete=models.CASCADE, related_name="usages", null=True, blank=True)
    # Exactly one of exam/group is set, same rule as ExamPin - a group-PIN-accepted
    # event (StudentCbtEntryView's group path) has no single exam yet at that point,
    # since the student hasn't picked a subject.
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="pin_usage_events", null=True, blank=True)
    group = models.ForeignKey(ExamGroup, on_delete=models.CASCADE, related_name="pin_usage_events", null=True, blank=True)
    student = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="exam_pin_usage_events",
    )
    attempt = models.ForeignKey("exams.ExamAttempt", on_delete=models.SET_NULL, null=True, blank=True, related_name="pin_usage_events")
    entered_pin_digest = models.CharField(max_length=64, blank=True, default="", db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES)
    message = models.CharField(max_length=255, blank=True, default="")
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["exam", "status", "created_at"]),
            models.Index(fields=["group", "status", "created_at"]),
            models.Index(fields=["pin", "status", "created_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                **{
                    _CHECK_CONSTRAINT_KWARG: (
                        models.Q(exam__isnull=False, group__isnull=True)
                        | models.Q(exam__isnull=True, group__isnull=False)
                    )
                },
                name="exampinusage_requires_exam_xor_group",
            ),
        ]


class ExamAttempt(TenantAwareModel, TimeStampedModel):
    exam = models.ForeignKey(Exam, on_delete=models.CASCADE)
    student = models.ForeignKey('users.User', on_delete=models.CASCADE)
    start_time = models.DateTimeField(auto_now_add=True)
    end_time = models.DateTimeField(null=True, blank=True)
    is_completed = models.BooleanField(default=False)
    is_submitted = models.BooleanField(default=False)
    score = models.FloatField(default=0)
    total_points = models.FloatField(default=0)
    percentage = models.FloatField(default=0)
    graded_at = models.DateTimeField(null=True, blank=True)
    auto_submitted = models.BooleanField(default=False)
    auto_submit_reason = models.CharField(max_length=80, blank=True, default="")
    auto_submit_reason_display = models.CharField(max_length=160, blank=True, default="")
    auto_submit_details = models.TextField(blank=True, default="")
    auto_submit_warning_history = models.JSONField(default=list, blank=True)
    auto_submit_activity_logs = models.JSONField(default=list, blank=True)
    question_order = models.JSONField(default=list, blank=True)

    # Set when an admin or teacher releases this result. Until then a student
    # gets "Exam Completed" with no score - submitting is not the same event as
    # being told how you did, and theory papers are not even graded yet at that
    # point. Also the marker for whether the score has been pushed into
    # StudentSubjectScore for report cards and broadsheets.
    results_published_at = models.DateTimeField(null=True, blank=True)
    results_published_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="published_exam_results",
    )
    
    # Sync fields
    device_id = models.CharField(max_length=255, null=True, blank=True)
    is_offline = models.BooleanField(default=False)
    sync_status = models.CharField(
        max_length=20,
        choices=[('pending', 'Pending'), ('synced', 'Synced'), ('failed', 'Failed')],
        default='pending'
    )

class StudentAnswer(TenantAwareModel, TimeStampedModel):
    attempt = models.ForeignKey(ExamAttempt, on_delete=models.CASCADE, related_name='answers')
    question = models.ForeignKey(Question, on_delete=models.CASCADE)
    answer_text = models.TextField(null=True, blank=True)
    selected_options = models.JSONField(null=True, blank=True)  # For MCQ
    is_correct = models.BooleanField(null=True, blank=True)
    score = models.FloatField(null=True, blank=True)
    teacher_feedback = models.TextField(null=True, blank=True)
