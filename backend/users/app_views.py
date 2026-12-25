import csv
import base64
import io
import json
import logging
import os
import re
import threading
import uuid
import zipfile
import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qs, quote, urlparse

import qrcode
import requests
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.core import signing
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.storage import default_storage
from django.core.signing import BadSignature, SignatureExpired
from django.core.validators import validate_email
from django.db import transaction as db_transaction
from django.db.models import Avg, Count, Exists, Max, OuterRef, Q, Sum, Prefetch
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.dateparse import parse_date, parse_datetime
from django.utils.text import slugify
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from finance.models import Wallet, SchoolFee, Transaction, AdminWallet, StudentPaymentReference, ActivationCreditPool, FeeAllocation
from finance.serializers import BillItemSerializer
from finance.services import process_due_fees, ensure_student_wallet, get_or_create_student_payment_reference, fee_paid_amount, sync_student_class_fees
from licensing.services import current_license_for
from attendance.utils import get_frontend_base_url
from attendance.models import AttendanceQRCode
from apps.app.views import admin_app_installer_path, offline_cbt_installer_path
from users import id_card_pdf
from rfid_attendance.models import CardAssignment

from academic.models import (
    AcademicYear,
    Class,
    Subject,
    Term,
    AttendanceRecord,
    LessonPlan,
    LessonPlanResource,
    QuestionPrompt,
    QuestionResponse,
    GradeScale,
    ResultBatch,
    ClassResultSnapshot,
    StudentSubjectScore,
    StudentTraitRecord,
    AFFECTIVE_TRAITS,
    PSYCHOMOTOR_SKILLS,
    check_and_advance_term_transition,
    attendance_window_open,
    StudentClassPromotion,
    SchoolActivityCalendar,
    ActivityReminderLog,
    TeacherNote,
    TimetableEntry,
    TimetableSettings,
    TermTransitionState,
)
from core.models import SchoolTenant, Domain
from settings_app.models import DocumentTheme
from django_countries import countries as django_countries_list
from exams.models import Exam, ExamAttempt, ExamGroup, ExamPin, ExamPinUsage, ExamType, Question, QuestionBank, QuestionGroup, StudentAnswer, Topic
from tenants.models import Tenant
from users.models import DatabaseImportJob, KidsMonitorSubscription, LoanApplication, ParentProfile, ServiceAgreement, StudentActivityTitle, StudentEnrollment, StudentProfile, StudentTestimonial, SupportTicket, TeacherProfile, User, generate_short_student_id, generate_short_teacher_id, random_code_digits, school_code_letters
from apps.app.views import ADMIN_APP_FILENAME, admin_app_installer_path

try:
    from hr.models import StaffProfile, SalaryAdvanceRequest as HrSalaryAdvanceRequest
except Exception:  # pragma: no cover - HR app is optional in older installs
    StaffProfile = None
    HrSalaryAdvanceRequest = None

logger = logging.getLogger(__name__)

try:
    from notifications.models import (
        Announcement,
        GroupMessage,
        InAppMessage,
        MessageGroup,
        MessageGroupMembership,
        Notification,
        NotificationPreference,
        PushSubscription,
        SMSConfiguration,
    )
    from notifications.push import push_for_notifications
except Exception:  # pragma: no cover - optional app fallback
    Announcement = None
    InAppMessage = None
    MessageGroup = None
    MessageGroupMembership = None
    GroupMessage = None
    Notification = None
    NotificationPreference = None
    PushSubscription = None
    SMSConfiguration = None

    def push_for_notifications(notifications):
        return None


# Deliberately excludes school_superadmin (proprietor) - every view gated by
# ADMIN_ROLES here assumes a single request.user.tenant, which proprietors
# never have (they own a SchoolGroup of many schools instead). Proprietors
# have their own endpoints in proprietor_views.py, keyed off school_group.
ADMIN_ROLES = {"school_admin", "principal", "super_admin"}
ID_CARD_SIGNING_SALT = "schooldom.id-card.verify"

# Student clock-in / clock-out. A scanner sends the same request every time, so
# the second scan of the day is what clocks a student out - see
# _record_attendance_clock. The guard interval stops an accidental double-scan
# at the gate from instantly clocking a child back out again.
ATTENDANCE_EVENT_CLOCK_IN = "clock_in"
ATTENDANCE_EVENT_CLOCK_OUT = "clock_out"
ATTENDANCE_EVENT_STATUS = "status"
ATTENDANCE_CLOCK_ACTIONS = {ATTENDANCE_EVENT_CLOCK_IN, ATTENDANCE_EVENT_CLOCK_OUT}
ATTENDANCE_DOUBLE_SCAN_SECONDS = 120
DEFAULT_STUDENT_ACTIVITY_TITLES = [
    "Prefect",
    "Class Monitor",
    "Assistant Class Monitor",
    "Sports Captain",
    "Club Leader",
]


def _resolve_school_tenant_for_user(user, school_code=""):
    linked_school = getattr(user, "tenant", None)
    if linked_school:
        return linked_school

    requested_code = str(school_code or "").strip().lower()
    if requested_code:
        school = SchoolTenant.objects.filter(schema_name__iexact=requested_code, is_active=True).first()
        if school and getattr(user, "role", None) != "super_admin":
            user.tenant = school
            user.save(update_fields=["tenant"])
        return school

    if getattr(user, "role", None) == "super_admin":
        return None

    schools = SchoolTenant.objects.filter(is_active=True).order_by("id")
    if schools.count() == 1:
        school = schools.first()
        user.tenant = school
        user.save(update_fields=["tenant"])
        return school

    return None


def _scope_to_user_tenant(queryset, user, school_code=""):
    """
    Scope queryset to current user tenant where model supports it.
    Handles both core.SchoolTenant and legacy tenants.Tenant relations.
    """
    try:
        field = queryset.model._meta.get_field("tenant")
    except Exception:
        return queryset

    user_tenant = _resolve_school_tenant_for_user(user, school_code=school_code)
    if not user_tenant:
        return queryset.none()

    related_model = field.remote_field.model
    if related_model == user_tenant.__class__:
        return queryset.filter(tenant=user_tenant)

    # Legacy mapping for models using tenants.Tenant
    if related_model._meta.label_lower == "tenants.tenant":
        mapped = related_model.objects.filter(slug__iexact=user_tenant.schema_name).first()
        if not mapped:
            mapped = related_model.objects.create(
                slug=user_tenant.schema_name,
                name=user_tenant.name,
            )
        return queryset.filter(tenant=mapped)

    return queryset.none()


def _tenant_for_model(model_class, user, school_code=""):
    """
    Resolve the correct tenant object for a model's tenant foreign key.
    """
    user_tenant = _resolve_school_tenant_for_user(user, school_code=school_code)
    if not user_tenant:
        return None

    try:
        field = model_class._meta.get_field("tenant")
    except Exception:
        return None

    related_model = field.remote_field.model
    if related_model == user_tenant.__class__:
        return user_tenant

    if related_model._meta.label_lower == "tenants.tenant":
        mapped = related_model.objects.filter(slug__iexact=user_tenant.schema_name).first()
        if not mapped:
            mapped = related_model.objects.create(
                slug=user_tenant.schema_name,
                name=user_tenant.name,
            )
        return mapped

    return None


DATABASE_IMPORT_EXTENSIONS = {
    ".csv",
    ".tsv",
    ".xlsx",
    ".xls",
    ".json",
    ".sql",
    ".zip",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".pdf",
    ".doc",
    ".docx",
}
DATABASE_IMPORT_MAX_BYTES = 100 * 1024 * 1024


def _database_import_job_payload(job, request=None):
    upload_url = ""
    try:
        upload_url = job.upload.url if job.upload else ""
        if upload_url and request:
            upload_url = request.build_absolute_uri(upload_url)
    except Exception:
        upload_url = ""
    return {
        "id": str(job.id),
        "import_type": job.import_type,
        "import_type_label": job.get_import_type_display(),
        "source_platform": job.source_platform,
        "link_key": job.link_key,
        "notes": job.notes,
        "original_filename": job.original_filename,
        "file_size": job.file_size,
        "status": job.status,
        "summary": job.summary or {},
        "errors": job.errors or [],
        "uploaded_by": job.uploaded_by.get_full_name() if job.uploaded_by else "",
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "upload_url": upload_url,
    }


def _decode_upload_sample(uploaded_file, max_bytes=2 * 1024 * 1024):
    uploaded_file.seek(0)
    raw = uploaded_file.read(max_bytes)
    uploaded_file.seek(0)
    return raw.decode("utf-8-sig", errors="replace")


def _summarize_delimited_upload(uploaded_file, delimiter=","):
    text = _decode_upload_sample(uploaded_file)
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    headers = rows[0] if rows else []
    data_rows = rows[1:] if len(rows) > 1 else []
    return {
        "format": "tsv" if delimiter == "\t" else "csv",
        "headers": headers[:80],
        "sample_rows": data_rows[:5],
        "estimated_rows_in_sample": len(data_rows),
    }


def _summarize_json_upload(uploaded_file):
    text = _decode_upload_sample(uploaded_file)
    parsed = json.loads(text)
    if isinstance(parsed, list):
        sample = parsed[:3]
        keys = sorted({key for item in sample if isinstance(item, dict) for key in item.keys()})
        count = len(parsed)
    elif isinstance(parsed, dict):
        sample = parsed
        keys = sorted(parsed.keys())
        count = len(parsed)
    else:
        sample = parsed
        keys = []
        count = 1
    return {"format": "json", "top_level_count": count, "keys": keys[:80], "sample": sample}


def _safe_zip_members(uploaded_file):
    uploaded_file.seek(0)
    with zipfile.ZipFile(uploaded_file) as archive:
        members = []
        unsafe = []
        for item in archive.infolist()[:500]:
            normalized = os.path.normpath(item.filename).replace("\\", "/")
            if normalized.startswith("../") or normalized.startswith("/") or item.file_size > DATABASE_IMPORT_MAX_BYTES:
                unsafe.append(item.filename)
                continue
            members.append(
                {
                    "name": item.filename,
                    "size": item.file_size,
                    "extension": os.path.splitext(item.filename)[1].lower(),
                }
            )
    uploaded_file.seek(0)
    return members, unsafe


def _summarize_zip_upload(uploaded_file):
    members, unsafe = _safe_zip_members(uploaded_file)
    media_extensions = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf", ".doc", ".docx"}
    data_extensions = {".csv", ".tsv", ".xlsx", ".xls", ".json", ".sql"}
    return {
        "format": "zip",
        "file_count": len(members),
        "data_files": [item for item in members if item["extension"] in data_extensions][:80],
        "media_files": [item for item in members if item["extension"] in media_extensions][:80],
        "unsafe_entries": unsafe,
    }


def _summarize_sql_upload(uploaded_file):
    text = _decode_upload_sample(uploaded_file)
    statements = [item.strip() for item in text.split(";") if item.strip()]
    return {
        "format": "sql",
        "statement_count_in_sample": len(statements),
        "tables_referenced": sorted(set(re.findall(r"(?:into|table|from)\s+[`\"]?([A-Za-z0-9_\.]+)", text, flags=re.IGNORECASE)))[:80],
        "execution_policy": "SQL backups are validated and stored for admin review; they are never executed directly from upload.",
    }


def _summarize_database_import_upload(uploaded_file):
    filename = uploaded_file.name or ""
    extension = os.path.splitext(filename)[1].lower()
    if extension not in DATABASE_IMPORT_EXTENSIONS:
        return {}, [f"{extension or 'This file type'} is not supported for school database import."]
    if uploaded_file.size > DATABASE_IMPORT_MAX_BYTES:
        return {}, ["Upload is larger than the 100 MB safety limit."]
    try:
        if extension == ".csv":
            summary = _summarize_delimited_upload(uploaded_file, ",")
        elif extension == ".tsv":
            summary = _summarize_delimited_upload(uploaded_file, "\t")
        elif extension == ".json":
            summary = _summarize_json_upload(uploaded_file)
        elif extension == ".zip":
            summary = _summarize_zip_upload(uploaded_file)
        elif extension == ".sql":
            summary = _summarize_sql_upload(uploaded_file)
        elif extension in {".xlsx", ".xls"}:
            summary = {
                "format": extension.lstrip("."),
                "review_note": "Spreadsheet accepted. Column mapping is completed during migration review.",
            }
        else:
            summary = {
                "format": extension.lstrip("."),
                "asset_import": True,
                "review_note": "Asset accepted. It can be linked to matching student, teacher, school, or document records by the selected key.",
            }
    except Exception as exc:
        return {}, [f"Could not inspect file safely: {exc}"]
    summary.update(
        {
            "filename": filename,
            "extension": extension,
            "size": uploaded_file.size,
            "supported_records": [
                "students",
                "teachers",
                "classes",
                "subjects",
                "cbt_results",
                "attendance",
                "payments",
                "timetables",
                "assignments",
                "documents",
                "academic_records",
            ],
            "asset_linking": "Images and documents can be matched by admission number, student ID, employee ID, email, class code, or filename convention.",
        }
    )
    return summary, list(summary.get("unsafe_entries") or [])


STUDENT_IMAGE_IMPORT_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


def _student_name_from_image_filename(filename):
    base = os.path.splitext(os.path.basename(filename or ""))[0]
    cleaned = re.sub(r"[_\-]+", " ", base)
    cleaned = re.sub(r"\b(copy|passport|photo|image|student)\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return "", ""
    parts = [part.capitalize() for part in cleaned.split(" ") if part]
    if len(parts) == 1:
        return parts[0], "Student"
    return " ".join(parts[:-1]), parts[-1]


def _student_import_email(first_name, last_name, school, index=0):
    school_slug = (slugify(getattr(school, "schema_name", "") or getattr(school, "name", "") or "school") or "school").replace("_", "-")
    name_slug = slugify(f"{first_name} {last_name}") or f"student-{index + 1}"
    email = f"{name_slug}@{school_slug}.imported.local"
    suffix = 2
    while User.objects.filter(email__iexact=email).exclude(role="student", tenant=school).exists():
        email = f"{name_slug}-{suffix}@{school_slug}.imported.local"
        suffix += 1
    return email


def _create_or_update_student_from_image(user, school, image_file, filename, index=0):
    first_name, last_name = _student_name_from_image_filename(filename)
    if not first_name:
        raise ValueError(f"{filename or 'Image'} does not contain a readable student name.")
    image_file.seek(0)
    return _ensure_student_profile_for_tenant(
        user=user,
        email=_student_import_email(first_name, last_name, school, index),
        first_name=first_name,
        last_name=last_name,
        guardian_name="Guardian",
        guardian_phone="",
        guardian_relation="Guardian",
        profile_picture=image_file,
        student_password="StudentPass123",
        confirm_student_password="StudentPass123",
    )


def _apply_student_image_database_import(user, school, uploaded_file, summary):
    filename = uploaded_file.name or ""
    extension = os.path.splitext(filename)[1].lower()
    imported = []
    errors = []

    if extension in STUDENT_IMAGE_IMPORT_EXTENSIONS:
        try:
            uploaded_file.seek(0)
            content = ContentFile(uploaded_file.read(), name=os.path.basename(filename))
            imported.append(_create_or_update_student_from_image(user, school, content, filename))
        except Exception as exc:
            errors.append(str(exc))
        finally:
            uploaded_file.seek(0)
    elif extension == ".zip":
        uploaded_file.seek(0)
        with zipfile.ZipFile(uploaded_file) as archive:
            image_members = [
                item
                for item in archive.infolist()
                if not item.is_dir()
                and os.path.splitext(item.filename)[1].lower() in STUDENT_IMAGE_IMPORT_EXTENSIONS
                and not os.path.normpath(item.filename).replace("\\", "/").startswith("../")
            ]
            for index, item in enumerate(image_members):
                try:
                    content = ContentFile(archive.read(item), name=os.path.basename(item.filename))
                    imported.append(_create_or_update_student_from_image(user, school, content, item.filename, index))
                except Exception as exc:
                    errors.append(f"{item.filename}: {exc}")
        uploaded_file.seek(0)

    if imported or errors:
        summary["student_image_import"] = {
            "created_or_updated": len(imported),
            "students": [
                {
                    "student_id": profile.student_id,
                    "name": profile.user.get_full_name(),
                    "email": profile.user.email,
                }
                for profile in imported[:50]
            ],
        }
    return imported, errors


def _class_label(class_obj):
    section = (class_obj.section or "").strip()
    return f"{class_obj.name} - {section}" if section else class_obj.name

def _current_student_class(user):
    profile = StudentProfile.objects.select_related("current_class").filter(user=user).first()
    if profile:
        return profile.current_class
    return None


def _active_academic_year(user):
    return _scope_to_user_tenant(AcademicYear.objects.all(), user).filter(is_active=True).order_by("-start_date").first()


def _active_term(user):
    return _scope_to_user_tenant(Term.objects.select_related("academic_year"), user).filter(is_active=True).order_by("-start_date").first()


def _active_or_latest_term(user):
    """Like _active_term, but when no term is currently flagged active - a
    term just ended and the next one hasn't been configured yet (see
    TermTransitionState.next_term_missing) - falls back to the most recently
    ended term instead of blocking. Finishing up a trait/result entry for a
    term that just ended is routine, not an error state; only a school with
    no term on record at all should actually be told to set one up."""
    return _active_term(user) or _scope_to_user_tenant(Term.objects.select_related("academic_year"), user).order_by("-end_date").first()


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def current_term(request):
    """The school's active term and academic year, for the "Current Term"
    indicator every page frame shows (admin, teacher, student and parent alike).

    Deliberately tiny and open to every signed-in role at the school, so the
    frames can fetch it once and refresh it cheaply - a term is set in School
    Settings and changes only a few times a year."""
    user = request.user
    if not getattr(user, "tenant_id", None):
        return Response({"success": True, "term": None, "academic_year": None})

    term = _active_term(user)
    year = (term.academic_year if term and term.academic_year_id else None) or _active_academic_year(user)
    days_left = None
    if term and term.end_date:
        days_left = max((term.end_date - timezone.localdate()).days, 0)
    payload = _term_payload(term)
    if payload:
        payload["days_left"] = days_left
    return Response({
        "success": True,
        "term": payload,
        "academic_year": _academic_year_payload(year),
    })


def _academic_year_payload(item):
    if not item:
        return None
    return {
        "id": item.id,
        "name": item.name,
        "start_date": item.start_date,
        "end_date": item.end_date,
        "is_active": item.is_active,
    }


def _pending_term_transition(user):
    """The tenant's unresolved TermTransitionState, if any - school-wide,
    not per-admin, so whichever admin loads /dashboard first sees it and
    resolving it (via term_transition_resolve below) clears it for every
    other admin at that school too.

    Self-heals a next_term_missing state here: an admin can fix "no next
    term configured" either via the popup's own "Open Term Settings" button
    or by just going to Settings on their own without ever seeing the
    popup's wording - either way, the school-settings endpoint (school_
    settings) doesn't know or care about this state when it saves a term.
    A currently active Term existing means the thing this state was nagging
    about is already done, so it's treated as stale the moment it's read
    rather than staying stuck referencing a term that ended terms ago."""
    state = (
        _scope_to_user_tenant(TermTransitionState.objects.select_related("ended_term", "ended_term__academic_year"), user)
        .filter(is_resolved=False)
        .first()
    )
    if state and state.next_term_missing and state.tenant_id:
        if Term.objects.filter(tenant_id=state.tenant_id, is_active=True).exists():
            state.is_resolved = True
            state.resolved_at = timezone.now()
            state.save(update_fields=["is_resolved", "resolved_at", "updated_at"])
            return None
    return state


def _term_transition_payload(state):
    if not state:
        return None
    term = state.ended_term
    return {
        "id": str(state.id),
        "ended_term": {"id": term.id, "name": term.name} if term else None,
        "session_also_ended": state.session_also_ended,
        "next_term_missing": state.next_term_missing,
    }


def _term_payload(item):
    if not item:
        return None
    return {
        "id": item.id,
        "name": item.name,
        "start_date": item.start_date,
        "end_date": item.end_date,
        "is_active": item.is_active,
        "academic_year_id": item.academic_year_id,
    }


def _activity_calendar_payload(item):
    return {
        "id": item.id,
        "month": item.month,
        "year": item.year,
        "title": item.title,
        "activity_date": item.activity_date,
        "end_date": item.end_date,
        "description": item.description,
        "color": item.color,
        "is_non_school_day": item.is_non_school_day,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def _upcoming_school_activities(user, limit=30):
    """Tenant-wide school activities that haven't passed yet, oldest first.

    Activities may only have a month/year (no exact date) when set from the
    settings calendar, so date-based and month-based entries both need a
    "has this passed" check rather than a single DB filter.
    """
    today = timezone.localdate()
    qs = _scope_to_user_tenant(SchoolActivityCalendar.objects.all(), user).order_by(
        "year", "month", "activity_date", "title"
    )
    upcoming = []
    for item in qs:
        reference_date = item.end_date or item.activity_date
        if reference_date:
            if reference_date < today:
                continue
        elif item.year and (item.year, item.month) < (today.year, today.month):
            continue
        upcoming.append(_activity_calendar_payload(item))
        if len(upcoming) >= limit:
            break
    return upcoming


def _activities_today_for_user(user):
    """Dated activities (not month/year-only placeholders) whose date range
    covers today, for the admin/teacher dashboard "happening today" badge."""
    today = timezone.localdate()
    qs = _scope_to_user_tenant(SchoolActivityCalendar.objects.all(), user).filter(
        activity_date__lte=today
    ).filter(
        Q(end_date__gte=today) | Q(end_date__isnull=True, activity_date=today)
    ).order_by("activity_date", "title")
    return [_activity_calendar_payload(item) for item in qs]


def _activity_calendar_items_from_request(request):
    raw_items = request.data.get("activity_calendar")
    if raw_items in (None, ""):
        return None
    if isinstance(raw_items, str):
        try:
            raw_items = json.loads(raw_items)
        except json.JSONDecodeError:
            raise ValueError("Activity calendar must be valid JSON.")
    if not isinstance(raw_items, list):
        raise ValueError("Activity calendar must be a list.")

    normalized = []
    for index, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Activity {index} must be an object.")
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        try:
            month = int(item.get("month") or 0)
        except (TypeError, ValueError):
            raise ValueError(f"Activity {index} month is invalid.")
        if month < 1 or month > 12:
            raise ValueError(f"Activity {index} month must be between 1 and 12.")
        year = item.get("year")
        if year in (None, ""):
            year = None
        else:
            try:
                year = int(year)
            except (TypeError, ValueError):
                raise ValueError(f"Activity {index} year is invalid.")
            if year < 1900 or year > 2200:
                raise ValueError(f"Activity {index} year must be between 1900 and 2200.")
        activity_date = parse_date(str(item.get("activity_date") or "")) if item.get("activity_date") else None
        end_date = parse_date(str(item.get("end_date") or "")) if item.get("end_date") else None
        if item.get("activity_date") and not activity_date:
            raise ValueError(f"Activity {index} date is invalid.")
        if item.get("end_date") and not end_date:
            raise ValueError(f"Activity {index} end date is invalid.")
        if activity_date and end_date and end_date < activity_date:
            raise ValueError(f"Activity {index} end date cannot be before the start date.")
        color = str(item.get("color") or "#2563EB").strip()
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            color = "#2563EB"
        # Only meaningful with a concrete activity_date - a month/year-only
        # placeholder has no single day for attendance_analytics.services
        # .closed_dates to exclude, so the flag is simply ignored for those.
        is_non_school_day = bool(item.get("is_non_school_day")) and activity_date is not None
        normalized.append(
            {
                "month": month,
                "year": year,
                "title": title[:200],
                "activity_date": activity_date,
                "end_date": end_date,
                "description": str(item.get("description") or "").strip(),
                "color": color,
                "is_non_school_day": is_non_school_day,
            }
        )
    return normalized


def _lesson_plan_payload(plan, request=None):
    return {
        "id": plan.id,
        "week_number": plan.week_number,
        "title": plan.title,
        "subject_id": plan.subject_id,
        "subject": plan.subject.name if plan.subject_id else "",
        "class_id": plan.class_group_id,
        "class_name": _class_label(plan.class_group) if plan.class_group_id else "",
        "teacher": plan.teacher.get_full_name() if plan.teacher_id else "",
        "objectives": plan.objectives,
        "activities": plan.activities,
        "resources": plan.resources,
        "assessment": plan.assessment,
        "notes": plan.notes,
        "attachment_url": _media_url(request, plan.attachment),
        "attachment_name": os.path.basename(plan.attachment.name) if plan.attachment else "",
        "status": plan.status,
        "term": plan.term.name if plan.term_id else "",
        "academic_year": plan.academic_year.name if plan.academic_year_id else "",
        "updated_at": plan.updated_at,
    }


def _school_fee_payload(fee):
    paid_amount = fee_paid_amount(fee)
    remaining_balance = max(fee.amount - paid_amount, Decimal("0.00"))
    if remaining_balance <= 0:
        payment_status = "paid"
    elif paid_amount > 0:
        payment_status = "partial"
    else:
        payment_status = fee.status
    return {
        "id": str(fee.id),
        "title": fee.title,
        "amount": fee.amount,
        "currency": fee.currency,
        "due_date": fee.due_date,
        "status": fee.status,
        "amount_paid": paid_amount,
        "remaining_balance": remaining_balance,
        "payment_status": payment_status,
        "items": BillItemSerializer(fee.bill.items.all().order_by("sort_order"), many=True).data if fee.bill_id else [],
    }


def _teacher_note_payload(note):
    return {
        "id": note.id,
        "title": note.title,
        "body": note.body,
        "pinned": note.pinned,
        "term": note.term.name if note.term_id else "",
        "academic_year": note.academic_year.name if note.academic_year_id else "",
        "updated_at": note.updated_at,
    }


def _exam_auto_submission_payload(attempt):
    warning_history = attempt.auto_submit_warning_history if isinstance(attempt.auto_submit_warning_history, list) else []
    activity_logs = attempt.auto_submit_activity_logs if isinstance(attempt.auto_submit_activity_logs, list) else []
    return {
        "id": attempt.id,
        "attempt_id": attempt.id,
        "exam_id": attempt.exam_id,
        "exam_title": attempt.exam.title,
        "student_name": attempt.student.get_full_name() or attempt.student.email,
        "student_email": attempt.student.email,
        "student_id": getattr(getattr(attempt.student, "student_profile", None), "student_id", ""),
        "class_name": _class_label(attempt.exam.class_group) if attempt.exam.class_group else "All classes",
        "subject": attempt.exam.subject.name if attempt.exam.subject else "General",
        "submitted_at": attempt.end_time,
        "reason_code": attempt.auto_submit_reason or "unknown",
        "reason": attempt.auto_submit_reason_display or attempt.auto_submit_reason or "Auto-submitted",
        "details": attempt.auto_submit_details,
        "warning_history": warning_history,
        "activity_logs": activity_logs,
        "warning_count": len(warning_history),
        "activity_count": len(activity_logs),
    }


def _notify_admins_exam_ready(exam, teacher):
    if not Notification or not getattr(teacher, "tenant_id", None):
        return

    admin_users = User.objects.filter(
        tenant=teacher.tenant,
        role__in=ADMIN_ROLES,
        is_active=True,
    ).exclude(id=teacher.id)[:20]
    teacher_name = teacher.get_full_name() or teacher.email
    notifications = [
        Notification(
            tenant=teacher.tenant,
            user=admin,
            title="Exam ready for publishing",
            message=f"{teacher_name} submitted {exam.title} for admin review and publishing.",
            notification_type="info",
            priority=3,
            channel="in_app",
            event_type="exam_ready_for_publishing",
            reference_id=exam.id,
            reference_model="exams.Exam",
            deep_link="/exams",
            is_delivered=True,
            delivered_at=timezone.now(),
        )
        for admin in admin_users
    ]
    if notifications:
        Notification.objects.bulk_create(notifications)
        push_for_notifications(notifications)


def _exam_pin_payload(pin, include_usage=False):
    usage_qs = pin.usages.select_related("student", "attempt").order_by("-created_at")
    successful_qs = usage_qs.filter(status=ExamPinUsage.STATUS_ACCEPTED)
    if pin.group_id:
        group = pin.group
        member_subjects = [m.subject.name for m in group.group_exams.select_related("subject").all() if m.subject]
        payload = {
            "id": pin.id,
            "exam_id": None,
            "group_id": group.id,
            "exam_title": group.title,
            "subject": ", ".join(member_subjects) or "Multiple subjects",
            "subject_id": None,
            "class_name": _class_label(group.class_group) if group.class_group else "All classes",
            "class_id": group.class_group_id,
            "exam_type": "Exam Group",
            "start_date": group.start_date,
            "end_date": group.end_date,
            "usage_policy": pin.usage_policy,
        }
    else:
        exam = pin.exam
        payload = {
            "id": pin.id,
            "exam_id": pin.exam_id,
            "group_id": None,
            "exam_title": exam.title,
            "subject": exam.subject.name if exam.subject else "General",
            "subject_id": exam.subject_id,
            "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
            "class_id": exam.class_group_id,
            "exam_type": exam.exam_type.name if exam.exam_type else "Exam",
            "start_date": exam.start_date,
            "end_date": exam.end_date,
            "usage_policy": pin.usage_policy,
        }
    payload.update({
        "is_active": pin.is_active,
        "is_expired": pin.is_expired,
        "expires_at": pin.expires_at,
        "pin_preview": pin.pin_preview,
        "plain_pin": getattr(pin, "plain_pin", "") or "",
        "created_by": pin.created_by.get_full_name() or pin.created_by.email if pin.created_by else "",
        "created_at": pin.created_at,
        "last_regenerated_at": pin.last_regenerated_at,
        "reset_at": pin.reset_at,
        "usage_count": successful_qs.count(),
        "rejected_count": usage_qs.filter(status=ExamPinUsage.STATUS_REJECTED).count(),
    })
    if include_usage:
        payload["usage_history"] = [
            {
                "id": usage.id,
                "status": usage.status,
                "message": usage.message,
                "student": usage.student.get_full_name() or usage.student.email if usage.student else "",
                "student_email": usage.student.email if usage.student else "",
                "attempt_id": usage.attempt_id,
                "ip_address": usage.ip_address,
                "created_at": usage.created_at,
            }
            for usage in usage_qs[:80]
        ]
    return payload


def _to_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value

    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "y", "submitted", "complete", "completed"}:
        return True
    if normalized in {"0", "false", "no", "n", "pending", "incomplete"}:
        return False
    return default


def _profile_picture_url(request, user_obj):
    if not user_obj or not getattr(user_obj, "profile_picture", None):
        return ""

    try:
        url = user_obj.profile_picture.url
    except Exception:
        return ""

    if not url:
        return ""

    try:
        return request.build_absolute_uri(url) if request else url
    except Exception:
        return url


def _media_url(request, file_field):
    if not file_field:
        return ""
    try:
        url = file_field.url
    except Exception:
        return ""
    if not url:
        return ""
    try:
        return request.build_absolute_uri(url) if request else url
    except Exception:
        return url


def _resolve_school_signature_url(school, request=None):
    """The single, school-wide signature shown on generated documents and ID
    cards - whoever completed Director's Compliance for this school. Prefers
    the school_superadmin (proprietor) role, but falls back to any admin who
    has one, since smaller schools sometimes manage compliance from a plain
    school_admin account instead."""
    if not school:
        return ""
    # NOT a plain .exclude(director_signature__in=["", None]) - a literal NULL
    # inside __in makes the whole NOT IN(...) comparison SQL-undefined for
    # every row (three-valued logic), silently excluding everyone. Q-OR'd
    # conditions inside exclude() apply De Morgan's correctly instead.
    no_signature = Q(director_signature="") | Q(director_signature__isnull=True)
    signer = (
        User.objects.filter(tenant=school, role="school_superadmin").exclude(no_signature).first()
        or User.objects.filter(tenant=school).exclude(no_signature).first()
    )
    return _media_url(request, signer.director_signature) if signer else ""


def _document_theme_for_school(school):
    if not school:
        return None
    theme = DocumentTheme.objects.filter(school_tenant=school).first()
    return _document_theme_payload(theme) if theme else _document_theme_payload(DocumentTheme(school_tenant=school))


def _school_payload(school, request=None):
    if not school:
        return {}
    return {
        "id": school.id,
        "name": school.name,
        "school_code": school.schema_name,
        "school_type": getattr(school, "school_type", "k12") or "k12",
        "email": school.email or "",
        "phone": school.phone or "",
        "address": school.address or "",
        "motto": getattr(school, "motto", "") or "",
        "tagline": getattr(school, "motto", "") or "",
        "student_rules": getattr(school, "student_rules", "") or "",
        "parent_faq": getattr(school, "parent_faq", "") or "",
        "staff_rules": getattr(school, "staff_rules", "") or "",
        "grading_enabled": school.is_grading_enabled(),
        "logo": _media_url(request, school.logo),
        "favicon": _media_url(request, school.favicon),
        "currency": school.currency,
        "timezone": school.timezone,
        "cac_registered_name": getattr(school, "cac_registered_name", "") or "",
        "cac_certificate": _media_url(request, school.cac_certificate),
        "entrance_photo": _media_url(request, school.entrance_photo),
        "proof_of_address": _media_url(request, school.proof_of_address),
        "ministry_approval_number": getattr(school, "ministry_approval_number", "") or "",
        "country": str(getattr(school, "country", "") or ""),
        "state": getattr(school, "state", "") or "",
        "signature": _resolve_school_signature_url(school, request),
        "compliance_status": getattr(school, "compliance_status", "") or "not_submitted",
        "compliance_days_remaining": (
            school.compliance_days_remaining()
            if getattr(school, "compliance_status", "not_submitted") in ("not_submitted", "rejected")
            else None
        ),
        "document_theme": _document_theme_for_school(school),
    }


def _director_payload(user, request=None):
    if not user:
        return {}
    return {
        "full_name": user.get_full_name(),
        "first_name": user.first_name or "",
        "middle_name": user.middle_name or "",
        "last_name": user.last_name or "",
        "email": user.email or "",
        "phone": user.phone or "",
        "phone_verified_at": user.phone_verified_at.isoformat() if user.phone_verified_at else None,
        "gender": user.gender or "",
        "date_of_birth": user.date_of_birth,
        "employment_date": user.created_at,
        "address": user.director_address or "",
        "proof_of_address": _media_url(request, user.director_proof_of_address),
        "id_type": user.director_id_type or "",
        "id_document": _media_url(request, user.director_id_document),
        "signature": _media_url(request, user.director_signature),
        "passport_photo": _profile_picture_url(request, user),
    }


def _is_non_k12_school(user):
    school = getattr(user, "tenant", None)
    return bool(school and (getattr(school, "school_type", "k12") or "k12") == SchoolTenant.NON_K12)


def _resolve_interface_style(request, user, current=Exam.INTERFACE_CLASSIC):
    """Reads an optional interface_style from the request for an Exam/ExamGroup
    create or update. Returns (value, None) to proceed, or (None, Response) with
    a 400 ready to return as-is. Only a Non K-12 school may choose the simulated
    JAMB/WAEC student interfaces - see _is_non_k12_school."""
    if "interface_style" not in request.data:
        return current, None
    value = str(request.data.get("interface_style") or Exam.INTERFACE_CLASSIC).strip().lower()
    if value not in dict(Exam.INTERFACE_STYLE_CHOICES):
        return None, Response(
            {"success": False, "message": "interface_style must be one of: classic, jamb, waec."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if value != Exam.INTERFACE_CLASSIC and not _is_non_k12_school(user):
        return None, Response(
            {"success": False, "message": "Only Non K-12 schools can choose a simulated exam interface."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return value, None


# K-12 term-length cap (school_settings' term_start_date/term_end_date):
# calendar-correct "3 months and 15 days", not a flat 105-day count, so a
# term starting near a long month doesn't get a shorter allowance than one
# starting near a short month.
TERM_MAX_MONTHS = 3
TERM_MAX_EXTRA_DAYS = 15


def _add_months_and_days(base_date, months, days):
    month_index = base_date.month - 1 + months
    year = base_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(base_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day) + timedelta(days=days)


def _build_id_card_verify_url(request, token):
    ngrok_url = str(getattr(settings, "NGROK_PUBLIC_URL", "") or "").strip().rstrip("/")
    base_url = ngrok_url or get_frontend_base_url(request)
    verify_path = f"/id-cards/verify/?token={quote(token)}"
    if base_url:
        return f"{base_url}{verify_path}"
    return request.build_absolute_uri(verify_path)


def _enrollment_payload(enrollment, request=None):
    exams = list(enrollment.exams.all())
    return {
        "id": str(enrollment.id),
        "student_id": str(enrollment.student.id),
        "student_name": enrollment.student.user.get_full_name(),
        "student_email": enrollment.student.user.email,
        "student_profile_picture": _profile_picture_url(request, enrollment.student.user),
        "school": enrollment.school.name,
        "class_id": enrollment.assigned_class_id,
        "class_name": _class_label(enrollment.assigned_class) if enrollment.assigned_class else "Unassigned",
        "exam_count": len(exams),
        "exam_titles": [exam.title for exam in exams[:5]],
        "message_sent": bool(enrollment.enrollment_message_id),
        "created_by": enrollment.created_by.get_full_name() if enrollment.created_by else "System",
        "created_at": enrollment.created_at,
    }


def _ensure_default_student_activity_titles(tenant):
    if not tenant:
        return
    existing = set(
        StudentActivityTitle.objects.filter(tenant=tenant)
        .values_list("name", flat=True)
    )
    for index, name in enumerate(DEFAULT_STUDENT_ACTIVITY_TITLES, start=1):
        if name not in existing:
            StudentActivityTitle.objects.get_or_create(
                tenant=tenant,
                name=name,
                defaults={"sort_order": index * 10, "is_active": True},
            )


def _student_activity_title_payload(title):
    star_rating = Decimal(str(getattr(title, "star_rating", 0) or 0))
    return {
        "id": str(title.id),
        "name": title.name,
        "star_rating": float(star_rating),
        "star_label": f"{star_rating.normalize()} star{'s' if star_rating != Decimal('1') else ''}",
        "is_active": title.is_active,
        "sort_order": title.sort_order,
        "student_count": getattr(title, "student_count", 0),
        "created_at": title.created_at,
        "updated_at": title.updated_at,
    }


def _student_activity_title_queryset(user, include_inactive=True):
    _ensure_default_student_activity_titles(getattr(user, "tenant", None))
    qs = StudentActivityTitle.objects.filter(tenant=user.tenant)
    if not include_inactive:
        qs = qs.filter(is_active=True)
    return qs.order_by("sort_order", "name")


def _normalize_student_activity_stars(value):
    try:
        stars = Decimal(str(value if value not in (None, "") else "1"))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Stars must be a number between 0.5 and 5.")
    if stars < Decimal("0.5") or stars > Decimal("5"):
        raise ValueError("Stars must be between 0.5 and 5.")
    doubled = stars * 2
    if doubled != doubled.to_integral_value():
        raise ValueError("Stars must increase in half-star steps.")
    return stars.quantize(Decimal("0.1"))


def _resolve_student_activity_title(user, raw_title_id, require_active=True):
    if raw_title_id in (None, ""):
        return None
    # Activity titles are a K-12-only feature - non-K12 schools never get one
    # assigned, regardless of what a request sends.
    if _is_non_k12_school(user):
        return None
    qs = _student_activity_title_queryset(user, include_inactive=not require_active)
    return get_object_or_404(qs, id=raw_title_id)


def _student_payload(student_profile, request=None):
    student_user = student_profile.user
    activity_title = getattr(student_profile, "extra_curricular_activity_title", None)
    activity_stars = Decimal(str(getattr(activity_title, "star_rating", 0) or 0)) if activity_title else Decimal("0")
    return {
        "id": str(student_profile.id),
        "user_id": str(student_user.id),
        "name": student_user.get_full_name(),
        "first_name": student_user.first_name,
        "middle_name": student_user.middle_name,
        "last_name": student_user.last_name,
        "email": student_user.email,
        "phone": student_user.phone,
        "gender": student_user.gender or "",
        "date_of_birth": student_user.date_of_birth,
        "is_active": student_user.is_active,
        "profile_picture": _profile_picture_url(request, student_user),
        "student_id": student_profile.student_id,
        "state_of_origin": student_profile.state_of_origin,
        "local_government": student_profile.local_government,
        "disability": student_profile.disability,
        "medical_records": student_profile.medical_conditions,
        "blood_group": student_profile.blood_group,
        "student_type": student_profile.student_type,
        "extra_curricular_activity_title_id": str(activity_title.id) if activity_title else "",
        "extra_curricular_activity_title": activity_title.name if activity_title else "",
        "extra_curricular_activity_stars": float(activity_stars) if activity_title else None,
        "extra_curricular_activity_star_label": f"{activity_stars.normalize()} star{'s' if activity_stars != Decimal('1') else ''}" if activity_title else "",
        "home_address": student_profile.home_address,
        "guardian_name": student_profile.guardian_name,
        "guardian_phone": student_profile.guardian_phone,
        "guardian_email": student_profile.guardian_email,
        "guardian_relation": student_profile.guardian_relation,
        "second_guardian_name": student_profile.second_guardian_name,
        "second_guardian_phone": student_profile.second_guardian_phone,
        "second_guardian_email": student_profile.second_guardian_email,
        "second_guardian_relation": student_profile.second_guardian_relation,
        "class_id": student_profile.current_class_id,
        "class_name": _class_label(student_profile.current_class) if student_profile.current_class else "Unassigned",
        "admission_date": student_profile.admission_date,
        "created_at": student_profile.created_at,
        "subject_ids": [subject.id for subject in student_profile.subjects.all()],
    }


def _guardian_phone_key(phone):
    return re.sub(r"\D+", "", str(phone or ""))


def _split_guardian_name(name):
    parts = str(name or "").strip().split()
    if not parts:
        return "Parent", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _find_parent_user_by_phone(tenant, phone_key):
    if not phone_key:
        return None
    for parent_user in User.objects.filter(role="parent", tenant=tenant).exclude(phone="")[:500]:
        if _guardian_phone_key(parent_user.phone) == phone_key:
            return parent_user
    return None


def _parent_payload(parent_profile, request=None, outstanding_student_ids=None):
    parent_user = parent_profile.user
    children = list(parent_profile.children.select_related("user", "current_class").all())
    # outstanding_student_ids, when passed, is a batch-computed set covering
    # every listed parent's children in one pass (see parents_snapshot) -
    # recomputing per-parent here would be the N+1 this was built to avoid.
    has_outstanding_balance = (
        any(child.id in outstanding_student_ids for child in children)
        if outstanding_student_ids is not None
        else None
    )

    # Fetch admin-assigned virtual account (if any)
    virtual_account = None
    try:
        from finance.models import ParentVirtualAccount
        vac = ParentVirtualAccount.objects.get(parent=parent_user, is_active=True)
        virtual_account = {
            "account_number": vac.account_number,
            "bank_name": vac.bank_name,
            "account_name": vac.account_name,
            "provider": vac.provider,
        }
    except Exception:
        pass

    child_monitor_active = False
    child_monitor_ref = ""
    child_monitor_expires_at = None
    try:
        km = parent_profile.kids_monitor
        child_monitor_active = km.is_currently_active
        child_monitor_ref = km.paystack_ref or ""
        child_monitor_expires_at = km.expires_at.isoformat() if km.expires_at else None
    except Exception:
        pass

    return {
        "id": str(parent_profile.id),
        "user_id": str(parent_user.id),
        "name": parent_user.get_full_name(),
        "first_name": parent_user.first_name,
        "middle_name": parent_user.middle_name,
        "last_name": parent_user.last_name,
        "email": parent_user.email,
        "phone": parent_user.phone,
        "is_active": parent_user.is_active,
        "occupation": parent_profile.occupation,
        "company": parent_profile.company,
        "preferred_contact": parent_profile.preferred_contact,
        "children_count": len(children),
        "children": [
            {
                "id": str(child.id),
                "name": child.user.get_full_name(),
                "student_id": child.student_id,
                "class_name": _class_label(child.current_class) if child.current_class else "Unassigned",
            }
            for child in children
        ],
        "virtual_account": virtual_account,
        "child_monitor_active": child_monitor_active,
        "child_monitor_ref": child_monitor_ref,
        "child_monitor_expires_at": child_monitor_expires_at,
        "has_outstanding_balance": has_outstanding_balance,
        "created_at": parent_profile.created_at,
    }


def _sync_guardian_parent(student_profile, name, phone, email="", relation="Guardian"):
    """Returns (parent_profile, found_existing) - found_existing tells the
    caller whether this landed on an already-known parent account (a
    deliberate reassignment) versus freshly creating one (nobody on file
    matched - most often a phone/email typo fix for the SAME real guardian,
    which must not be treated as a handover to someone new)."""
    phone_key = _guardian_phone_key(phone)
    if not phone_key:
        return None, False

    tenant = student_profile.user.tenant
    first_name, last_name = _split_guardian_name(name or relation or "Parent")
    email = str(email or "").strip().lower()
    if email and User.objects.filter(email__iexact=email).exclude(role="parent", tenant=tenant).exists():
        email = ""

    parent_user = _find_parent_user_by_phone(tenant, phone_key) or (
        User.objects.filter(role="parent", tenant=tenant, email__iexact=email).first() if email else None
    )
    found_existing = parent_user is not None

    if not parent_user:
        tenant_key = str(getattr(tenant, "id", "") or "school").replace("-", "")[:12]
        generated_email = f"parent{phone_key}.{tenant_key}@schooldom.local"
        user_phone = str(phone or "").strip()
        if not re.match(r"^\+?1?\d{9,15}$", user_phone):
            user_phone = phone_key[:17]
        parent_user = User.objects.create_user(
            email=email or generated_email,
            password=f"Parent{uuid.uuid4().hex[:10]}1",
            first_name=first_name,
            last_name=last_name,
            phone=user_phone,
            role="parent",
            tenant=tenant,
            is_active=True,
            is_verified=True,
        )
    else:
        update_fields = []
        if first_name and parent_user.first_name != first_name:
            parent_user.first_name = first_name
            update_fields.append("first_name")
        if last_name and parent_user.last_name != last_name:
            parent_user.last_name = last_name
            update_fields.append("last_name")
        if phone and parent_user.phone != phone:
            parent_user.phone = phone
            update_fields.append("phone")
        if email and parent_user.email.endswith("@schooldom.local") and parent_user.email != email and not User.objects.filter(email__iexact=email).exclude(id=parent_user.id).exists():
            parent_user.email = email
            update_fields.append("email")
        if update_fields:
            parent_user.save(update_fields=sorted(set(update_fields)))

    parent_profile, _ = ParentProfile.objects.get_or_create(user=parent_user)
    parent_profile.children.add(student_profile)
    return parent_profile, found_existing


def _sync_student_finance_for_class(student_profile, actor=None):
    """Backfill this student's fee/bill records for their current class -
    call this every time a student is created or moved into a class.
    Neither create_student nor student_detail used to do this at all, so a
    student added to a class after its ClassFee/Bill already existed simply
    never got a SchoolFee row (invisible on every finance screen, and any
    payment recorded for them silently became "overpayment" wallet credit
    instead of paying an invoice - see apply_bank_payment_to_student). Both
    sync functions are explicitly safe/idempotent to re-run and never touch
    an already-paid row."""
    if not student_profile or not student_profile.current_class_id:
        return
    from finance.models import Bill
    from finance.services import (
        apply_eligible_one_time_charges_for_new_student,
        apply_eligible_recurring_plans_for_new_student,
        drop_stale_fees_for_class_change,
        sync_bill_invoices,
        sync_student_class_fees,
    )

    sync_student_class_fees(student_profile, actor=actor)
    # Excludes a bill due before this student's own admission_date - they
    # cannot owe a bill for a period before they joined the school. Without
    # this, a non-K12 school's months-old published Bills (Bill has no
    # per-term close the way ClassFee gets from close_term_finance, and no
    # is_active flag at all - once published it stays published forever)
    # all land on a brand-new student the moment they're assigned to the
    # class, backbilling them for months they were never enrolled. A bill
    # with no due_date carries no period to judge, so it still applies.
    published_bills = Bill.objects.filter(
        classes=student_profile.current_class_id, status=Bill.STATUS_PUBLISHED
    ).filter(
        Q(due_date__isnull=True) | Q(due_date__gte=student_profile.admission_date)
    ).distinct()
    for bill in published_bills:
        sync_bill_invoices(bill, actor=actor)
    drop_stale_fees_for_class_change(student_profile, actor=actor)
    # Same admission_date guard as sync_student_class_fees above: a plan/
    # charge only ever applies to a student whose own admission_date is on
    # or after its effective_start_date, so a brand-new plan can never
    # backbill a student who was already enrolled when it was created,
    # merely because their profile got saved again for an unrelated reason.
    # Both calls are idempotent (get_or_create under the hood), so running
    # them on every sync - not just on creation - never double-enrolls or
    # double-charges an already-handled student.
    apply_eligible_recurring_plans_for_new_student(student_profile, actor=actor)
    apply_eligible_one_time_charges_for_new_student(student_profile, actor=actor)


def _sync_student_guardians_to_parent_directory(student_profile):
    previous_parent_ids = set(
        ParentProfile.objects.filter(children=student_profile).values_list("id", flat=True)
    )
    primary, found_existing = _sync_guardian_parent(
        student_profile,
        student_profile.guardian_name,
        student_profile.guardian_phone,
        student_profile.guardian_email,
        student_profile.guardian_relation,
    )
    if primary and found_existing:
        # The guardian now resolves to a different, already-known parent
        # account - a deliberate reassignment (e.g. a custody change), not a
        # typo fix (that would find no match and create a fresh account
        # instead, leaving this empty and the old guardian untouched). The
        # old guardian must not keep dashboard visibility or virtual-account
        # payment routing to a child that is no longer theirs.
        stale_ids = previous_parent_ids - {primary.id}
        for stale_parent in ParentProfile.objects.filter(id__in=stale_ids):
            stale_parent.children.remove(student_profile)
    return [item for item in (primary,) if item]


def _student_document_payload(student_profile, request=None):
    payload = _student_payload(student_profile, request=request)
    payload["admission_number"] = student_profile.admission_number
    # Testimonials are available for every student, regardless of class.
    payload["is_testimonial_eligible"] = True
    return payload


def _testimonial_defaults_for_student(student_profile, request=None):
    current_class = _class_label(student_profile.current_class) if student_profile.current_class else ""
    subjects = (
        Subject.objects.filter(classes=student_profile.current_class)
        .order_by("name")
        .values_list("name", flat=True)
        if student_profile.current_class_id
        else []
    )
    return {
        "admission_number": student_profile.admission_number,
        "student_name": student_profile.user.get_full_name(),
        "date_of_birth": student_profile.user.date_of_birth,
        "gender": student_profile.user.gender or "",
        "state_of_origin": student_profile.state_of_origin,
        "local_government": student_profile.local_government,
        "admission_date": student_profile.admission_date,
        "class_of_admission": "",
        "date_of_leaving": date.today(),
        "class_of_leaving": current_class,
        "reason_for_leaving": "Completion of course",
        "educational_attainment": "Basic Education Certificate" if "JSS" in current_class.upper() else "SSCE",
        "subjects_offered": ", ".join(subjects),
        "co_curricular_activities": "NIL",
        "prizes_and_honors": "NIL",
        "office_held": "NIL",
        "administrator_remarks": "He/she is well behaved.",
        "issue_date": date.today(),
        "principal_name": "",
    }


def _testimonial_payload(record, student_profile, request=None):
    defaults = _testimonial_defaults_for_student(student_profile, request=request)
    if record:
        defaults.update(
            {
                "class_of_admission": record.class_of_admission,
                "date_of_leaving": record.date_of_leaving,
                "class_of_leaving": record.class_of_leaving,
                "reason_for_leaving": record.reason_for_leaving,
                "educational_attainment": record.educational_attainment,
                "subjects_offered": record.subjects_offered,
                "co_curricular_activities": record.co_curricular_activities,
                "prizes_and_honors": record.prizes_and_honors,
                "office_held": record.office_held,
                "administrator_remarks": record.administrator_remarks,
                "issue_date": record.issue_date,
                "principal_name": record.principal_name,
            }
        )
    return defaults


def _transcript_payload(student_profile, request=None):
    scores_qs = (
        StudentSubjectScore.objects.select_related("subject", "class_group", "term__academic_year")
        .filter(student=student_profile)
        .exclude(approval_status=ResultBatch.REJECTED)
        .order_by("term__academic_year__start_date", "term__start_date", "subject__name")
    )

    # Grade points (for GPA) come from the same admin-configured GradeScale
    # every other grade in this payload already resolves through - one
    # lookup per tenant, not per subject.
    # A Non K-12 school with grading switched off shows scores only: no stored
    # letters/remarks either, since those were saved while grading was on.
    grading_on = _grading_enabled_for_user(student_profile.user)
    tenant_obj = _tenant_for_model(GradeScale, student_profile.user)
    grade_points_by_letter = (
        {gs.letter: float(gs.grade_point) for gs in GradeScale.objects.filter(tenant=tenant_obj)}
        if tenant_obj and grading_on else {}
    )

    history_map = {}
    total_score = 0.0
    total_max = 0.0
    all_grade_points = []
    for item in scores_qs:
        score = float(item.score or 0)
        max_score = float(item.max_score or 0)
        total_score += score
        total_max += max_score
        percentage = item.percentage
        grade = item.grade if grading_on else ""
        remark = (item.performance_remark or item.remarks) if grading_on else (item.remarks or "")
        if percentage is not None and not grade:
            grade, remark = _grade_for_percentage(student_profile.user, percentage)

        year_name = item.term.academic_year.name if item.term_id and item.term.academic_year_id else "Unassigned Session"
        term_name = item.term.name if item.term_id else "Unassigned Term"
        class_name = _class_label(item.class_group) if item.class_group_id else _class_label(student_profile.current_class) if student_profile.current_class_id else ""
        group_key = (year_name, term_name, class_name)
        group = history_map.setdefault(
            group_key,
            {
                "session": year_name,
                "term": term_name,
                "class_name": class_name,
                "subjects": [],
                "total_score": 0.0,
                "total_max": 0.0,
                "_grade_points": [],
            },
        )
        group["subjects"].append(
            {
                "id": str(item.id),
                "subject_id": item.subject_id,
                "subject": item.subject.name if item.subject_id else "",
                "score": score,
                "max_score": max_score,
                "percentage": percentage,
                "grade": grade,
                "remark": remark,
                "status": item.approval_status,
            }
        )
        group["total_score"] += score
        group["total_max"] += max_score
        if grade and grade in grade_points_by_letter:
            group["_grade_points"].append(grade_points_by_letter[grade])
            all_grade_points.append(grade_points_by_letter[grade])

    history = []
    for group in history_map.values():
        average = round((group["total_score"] / group["total_max"]) * 100, 2) if group["total_max"] else 0
        grade, remark = _grade_for_percentage(student_profile.user, average) if average else ("", "")
        group["average"] = average
        group["grade"] = grade
        group["remark"] = remark
        term_grade_points = group.pop("_grade_points")
        group["gpa"] = round(sum(term_grade_points) / len(term_grade_points), 2) if term_grade_points else 0.0
        history.append(group)

    cumulative = round((total_score / total_max) * 100, 2) if total_max else 0
    cumulative_grade, cumulative_remark = _grade_for_percentage(student_profile.user, cumulative) if cumulative else ("", "")
    cumulative_gpa = round(sum(all_grade_points) / len(all_grade_points), 2) if all_grade_points else 0.0
    class_history = []
    seen_classes = set()
    for item in scores_qs:
        if item.class_group_id:
            label = _class_label(item.class_group)
            if label not in seen_classes:
                seen_classes.add(label)
                class_history.append(label)
    if student_profile.current_class_id and _class_label(student_profile.current_class) not in seen_classes:
        class_history.append(_class_label(student_profile.current_class))

    return {
        "school": _school_payload(student_profile.user.tenant, request),
        "student": _student_document_payload(student_profile, request=request),
        "admission_date": student_profile.admission_date,
        "grading_enabled": grading_on,
        "class_history": class_history,
        "session_history": sorted({group["session"] for group in history if group["session"]}),
        "term_records": history,
        "cumulative": {
            "total_score": round(total_score, 2),
            "total_max": round(total_max, 2),
            "average": cumulative,
            "grade": cumulative_grade,
            "remark": cumulative_remark,
            "gpa": cumulative_gpa,
            "subject_records": sum(len(group["subjects"]) for group in history),
        },
    }


def _teacher_payload(teacher_profile, request=None):
    user = teacher_profile.user
    return {
        "id": str(teacher_profile.id),
        "user_id": str(user.id),
        "name": user.get_full_name(),
        "first_name": user.first_name,
        "middle_name": user.middle_name,
        "last_name": user.last_name,
        "email": user.email,
        "phone": user.phone,
        "gender": user.gender or "",
        "date_of_birth": user.date_of_birth,
        "profile_picture": _profile_picture_url(request, user),
        "employee_id": teacher_profile.employee_id,
        "specialization": teacher_profile.specialization,
        "qualification": teacher_profile.qualification,
        "subjects_text": teacher_profile.subjects_text,
        "employment_type": teacher_profile.employment_type,
        "years_of_experience": teacher_profile.years_of_experience,
        "hire_date": teacher_profile.hire_date,
        "monthly_salary": teacher_profile.monthly_salary,
        "emergency_contact_name": teacher_profile.emergency_contact_name,
        "emergency_contact_phone": teacher_profile.emergency_contact_phone,
        "emergency_contact_relation": teacher_profile.emergency_contact_relation,
        "cv": _media_url(request, teacher_profile.resume),
        "resume": _media_url(request, teacher_profile.resume),
        "certificates": _media_url(request, teacher_profile.certificates),
        "is_active": user.is_active,
        "created_at": teacher_profile.created_at,
        "subjects": [
            {
                "id": subject.id,
                "name": subject.name,
                "code": subject.code,
            }
            for subject in teacher_profile.subjects.all()[:50]
        ],
        "assigned_classes": [
            {
                "id": class_obj.id,
                "name": class_obj.name,
                "section": class_obj.section,
                "label": _class_label(class_obj),
            }
            for class_obj in teacher_profile.assigned_classes.all()[:50]
        ],
    }


def _school_identity_payload(tenant, request=None):
    if not tenant:
        return {"name": "SchoolDom", "code": "", "logo": ""}
    logo_url = ""
    logo = getattr(tenant, "logo", None)
    if logo:
        try:
            logo_url = logo.url
            if request:
                logo_url = request.build_absolute_uri(logo_url)
        except Exception:
            logo_url = ""
    return {
        "name": getattr(tenant, "name", "") or "SchoolDom",
        "code": getattr(tenant, "school_code", "") or getattr(tenant, "schema_name", "") or "",
        "school_type": getattr(tenant, "school_type", "k12") or "k12",
        "logo": logo_url,
        "motto": getattr(tenant, "motto", "") or getattr(tenant, "tagline", "") or "",
        "tagline": getattr(tenant, "tagline", "") or getattr(tenant, "motto", "") or "",
        "email": getattr(tenant, "email", "") or "",
        "phone": getattr(tenant, "phone", "") or "",
        "address": getattr(tenant, "address", "") or "",
        "signature": _resolve_school_signature_url(tenant, request),
        "document_theme": _document_theme_for_school(tenant),
    }


def _id_card_student_payload(student_profile, request=None, card_assigned=False):
    payload = _student_payload(student_profile, request=request)
    return {
        "id": payload["id"],
        "person_type": "student",
        "display_type": "Student",
        "name": payload["name"],
        "first_name": payload["first_name"],
        "last_name": payload["last_name"],
        "unique_id": payload["student_id"],
        "profile_picture": payload["profile_picture"],
        "date_of_birth": payload["date_of_birth"],
        "gender": payload["gender"],
        "primary_label": payload["class_name"],
        "secondary_label": payload["student_type"] or "",
        "admission_or_employment_date": payload["admission_date"],
        "email": payload["email"],
        "phone": payload["phone"],
        "guardian_name": payload["guardian_name"],
        "guardian_phone": payload["guardian_phone"],
        "blood_group": payload["blood_group"],
        "address": payload["home_address"],
        "is_active": payload["is_active"],
        "physical_card_assigned": bool(card_assigned),
    }


def _id_card_teacher_payload(teacher_profile, request=None):
    payload = _teacher_payload(teacher_profile, request=request)
    class_labels = [item.get("label") for item in payload.get("assigned_classes", []) if item.get("label")]
    subject_labels = [item.get("name") for item in payload.get("subjects", []) if item.get("name")]
    return {
        "id": payload["id"],
        "person_type": "teacher",
        "display_type": "Teaching Staff",
        "name": payload["name"],
        "first_name": payload["first_name"],
        "last_name": payload["last_name"],
        "unique_id": payload["employee_id"],
        "profile_picture": payload["profile_picture"],
        "date_of_birth": getattr(teacher_profile.user, "date_of_birth", None),
        "gender": getattr(teacher_profile.user, "gender", "") or "",
        "primary_label": payload["specialization"] or "Teacher",
        "secondary_label": ", ".join(subject_labels[:3]) or payload["subjects_text"] or "Academic staff",
        "admission_or_employment_date": payload["hire_date"],
        "email": payload["email"],
        "phone": payload["phone"],
        "department": "Teaching",
        "assigned_classes": ", ".join(class_labels[:4]),
        "qualification": payload["qualification"],
        "employment_type": payload["employment_type"],
        "is_active": payload["is_active"],
    }


def _id_card_staff_payload(staff, request=None):
    linked_user = getattr(staff, "user", None)
    profile_picture = _profile_picture_url(request, linked_user) if linked_user else ""
    return {
        "id": str(staff.id),
        "person_type": "staff",
        "display_type": staff.get_staff_type_display() if hasattr(staff, "get_staff_type_display") else "Staff",
        "name": staff.full_name,
        "first_name": staff.first_name,
        "last_name": staff.last_name,
        "unique_id": staff.staff_code,
        "profile_picture": profile_picture,
        "date_of_birth": getattr(linked_user, "date_of_birth", None) if linked_user else None,
        "gender": staff.gender or (getattr(linked_user, "gender", "") if linked_user else ""),
        "primary_label": staff.role,
        "secondary_label": staff.department or staff.employment_type,
        "admission_or_employment_date": staff.hire_date,
        "email": staff.email,
        "phone": staff.phone,
        "department": staff.department,
        "employment_type": staff.employment_type,
        "employment_status": staff.employment_status,
        "address": staff.address,
        "is_active": staff.employment_status == "active",
    }


def _id_card_admin_payload(user, request=None):
    role_label = "Principal" if user.role == "principal" else "Administrator"
    return {
        "id": str(user.id),
        "person_type": "admin",
        "display_type": role_label,
        "name": user.get_full_name(),
        "first_name": user.first_name,
        "last_name": user.last_name,
        "unique_id": f"ADM-{str(user.id)[:8].upper()}",
        "profile_picture": _profile_picture_url(request, user),
        "date_of_birth": user.date_of_birth,
        "gender": user.gender or "",
        "primary_label": role_label,
        "secondary_label": "School Administration",
        "admission_or_employment_date": user.created_at,
        "email": user.email,
        "phone": user.phone,
        "department": "Administration",
        "is_active": user.is_active,
    }


def _public_id_card_verification_person(person):
    return {
        "person_type": person.get("person_type"),
        "display_type": person.get("display_type") or "ID Card",
        "name": person.get("name") or "",
        "unique_id": person.get("unique_id") or "",
        "email": person.get("email") or "",
        "is_active": bool(person.get("is_active")),
    }


def _id_card_challenge_payload(person):
    return {
        "person_type": person.get("person_type"),
        "display_type": person.get("display_type") or "ID Card",
        "id_label": "Student ID" if person.get("person_type") == "student" else "Staff ID",
    }


def _id_card_credentials_match(person, email, unique_id):
    expected_email = str(person.get("email") or "").strip().lower()
    expected_id = str(person.get("unique_id") or "").strip().lower()
    return bool(expected_email and expected_id and email.strip().lower() == expected_email and unique_id.strip().lower() == expected_id)


def _resolve_id_card_person(user, person_type, person_id, request=None):
    tenant = getattr(user, "tenant", None)
    normalized_type = str(person_type or "").strip().lower()
    normalized_id = str(person_id or "").strip()
    if not tenant or not normalized_id:
        return None
    if normalized_type == "student":
        student = get_object_or_404(
            StudentProfile.objects.select_related("user", "current_class").filter(user__tenant=tenant),
            id=normalized_id,
        )
        return _id_card_student_payload(student, request=request)
    if normalized_type == "teacher":
        teacher = get_object_or_404(
            TeacherProfile.objects.select_related("user").prefetch_related("subjects", "assigned_classes").filter(user__tenant=tenant),
            id=normalized_id,
        )
        return _id_card_teacher_payload(teacher, request=request)
    if normalized_type == "staff" and StaffProfile is not None:
        staff = get_object_or_404(StaffProfile.objects.select_related("user").filter(tenant=tenant), id=normalized_id)
        return _id_card_staff_payload(staff, request=request)
    if normalized_type == "admin":
        admin_user = get_object_or_404(
            User.objects.filter(tenant=tenant, role__in=ADMIN_ROLES),
            id=normalized_id,
        )
        return _id_card_admin_payload(admin_user, request=request)
    return None


def _resolve_id_card_person_for_tenant(tenant, person_type, person_id, request=None):
    normalized_type = str(person_type or "").strip().lower()
    normalized_id = str(person_id or "").strip()
    if not tenant or not normalized_id:
        return None
    if normalized_type == "student":
        student = get_object_or_404(
            StudentProfile.objects.select_related("user", "current_class").filter(user__tenant=tenant),
            id=normalized_id,
        )
        return _id_card_student_payload(student, request=request)
    if normalized_type == "teacher":
        teacher = get_object_or_404(
            TeacherProfile.objects.select_related("user").prefetch_related("subjects", "assigned_classes").filter(user__tenant=tenant),
            id=normalized_id,
        )
        return _id_card_teacher_payload(teacher, request=request)
    if normalized_type == "staff" and StaffProfile is not None:
        staff = get_object_or_404(StaffProfile.objects.select_related("user").filter(tenant=tenant), id=normalized_id)
        return _id_card_staff_payload(staff, request=request)
    if normalized_type == "admin":
        admin_user = get_object_or_404(
            User.objects.filter(tenant=tenant, role__in=ADMIN_ROLES),
            id=normalized_id,
        )
        return _id_card_admin_payload(admin_user, request=request)
    return None


def _assessment_type_for_exam(exam):
    exam_type_name = str(getattr(getattr(exam, "exam_type", None), "name", "") or "").strip().lower()
    if exam_type_name == "test":
        return "test"
    return "exam"


def _subjects_taught_for_teacher(user, limit=12):
    if not user:
        return []

    names = set()
    profile = TeacherProfile.objects.filter(user=user).prefetch_related("subjects").first()
    if profile:
        names.update(subject.name for subject in profile.subjects.all())

    subject_names = (
        _scope_to_user_tenant(Exam.objects.select_related("subject"), user)
        .filter(teacher=user, subject__isnull=False)
        .values_list("subject__name", flat=True)
        .distinct()
    )
    names.update(name for name in subject_names[:limit] if str(name or "").strip())
    return list(names)


def _validate_teacher_password(teacher_password, confirm_teacher_password):
    password = str(teacher_password or "")
    confirm = str(confirm_teacher_password or "")

    if not password:
        raise ValueError("teacher_password is required for new teacher accounts.")

    if password != confirm:
        raise ValueError("teacher_password and confirm_teacher_password do not match.")

    if len(password) < 8:
        raise ValueError("teacher_password must be at least 8 characters.")

    if not re.search(r"[A-Z]", password):
        raise ValueError("teacher_password must include at least one uppercase letter.")

    if not re.search(r"[a-z]", password):
        raise ValueError("teacher_password must include at least one lowercase letter.")

    if not re.search(r"[0-9]", password):
        raise ValueError("teacher_password must include at least one number.")

    return password


def _validate_student_password(student_password, confirm_student_password):
    password = str(student_password or "")
    confirm = str(confirm_student_password or "")

    if not password:
        raise ValueError("student_password is required for new student accounts.")

    if password != confirm:
        raise ValueError("student_password and confirm_student_password do not match.")

    if len(password) < 8:
        raise ValueError("student_password must be at least 8 characters.")

    if not re.search(r"[A-Z]", password):
        raise ValueError("student_password must include at least one uppercase letter.")

    if not re.search(r"[a-z]", password):
        raise ValueError("student_password must include at least one lowercase letter.")

    if not re.search(r"[0-9]", password):
        raise ValueError("student_password must include at least one number.")

    return password


def _positive_duration_minutes(value):
    try:
        duration = int(value)
    except (TypeError, ValueError):
        return 0
    return duration if duration > 0 else 0


_STUDENT_PHONE_MAX_LENGTH = 17  # StudentProfile / User phone columns are varchar(17)


def _check_phone_lengths(**phones):
    """Raise ValueError (a clean 400 for callers) when a phone would overflow its
    varchar(17) column, instead of a database error and a 500."""
    labels = {
        "phone": "Student phone",
        "guardian_phone": "Guardian phone",
        "second_guardian_phone": "Second guardian phone",
    }
    for field, value in phones.items():
        if len(str(value or "")) > _STUDENT_PHONE_MAX_LENGTH:
            raise ValueError(
                f"{labels.get(field, field)} is too long (maximum {_STUDENT_PHONE_MAX_LENGTH} characters). "
                "Enter just the number, for example 08012345678 or +2348012345678."
            )


def _ensure_student_profile_for_tenant(
    user,
    email,
    first_name,
    last_name,
    guardian_name,
    guardian_phone,
    guardian_email="",
    guardian_relation="Guardian",
    second_guardian_name="",
    second_guardian_phone="",
    second_guardian_email="",
    second_guardian_relation="",
    state_of_origin="",
    local_government="",
    disability="no",
    medical_records="",
    blood_group="",
    student_type="",
    extra_curricular_activity_title=None,
    home_address="",
    profile_picture=None,
    student_password=None,
    confirm_student_password=None,
    middle_name="",
):
    _check_phone_lengths(guardian_phone=guardian_phone, second_guardian_phone=second_guardian_phone)
    student_user = User.objects.filter(email__iexact=email).first()
    if student_user and student_user.role != "student":
        raise ValueError("This email already exists for a non-student account.")

    if student_user and student_user.tenant_id != user.tenant_id:
        raise ValueError("Student email belongs to another school.")

    if not student_user:
        if not first_name or not last_name:
            raise ValueError("first_name and last_name are required when creating a new student.")

        student_user = User(
            email=email,
            first_name=first_name,
            middle_name=str(middle_name or "").strip(),
            last_name=last_name,
            role="student",
            tenant=user.tenant,
            is_active=True,
            is_verified=True,
            admin_otp_purpose='',  # Default value for admin OTP purpose
        )
        if profile_picture:
            student_user.profile_picture = profile_picture
        validated_password = _validate_student_password(student_password, confirm_student_password)
        student_user.set_password(validated_password)
        student_user.save()
    else:
        update_fields = []
        if profile_picture:
            student_user.profile_picture = profile_picture
            update_fields.append("profile_picture")

        if student_password or confirm_student_password:
            validated_password = _validate_student_password(student_password, confirm_student_password)
            student_user.set_password(validated_password)
            update_fields.append("password")

        if update_fields:
            student_user.save(update_fields=update_fields)

    profile = StudentProfile.objects.filter(user=student_user).first()
    if profile:
        return profile

    if not guardian_name:
        raise ValueError("guardian_name is required when creating a new student profile.")

    stamp = timezone.now().strftime("%Y%m%d%H%M%S")
    base = slugify(student_user.email.split("@")[0]).replace("-", "").upper() or student_user.id.hex
    student_code = generate_short_student_id(f"{base}{student_user.id.hex}", user.tenant)
    admission = f"ADM{stamp}{student_user.id.hex[:4].upper()}"

    return StudentProfile.objects.create(
        user=student_user,
        student_id=student_code,
        admission_number=admission,
        admission_date=timezone.now().date(),
        guardian_name=guardian_name,
        guardian_phone=guardian_phone or "",
        guardian_email=guardian_email or "",
        guardian_relation=guardian_relation or "Guardian",
        second_guardian_name=second_guardian_name or "",
        second_guardian_phone=second_guardian_phone or "",
        second_guardian_email=second_guardian_email or "",
        second_guardian_relation=second_guardian_relation or "",
        state_of_origin=state_of_origin or "",
        local_government=local_government or "",
        disability=disability or "no",
        medical_conditions=medical_records or "",
        blood_group=blood_group or "",
        student_type=student_type or "",
        extra_curricular_activity_title=extra_curricular_activity_title,
        home_address=home_address or "",
        # The admin ID Cards screen used to be the only thing that could set
        # this (only when they explicitly downloaded that student's card),
        # which gated the student's own "My ID Card" page behind a manual,
        # one-at-a-time admin action nobody was reliably doing - every new
        # student's card is ready to view immediately now instead.
        id_card_generated_at=timezone.now(),
    )


def _ensure_teacher_user_for_tenant(
    user,
    email,
    first_name,
    last_name,
    phone,
    profile_picture=None,
    teacher_password=None,
    confirm_teacher_password=None,
    middle_name=None,
):
    """`middle_name=None` means "not supplied" (leave an existing one alone);
    an empty string clears it."""
    teacher_user = User.objects.filter(email__iexact=email).first()
    if teacher_user and teacher_user.role != "teacher":
        raise ValueError("This email already exists for a non-teacher account.")

    if teacher_user and teacher_user.tenant_id != user.tenant_id:
        raise ValueError("Teacher email belongs to another school.")

    if not teacher_user:
        if not first_name or not last_name:
            raise ValueError("first_name and last_name are required when creating a new teacher.")

        teacher_user = User(
            email=email,
            first_name=first_name,
            middle_name=str(middle_name or "").strip(),
            last_name=last_name,
            role="teacher",
            tenant=user.tenant,
            is_active=True,
            is_verified=True,
            phone=phone or "",
            admin_otp_purpose='',  # Default value for admin OTP purpose
        )
        if profile_picture:
            teacher_user.profile_picture = profile_picture
        if teacher_password is None or confirm_teacher_password is None:
            # Django removed BaseUserManager.make_random_password() in 5.1; this
            # mirrors its former default length and unambiguous alphabet.
            teacher_user.set_password(
                get_random_string(10, "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789")
            )
        else:
            validated_password = _validate_teacher_password(teacher_password, confirm_teacher_password)
            teacher_user.set_password(validated_password)
        teacher_user.save()
        return teacher_user

    update_fields = []
    if teacher_password or confirm_teacher_password:
        validated_password = _validate_teacher_password(teacher_password, confirm_teacher_password)
        teacher_user.set_password(validated_password)
        update_fields.append("password")
    if first_name and teacher_user.first_name != first_name:
        teacher_user.first_name = first_name
        update_fields.append("first_name")
    if middle_name is not None and teacher_user.middle_name != str(middle_name).strip():
        teacher_user.middle_name = str(middle_name).strip()
        update_fields.append("middle_name")
    if last_name and teacher_user.last_name != last_name:
        teacher_user.last_name = last_name
        update_fields.append("last_name")
    if phone and teacher_user.phone != phone:
        teacher_user.phone = phone
        update_fields.append("phone")
    if profile_picture:
        teacher_user.profile_picture = profile_picture
        update_fields.append("profile_picture")

    if update_fields:
        teacher_user.save(update_fields=update_fields)

    return teacher_user


def _request_multi_value(request, field_name):
    """Read a repeated-key field from request.data. A multipart body (any
    request with a file attached, e.g. profile_picture) is backed by a
    QueryDict, whose plain .get() silently returns only the LAST of several
    same-named fields - .getlist() is needed to get all of them. A JSON body
    is already a real list/string under .get(), so this is a no-op there."""
    data = request.data
    if hasattr(data, "getlist"):
        return data.getlist(field_name)
    return data.get(field_name)


def _parse_id_list(raw_value):
    """
    Accepts lists, tuples, QueryDict lists, or comma-separated strings and returns a list of IDs.
    """
    if raw_value is None:
        return []
    if isinstance(raw_value, (list, tuple)):
        return [str(item).strip() for item in raw_value if str(item).strip()]
    if isinstance(raw_value, str):
        return [item.strip() for item in raw_value.split(",") if item.strip()]
    try:
        return [str(raw_value).strip()]
    except Exception:
        return []


def _parse_money_amount(raw_value, field_name="amount"):
    try:
        amount = Decimal(str(raw_value if raw_value not in (None, "") else "0"))
        if amount < 0:
            raise ValueError
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{field_name} must be a valid amount.")


def _decimal_from_request(value, field_name):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field_name} must be a valid number.")


def _attendance_location_payload(request, *, require_location=True):
    payload = request.data.get("location") or {}
    latitude = payload.get("latitude", request.data.get("latitude"))
    longitude = payload.get("longitude", request.data.get("longitude"))
    accuracy = payload.get("accuracy", request.data.get("accuracy"))
    device_info = str(
        payload.get("device_info")
        or request.data.get("device_info")
        or request.data.get("client_device_info")
        or request.META.get("HTTP_USER_AGENT", "")
        or ""
    ).strip()

    if latitude in (None, "") or longitude in (None, ""):
        if not require_location:
            return {
                "latitude": None,
                "longitude": None,
                "accuracy": None,
                "address": "",
                "device_info": device_info[:2000],
            }
        raise ValueError("Enable device location services and allow GPS access before marking attendance.")

    latitude = _decimal_from_request(latitude, "Latitude")
    longitude = _decimal_from_request(longitude, "Longitude")
    if latitude < Decimal("-90") or latitude > Decimal("90"):
        raise ValueError("Latitude is outside the valid GPS range.")
    if longitude < Decimal("-180") or longitude > Decimal("180"):
        raise ValueError("Longitude is outside the valid GPS range.")

    accuracy_value = None
    if accuracy not in (None, ""):
        accuracy_value = _decimal_from_request(accuracy, "Accuracy")
        if accuracy_value < 0:
            raise ValueError("GPS accuracy cannot be negative.")

    address = str(payload.get("address") or request.data.get("address") or "").strip()
    if not address:
        address = f"{latitude}, {longitude}"

    return {
        "latitude": latitude,
        "longitude": longitude,
        "accuracy": accuracy_value,
        "address": address[:2000],
        "device_info": device_info[:2000],
    }


def _qr_token_from_request(request):
    raw_value = (
        request.data.get("qr_token")
        or request.data.get("token")
        or request.data.get("qr_url")
        or request.data.get("value")
        or ""
    )
    token = str(raw_value).strip()
    if not token:
        return ""

    if "token=" in token:
        token = token.split("token=", 1)[1].split("&", 1)[0]
    if "/" in token:
        token = token.rstrip("/").rsplit("/", 1)[-1]
    return token.strip()


def _id_card_token_from_value(value):
    token = str(value or "").strip()
    if not token:
        return ""
    if "token=" in token:
        parsed = urlparse(token)
        query_token = parse_qs(parsed.query).get("token", [""])[0]
        if query_token:
            return query_token.strip()
        return token.split("token=", 1)[1].split("&", 1)[0].strip()
    return token.rstrip("/").rsplit("/", 1)[-1].strip() if "/" in token else token


def _id_card_token_from_request(request):
    return _id_card_token_from_value(
        request.data.get("id_card_token")
        or request.data.get("qr_token")
        or request.data.get("token")
        or request.data.get("qr_url")
        or request.data.get("value")
        or ""
    )


def _id_card_qr_data_url(request, tenant, person):
    payload = {
        "tenant_id": str(tenant.id),
        "person_type": person["person_type"],
        "person_id": person["id"],
        "unique_id": person["unique_id"],
    }
    token = signing.dumps(payload, salt=ID_CARD_SIGNING_SALT, compress=True)
    verify_url = _build_id_card_verify_url(request, token)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=3)
    qr.add_data(verify_url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#08111f", back_color="white")
    image_io = io.BytesIO()
    image.save(image_io, "PNG")
    encoded = base64.b64encode(image_io.getvalue()).decode("ascii")
    return {
        "token": token,
        "verify_url": verify_url,
        "qr_data_url": f"data:image/png;base64,{encoded}",
    }


def _subject_payload(subject):
    return {"id": subject.id, "name": subject.name, "code": subject.code}


def _class_payload(class_obj, student_count=None):
    payload = {
        "id": class_obj.id,
        "name": class_obj.name,
        "section": class_obj.section or "",
        "label": _class_label(class_obj),
        "subjects": [_subject_payload(subject) for subject in class_obj.subjects.all()],
        "subject_ids": [subject.id for subject in class_obj.subjects.all()],
    }
    if student_count is not None:
        payload["student_count"] = student_count
    return payload


def _promotion_payload(promotion):
    return {
        "id": promotion.id,
        "student_id": str(promotion.student_id),
        "student_name": promotion.student.user.get_full_name() if promotion.student_id else "",
        "student_code": promotion.student.student_id if promotion.student_id else "",
        "from_class_id": promotion.from_class_id,
        "from_class_name": _class_label(promotion.from_class) if promotion.from_class else "Unassigned",
        "to_class_id": promotion.to_class_id,
        "to_class_name": _class_label(promotion.to_class) if promotion.to_class else "Unassigned",
        "from_term_id": promotion.from_term_id,
        "from_term_name": promotion.from_term.name if promotion.from_term else "",
        "to_term_id": promotion.to_term_id,
        "to_term_name": promotion.to_term.name if promotion.to_term else "",
        "from_academic_year_id": promotion.from_academic_year_id,
        "from_academic_year_name": promotion.from_academic_year.name if promotion.from_academic_year else "",
        "to_academic_year_id": promotion.to_academic_year_id,
        "to_academic_year_name": promotion.to_academic_year.name if promotion.to_academic_year else "",
        "scope": promotion.scope,
        "scope_value": promotion.scope_value,
        "batch_reference": promotion.batch_reference,
        "promoted_by": promotion.promoted_by.get_full_name() if promotion.promoted_by else "System",
        "created_at": promotion.created_at,
    }


def _promotion_scope_students(user, payload):
    scope = str(payload.get("scope") or StudentClassPromotion.SCOPE_CLASS).strip().lower()
    if scope not in {choice[0] for choice in StudentClassPromotion.SCOPE_CHOICES}:
        raise ValueError("Choose a valid promotion scope.")

    students = StudentProfile.objects.select_related("user", "current_class", "current_term").filter(
        user__tenant=user.tenant,
        user__is_active=True,
    )
    scope_value = ""
    source_class = None
    source_term = None

    source_class_id = payload.get("source_class_id")
    if source_class_id not in (None, ""):
        source_class = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=source_class_id)
        students = students.filter(current_class=source_class)
        scope_value = _class_label(source_class)

    source_term_id = payload.get("source_term_id")
    if source_term_id not in (None, ""):
        source_term = get_object_or_404(_scope_to_user_tenant(Term.objects.select_related("academic_year"), user), id=source_term_id)
        students = students.filter(current_term=source_term)

    if scope == StudentClassPromotion.SCOPE_CLASS and not source_class:
        raise ValueError("Select the class you want to promote from.")

    if scope == StudentClassPromotion.SCOPE_DEPARTMENT:
        department = str(payload.get("source_department") or payload.get("scope_value") or "").strip()
        if not department:
            raise ValueError("Enter or select a department/section.")
        students = students.filter(current_class__section__iexact=department)
        scope_value = department

    if scope == StudentClassPromotion.SCOPE_LEVEL:
        level = str(payload.get("source_level") or payload.get("scope_value") or "").strip()
        if not level:
            raise ValueError("Enter an academic level to match.")
        students = students.filter(current_class__name__icontains=level)
        scope_value = level

    if scope == StudentClassPromotion.SCOPE_SESSION:
        if not source_term:
            raise ValueError("Select a current term/session for session-wide promotion.")
        scope_value = source_term.name

    return scope, scope_value, source_class, source_term, students.order_by("user__first_name", "user__last_name")


# Sentinel destination for the "Promote / Transfer To" dropdown. Graduating is
# a promotion out of the school rather than into another class, so it travels
# through the same preview/apply flow with no real Class on the other end.
PROMOTION_TARGET_ALUMNI = "alumni"


def _build_promotion_preview(user, payload):
    scope, scope_value, source_class, source_term, students_qs = _promotion_scope_students(user, payload)
    target_class_id = payload.get("target_class_id")
    if target_class_id in (None, ""):
        raise ValueError("Select the destination class.")

    to_alumni = str(target_class_id).strip().lower() == PROMOTION_TARGET_ALUMNI
    target_class = (
        None if to_alumni
        else get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=target_class_id)
    )

    target_term = None
    target_term_id = payload.get("target_term_id")
    if target_term_id not in (None, ""):
        target_term = get_object_or_404(_scope_to_user_tenant(Term.objects.select_related("academic_year"), user), id=target_term_id)
    else:
        target_term = _active_term(user)

    source_term = source_term or _active_term(user)
    source_year = source_term.academic_year if source_term and source_term.academic_year_id else _active_academic_year(user)
    target_year = target_term.academic_year if target_term and target_term.academic_year_id else source_year

    if source_class and target_class and source_class.id == target_class.id:
        raise ValueError("Source and destination class cannot be the same.")

    # Graduating has no destination class, so a repeat is detected by the
    # student already holding an alumni archive record rather than by a
    # duplicate promotion row.
    already_alumni = set()
    if to_alumni:
        from alumni.models import ArchivedStudentRecord

        already_alumni = set(
            ArchivedStudentRecord.objects.filter(
                tenant=user.tenant,
                source_student_id__in=students_qs.values_list("id", flat=True),
            ).values_list("source_student_id", flat=True)
        )
        existing = set()
    else:
        existing_qs = StudentClassPromotion.objects.filter(
            tenant=_tenant_for_model(StudentClassPromotion, user),
            student_id__in=students_qs.values_list("id", flat=True),
            to_class=target_class,
            from_term=source_term,
            to_term=target_term,
            from_academic_year=source_year,
            to_academic_year=target_year,
        )
        if source_class:
            existing_qs = existing_qs.filter(from_class=source_class)
        existing = set(existing_qs.values_list("student_id", flat=True))

    eligible = []
    blocked = []
    for student in students_qs[:1000]:
        reason = ""
        if to_alumni:
            if student.id in already_alumni:
                reason = "Already an alumnus"
        elif student.current_class_id == target_class.id:
            reason = "Already in destination class"
        elif student.id in existing:
            reason = "Already promoted for this class/session"

        item = {
            "id": str(student.id),
            "name": student.user.get_full_name(),
            "student_id": student.student_id,
            "email": student.user.email,
            "from_class_id": student.current_class_id,
            "from_class_name": _class_label(student.current_class) if student.current_class else "Unassigned",
            "to_class_id": None if to_alumni else target_class.id,
            "to_class_name": "Alumni" if to_alumni else _class_label(target_class),
            "current_term_id": student.current_term_id,
            "current_term_name": student.current_term.name if student.current_term else "",
        }
        if reason:
            blocked.append({**item, "reason": reason})
        else:
            eligible.append(item)

    return {
        "scope": scope,
        "scope_value": scope_value,
        "to_alumni": to_alumni,
        "source_class": _class_payload(source_class) if source_class else None,
        "target_class": None if to_alumni else _class_payload(target_class),
        "source_term": _term_payload(source_term),
        "target_term": _term_payload(target_term),
        "source_academic_year": _academic_year_payload(source_year),
        "target_academic_year": _academic_year_payload(target_year),
        "summary": {
            "matched_students": students_qs.count(),
            "eligible_students": len(eligible),
            "blocked_students": len(blocked),
            "already_in_target": len([item for item in blocked if item["reason"] == "Already in destination class"]),
            "duplicate_promotions": len(
                [
                    item for item in blocked
                    if item["reason"] in {"Already promoted for this class/session", "Already an alumnus"}
                ]
            ),
        },
        "target_label": "Alumni" if to_alumni else _class_label(target_class),
        "students": eligible[:100],
        "blocked_students": blocked[:100],
    }


def _teacher_assigned_classes(user):
    teacher_profile = TeacherProfile.objects.filter(user=user).prefetch_related("assigned_classes").first()
    if not teacher_profile:
        return Class.objects.none()
    return _scope_to_user_tenant(teacher_profile.assigned_classes.all(), user)


def _teacher_eligible_classes(user):
    """Classes a teacher can plan lessons or grade for: assigned to the
    teacher AND taking at least one subject the teacher teaches. A class an
    admin created without picking any subjects yet (Class.subjects empty) is
    treated as eligible by assignment alone rather than hidden - a strict AND
    would otherwise vanish it from every teacher until an admin backfills
    that class's subject list."""
    teacher_profile = TeacherProfile.objects.filter(user=user).prefetch_related("subjects", "assigned_classes").first()
    if not teacher_profile:
        return Class.objects.none()
    assigned = _scope_to_user_tenant(teacher_profile.assigned_classes.all(), user)
    subject_ids = list(teacher_profile.subjects.values_list("id", flat=True))
    if not subject_ids:
        return assigned
    return assigned.filter(Q(subjects__id__in=subject_ids) | Q(subjects__isnull=True)).distinct()


def _teacher_eligible_subjects(user, class_obj=None):
    """Subjects a teacher teaches, optionally narrowed to one class's own
    subject list (same empty-Class.subjects fallback as
    _teacher_eligible_classes)."""
    teacher_profile = TeacherProfile.objects.filter(user=user).prefetch_related("subjects").first()
    if not teacher_profile:
        return Subject.objects.none()
    subjects_qs = _scope_to_user_tenant(teacher_profile.subjects.all(), user)
    if class_obj is not None and class_obj.subjects.exists():
        subjects_qs = subjects_qs.filter(id__in=class_obj.subjects.values_list("id", flat=True))
    return subjects_qs


def _teacher_is_eligible_for_class_subject(user, class_obj, subject):
    """Authorization check for one (teacher, class, subject) combination -
    assigned to the class, teaches the subject, and (only when the class has
    any subjects configured at all) the subject is actually one of them."""
    teacher_profile = TeacherProfile.objects.filter(user=user).prefetch_related("subjects", "assigned_classes").first()
    if not teacher_profile:
        return False
    if not teacher_profile.assigned_classes.filter(id=class_obj.id).exists():
        return False
    if not teacher_profile.subjects.filter(id=subject.id).exists():
        return False
    if class_obj.subjects.exists() and not class_obj.subjects.filter(id=subject.id).exists():
        return False
    return True


def _class_scope_for_attendance_marking(user):
    """All classes in the school for an admin, or just a teacher's own
    assigned classes. Mirrors scanner_attendance_history's scoping, reused by
    teacher_class_students/teacher_mark_student_attendance so both the web
    Tap Attendance panel and the SchoolDom Scanner app work the same way for
    either role."""
    if user.role in ADMIN_ROLES:
        return _scope_to_user_tenant(Class.objects.all(), user)
    return _teacher_assigned_classes(user)


def _sync_teacher_hr_salary(teacher_profile, actor=None):
    if StaffProfile is None:
        return
    teacher_user = teacher_profile.user
    staff = StaffProfile.objects.filter(tenant=teacher_user.tenant, user=teacher_user).first()
    if not staff and teacher_user.email:
        # A staff record already exists under this email (e.g. from an earlier
        # non-teaching role) but was never linked to this user - link it rather
        # than creating a second, orphaned one.
        staff = StaffProfile.objects.filter(tenant=teacher_user.tenant, email__iexact=teacher_user.email).first()
        if staff and not staff.user_id:
            staff.user = teacher_user
            staff.save(update_fields=["user", "updated_at"])
    if not staff:
        # A teacher created by an admin never had an HR record at all until
        # they happened to visit their own staff self-service page (see
        # hr.views._self_staff_profile) - most never do, so they simply never
        # showed up in HR. Give every teacher one immediately on creation.
        from hr.views import create_teacher_staff_profile

        create_teacher_staff_profile(teacher_user, tenant=teacher_user.tenant, actor=actor)
        return
    update_fields = []
    if staff.base_salary != teacher_profile.monthly_salary:
        staff.base_salary = teacher_profile.monthly_salary
        update_fields.append("base_salary")
    if staff.staff_type != StaffProfile.TEACHING:
        staff.staff_type = StaffProfile.TEACHING
        update_fields.append("staff_type")
    if update_fields:
        staff.save(update_fields=sorted(set(update_fields + ["updated_at"])))


def _message_recipient_queryset_for_user(user):
    # In-app messaging is staff and students only - parents are never valid
    # senders or recipients here (they get SMS/notifications instead). Nor is
    # a scanner kiosk: Device.scanner_user gives every registered device its
    # own real, active, role="staff" User so a scan can authenticate like a
    # normal API caller (see device_fleet.views.register_device) - without
    # this exclusion those show up here as messageable "staff" named e.g.
    # "SCN-004 SchoolDom Scanner". The scanner_device exclusion alone misses
    # an orphaned scanner account whose Device row was deleted or never
    # committed (see Device._next_device_id's note on SET_NULL leaving the
    # User behind) - the email-domain exclusion catches those too, the same
    # fix facegate.fleet_views already applies for its own staff list.
    base = (
        User.objects.filter(tenant=user.tenant, is_active=True)
        .exclude(id=user.id)
        .exclude(role="parent")
        .exclude(scanner_device__isnull=False)
        .exclude(email__iendswith="@scanner.schooldom.internal")
    )
    role = getattr(user, "role", "")
    if role == "parent":
        return User.objects.none()
    if role == "student":
        allowed_roles = ["teacher", "school_admin", "principal", "super_admin"]
        if _is_non_k12_school(user):
            allowed_roles.append("student")
        return base.filter(role__in=allowed_roles)
    if role == "teacher":
        student_user_ids = StudentProfile.objects.filter(
            user__tenant=user.tenant,
            user__is_active=True,
        ).values_list("user_id", flat=True)
        return base.filter(Q(role__in=["school_admin", "principal", "super_admin"]) | Q(id__in=student_user_ids))
    return base


def _is_allowed_message_recipient(sender, recipient):
    if getattr(recipient, "role", "") == "parent":
        return False
    if _can_manage_school_settings(sender):
        return True
    return _message_recipient_queryset_for_user(sender).filter(id=recipient.id).exists()


def _normalize_sms_phone(value):
    digits = re.sub(r"\D+", "", str(value or ""))
    if not digits:
        return ""
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        return f"234{digits[1:]}"
    if len(digits) == 10:
        return f"234{digits}"
    return digits


def _guardian_sms_contacts_for_school(school):
    if not school:
        return []

    contacts = []
    seen = set()
    profiles = (
        StudentProfile.objects.select_related("user", "current_class")
        .filter(user__tenant=school, user__is_active=True)
        .order_by("user__first_name", "user__last_name", "student_id")
    )
    for profile in profiles:
        student_name = profile.user.get_full_name() or profile.student_id
        for slot, name_attr, phone_attr, relation_attr in (
            ("primary", "guardian_name", "guardian_phone", "guardian_relation"),
            ("secondary", "second_guardian_name", "second_guardian_phone", "second_guardian_relation"),
        ):
            phone = _normalize_sms_phone(getattr(profile, phone_attr, ""))
            if not phone or phone in seen:
                continue
            seen.add(phone)
            guardian_name = str(getattr(profile, name_attr, "") or "").strip()
            relation = str(getattr(profile, relation_attr, "") or "").strip()
            contacts.append(
                {
                    "id": f"{profile.id}:{slot}",
                    "name": guardian_name or relation or "Guardian",
                    "phone": phone,
                    "raw_phone": getattr(profile, phone_attr, "") or "",
                    "relation": relation,
                    "student_id": str(profile.id),
                    "student_code": profile.student_id,
                    "student_name": student_name,
                    "class_name": _class_label(profile.current_class) if profile.current_class else "Unassigned",
                    "source": slot,
                }
            )
    return contacts


def _kudisms_config_for_school(school):
    config = None
    if SMSConfiguration and school:
        try:
            config = getattr(school, "sms_config", None)
        except Exception:
            config = None

    token = (
        str(getattr(config, "api_key", "") or "").strip()
        or str(getattr(settings, "KUDISMS_TOKEN", "") or os.environ.get("KUDISMS_TOKEN", "")).strip()
    )
    sender_id = (
        str(getattr(config, "sender_id", "") or "").strip()
        or str(getattr(settings, "KUDISMS_SENDER_ID", "") or os.environ.get("KUDISMS_SENDER_ID", "")).strip()
        or "XCEL"
    )
    gateway = str(getattr(settings, "KUDISMS_GATEWAY", "") or os.environ.get("KUDISMS_GATEWAY", "") or "2").strip()
    is_active = bool(getattr(config, "is_active", False)) if config else bool(token)
    if config and getattr(config, "provider", "") and getattr(config, "provider", "") != "custom":
        is_active = False

    return {
        "token": token,
        "sender_id": sender_id,
        "gateway": gateway,
        "is_active": is_active,
    }


def _send_kudisms_bulk_sms(school, phone_numbers, message):
    config = _kudisms_config_for_school(school)
    if not config["token"] or not config["is_active"]:
        raise ValueError("Bulk SMS is not configured. Add a Custom SMS configuration with your KudiSMS token.")

    recipients = []
    seen = set()
    for phone in phone_numbers:
        normalized = _normalize_sms_phone(phone)
        if normalized and normalized not in seen:
            seen.add(normalized)
            recipients.append(normalized)

    if not recipients:
        raise ValueError("Add at least one valid guardian phone number.")

    response = requests.get(
        "https://my.kudisms.net/api/sms",
        params={
            "token": config["token"],
            "senderID": config["sender_id"],
            "recipients": ",".join(recipients),
            "message": message,
            "gateway": config["gateway"],
        },
        timeout=20,
    )
    if response.status_code >= 400:
        raise ValueError(f"KudiSMS rejected the request with status {response.status_code}.")

    return {
        "recipient_count": len(recipients),
        "recipients": recipients,
        "provider_response": response.text[:500],
        "sender_id": config["sender_id"],
    }


MESSAGE_ATTACHMENT_MAX_FILES = 5
MESSAGE_ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024


def _message_attachment_url(path, request=None):
    if not path:
        return ""
    try:
        url = default_storage.url(path)
    except Exception:
        media_url = getattr(settings, "MEDIA_URL", "/media/")
        url = f"{media_url.rstrip('/')}/{path.lstrip('/')}"
    return request.build_absolute_uri(url) if request else url


def _message_attachment_payload(item, request=None):
    if not isinstance(item, dict):
        return None
    payload = {
        "name": item.get("name") or item.get("filename") or "Attachment",
        "content_type": item.get("content_type") or "",
        "size": item.get("size") or 0,
        "url": item.get("url") or _message_attachment_url(item.get("path"), request=request),
    }
    return payload if payload["url"] else None


def _message_payload(message, request=None, viewer=None):
    viewer_id = getattr(viewer, "id", None)
    outgoing = viewer_id and message.sender_id == viewer_id
    attachments = [
        payload
        for payload in (_message_attachment_payload(item, request=request) for item in (message.attachments or []))
        if payload
    ]
    return {
        "id": str(message.id),
        "from": message.sender.get_full_name(),
        "from_name": message.sender.get_full_name(),
        "from_email": message.sender.email,
        "from_role": message.sender.role,
        "to": message.recipient.get_full_name(),
        "to_name": message.recipient.get_full_name(),
        "to_email": message.recipient.email,
        "to_role": message.recipient.role,
        "tenant_id": getattr(message, "tenant_id", None),
        "school_id": getattr(message, "tenant_id", None),
        "direction": "outgoing" if outgoing else "incoming",
        "subject": message.subject or "",
        "body": message.body,
        "attachments": attachments,
        "is_read": message.is_read,
        "created_at": message.created_at,
    }


def _tenant_notifications_for_user(user):
    if not Notification or not getattr(user, "tenant_id", None):
        return Notification.objects.none() if Notification else []
    return Notification.objects.filter(user=user, tenant=user.tenant)


def _ongoing_meeting_invites_for_user(user, now=None, limit=5):
    """Meeting-invite notifications still inside their meeting window for
    this user - lets a dashboard show "a meeting is ongoing, join now"
    without a separate meeting model: expires_at (set when the invite is
    created) is reused as the "still live" marker."""
    if not Notification or not getattr(user, "tenant_id", None):
        return []
    now = now or timezone.now()
    notifications = list(
        Notification.objects.filter(
            user=user,
            tenant=user.tenant,
            event_type="meeting_invite",
            action_url__isnull=False,
            expires_at__gte=now,
        )
        .exclude(action_url="")
        .order_by("-created_at")[:limit]
    )
    return [
        {
            "id": str(item.id),
            "title": item.title,
            "message": item.message,
            "meet_link": item.action_url,
            "started_at": item.created_at,
            "expires_at": item.expires_at,
        }
        for item in notifications
    ]


def _tenant_inbox_for_user(user):
    if not InAppMessage or not getattr(user, "tenant_id", None):
        return InAppMessage.objects.none() if InAppMessage else []
    return InAppMessage.objects.filter(recipient=user, tenant=user.tenant, deleted_by_recipient=False)


def _collect_message_attachments(request):
    uploaded_files = []
    for field_name in ("attachments", "attachment", "files"):
        uploaded_files.extend(request.FILES.getlist(field_name))
    if len(uploaded_files) > MESSAGE_ATTACHMENT_MAX_FILES:
        raise ValueError(f"You can attach up to {MESSAGE_ATTACHMENT_MAX_FILES} files per message.")

    attachments = []
    for uploaded_file in uploaded_files:
        if uploaded_file.size > MESSAGE_ATTACHMENT_MAX_BYTES:
            raise ValueError(f"{uploaded_file.name} is larger than 10 MB.")
        original_name = os.path.basename(uploaded_file.name or "attachment")
        saved_path = default_storage.save(
            f"message_attachments/{timezone.now():%Y/%m}/{uuid.uuid4().hex}_{original_name}",
            uploaded_file,
        )
        attachments.append(
            {
                "name": original_name,
                "path": saved_path,
                "url": _message_attachment_url(saved_path, request=request),
                "size": uploaded_file.size,
                "content_type": getattr(uploaded_file, "content_type", "") or "",
            }
        )
    return attachments


_MEET_LINK_RE = re.compile(r"^https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}$", re.IGNORECASE)


def _clean_meet_link(raw):
    """Validates an optional Google Meet room link for a meeting-invite
    message. Only a genuine meet.google.com room URL (the shape meet.new
    itself redirects to) is accepted - this becomes the attachment/
    Notification.action_url every recipient sees a "Join Meeting" button
    for, so anything looser here would let a sender point that button at
    an arbitrary site."""
    raw = str(raw or "").strip()
    if not raw:
        return "", ""
    if not _MEET_LINK_RE.match(raw):
        return "", "meet_link must be a real https://meet.google.com/xxx-xxxx-xxx link."
    return raw, ""


def _meet_link_attachment(meet_link):
    """A Meet link packaged as a message attachment dict - round-trips through
    _message_attachment_payload/_group_message_payload unchanged (they only
    ever read name/content_type/url), so the frontend gets a normal-looking
    attachment it can render as a distinct "Join Meeting" action by checking
    content_type, with no backend payload-shape changes needed."""
    return {"name": "Join Google Meet", "url": meet_link, "content_type": "meeting/google-meet"}


MEETING_WINDOW_MINUTES = 90


def _meeting_expiry(meet_link, now=None):
    """How long a meeting invite counts as "ongoing" on a dashboard. There's
    no signal for when a meet.new call actually ends, so this is a fixed
    window (one class period) from when the invite was sent; reuses
    Notification.expires_at rather than a separate meeting model."""
    if not meet_link:
        return None
    return (now or timezone.now()) + timedelta(minutes=MEETING_WINDOW_MINUTES)


def _notify_admins_of_meeting(host, title, message, meet_link, expires_at, exclude_user_ids=()):
    """Gives school admins visibility into meetings teachers/students start
    (oversight), and - since this reuses the same Notification row the
    recipient-side dashboard banner reads via _ongoing_meeting_invites_for_user
    - doubles as the admin's own "ongoing meeting" dashboard entry.
    exclude_user_ids lets a caller skip admins already notified some other
    way (e.g. an admin who is already a member of the group chat)."""
    if not Notification or not meet_link or not getattr(host, "tenant_id", None):
        return
    skip_ids = {host.id, *exclude_user_ids}
    admins = list(
        User.objects.filter(
            tenant_id=host.tenant_id,
            is_active=True,
            role__in=["school_admin", "principal", "super_admin"],
        ).exclude(id__in=skip_ids)
    )
    if not admins:
        return
    notifications = Notification.objects.bulk_create(
        [
            Notification(
                tenant_id=host.tenant_id,
                user=admin,
                title=title,
                message=message,
                notification_type="alert",
                priority=3,
                channel="in_app",
                is_delivered=True,
                delivered_at=timezone.now(),
                event_type="meeting_invite",
                action_url=meet_link,
                action_text="Join Meeting",
                deep_link="/messages",
                expires_at=expires_at,
            )
            for admin in admins
        ]
    )
    push_for_notifications(notifications)


def _group_student_candidates_queryset(user, class_id=None, search=None):
    """Active students in the admin's tenant eligible to be added to a group -
    any student, any class, no Non-K12 restriction (admin-managed groups are
    supervised, unlike freeform peer-to-peer messaging)."""
    qs = StudentProfile.objects.select_related("user", "current_class").filter(
        user__tenant=user.tenant, user__is_active=True
    )
    if class_id:
        qs = qs.filter(current_class_id=class_id)
    if search:
        needle = str(search).strip()
        qs = qs.filter(
            Q(user__first_name__icontains=needle)
            | Q(user__middle_name__icontains=needle)
            | Q(user__last_name__icontains=needle)
            | Q(student_id__icontains=needle)
            | Q(admission_number__icontains=needle)
        )
    return qs.order_by("user__first_name", "user__last_name")


def _student_option_payload(student_profile):
    return {
        "student_profile_id": str(student_profile.id),
        "user_id": str(student_profile.user_id),
        "name": student_profile.user.get_full_name(),
        "student_id": student_profile.student_id or student_profile.admission_number or "",
        "class_label": _class_label(student_profile.current_class) if student_profile.current_class_id else "",
    }


def _group_staff_candidates_queryset(user, search=None):
    """Active staff in the admin's tenant eligible to be added to a group -
    this is who the group member picker searches (teachers and other staff,
    not students - students are added automatically via their class)."""
    if not StaffProfile:
        return []
    qs = StaffProfile.objects.select_related("user").filter(
        tenant=user.tenant, user__isnull=False, user__is_active=True
    ).exclude(employment_status=StaffProfile.EXITED)
    if search:
        needle = str(search).strip()
        qs = qs.filter(
            Q(user__first_name__icontains=needle)
            | Q(user__middle_name__icontains=needle)
            | Q(user__last_name__icontains=needle)
            | Q(staff_code__icontains=needle)
            | Q(role__icontains=needle)
            | Q(department__icontains=needle)
        )
    return qs.order_by("user__first_name", "user__last_name")


def _staff_option_payload(staff_profile):
    return {
        "staff_profile_id": str(staff_profile.id),
        "user_id": str(staff_profile.user_id),
        "name": staff_profile.user.get_full_name(),
        "role": staff_profile.role or "",
        "department": staff_profile.department or "",
    }


def _group_message_payload(message, request=None, viewer=None):
    if not message:
        return None
    viewer_id = getattr(viewer, "id", None)
    attachments = [
        payload
        for payload in (_message_attachment_payload(item, request=request) for item in (message.attachments or []))
        if payload
    ]
    return {
        "id": str(message.id),
        "group_id": str(message.group_id),
        "sender_id": str(message.sender_id),
        "sender_name": message.sender.get_full_name(),
        "sender_email": message.sender.email,
        "outgoing": bool(viewer_id and message.sender_id == viewer_id),
        "body": message.body,
        "attachments": attachments,
        "is_announcement": message.is_announcement,
        "created_at": message.created_at,
    }


def _group_payload(group, viewer=None, request=None, include_messages=False, message_limit=100):
    memberships = list(group.memberships.select_related("user").all())
    membership = next((m for m in memberships if m.user_id == getattr(viewer, "id", None)), None)
    last_message = group.messages.order_by("-created_at").first()

    unread = 0
    if membership:
        unread_qs = group.messages.exclude(sender=viewer)
        if membership.last_read_at:
            unread_qs = unread_qs.filter(created_at__gt=membership.last_read_at)
        unread = unread_qs.count()

    payload = {
        "id": str(group.id),
        "name": group.name,
        "description": group.description,
        "school_class": str(group.school_class_id) if group.school_class_id else None,
        "class_label": _class_label(group.school_class) if group.school_class_id else "",
        "is_active": group.is_active,
        "status": "active" if group.is_active else "inactive",
        "created_by": group.created_by.get_full_name(),
        "created_by_id": str(group.created_by_id),
        "members": [
            {"id": str(m.user_id), "name": m.user.get_full_name(), "email": m.user.email}
            for m in memberships
        ],
        "member_count": len(memberships),
        "last_message": _group_message_payload(last_message, request=request, viewer=viewer) if last_message else None,
        "unread": unread,
        "created_at": group.created_at,
        "updated_at": group.updated_at,
    }
    if include_messages:
        messages_qs = group.messages.select_related("sender").order_by("created_at")[:message_limit]
        payload["messages"] = [_group_message_payload(m, request=request, viewer=viewer) for m in messages_qs]
    return payload


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def message_departments(request):
    """Distinct staff departments for this tenant - backs the department
    picker in the meeting-invite/messaging composer. Admin-only, same gate
    as the "department" send_message target itself."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response(
            {"success": False, "message": "Only administrators can view departments."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not StaffProfile:
        return Response({"success": True, "departments": []})

    departments = (
        StaffProfile.objects.filter(tenant=user.tenant)
        .exclude(department="")
        .exclude(employment_status=StaffProfile.EXITED)
        .values_list("department", flat=True)
        .distinct()
        .order_by("department")
    )
    return Response({"success": True, "departments": list(departments)})


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def message_groups(request):
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    user = request.user

    if request.method == "GET":
        if _can_manage_school_settings(user):
            # Admins manage every group in the tenant, not just ones they're a
            # member of - this same list backs both the Groups management
            # dropdown and the Groups tab in the chat UI.
            groups = MessageGroup.objects.filter(tenant=user.tenant).select_related("school_class", "created_by").order_by("-updated_at")
        else:
            groups = (
                MessageGroup.objects.filter(tenant=user.tenant, memberships__user=user, is_active=True)
                .select_related("school_class", "created_by")
                .distinct()
                .order_by("-updated_at")
            )
        return Response(
            {"success": True, "groups": [_group_payload(group, viewer=user, request=request) for group in groups]}
        )

    if not _can_manage_school_settings(user):
        return Response(
            {"success": False, "message": "Only administrators can create groups."},
            status=status.HTTP_403_FORBIDDEN,
        )

    description = str(request.data.get("description", "")).strip()
    school_class = None
    school_class_id = request.data.get("school_class_id") or request.data.get("class_id")
    if school_class_id:
        school_class = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=school_class_id)

    name = str(request.data.get("name", "")).strip()
    if not name:
        if school_class:
            name = _class_label(school_class)
        else:
            return Response({"success": False, "message": "A group name is required."}, status=status.HTTP_400_BAD_REQUEST)

    staff_user_ids = request.data.get("staff_user_ids") or request.data.get("user_ids") or []
    member_users = list(User.objects.filter(tenant=user.tenant, id__in=staff_user_ids, is_active=True))

    with db_transaction.atomic():
        group = MessageGroup.objects.create(
            tenant=user.tenant, name=name, description=description, school_class=school_class, created_by=user
        )
        if school_class:
            member_users += [
                sp.user
                for sp in _group_student_candidates_queryset(user, class_id=school_class.id)
                if sp.user not in member_users
            ]
        if member_users:
            MessageGroupMembership.objects.bulk_create(
                [MessageGroupMembership(group=group, user=member) for member in member_users]
            )

    return Response(
        {"success": True, "message": "Group created.", "group": _group_payload(group, viewer=user, request=request)},
        status=status.HTTP_201_CREATED,
    )


def _user_message_group_or_404(user, group_id):
    """Admins can access/manage any group in their tenant; everyone else
    (students, teachers) must be an actual member to view or chat in it."""
    if _can_manage_school_settings(user):
        return get_object_or_404(MessageGroup, id=group_id, tenant=user.tenant)
    return get_object_or_404(MessageGroup, id=group_id, tenant=user.tenant, memberships__user=user)


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def message_group_detail(request, group_id):
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    user = request.user
    group = _user_message_group_or_404(user, group_id)

    if request.method == "GET":
        return Response(
            {"success": True, "group": _group_payload(group, viewer=user, request=request, include_messages=True)}
        )

    if not _can_manage_school_settings(user):
        return Response(
            {"success": False, "message": "Only administrators can edit or delete groups."},
            status=status.HTTP_403_FORBIDDEN,
        )

    if request.method == "DELETE":
        group.delete()
        return Response({"success": True, "message": "Group deleted."})

    # PATCH - edit name/description/class, or archive/reactivate via is_active
    update_fields = []
    if "name" in request.data:
        name = str(request.data.get("name") or "").strip()
        if not name:
            return Response({"success": False, "message": "name cannot be blank."}, status=status.HTTP_400_BAD_REQUEST)
        group.name = name
        update_fields.append("name")
    if "description" in request.data:
        group.description = str(request.data.get("description") or "").strip()
        update_fields.append("description")
    if "school_class_id" in request.data or "class_id" in request.data:
        school_class_id = request.data.get("school_class_id") or request.data.get("class_id")
        group.school_class = (
            get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=school_class_id)
            if school_class_id
            else None
        )
        update_fields.append("school_class")
    if "is_active" in request.data:
        raw_active = request.data.get("is_active")
        group.is_active = raw_active if isinstance(raw_active, bool) else str(raw_active).strip().lower() in {"1", "true", "yes", "on"}
        update_fields.append("is_active")

    if update_fields:
        group.save(update_fields=update_fields + ["updated_at"])

    return Response(
        {"success": True, "message": "Group updated.", "group": _group_payload(group, viewer=user, request=request)}
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def send_group_message(request, group_id):
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    group = _user_message_group_or_404(request.user, group_id)
    body = str(request.data.get("body", "")).strip()
    is_announcement = str(request.data.get("is_announcement", "")).strip().lower() in {"1", "true", "yes", "on"}
    try:
        attachments = _collect_message_attachments(request)
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    meet_link, link_error = _clean_meet_link(request.data.get("meet_link"))
    if link_error:
        return Response({"success": False, "message": link_error}, status=status.HTTP_400_BAD_REQUEST)
    meeting_expires_at = _meeting_expiry(meet_link)
    if meet_link:
        attachments.append(_meet_link_attachment(meet_link))

    if not body and not attachments:
        return Response(
            {"success": False, "message": "Message body or attachment is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    message = GroupMessage.objects.create(
        group=group, sender=request.user, body=body, attachments=attachments, is_announcement=is_announcement
    )
    group.save(update_fields=["updated_at"])
    MessageGroupMembership.objects.filter(group=group, user=request.user).update(last_read_at=timezone.now())

    if Notification:
        notification_title = (
            f"Meeting invite in {group.name}" if meet_link
            else f"{'Announcement' if is_announcement else 'New message'} in {group.name}"
        )
        group_notifications = Notification.objects.bulk_create(
            [
                Notification(
                    tenant=request.user.tenant,
                    user_id=membership.user_id,
                    title=notification_title,
                    message=body or "Sent an attachment",
                    notification_type="alert" if meet_link else "info",
                    priority=3 if meet_link else 2,
                    channel="in_app",
                    is_delivered=True,
                    delivered_at=timezone.now(),
                    event_type="meeting_invite" if meet_link else "group_message_received",
                    reference_id=message.id,
                    reference_model="GroupMessage",
                    action_url=meet_link or None,
                    action_text="Join Meeting" if meet_link else None,
                    deep_link="/messages",
                    expires_at=meeting_expires_at,
                )
                for membership in group.memberships.exclude(user=request.user)
            ]
        )
        push_for_notifications(group_notifications)
        if meet_link:
            member_ids = group.memberships.values_list("user_id", flat=True)
            _notify_admins_of_meeting(
                request.user, notification_title, body or "Sent an attachment", meet_link,
                meeting_expires_at, exclude_user_ids=member_ids,
            )

    return Response(
        {
            "success": True,
            "message": "Message sent.",
            "group_message": _group_message_payload(message, request=request, viewer=request.user),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mark_group_read(request, group_id):
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    group = _user_message_group_or_404(request.user, group_id)
    MessageGroupMembership.objects.filter(group=group, user=request.user).update(last_read_at=timezone.now())
    return Response({"success": True, "message": "Group marked as read."})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def add_group_members(request, group_id):
    """Admin-only: add one or more staff (by user id) to a group. Students
    are added automatically via their class, not hand-picked here."""
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can manage group members."}, status=status.HTTP_403_FORBIDDEN)

    group = _user_message_group_or_404(user, group_id)

    staff_user_ids = request.data.get("staff_user_ids") or request.data.get("user_ids") or []
    if not staff_user_ids:
        return Response({"success": False, "message": "Select at least one staff member to add."}, status=status.HTTP_400_BAD_REQUEST)

    candidates = {
        str(u.id): u
        for u in User.objects.filter(tenant=user.tenant, id__in=staff_user_ids, is_active=True)
    }
    existing_member_ids = set(group.memberships.values_list("user_id", flat=True))
    to_add = [
        candidates[str(uid)] for uid in staff_user_ids
        if str(uid) in candidates and candidates[str(uid)].id not in existing_member_ids
    ]
    if not to_add:
        return Response({"success": False, "message": "No new eligible staff to add."}, status=status.HTTP_400_BAD_REQUEST)

    MessageGroupMembership.objects.bulk_create([MessageGroupMembership(group=group, user=member) for member in to_add])
    return Response(
        {
            "success": True,
            "message": f"Added {len(to_add)} member(s).",
            "group": _group_payload(group, viewer=user, request=request),
        }
    )


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def remove_group_member(request, group_id, user_id):
    """Admin-only: remove a single member from a group."""
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can manage group members."}, status=status.HTTP_403_FORBIDDEN)

    group = _user_message_group_or_404(user, group_id)
    MessageGroupMembership.objects.filter(group=group, user_id=user_id).delete()
    return Response(
        {"success": True, "message": "Member removed.", "group": _group_payload(group, viewer=user, request=request)}
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def add_group_class(request, group_id):
    """Admin-only: add every active student in a class to a group in one click."""
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can manage group members."}, status=status.HTTP_403_FORBIDDEN)

    group = _user_message_group_or_404(user, group_id)
    class_id = request.data.get("class_id")
    if not class_id:
        return Response({"success": False, "message": "class_id is required."}, status=status.HTTP_400_BAD_REQUEST)
    target_class = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)

    existing_member_ids = set(group.memberships.values_list("user_id", flat=True))
    to_add = [
        sp.user for sp in _group_student_candidates_queryset(user, class_id=target_class.id)
        if sp.user_id not in existing_member_ids
    ]
    if to_add:
        MessageGroupMembership.objects.bulk_create([MessageGroupMembership(group=group, user=member) for member in to_add])

    return Response(
        {
            "success": True,
            "message": f"Added {len(to_add)} student(s) from {_class_label(target_class)}.",
            "group": _group_payload(group, viewer=user, request=request),
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def group_student_options(request):
    """Admin-only: searchable student list for the group member picker."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can view this."}, status=status.HTTP_403_FORBIDDEN)

    class_id = request.query_params.get("class_id") or ""
    search = request.query_params.get("q") or ""
    students = _group_student_candidates_queryset(user, class_id=class_id or None, search=search or None)[:200]
    return Response({"success": True, "students": [_student_option_payload(sp) for sp in students]})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def group_staff_options(request):
    """Admin-only: searchable staff list for the group member picker."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can view this."}, status=status.HTTP_403_FORBIDDEN)

    search = request.query_params.get("q") or ""
    staff = _group_staff_candidates_queryset(user, search=search or None)[:200]
    return Response({"success": True, "staff": [_staff_option_payload(sp) for sp in staff]})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def leave_message_group(request, group_id):
    if not MessageGroup:
        return Response(
            {"success": False, "message": "Group messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    group = _user_message_group_or_404(request.user, group_id)
    MessageGroupMembership.objects.filter(group=group, user=request.user).delete()
    if not group.memberships.exists():
        group.delete()
    return Response({"success": True, "message": "You left the group."})


_DEFAULT_GRADE_SCALES = [
    # letter, min_percentage, max_percentage, remark, grade_point (5-point scale)
    ("A", 70, 100, "Excellent", 5),
    ("B", 60, 69.99, "Very good", 4),
    ("C", 50, 59.99, "Good", 3),
    ("D", 45, 49.99, "Fair", 2),
    ("E", 40, 44.99, "Pass", 1),
    ("F", 0, 39.99, "Needs improvement", 0),
]


GRADING_OFF_MESSAGE = "Grading is turned off for this school. Turn it on in School Settings to use grade scales."


def _grading_enabled_for_user(user):
    """False only for a Non K-12 school that turned grading off in School
    Settings (K-12 schools always grade)."""
    school = getattr(user, "tenant", None)
    return school.is_grading_enabled() if school else True


def _grading_enabled_for_legacy_tenant(tenant):
    """Same check for a tenants.Tenant - the model GradeScale hangs off - which
    is tied to its core.SchoolTenant only by slug == schema_name."""
    if not tenant:
        return True
    school = (
        SchoolTenant.objects.filter(schema_name__iexact=tenant.slug)
        .only("school_type", "grading_enabled")
        .first()
    )
    return school.is_grading_enabled() if school else True


def _seed_default_grade_scales(tenant_obj):
    if not tenant_obj:
        return
    for letter, min_value, max_value, remark, grade_point in _DEFAULT_GRADE_SCALES:
        GradeScale.objects.get_or_create(
            tenant=tenant_obj,
            letter=letter,
            defaults={
                "min_percentage": min_value,
                "max_percentage": max_value,
                "remark": remark,
                "grade_point": grade_point,
            },
        )


def _ensure_default_grade_scales(user):
    if not _grading_enabled_for_user(user):
        return GradeScale.objects.none()
    tenant_obj = _tenant_for_model(GradeScale, user)
    if not tenant_obj:
        return GradeScale.objects.none()
    _seed_default_grade_scales(tenant_obj)
    return GradeScale.objects.filter(tenant=tenant_obj, is_active=True)


def grade_scale_for_percentage(tenant, percentage):
    """Single source of truth for turning a percentage into a (letter, remark)
    using the tenant's admin-configured GradeScale, seeding sane defaults on
    first use. CBT results, quiz results, manual score entry, report cards,
    broadsheets, and transcripts must all resolve grades through this (or the
    user-based _grade_for_percentage wrapper below) so grading is consistent
    everywhere, instead of each place inventing its own boundaries.

    `tenant` must be a tenants.Tenant instance (GradeScale's actual FK target,
    via TenantAwareModel) - NOT a core.SchoolTenant / user.tenant. Callers
    that only have a user should call _grade_for_percentage(user, percentage)
    instead, which does that resolution via _tenant_for_model.

    A Non K-12 school that has switched grading off gets no letter and no
    remark - the same "" callers already handle when no band matches."""
    if not tenant:
        return "", ""
    if not _grading_enabled_for_legacy_tenant(tenant):
        return "", ""
    _seed_default_grade_scales(tenant)
    grade = GradeScale.objects.filter(
        tenant=tenant,
        is_active=True,
        min_percentage__lte=percentage,
        max_percentage__gte=percentage,
    ).order_by("-min_percentage").first()
    if not grade:
        return "", ""
    return grade.letter, grade.remark


def _grade_for_percentage(user, percentage):
    return grade_scale_for_percentage(_tenant_for_model(GradeScale, user), percentage)


def _can_manage_school_settings(user):
    return user.role in {"school_admin", "principal", "super_admin"}


def _normalize_school_code(raw_value):
    normalized = slugify(str(raw_value or "")).replace("-", "_")
    normalized = re.sub(r"[^a-z0-9_]", "_", normalized)
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    if not normalized:
        normalized = "school"
    if normalized[0].isdigit():
        normalized = f"sch_{normalized}"
    return normalized[:63]


def _unique_school_code_for_name(school, name):
    base = _normalize_school_code(name)
    candidate = base
    suffix = 1
    while (
        SchoolTenant.objects.filter(schema_name__iexact=candidate).exclude(id=school.id).exists()
        or Tenant.objects.filter(slug__iexact=candidate).exclude(slug__iexact=school.schema_name).exists()
    ):
        suffix += 1
        suffix_text = f"_{suffix}"
        candidate = f"{base[:63 - len(suffix_text)]}{suffix_text}"
    return candidate


def _unique_school_domain(schema_name, school):
    base = f"{schema_name}.school.local"
    candidate = base
    suffix = 1
    while Domain.objects.filter(domain__iexact=candidate).exclude(tenant=school).exists():
        suffix += 1
        candidate = f"{schema_name}-{suffix}.school.local"
    return candidate


def _random_school_identifier(prefix, school, exists):
    letters = school_code_letters(school)
    candidate = f"{prefix}{letters}{random_code_digits()}"
    while exists(candidate):
        candidate = f"{prefix}{letters}{random_code_digits()}"
    return candidate


def _regenerate_school_linked_codes(school):
    students = list(StudentProfile.objects.select_related("user").filter(user__tenant=school).order_by("created_at", "id"))
    teachers = list(TeacherProfile.objects.select_related("user").filter(user__tenant=school).order_by("created_at", "id"))
    staff_records = list(StaffProfile.objects.select_related("user", "tenant").filter(tenant=school).order_by("created_at", "id")) if StaffProfile is not None else []

    for index, student in enumerate(students, start=1):
        student.student_id = f"TMPST{index:06d}"
        student.save(update_fields=["student_id"])

    for index, teacher in enumerate(teachers, start=1):
        teacher.employee_id = f"TMPTC{index:06d}"
        teacher.save(update_fields=["employee_id"])

    for index, staff in enumerate(staff_records, start=1):
        staff.staff_code = f"TMPSF{index:06d}"
        staff.save(update_fields=["staff_code"])

    references = list(StudentPaymentReference.objects.select_related("student").filter(student__user__tenant=school).order_by("created_at", "id"))
    for index, reference in enumerate(references, start=1):
        reference.code = f"TMPRF{index:06d}"
        reference.save(update_fields=["code"])

    used_student_codes = set()
    student_codes_by_id = {}
    for student in students:
        student.student_id = _random_school_identifier(
            "ST",
            school,
            lambda value: value in used_student_codes or StudentProfile.objects.filter(student_id__iexact=value).exclude(id=student.id).exists(),
        )
        used_student_codes.add(student.student_id)
        student_codes_by_id[str(student.id)] = student.student_id
        student.save(update_fields=["student_id", "updated_at"])

    teacher_codes_by_user = {}
    used_teacher_codes = set()
    for teacher in teachers:
        teacher.employee_id = _random_school_identifier(
            "TC",
            school,
            lambda value: value in used_teacher_codes or TeacherProfile.objects.filter(employee_id__iexact=value).exclude(id=teacher.id).exists(),
        )
        used_teacher_codes.add(teacher.employee_id)
        teacher_codes_by_user[str(teacher.user_id)] = teacher.employee_id
        teacher.save(update_fields=["employee_id", "updated_at"])

    used_staff_codes = set()
    for staff in staff_records:
        linked_teacher_code = teacher_codes_by_user.get(str(staff.user_id))
        if staff.staff_type == StaffProfile.TEACHING and linked_teacher_code and linked_teacher_code not in used_staff_codes:
            next_code = linked_teacher_code
        else:
            prefix = "NS" if staff.staff_type == StaffProfile.NON_TEACHING else "TC"
            next_code = _random_school_identifier(
                prefix,
                school,
                lambda value: value in used_staff_codes or StaffProfile.objects.filter(tenant=school, staff_code__iexact=value).exclude(id=staff.id).exists(),
            )
        used_staff_codes.add(next_code)
        staff.staff_code = next_code
        staff.save(update_fields=["staff_code", "updated_at"])

    for reference in references:
        reference.code = student_codes_by_id.get(str(reference.student_id)) or StudentProfile.objects.get(id=reference.student_id).student_id
        reference.save(update_fields=["code", "updated_at"])

    return {
        "students": len(students),
        "teachers": len(teachers),
        "staff": len(staff_records),
        "payment_references": len(references),
    }


def _announcement_visible_to_user(announcement, user):
    role = getattr(user, "role", "")
    audience_type = str(getattr(announcement, "audience_type", "") or "all").strip().lower()

    if audience_type == "all":
        return True
    if audience_type == "students":
        return role == "student"
    if audience_type == "teachers":
        return role == "teacher"
    if audience_type == "parents":
        return role == "parent"
    if audience_type == "staff":
        return role in {"school_admin", "principal", "super_admin", "teacher"}
    if audience_type == "role":
        target_roles = announcement.target_roles if isinstance(announcement.target_roles, list) else []
        return role in target_roles

    return role in {"school_admin", "principal", "super_admin"}


def _visible_announcements_for_user(user, now=None):
    if not Announcement or not getattr(user, "tenant_id", None):
        return []

    current_time = now or timezone.now()
    base_queryset = (
        Announcement.objects.filter(
            tenant=user.tenant,
            is_published=True,
            publish_from__lte=current_time,
        )
        .filter(Q(publish_until__isnull=True) | Q(publish_until__gte=current_time))
        .order_by("-is_pinned", "-priority", "-publish_from")
    )
    return [item for item in base_queryset if _announcement_visible_to_user(item, user)]


def _build_unique_announcement_slug(title):
    base_slug = slugify(title) or "announcement"
    base_slug = base_slug[:220]
    timestamp = timezone.now().strftime("%Y%m%d%H%M%S%f")
    candidate = f"{base_slug}-{timestamp}"
    if len(candidate) > 250:
        candidate = candidate[:250]

    suffix = 1
    while Announcement and Announcement.objects.filter(slug=candidate).exists():
        numbered_suffix = f"{timestamp}-{suffix}"
        allowed_base = max(1, 250 - len(numbered_suffix) - 1)
        candidate = f"{base_slug[:allowed_base]}-{numbered_suffix}"
        suffix += 1

    return candidate


def _announcement_payload(item):
    return {
        "id": str(item.id),
        "title": item.title,
        "summary": item.summary or "",
        "content": item.content,
        "category": item.category,
        "priority": item.priority,
        "audience_type": item.audience_type,
        "is_published": item.is_published,
        "is_pinned": item.is_pinned,
        "publish_from": item.publish_from,
        "publish_until": item.publish_until,
        "author_name": item.author.get_full_name() if item.author else "",
        "created_at": item.created_at,
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def announcements_list(request):
    """Admin app's Announcements tab - unlike _visible_announcements_for_user
    (used by dashboards to show what's relevant to *that* viewer), an admin
    managing announcements needs to see everything they've published for
    their school, including unpublished/archived ones, not just what's
    currently visible."""
    user = request.user
    if not Announcement:
        return Response({"success": False, "message": "Announcements module is not available."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school administrators can manage announcements."}, status=status.HTTP_403_FORBIDDEN)
    if not user.tenant_id:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    items = Announcement.objects.filter(tenant=user.tenant).order_by("-is_pinned", "-publish_from")
    category = str(request.query_params.get("category") or "").strip().lower()
    if category in dict(Announcement.CATEGORY_CHOICES):
        items = items.filter(category=category)

    return Response({
        "success": True,
        "announcements": [_announcement_payload(item) for item in items.select_related("author")[:100]],
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def announcement_create(request):
    user = request.user
    if not Announcement:
        return Response({"success": False, "message": "Announcements module is not available."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school administrators can publish announcements."}, status=status.HTTP_403_FORBIDDEN)
    if not user.tenant_id:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    title = str(request.data.get("title") or "").strip()
    content = str(request.data.get("content") or "").strip()
    if not title or not content:
        return Response({"success": False, "message": "Title and content are required."}, status=status.HTTP_400_BAD_REQUEST)

    category = str(request.data.get("category") or "notice").strip().lower()
    if category not in dict(Announcement.CATEGORY_CHOICES):
        category = "notice"

    announcement = Announcement.objects.create(
        tenant=user.tenant,
        author=user,
        title=title[:200],
        slug=_build_unique_announcement_slug(title),
        summary=content[:500],
        content=content,
        category=category,
        audience_type="all",
        publish_from=timezone.now(),
        is_published=True,
    )
    return Response(
        {"success": True, "message": "Announcement published.", "announcement": _announcement_payload(announcement)},
        status=status.HTTP_201_CREATED,
    )


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def announcement_detail(request, announcement_id):
    user = request.user
    if not Announcement:
        return Response({"success": False, "message": "Announcements module is not available."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school administrators can manage announcements."}, status=status.HTTP_403_FORBIDDEN)

    announcement = get_object_or_404(Announcement, id=announcement_id, tenant=user.tenant)
    if request.method == "DELETE":
        announcement.delete()
        return Response({"success": True, "message": "Announcement deleted."})

    update_fields = []
    if "title" in request.data:
        title = str(request.data.get("title") or "").strip()
        if not title:
            return Response({"success": False, "message": "Title cannot be empty."}, status=status.HTTP_400_BAD_REQUEST)
        announcement.title = title[:200]
        update_fields.append("title")
    if "content" in request.data:
        content = str(request.data.get("content") or "").strip()
        if not content:
            return Response({"success": False, "message": "Content cannot be empty."}, status=status.HTTP_400_BAD_REQUEST)
        announcement.content = content
        announcement.summary = content[:500]
        update_fields.extend(["content", "summary"])
    if "category" in request.data:
        category = str(request.data.get("category") or "").strip().lower()
        if category in dict(Announcement.CATEGORY_CHOICES):
            announcement.category = category
            update_fields.append("category")
    if "is_published" in request.data:
        announcement.is_published = _to_bool(request.data.get("is_published"), default=announcement.is_published)
        update_fields.append("is_published")
    if update_fields:
        announcement.save(update_fields=update_fields + ["updated_at"])
    return Response({"success": True, "message": "Announcement updated.", "announcement": _announcement_payload(announcement)})


def _performance_status(value, low=50, mid=70, inverse=False):
    numeric = float(value or 0)
    if inverse:
        if numeric <= low:
            return "strong"
        if numeric <= mid:
            return "watch"
        return "weak"
    if numeric >= mid:
        return "strong"
    if numeric >= low:
        return "watch"
    return "weak"


def _department_bucket(subject_name="", subject_code=""):
    label = f"{subject_name} {subject_code}".lower()
    if any(item in label for item in ["math", "physics", "chem", "biology", "basic science", "agric", "computer", "ict"]):
        return "Sciences"
    if any(item in label for item in ["english", "literature", "language", "french", "yoruba", "igbo", "hausa"]):
        return "Languages"
    if any(item in label for item in ["account", "commerce", "economics", "business"]):
        return "Commercial"
    if any(item in label for item in ["government", "history", "civic", "social", "religion", "crs", "irs"]):
        return "Humanities"
    return "General Studies"


def _score_percentage(score):
    max_score = float(score.max_score or 0)
    if max_score <= 0:
        return 0
    return round((float(score.score or 0) / max_score) * 100, 1)


def _average(values):
    values = [float(item or 0) for item in values]
    if not values:
        return 0
    return round(sum(values) / len(values), 1)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def performance_heatmap_snapshot(request):
    user = request.user
    # Accountants can view analytics (added to their nav alongside SMS Wallet,
    # Student Directory and Settings) but never gain any of ADMIN_ROLES' other
    # powers - this is a local addition, not a change to that shared set.
    if user.role not in ADMIN_ROLES | {"accountant"}:
        return Response(
            {"success": False, "message": "Only school administrators can view performance analytics."},
            status=status.HTTP_403_FORBIDDEN,
        )

    school = _resolve_school_tenant_for_user(user, school_code=request.query_params.get("school_code"))
    if not school:
        return Response({"success": False, "message": "Could not resolve school tenant."}, status=status.HTTP_400_BAD_REQUEST)

    today = timezone.localdate()
    current_start = today - timedelta(days=13)
    previous_start = today - timedelta(days=27)
    month_start = today.replace(day=1)

    students_qs = User.objects.filter(role="student", tenant=school)
    scores_qs = (
        _scope_to_user_tenant(StudentSubjectScore.objects.select_related("subject", "class_group", "student"), user)
        .filter(student__user__tenant=school)
        .order_by("-updated_at")
    )
    scores = list(scores_qs[:2000])

    subjects = {}
    classes = {}
    departments = {}
    for item in scores:
        percentage = _score_percentage(item)
        subject_name = item.subject.name if item.subject else "General"
        subject_code = item.subject.code if item.subject else ""
        class_name = _class_label(item.class_group) if item.class_group else "Unassigned"
        subject_key = item.subject_id or subject_name
        class_key = item.class_group_id or class_name

        subjects.setdefault(subject_key, {"name": subject_name, "code": subject_code, "scores": [], "classes": set()})
        subjects[subject_key]["scores"].append(percentage)
        subjects[subject_key]["classes"].add(class_name)

        classes.setdefault(class_key, {"name": class_name, "scores": [], "subjects": set()})
        classes[class_key]["scores"].append(percentage)
        classes[class_key]["subjects"].add(subject_name)

        department = _department_bucket(subject_name, subject_code)
        departments.setdefault(department, {"name": department, "scores": [], "subjects": set()})
        departments[department]["scores"].append(percentage)
        departments[department]["subjects"].add(subject_name)

    weak_subjects = sorted(
        [
            {
                "name": item["name"],
                "code": item["code"],
                "average": _average(item["scores"]),
                "entries": len(item["scores"]),
                "class_count": len(item["classes"]),
                "status": _performance_status(_average(item["scores"])),
            }
            for item in subjects.values()
        ],
        key=lambda row: row["average"],
    )[:12]

    low_classes = sorted(
        [
            {
                "name": item["name"],
                "average": _average(item["scores"]),
                "entries": len(item["scores"]),
                "subject_count": len(item["subjects"]),
                "status": _performance_status(_average(item["scores"])),
            }
            for item in classes.values()
        ],
        key=lambda row: row["average"],
    )[:12]

    attendance_qs = (
        _scope_to_user_tenant(AttendanceRecord.objects.select_related("class_group", "student"), user)
        .filter(student__tenant=school, date__gte=previous_start)
    )
    attendance_by_class = {}
    present_statuses = {"present", "late"}
    for item in attendance_qs[:5000]:
        class_name = _class_label(item.class_group) if item.class_group else "Unassigned"
        bucket = attendance_by_class.setdefault(class_name, {"current_total": 0, "current_present": 0, "previous_total": 0, "previous_present": 0})
        is_present = str(item.status or "").lower() in present_statuses
        if item.date >= current_start:
            bucket["current_total"] += 1
            bucket["current_present"] += 1 if is_present else 0
        else:
            bucket["previous_total"] += 1
            bucket["previous_present"] += 1 if is_present else 0

    attendance_decline = []
    for class_name, item in attendance_by_class.items():
        current_rate = round((item["current_present"] / item["current_total"]) * 100, 1) if item["current_total"] else 0
        previous_rate = round((item["previous_present"] / item["previous_total"]) * 100, 1) if item["previous_total"] else current_rate
        decline = round(previous_rate - current_rate, 1)
        attendance_decline.append(
            {
                "class_name": class_name,
                "current_rate": current_rate,
                "previous_rate": previous_rate,
                "decline": decline,
                "status": _performance_status(current_rate),
            }
        )
    attendance_decline = sorted(attendance_decline, key=lambda row: (row["decline"], -row["current_rate"]), reverse=True)[:10]

    fees_qs = (
        SchoolFee.objects.select_related("student", "student__user", "student__current_class")
        .filter(student__user__tenant=school)
        .order_by("-created_at")[:1500]
    )
    fee_expected = Decimal("0")
    fee_paid = Decimal("0")
    fee_by_class = {}
    for fee in fees_qs:
        amount = Decimal(fee.amount or 0)
        paid = Decimal(fee_paid_amount(fee) or 0)
        fee_expected += amount
        fee_paid += paid
        class_name = _class_label(fee.student.current_class) if getattr(fee.student, "current_class", None) else "Unassigned"
        bucket = fee_by_class.setdefault(class_name, {"expected": Decimal("0"), "paid": Decimal("0")})
        bucket["expected"] += amount
        bucket["paid"] += paid
    collection_rate = round((float(fee_paid) / float(fee_expected)) * 100, 1) if fee_expected else 0
    fee_class_trends = []
    for class_name, item in fee_by_class.items():
        rate = round((float(item["paid"]) / float(item["expected"])) * 100, 1) if item["expected"] else 0
        fee_class_trends.append(
            {
                "class_name": class_name,
                "expected": float(item["expected"]),
                "paid": float(item["paid"]),
                "collection_rate": rate,
                "status": _performance_status(rate),
            }
        )
    fee_class_trends = sorted(fee_class_trends, key=lambda row: row["collection_rate"])[:10]

    monthly_transactions = [
        {
            "date": tx.created_at.date(),
            "amount": float(tx.amount or 0),
            "status": tx.status,
            "type": tx.tx_type,
        }
        for tx in Transaction.objects.filter(admin_wallet__tenant=school, created_at__date__gte=month_start).order_by("created_at")[:500]
    ]

    attempts_qs = (
        _scope_to_user_tenant(ExamAttempt.objects.select_related("exam", "exam__subject", "exam__class_group"), user)
        .filter(created_at__date__gte=month_start)
        .order_by("-created_at")
    )
    attempts = list(attempts_qs[:2000])
    exam_completion = _average([100 if item.is_submitted or item.is_completed else 0 for item in attempts])
    exam_average = _average([float(item.percentage or 0) for item in attempts if item.is_submitted or item.is_completed])
    exam_auto_rate = _average([100 if item.auto_submitted else 0 for item in attempts])
    exams_by_subject = {}
    for item in attempts:
        subject_name = item.exam.subject.name if item.exam and item.exam.subject else "General"
        bucket = exams_by_subject.setdefault(subject_name, {"scores": [], "attempts": 0, "auto": 0})
        bucket["attempts"] += 1
        bucket["auto"] += 1 if item.auto_submitted else 0
        if item.is_submitted or item.is_completed:
            bucket["scores"].append(float(item.percentage or 0))
    exam_subjects = sorted(
        [
            {
                "name": name,
                "average": _average(item["scores"]),
                "attempts": item["attempts"],
                "auto_submitted": item["auto"],
                "status": _performance_status(_average(item["scores"])),
            }
            for name, item in exams_by_subject.items()
        ],
        key=lambda row: row["average"],
    )[:10]

    department_rows = sorted(
        [
            {
                "name": item["name"],
                "average": _average(item["scores"]),
                "subject_count": len(item["subjects"]),
                "entries": len(item["scores"]),
                "status": _performance_status(_average(item["scores"])),
            }
            for item in departments.values()
        ],
        key=lambda row: row["average"],
    )

    risk_score = _average(
        [
            100 - _average([row["average"] for row in weak_subjects]) if weak_subjects else 0,
            100 - _average([row["average"] for row in low_classes]) if low_classes else 0,
            100 - _average([row["current_rate"] for row in attendance_decline]) if attendance_decline else 0,
            100 - collection_rate,
            100 - exam_average,
        ]
    )

    return Response(
        {
            "success": True,
            "generated_at": timezone.now(),
            "school": _school_payload(school, request),
            "summary": {
                "students": students_qs.count(),
                "score_entries": len(scores),
                "weak_subjects": sum(1 for item in weak_subjects if item["status"] == "weak"),
                "low_classes": sum(1 for item in low_classes if item["status"] == "weak"),
                "attendance_current": _average([row["current_rate"] for row in attendance_decline]),
                "fee_collection_rate": collection_rate,
                "exam_average": exam_average,
                "exam_completion": exam_completion,
                "exam_auto_submit_rate": exam_auto_rate,
                "risk_score": round(risk_score, 1),
                "risk_status": _performance_status(100 - risk_score),
            },
            "weak_subjects": weak_subjects,
            "low_classes": low_classes,
            "attendance_decline": attendance_decline,
            "fee_trends": {
                "expected": float(fee_expected),
                "paid": float(fee_paid),
                "collection_rate": collection_rate,
                "class_trends": fee_class_trends,
                "monthly_transactions": monthly_transactions,
            },
            "examination_statistics": {
                "attempts": len(attempts),
                "completion_rate": exam_completion,
                "average": exam_average,
                "auto_submit_rate": exam_auto_rate,
                "subjects": exam_subjects,
            },
            "departmental_performance": department_rows,
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def dashboard_snapshot(request):
    user = request.user
    now = timezone.now()
    seven_days_ago = now - timedelta(days=7)

    students_qs = User.objects.filter(role="student", tenant=user.tenant)
    active_students = students_qs.filter(is_active=True).count()
    new_students_7d = students_qs.filter(created_at__gte=seven_days_ago).count()

    classes_qs = _scope_to_user_tenant(Class.objects.all(), user)
    exams_qs = _scope_to_user_tenant(Exam.objects.all(), user)
    attempts_qs = _scope_to_user_tenant(ExamAttempt.objects.all(), user)
    announcements = _visible_announcements_for_user(user, now=now)

    upcoming_exams = exams_qs.filter(start_date__gte=now).count()
    pending_submissions = attempts_qs.filter(is_submitted=False).count()
    auto_submitted_exams = attempts_qs.filter(auto_submitted=True, is_submitted=True).count()
    unread_notifications = _tenant_notifications_for_user(user).filter(is_read=False).count() if Notification else 0

    recent_announcements = announcements[:3]
    recent_students = (
        StudentProfile.objects.select_related("user", "current_class")
        .filter(user__tenant=user.tenant)
        .order_by("-created_at")[:8]
    )

    finance_summary = None
    if user.role in ADMIN_ROLES:
        admin_wallet, _ = AdminWallet.objects.get_or_create(tenant=user.tenant)
        finance_summary = {
            "balance": admin_wallet.balance,
            "currency": admin_wallet.currency,
            "pending_fees": SchoolFee.objects.filter(
                student__user__tenant=user.tenant, status=SchoolFee.STATUS_PENDING
            ).count(),
            "overdue_fees": SchoolFee.objects.filter(
                student__user__tenant=user.tenant, status=SchoolFee.STATUS_OVERDUE
            ).count(),
        }

    prompt_qs = _scope_to_user_tenant(QuestionPrompt.objects.filter(is_active=True), user).order_by("-created_at")
    if user.role == "teacher":
        prompt_qs = prompt_qs.filter(created_by=user)
    prompt_qs = prompt_qs.select_related("class_group").prefetch_related(
        Prefetch(
            "responses",
            queryset=QuestionResponse.objects.select_related("student").order_by("-updated_at"),
            to_attr="ordered_responses",
        )
    )
    question_prompts_list = list(prompt_qs[:8])

    alerts = []
    try:
        from finance.models import ActivationCreditPool, TokenAllocation
        pool = ActivationCreditPool.objects.filter(tenant=user.tenant).first()
        if pool is not None and pool.balance <= 0:
            latest_expired = (
                TokenAllocation.objects.filter(
                    tenant=user.tenant, expires_at__isnull=False, expires_at__lt=timezone.localdate(),
                )
                .order_by("-expires_at")
                .first()
            )
            if latest_expired is not None:
                alerts.append({
                    "type": "token_allocation_expired",
                    "title": "Token allocation expired",
                    "message": (
                        f"Your token allocation ({latest_expired.credits} tokens) expired on "
                        f"{latest_expired.expires_at} and needs to be renewed."
                    ),
                    "expired_at": latest_expired.expires_at,
                })
    except Exception:
        pass

    try:
        from finance.services import get_or_create_sms_wallet, SMS_CREDITS_PER_MESSAGE
        sms_wallet = get_or_create_sms_wallet(user.tenant)
        if sms_wallet.balance < SMS_CREDITS_PER_MESSAGE:
            alerts.append({
                "type": "sms_wallet_dry",
                "title": "SMS wallet empty",
                "message": (
                    "Your SMS wallet is empty - gate/kiosk attendance scans that rely on it "
                    "will be refused until you top up."
                ),
            })
        elif sms_wallet.balance <= sms_wallet.low_balance_threshold:
            alerts.append({
                "type": "sms_wallet_low",
                "title": "SMS wallet running low",
                "message": f"Your SMS wallet has {sms_wallet.balance} credit(s) left. Top up soon to avoid interrupted attendance alerts.",
            })
    except Exception:
        pass

    term_transition = None
    if user.role in ADMIN_ROLES:
        # No confirmed Celery worker in production runs the nightly sweep
        # reliably (see academic/tasks.advance_terms) - checking here too
        # means the popup appears the moment an admin logs in after the
        # term ends, not whenever/if the sweep next happens to run.
        legacy_tenant = _tenant_for_model(Term, user)
        if legacy_tenant:
            try:
                check_and_advance_term_transition(legacy_tenant)
            except Exception:
                pass
        term_transition = _term_transition_payload(_pending_term_transition(user))

    from users.views import needs_phone_verification

    return Response(
        {
            "success": True,
            "school": _school_payload(user.tenant, request),
            "alerts": alerts,
            "term_transition": term_transition,
            "phone_verification_needed": needs_phone_verification(user),
            "metrics": {
                "active_students": active_students,
                "new_students_7d": new_students_7d,
                "classes": classes_qs.count(),
                "upcoming_exams": upcoming_exams,
                "pending_submissions": pending_submissions,
                "auto_submitted_exams": auto_submitted_exams,
                "unread_notifications": unread_notifications,
            },
            "announcements": [
                {
                    "id": str(item.id),
                    "title": item.title,
                    "priority": item.priority,
                    "published_at": item.publish_from,
                }
                for item in recent_announcements
            ],
            "finance": finance_summary,
            "recent_students": [
                {
                    "id": str(student.id),
                    "name": student.user.get_full_name(),
                    "email": student.user.email,
                    "student_id": student.student_id,
                    "class_name": _class_label(student.current_class) if student.current_class else "Unassigned",
                    "admission_date": student.admission_date,
                    "created_at": student.created_at,
                    "profile_picture": _profile_picture_url(request, student.user),
                }
                for student in recent_students
            ],
            "ongoing_meetings": _ongoing_meeting_invites_for_user(user, now=now),
            "activities_today": _activities_today_for_user(user),
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def term_transition_resolve(request):
    """Confirms the tenant's pending term transition, resolving it for
    every admin at that school (not just the one who clicked) - see
    TermTransitionState's docstring for why this is school-wide."""
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can resolve a term transition."},
            status=status.HTTP_403_FORBIDDEN,
        )

    state = _pending_term_transition(user)
    if not state:
        return Response({"success": True, "message": "No pending term transition."})

    state.is_resolved = True
    state.resolved_by = user
    state.resolved_at = timezone.now()
    state.save(update_fields=["is_resolved", "resolved_by", "resolved_at", "updated_at"])
    return Response({"success": True, "message": "Term transition confirmed."})


def _term_summary_payload(term, user):
    """Compact stats for one term - shared by the term-transition popup
    (the term that JUST ended) and the Settings page's persistent "Last
    Term Overview" (whichever past term an admin picks), so both read the
    same aggregations."""
    student_count = StudentProfile.objects.filter(user__tenant=user.tenant, current_term=term).count()
    if not student_count:
        # Non-K12/implicit-term schools (and any school that doesn't stamp
        # current_term per student) fall back to the whole tenant roster.
        student_count = StudentProfile.objects.filter(user__tenant=user.tenant).count()

    results_published = ResultBatch.objects.filter(tenant=term.tenant, term=term, status=ResultBatch.PUBLISHED).count()

    attendance_qs = AttendanceRecord.objects.filter(tenant=term.tenant, term=term)
    attendance_total = attendance_qs.count()
    attendance_present = attendance_qs.filter(status__in=["present", "late"]).count()
    attendance_percentage = round(attendance_present / attendance_total * 100, 1) if attendance_total else None

    from finance.models import SchoolFee
    fees_collected = SchoolFee.objects.filter(
        student__user__tenant=user.tenant, bill__term=term,
    ).aggregate(total=Sum("amount_paid"))["total"] or 0

    return {
        "term": {"id": term.id, "name": term.name, "start_date": term.start_date, "end_date": term.end_date},
        "summary": {
            "student_count": student_count,
            "results_published": results_published,
            "attendance_percentage": attendance_percentage,
            "fees_collected": fees_collected,
        },
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def term_transition_summary(request):
    """Compact stats for the term that just ended, for the transition
    popup - reuses existing aggregations rather than a new report."""
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can view this summary."},
            status=status.HTTP_403_FORBIDDEN,
        )

    state = _pending_term_transition(user)
    term = state.ended_term if state else None
    if not term:
        return Response({"success": False, "message": "No ended term to summarize."}, status=status.HTTP_400_BAD_REQUEST)

    return Response({"success": True, **_term_summary_payload(term, user)})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def account_phone_send_otp(request):
    """Authenticated counterpart to the login-flow phone OTP in users.views -
    used from Settings by an admin who is already signed in and just needs
    to add/confirm a phone number, not re-prove who they are. Also doubles
    as "resend": call it again with no body to get a fresh code on the
    phone already on file."""
    from users.views import (
        PHONE_OTP_EXPIRY_MINUTES,
        needs_phone_verification,
        normalize_phone_number,
        phone_otp_debug_payload,
        send_phone_otp,
    )

    user = request.user
    if not needs_phone_verification(user):
        return Response(
            {"success": False, "message": "Phone verification is not required for this account."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    raw_phone = request.data.get("phone")
    if raw_phone is not None:
        phone = str(raw_phone).strip()
        if not normalize_phone_number(phone).startswith("234"):
            return Response({"success": False, "message": "Enter a valid Nigerian phone number."}, status=status.HTTP_400_BAD_REQUEST)
        if user.phone != phone:
            user.phone = phone
            user.save(update_fields=["phone"])
    if not user.phone:
        return Response({"success": False, "message": "Add a phone number first."}, status=status.HTTP_400_BAD_REQUEST)

    try:
        challenge = send_phone_otp(user, purpose="settings")
    except Exception:
        logger.warning("Phone OTP send failed for %s via Settings.", user.email, exc_info=True)
        return Response(
            {"success": False, "message": "Could not send the verification code. Please try again shortly."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return Response({
        "success": True,
        "phone": user.phone,
        "phone_otp_challenge": challenge,
        "phone_otp_expires_in": PHONE_OTP_EXPIRY_MINUTES * 60,
        "message": "Enter the 6-digit code sent to your phone.",
        **phone_otp_debug_payload(user),
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def account_phone_verify_otp(request):
    from django.contrib.auth.hashers import check_password

    from users.views import PHONE_OTP_MAX_ATTEMPTS, clear_phone_otp, get_phone_otp_device

    user = request.user
    code = str(request.data.get("code") or "").strip()
    challenge = str(request.data.get("challenge") or "").strip()
    if not code or not challenge:
        return Response({"success": False, "message": "Code and challenge are required."}, status=status.HTTP_400_BAD_REQUEST)
    if not re.fullmatch(r"\d{6}", code):
        return Response({"success": False, "message": "Code must be 6 digits."}, status=status.HTTP_400_BAD_REQUEST)

    otp_user = get_phone_otp_device(user, challenge=challenge)
    if not otp_user:
        return Response(
            {"success": False, "message": "Verification code expired or invalid - request a new one."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    too_many_response = Response(
        {"success": False, "message": "Too many incorrect codes. Request a new one."},
        status=status.HTTP_429_TOO_MANY_REQUESTS,
    )
    if user.phone_otp_attempts >= PHONE_OTP_MAX_ATTEMPTS:
        return too_many_response
    if not user.phone_otp_hash or not check_password(code, user.phone_otp_hash):
        user.phone_otp_attempts += 1
        user.save(update_fields=["phone_otp_attempts"])
        remaining = max(PHONE_OTP_MAX_ATTEMPTS - user.phone_otp_attempts, 0)
        if remaining == 0:
            return too_many_response
        return Response(
            {"success": False, "message": f"Invalid code. {remaining} attempt(s) remaining."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    clear_phone_otp(user)
    return Response({"success": True, "message": "Phone verified."})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def past_terms_summary(request):
    """Settings page > Last Term Overview: every past (non-active) term for
    the school, newest first, so an admin can check a previous term's
    numbers any time - not just in the one-shot popup right when it ends.
    ?term_id picks one explicitly; otherwise the most recently ended term."""
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can view this summary."},
            status=status.HTTP_403_FORBIDDEN,
        )

    past_terms_qs = _scope_to_user_tenant(Term.objects.all(), user).filter(is_active=False).order_by("-end_date", "-start_date")
    past_terms = list(past_terms_qs[:50])

    term_id = request.query_params.get("term_id")
    term = None
    if term_id:
        term = next((item for item in past_terms if str(item.id) == str(term_id)), None)
    if not term:
        term = past_terms[0] if past_terms else None

    payload = {
        "success": True,
        "past_terms": [{"id": item.id, "name": item.name, "end_date": item.end_date} for item in past_terms],
        "term": None,
        "summary": None,
    }
    if term:
        payload.update(_term_summary_payload(term, user))
    return Response(payload)


def _public_admin_app_school(request):
    requested_code = str(request.GET.get("school_code") or "").strip()
    if requested_code:
        school = SchoolTenant.objects.filter(schema_name__iexact=requested_code, is_active=True).first()
        if school:
            return school
        return None

    host = request.get_host().split(":", 1)[0].lower()
    domain = Domain.objects.select_related("tenant").filter(domain__iexact=host).first()
    if domain and domain.tenant and domain.tenant.is_active:
        return domain.tenant

    return None


@api_view(["GET"])
@permission_classes([AllowAny])
def admin_desktop_bootstrap(request):
    school = _public_admin_app_school(request)
    now = timezone.now()
    legacy_tenant = None
    if school:
        legacy_tenant = (
            Tenant.objects.filter(slug__iexact=school.schema_name).first()
            or Tenant.objects.filter(slug__iexact=slugify(school.schema_name)).first()
            or Tenant.objects.filter(slug__iexact=slugify(school.name)).first()
            or Tenant.objects.filter(name__iexact=school.name).first()
        )
    tenant_filter = {"tenant": legacy_tenant} if legacy_tenant else None
    students_qs = User.objects.filter(role="student", tenant=school) if school else User.objects.none()
    student_profiles_qs = (
        StudentProfile.objects.select_related("user", "current_class", "current_term", "activation_credit")
        .filter(user__tenant=school if school else None)
        if school
        else StudentProfile.objects.none()
    )
    student_class_ids = student_profiles_qs.exclude(current_class__isnull=True).values_list("current_class_id", flat=True)
    classes_qs = (
        Class.objects.filter(Q(**tenant_filter) | Q(id__in=student_class_ids))
        if tenant_filter
        else Class.objects.filter(id__in=student_class_ids)
    ).distinct()
    exams_qs = Exam.objects.filter(**tenant_filter).select_related("subject", "class_group", "exam_type").prefetch_related("questions") if tenant_filter else Exam.objects.none()
    attempts_qs = ExamAttempt.objects.filter(**tenant_filter) if tenant_filter else ExamAttempt.objects.none()
    banks_qs = QuestionBank.objects.filter(**tenant_filter) if tenant_filter else QuestionBank.objects.none()
    token_pool = ActivationCreditPool.objects.filter(tenant=school).first() if school else None
    active_year = AcademicYear.objects.filter(tenant=legacy_tenant, is_active=True).order_by("-start_date").first() if legacy_tenant else None
    active_term = Term.objects.select_related("academic_year").filter(tenant=legacy_tenant, is_active=True).order_by("-start_date").first() if legacy_tenant else None
    active_credit_count = 0
    inactive_credit_count = 0
    desktop_students = []
    for profile in student_profiles_qs.order_by("user__first_name", "user__last_name", "student_id"):
        credit = getattr(profile, "activation_credit", None)
        has_login_credit = bool(getattr(credit, "has_login_credit", False))
        is_active = bool(profile.user.is_active and has_login_credit)
        if is_active:
            active_credit_count += 1
        else:
            inactive_credit_count += 1
        desktop_students.append(
            {
                "id": str(profile.id),
                "user_id": str(profile.user_id),
                "student_id": profile.student_id,
                "admission_number": profile.admission_number or "",
                "full_name": profile.user.get_full_name() or profile.user.email,
                "email": profile.user.email,
                "phone": profile.user.phone or "",
                "class_id": profile.current_class_id,
                "class_name": _class_label(profile.current_class) if profile.current_class else "Unassigned",
                "current_term_id": profile.current_term_id,
                "current_term_name": profile.current_term.name if profile.current_term else "",
                "admission_date": profile.admission_date,
                "profile_picture": _profile_picture_url(request, profile.user),
                "gender": profile.user.gender or "",
                "date_of_birth": profile.user.date_of_birth,
                "state_of_origin": profile.state_of_origin or "",
                "local_government": profile.local_government or "",
                "guardian_name": profile.guardian_name or "",
                "guardian_phone": profile.guardian_phone or "",
                "guardian_email": profile.guardian_email or "",
                "guardian_relation": profile.guardian_relation or "",
                "second_guardian_name": profile.second_guardian_name or "",
                "second_guardian_phone": profile.second_guardian_phone or "",
                "second_guardian_email": profile.second_guardian_email or "",
                "second_guardian_relation": profile.second_guardian_relation or "",
                "home_address": profile.home_address or "",
                "blood_group": profile.blood_group or "",
                "disability": profile.disability or "",
                "student_type": profile.student_type or "",
                "allergies": profile.allergies or "",
                "medical_conditions": profile.medical_conditions or "",
                "is_active": is_active,
                "user_is_active": profile.user.is_active,
                "activation": {
                    "has_login_credit": has_login_credit,
                    "active_until": getattr(credit, "active_until", None),
                    "credits_assigned": getattr(credit, "credits_assigned", 0) if credit else 0,
                    "inactive_since": getattr(credit, "inactive_since", None),
                    "excluded_from_auto_deductions": bool(getattr(credit, "is_excluded_from_auto_deductions", False)) if credit else False,
                },
            }
        )

    desktop_classes = [
        {
            "id": item.id,
            "name": _class_label(item),
            "raw_name": item.name,
            "section": getattr(item, "section", "") or "",
        }
        for item in classes_qs.order_by("name")
    ]

    desktop_exams = []
    for exam in exams_qs.order_by("-created_at")[:100]:
        desktop_exams.append(
            {
                "id": exam.id,
                "title": exam.title,
                "subject": exam.subject.name if exam.subject else "",
                "subject_id": exam.subject_id,
                "class_id": exam.class_group_id,
                "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
                "duration_minutes": exam.duration_minutes,
                "instructions": exam.instructions,
                "start_date": exam.start_date,
                "end_date": exam.end_date,
                "is_published": exam.is_published,
                "active_pin_count": exam.pins.filter(is_active=True).count(),
                "questions": [
                    {
                        "id": question.id,
                        "text": question.text,
                        "type": "multiple_choice" if question.question_type == "mcq" else question.question_type,
                        "options": question.options or [],
                        "marks": question.points,
                    }
                    for question in exam.questions.all()[:200]
                ],
            }
        )

    school_payload = _school_payload(school, request) if school else {
        "name": "SchoolDom",
        "school_code": "",
        "email": "",
        "phone": "",
        "address": "",
        "logo": "",
    }

    return Response(
        {
            "success": True,
            "school": school_payload,
            "server": {
                "online": True,
                "host": request.get_host(),
                "checked_at": now,
            },
            "downloads": {
                "student_cbt": request.build_absolute_uri("/app/download/student-cbt/"),
            },
            "academic_year": _academic_year_payload(active_year),
            "term": _term_payload(active_term),
            "dashboard": {
                "settings": {
                    "name": school_payload.get("name") or "SchoolDom",
                    "ip_address": request.get_host(),
                    "refresh_interval": "30 sec",
                },
                "content": {
                    "total": banks_qs.count() + Question.objects.filter(question_banks__in=banks_qs).distinct().count(),
                },
                "candidate": {
                    "total": students_qs.count(),
                    "class": classes_qs.count(),
                },
                "client": {
                    "total": 1,
                },
                "test": {
                    "total": exams_qs.count(),
                    "licensed": exams_qs.filter(is_published=True).count(),
                    "pending": attempts_qs.filter(is_submitted=False).count(),
                    "ongoing": attempts_qs.filter(is_submitted=False, end_time__gte=now).count(),
                    "submitted": attempts_qs.filter(is_submitted=True).count(),
                    "batch_count": ResultBatch.objects.filter(**tenant_filter).count() if tenant_filter else 0,
                },
            },
            "local_data": {
                "school": school_payload,
                "classes": desktop_classes,
                "students": desktop_students,
                "exams": desktop_exams,
                "activation_tokens": {
                    "balance": token_pool.balance if token_pool else 0,
                    "price_per_credit": str(token_pool.price_per_credit) if token_pool else "200.00",
                    "currency": token_pool.currency if token_pool else school_payload.get("currency", "NGN"),
                    "auto_assign_enabled": bool(token_pool.auto_assign_enabled) if token_pool else False,
                    "active_students": active_credit_count,
                    "inactive_students": inactive_credit_count,
                },
            },
        }
    )


@api_view(["GET"])
@authentication_classes([])
@permission_classes([AllowAny])
def admin_desktop_download(request):
    app_path = admin_app_installer_path()

    # When no proper installer exists locally (only a ZIP is present), redirect to the
    # GitHub release URL from settings so users always get a runnable Setup.exe.
    if app_path is None or app_path.suffix.lower() == ".zip":
        version_info = getattr(settings, "CBT_ADMIN_APP_VERSION", {})
        github_url = version_info.get("download_url", "")
        if github_url:
            return HttpResponseRedirect(github_url)
        if app_path is None:
            return Response(
                {
                    "success": False,
                    "message": "SchoolDom Admin installer is not available on this server yet.",
                },
                status=status.HTTP_404_NOT_FOUND,
            )
        # Serve ZIP with correct content-type so the browser doesn't try to run it
        response = FileResponse(
            app_path.open("rb"),
            as_attachment=True,
            filename=ADMIN_APP_FILENAME.replace(".exe", ".zip"),
            content_type="application/zip",
        )
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    response = FileResponse(
        app_path.open("rb"),
        as_attachment=True,
        filename=ADMIN_APP_FILENAME,
        content_type="application/vnd.microsoft.portable-executable",
    )
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def admin_desktop_support_tickets(request):
    school_code = str(request.data.get("school_code") or request.data.get("schoolCode") or "").strip()
    school = SchoolTenant.objects.filter(schema_name__iexact=school_code, is_active=True).first() if school_code else None
    if not school:
        return Response({"success": False, "message": "Select a valid school before sending support."}, status=status.HTTP_400_BAD_REQUEST)

    category = str(request.data.get("category") or "technical_issue").strip()
    allowed_categories = {value for value, _label in SupportTicket.CATEGORY_CHOICES}
    if category not in allowed_categories:
        category = "technical_issue"

    subject = str(request.data.get("subject") or "").strip()
    description = str(request.data.get("description") or request.data.get("message") or "").strip()
    requester_email = str(request.data.get("requester_email") or request.data.get("email") or school.email or "").strip()
    if len(subject) < 3:
        return Response({"success": False, "message": "Enter a support ticket subject."}, status=status.HTTP_400_BAD_REQUEST)
    if len(description) < 10:
        return Response({"success": False, "message": "Enter a brief description of the issue."}, status=status.HTTP_400_BAD_REQUEST)

    ticket = SupportTicket.objects.create(
        school=school,
        submitted_by=None,
        category=category,
        subject=subject[:180],
        description=description,
        requester_email=requester_email,
    )
    notified = _send_support_ticket_email(ticket, kind="created")
    if notified:
        now = timezone.now()
        ticket.support_notified_at = now
        ticket.requester_notified_at = now
        ticket.save(update_fields=["support_notified_at", "requester_notified_at"])

    return Response(
        {
            "success": True,
            "message": "Support ticket submitted.",
            "notified": notified,
            "ticket": _support_ticket_payload(ticket, request),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
def public_contact_email(request):
    recipient = _support_email()
    name = str(request.data.get("name") or request.data.get("full_name") or "").strip()
    email = str(request.data.get("email") or "").strip()
    message = str(request.data.get("message") or request.data.get("body") or "").strip()

    if len(name) < 2:
        return Response({"success": False, "message": "Enter your name."}, status=status.HTTP_400_BAD_REQUEST)
    if "@" not in email:
        return Response({"success": False, "message": "Enter a valid email address."}, status=status.HTTP_400_BAD_REQUEST)
    if len(message) < 10:
        return Response({"success": False, "message": "Enter a brief message."}, status=status.HTTP_400_BAD_REQUEST)

    subject = f"Schooldom contact from {name}"
    body = (
        f"Name: {name}\n"
        f"Email: {email}\n\n"
        f"{message}"
    )
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [recipient], fail_silently=False)
    except Exception:
        return Response(
            {"success": False, "message": "Could not send your message right now."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    return Response(
        {"success": True, "message": f"Message sent to {recipient}."},
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_dashboard(request):
    user = request.user
    if user.role != "student":
        return Response(
            {"success": False, "message": "Only student accounts can access this dashboard."},
            status=status.HTTP_403_FORBIDDEN,
        )

    school = _resolve_school_tenant_for_user(user)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    now = timezone.now()
    student_profile = StudentProfile.objects.select_related("current_class", "extra_curricular_activity_title").filter(user=user).first()
    active_term = _active_term(user)

    upcoming_exams_qs = _scope_to_user_tenant(
        Exam.objects.select_related("subject", "class_group"),
        user,
    ).filter(is_published=True, end_date__gte=now)
    enrolled_exam_ids = []
    if student_profile:
        enrolled_exam_ids = list(
            StudentEnrollment.objects.filter(school=school, student=student_profile)
            .values_list("exams__id", flat=True)
        )
        enrolled_exam_ids = [exam_id for exam_id in enrolled_exam_ids if exam_id]
    if student_profile and student_profile.current_class_id:
        upcoming_exams_qs = upcoming_exams_qs.filter(
            Q(class_group_id=student_profile.current_class_id)
            | Q(class_group__isnull=True)
            | Q(id__in=enrolled_exam_ids)
        )
    elif enrolled_exam_ids:
        upcoming_exams_qs = upcoming_exams_qs.filter(Q(class_group__isnull=True) | Q(id__in=enrolled_exam_ids))
    if student_profile:
        # A student's own edited subject list (electives added, class
        # subjects excluded - see StudentProfile.effective_subjects) always
        # wins over what the class offers: an exam for a subject this
        # student doesn't take shouldn't show just because the rest of
        # their class still takes it. An explicit enrollment (above) is a
        # deliberate override and bypasses this.
        effective_subject_ids = set(student_profile.effective_subjects().values_list("id", flat=True))
        upcoming_exams_qs = upcoming_exams_qs.filter(
            Q(subject__isnull=True) | Q(subject_id__in=effective_subject_ids) | Q(id__in=enrolled_exam_ids)
        )
    upcoming_exams_qs = upcoming_exams_qs.distinct()

    attempts_qs = _scope_to_user_tenant(
        ExamAttempt.objects.select_related("exam", "exam__subject", "exam__class_group"),
        user,
    ).filter(student=user)
    attempts_by_exam = {attempt.exam_id: attempt for attempt in attempts_qs}
    results_qs = attempts_qs.filter(Q(is_submitted=True) | Q(is_completed=True)).order_by("-updated_at", "-created_at")
    recent_result_attempts = list(results_qs[:10])

    inbox_qs = _tenant_inbox_for_user(user).order_by("-created_at") if InAppMessage else []
    unread_inbox = inbox_qs.filter(is_read=False).count() if InAppMessage else 0
    unread_notifications = _tenant_notifications_for_user(user).filter(is_read=False).count() if Notification else 0

    announcements = _visible_announcements_for_user(user, now=now)
    admin_contacts_qs = User.objects.filter(
        tenant=school,
        is_active=True,
        role__in=["school_admin", "principal", "super_admin"],
    ).order_by("first_name", "last_name", "email")
    teacher_contacts_qs = User.objects.filter(
        tenant=school,
        is_active=True,
        role="teacher",
    ).order_by("first_name", "last_name", "email")
    message_recipients_qs = (admin_contacts_qs | teacher_contacts_qs).distinct().order_by("first_name", "last_name", "email")

    student_class = student_profile.current_class if student_profile else None
    today_date = timezone.localdate()
    attendance_today = AttendanceRecord.objects.filter(student=user, date=today_date).first()
    attendance_history = list(
        AttendanceRecord.objects.filter(student=user).order_by("-date")[:5]
    )

    question_prompt_qs = _scope_to_user_tenant(
        QuestionPrompt.objects.filter(is_active=True),
        user,
    )
    if student_class:
        question_prompt_qs = question_prompt_qs.filter(
            Q(class_group=student_class) | Q(class_group__isnull=True)
        )
    else:
        question_prompt_qs = question_prompt_qs.filter(class_group__isnull=True)
    question_prompt_list = list(question_prompt_qs.order_by("-created_at")[:8])
    prompt_ids = [prompt.id for prompt in question_prompt_list]
    response_map = {
        response.prompt_id: response
        for response in QuestionResponse.objects.filter(student=user, prompt_id__in=prompt_ids)
    }

    wallet = Wallet.objects.filter(user=user).first()
    wallet_data = None
    wallet_transactions = []
    wallet_fees = []
    payment_reference_data = None
    payment_instructions = {}
    if student_profile:
        if not wallet:
            wallet = ensure_student_wallet(user)
        # Sync before sweeping so a credit balance is applied to any
        # newly-due fee (e.g. a new term's) in this same request, matching
        # the Fees screen's own sync-then-sweep order (finance/views.py).
        sync_student_class_fees(student_profile, actor=user)
        process_due_fees(student_profile, actor=user)
        payment_reference = get_or_create_student_payment_reference(student_profile)
        admin_wallet = AdminWallet.objects.filter(tenant=user.tenant).first()
        payment_reference_data = {"code": payment_reference.code}
        # Check if any of the student's parents has an assigned virtual account
        parent_virtual_account = None
        try:
            from finance.models import ParentVirtualAccount
            parent_vac = ParentVirtualAccount.objects.filter(
                parent__parent_profile__children=student_profile,
                is_active=True,
            ).select_related("parent").first()
            if parent_vac:
                parent_virtual_account = {
                    "account_number": parent_vac.account_number,
                    "bank_name": parent_vac.bank_name,
                    "account_name": parent_vac.account_name,
                    "provider": parent_vac.provider,
                }
        except Exception:
            pass

        # Prefer the school's Kuda dedicated virtual account (has a real
        # bank name string) over the manually-entered bank account (which
        # only stores a routing bank_code, not a human-readable bank name).
        settlement_account_number = ""
        settlement_account_name = ""
        settlement_bank_name = ""
        if admin_wallet:
            if admin_wallet.kuda_virtual_account_number:
                settlement_account_number = admin_wallet.kuda_virtual_account_number
                settlement_account_name = admin_wallet.kuda_virtual_account_name
                settlement_bank_name = admin_wallet.kuda_virtual_account_bank_name
            elif admin_wallet.bank_account_number:
                settlement_account_number = admin_wallet.bank_account_number
                settlement_account_name = admin_wallet.bank_account_name
                settlement_bank_name = admin_wallet.bank_code

        payment_instructions = {
            "bank_account_name": settlement_account_name,
            "bank_account_number": settlement_account_number,
            "bank_name": settlement_bank_name,
            "bank_code": admin_wallet.bank_code if admin_wallet else "",
            "reference_code": payment_reference.code,
            "narration": f"School fees {payment_reference.code}",
            "parent_virtual_account": parent_virtual_account,
        }
        wallet = Wallet.objects.prefetch_related("transactions").get(pk=wallet.pk)
        wallet_data = {
            "balance": wallet.balance,
            "currency": wallet.currency,
            "is_locked": wallet.is_locked,
            "id": str(wallet.id),
        }
        # Paystack split/DVA payments (paid by a parent's virtual account) never
        # attach to this wallet FK - they're only linked via FeeAllocation
        # against this student's fees, so pull those in too.
        split_tx_ids = FeeAllocation.objects.filter(fee__student=student_profile).values_list("transaction_id", flat=True)
        recent_transactions = Transaction.objects.filter(
            Q(wallet=wallet) | Q(id__in=split_tx_ids)
        ).order_by("-created_at")[:12]
        wallet_transactions = [
            {
                "id": str(tx.id),
                "amount": tx.amount,
                "currency": tx.currency,
                "status": tx.status,
                "type": tx.tx_type,
                "reference": tx.reference,
                "narration": tx.narration,
                "created_at": tx.created_at,
            }
            for tx in recent_transactions
        ]
        wallet_fees = [
            _school_fee_payload(fee)
            for fee in SchoolFee.objects.filter(student=student_profile)
            .select_related("bill")
            .prefetch_related("bill__items")
            .order_by("due_date")[:12]
        ]
    id_card_generated_at = student_profile.id_card_generated_at if student_profile else None
    id_card_viewed_at = student_profile.id_card_viewed_at if student_profile else None
    id_card_is_new = bool(
        id_card_generated_at
        and (
            not id_card_viewed_at
            or id_card_generated_at > id_card_viewed_at
        )
    )

    upcoming_exams = []
    for exam in upcoming_exams_qs.order_by("start_date")[:8]:
        attempt = attempts_by_exam.get(exam.id)
        upcoming_exams.append(
            {
                "id": exam.id,
                "title": exam.title,
                "subject": exam.subject.name if exam.subject else "General",
                "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
                "start_date": exam.start_date,
                "end_date": exam.end_date,
                "duration_minutes": exam.duration_minutes,
                "can_start": exam.start_date <= now <= exam.end_date,
                "is_published": exam.is_published,
                "is_submitted": bool(attempt.is_submitted) if attempt else False,
                "is_completed": bool(attempt.is_completed) if attempt else False,
            }
        )

    subject_ids = set()
    if student_profile:
        subject_ids.update(
            StudentSubjectScore.objects.filter(student=student_profile, subject__isnull=False).values_list(
                "subject_id", flat=True
            )
        )
        enrollments = (
            StudentEnrollment.objects.filter(school=school, student=student_profile)
            .prefetch_related("exams__subject")
            .order_by("-created_at")
        )
        for enrollment in enrollments[:10]:
            subject_ids.update(exam.subject_id for exam in enrollment.exams.all() if exam.subject_id)

    subject_ids.update(upcoming_exams_qs.filter(subject__isnull=False).values_list("subject_id", flat=True))
    subject_ids.update(
        attempts_qs.filter(exam__subject__isnull=False).values_list("exam__subject_id", flat=True)
    )
    if student_profile:
        subject_ids.update(student_profile.effective_subjects().values_list("id", flat=True))
    if not subject_ids and student_class:
        subject_ids.update(
            _scope_to_user_tenant(Exam.objects.filter(subject__isnull=False), user)
            .filter(Q(class_group=student_class) | Q(class_group__isnull=True))
            .values_list("subject_id", flat=True)
        )

    subjects = [
        {"id": subject.id, "name": subject.name, "code": subject.code}
        for subject in _scope_to_user_tenant(Subject.objects.filter(id__in=subject_ids), user).order_by("name", "code")
    ]

    daily_quiz = {
        "daily_date": today_date,
        "completed_today": 0,
        "total_subjects": len(subjects),
        "available_today": len(subjects),
        "average_percentage": 0,
        "best_percentage": 0,
        "streak_days": 0,
        "recent": [],
    }
    try:
        from quizzes.models import PersonalQuizAttempt

        personal_attempts = list(
            PersonalQuizAttempt.objects.filter(student=user, is_submitted=True)
            .select_related("subject", "class_group")
            .order_by("-submitted_at")[:100]
        )
        today_attempts = [attempt for attempt in personal_attempts if attempt.daily_date == today_date]
        percentages = [
            round((attempt.score / max(attempt.total_points, 1)) * 100, 1)
            for attempt in personal_attempts
            if attempt.total_points
        ]
        date_set = {attempt.daily_date for attempt in personal_attempts if attempt.daily_date}
        streak = 0
        cursor_date = today_date
        while cursor_date in date_set:
            streak += 1
            cursor_date = cursor_date - timedelta(days=1)
        daily_quiz = {
            "daily_date": today_date,
            "completed_today": len(today_attempts),
            "total_subjects": len(subjects),
            "available_today": max(len(subjects) - len(today_attempts), 0),
            "average_percentage": round(sum(percentages) / len(percentages), 1) if percentages else 0,
            "best_percentage": max(percentages, default=0),
            "streak_days": streak,
            "recent": [
                {
                    "id": attempt.id,
                    "subject": attempt.subject.name if attempt.subject else "Personal Quiz",
                    "score": attempt.score,
                    "total_points": attempt.total_points,
                    "percentage": round((attempt.score / max(attempt.total_points, 1)) * 100, 1) if attempt.total_points else 0,
                    "submitted_at": attempt.submitted_at,
                    "auto_submitted": attempt.auto_submitted,
                }
                for attempt in personal_attempts[:5]
            ],
        }
    except Exception:
        pass

    recent_results = []
    for attempt in recent_result_attempts:
        exam = attempt.exam
        if not exam:
            continue

        # Deliberately no score/percentage/grade here - students never see
        # their own CBT result, only that it was submitted/completed.
        recent_results.append(
            {
                "id": str(attempt.id),
                "exam_id": exam.id,
                "exam_title": exam.title,
                "subject": exam.subject.name if exam.subject else "General",
                "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
                "status": "Completed" if attempt.is_completed else "Submitted",
                "is_submitted": attempt.is_submitted,
                "is_completed": attempt.is_completed,
                "exam_start_date": exam.start_date,
                "updated_at": attempt.updated_at,
            }
        )

    return Response(
        {
            "success": True,
            "school": _school_payload(school, request),
            "student": {
                "name": user.get_full_name(),
                "email": user.email,
                "phone": user.phone,
                "gender": user.gender or "",
                "date_of_birth": user.date_of_birth,
                "student_id": student_profile.student_id if student_profile else "",
                "admission_number": student_profile.student_id if student_profile else "",
                "admission_date": student_profile.admission_date if student_profile else None,
                "class_name": _class_label(student_profile.current_class) if student_profile and student_profile.current_class else "Unassigned",
                "term": active_term.name if active_term else "",
                "profile_picture": _profile_picture_url(request, user),
                "state_of_origin": student_profile.state_of_origin if student_profile else "",
                "local_government": student_profile.local_government if student_profile else "",
                "guardian_name": student_profile.guardian_name if student_profile else "",
                "guardian_phone": student_profile.guardian_phone if student_profile else "",
                "guardian_email": student_profile.guardian_email if student_profile else "",
                "guardian_relation": student_profile.guardian_relation if student_profile else "",
                "second_guardian_name": student_profile.second_guardian_name if student_profile else "",
                "second_guardian_phone": student_profile.second_guardian_phone if student_profile else "",
                "second_guardian_email": student_profile.second_guardian_email if student_profile else "",
                "second_guardian_relation": student_profile.second_guardian_relation if student_profile else "",
                "student_type": student_profile.student_type if student_profile else "",
                "extra_curricular_activity_title": student_profile.extra_curricular_activity_title.name if student_profile and student_profile.extra_curricular_activity_title else "",
                "extra_curricular_activity_stars": float(student_profile.extra_curricular_activity_title.star_rating) if student_profile and student_profile.extra_curricular_activity_title else None,
                "extra_curricular_activity_star_label": _student_activity_title_payload(student_profile.extra_curricular_activity_title)["star_label"] if student_profile and student_profile.extra_curricular_activity_title else "",
                "blood_group": student_profile.blood_group if student_profile else "",
                "disability": student_profile.disability if student_profile else "",
                "home_address": student_profile.home_address if student_profile else "",
            },
            "active_term": _term_payload(active_term),
            "metrics": {
                "upcoming_exams": upcoming_exams_qs.count(),
                "completed_exams": attempts_qs.filter(is_completed=True).count(),
                "pending_submissions": attempts_qs.filter(is_submitted=False).count(),
                "unread_inbox": unread_inbox,
                "unread_notifications": unread_notifications,
                "available_results": results_qs.count(),
                "attendance_marked_today": bool(attendance_today),
                "subjects_offered": len(subjects),
                "new_id_card": id_card_is_new,
            },
            "id_card": {
                "available": bool(student_profile),
                "is_new": id_card_is_new,
                "generated_at": id_card_generated_at,
                "viewed_at": id_card_viewed_at,
            },
            "upcoming_exams": upcoming_exams,
            "subjects": subjects,
            "daily_personal_quiz": daily_quiz,
            "announcements": [
                {
                    "id": str(item.id),
                    "title": item.title,
                    "priority": item.priority,
                    "published_at": item.publish_from,
                }
                for item in announcements[:4]
            ],
            "wallet": wallet_data,
            "payment_reference": payment_reference_data,
            "payment_instructions": payment_instructions,
            "transactions": wallet_transactions,
            "fees": wallet_fees,
            "attendance": {
                "class_name": _class_label(student_class) if student_class else "Unassigned",
                "today": {
                    "status": attendance_today.status,
                    "date": attendance_today.date,
                    "noted_by": attendance_today.noted_by.get_full_name() if attendance_today.noted_by else None,
                }
                if attendance_today
                else None,
                "history": [
                    {
                        "date": record.date,
                        "status": record.status,
                        "class_name": _class_label(record.class_group) if record.class_group else "Unassigned",
                        "noted_by": record.noted_by.get_full_name() if record.noted_by else None,
                    }
                    for record in attendance_history
                ],
            },
            "question_prompts": [
                {
                    "id": str(prompt.id),
                    "title": prompt.title,
                    "body": prompt.body,
                    "class_name": _class_label(prompt.class_group) if prompt.class_group else "General",
                    "due_date": prompt.due_date,
                    "created_at": prompt.created_at,
                    "is_active": prompt.is_active,
                    "response_text": response_map.get(prompt.id).response_text if response_map.get(prompt.id) else "",
                    "response_updated_at": response_map.get(prompt.id).updated_at if response_map.get(prompt.id) else None,
                    "is_answered": prompt.id in response_map,
                }
                for prompt in question_prompt_list
            ],
            "inbox": [
                _message_payload(item, request=request, viewer=user)
                for item in inbox_qs[:12]
            ],
            "recent_results": recent_results,
            "admin_contacts": [
                {
                    "id": str(item.id),
                    "name": item.get_full_name(),
                    "email": item.email,
                    "role": item.role,
                    "profile_picture": _profile_picture_url(request, item),
                }
                for item in admin_contacts_qs[:10]
            ],
            "recipients": [
                {
                    "id": str(item.id),
                    "name": item.get_full_name(),
                    "email": item.email,
                    "role": item.role,
                    "profile_picture": _profile_picture_url(request, item),
                }
                for item in message_recipients_qs[:100]
            ],
            "ongoing_meetings": _ongoing_meeting_invites_for_user(user, now=now),
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mark_attendance(request):
    return Response(
        {"success": False, "message": "Students cannot mark their own attendance. A teacher must mark attendance."},
        status=status.HTTP_403_FORBIDDEN,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def student_qr_mark_attendance(request):
    user = request.user
    if user.role != "student":
        return Response(
            {"success": False, "message": "Only student accounts can scan student attendance QR codes."},
            status=status.HTTP_403_FORBIDDEN,
        )

    school = _resolve_school_tenant_for_user(user)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not _is_non_k12_school(user):
        return Response(
            {"success": False, "message": "Student QR attendance is only enabled for non K-12 schools."},
            status=status.HTTP_403_FORBIDDEN,
        )

    token = _qr_token_from_request(request)
    if not token:
        return Response(
            {"success": False, "message": "Scan a valid school attendance QR code."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    qr_code = AttendanceQRCode.verify_token(token)
    if not qr_code or qr_code.tenant_id != school.id:
        return Response(
            {"success": False, "message": "This QR code does not belong to your school."},
            status=status.HTTP_401_UNAUTHORIZED,
        )

    student_profile = StudentProfile.objects.select_related("current_class").filter(user=user).first()
    if not student_profile:
        return Response(
            {"success": False, "message": "Your student profile is not ready for attendance."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        location = _attendance_location_payload(request, require_location=False)
    except ValueError as exc:
        return Response(
            {"success": False, "message": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant_obj = _tenant_for_model(AttendanceRecord, user)
    if not tenant_obj:
        return Response(
            {"success": False, "message": "Unable to resolve school attendance records."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    today = timezone.localdate()
    try:
        attendance, action, message = _record_attendance_clock(
            student_user=user,
            student_profile=student_profile,
            tenant_obj=tenant_obj,
            actor=user,
            location=location,
            attendance_date=today,
            requested_action=request.data.get("action"),
            school_name=school.name,
            school=school,
        )
    except AttendanceClockError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    return Response(
        {
            "success": True,
            "message": message,
            "action": action,
            "attendance": {
                "status": attendance.status,
                "date": attendance.date,
                "class_name": _class_label(attendance.class_group) if attendance.class_group else "Unassigned",
                "noted_by": attendance.noted_by.get_full_name() if attendance.noted_by else None,
                **_attendance_clock_payload(attendance),
            },
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_attendance_list(request):
    user = request.user
    if not _can_manage_school_settings(user):
        return Response(
            {"success": False, "message": "Only school administrators can view student attendance."},
            status=status.HTTP_403_FORBIDDEN,
        )

    school = _resolve_school_tenant_for_user(user)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not _is_non_k12_school(user):
        return Response(
            {"success": False, "message": "Student QR attendance list is only enabled for non K-12 schools."},
            status=status.HTTP_403_FORBIDDEN,
        )

    date_raw = str(request.query_params.get("date") or "").strip()
    attendance_date = parse_date(date_raw) if date_raw else timezone.localdate()
    if not attendance_date:
        return Response(
            {"success": False, "message": "Attendance date is invalid."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    records = list(
        _scope_to_user_tenant(
            AttendanceRecord.objects.select_related("student", "class_group", "noted_by"),
            user,
        )
        .filter(student__tenant=school, date=attendance_date)
        .order_by("-updated_at", "student__first_name", "student__last_name")[:500]
    )

    return Response(
        {
            "success": True,
            "date": attendance_date,
            "total_present": sum(1 for item in records if item.status in {"present", "late"}),
            "total_clocked_out": sum(1 for item in records if item.clock_out_at is not None),
            "total_on_site": sum(
                1 for item in records if item.clock_in_at is not None and item.clock_out_at is None
            ),
            "records": [
                {
                    "id": item.id,
                    "student_id": str(item.student_id),
                    "student_name": item.student.get_full_name() or item.student.email,
                    "student_email": item.student.email,
                    "student_code": getattr(item.student, "student_id", "") or "",
                    "class_name": _class_label(item.class_group) if item.class_group else "Unassigned",
                    "date": item.date,
                    "status": item.status,
                    "marked_by": item.noted_by.get_full_name() if item.noted_by else "Self scan",
                    "latitude": item.latitude,
                    "longitude": item.longitude,
                    "accuracy": item.location_accuracy_meters,
                    "address": item.location_address,
                    "device_info": item.device_info,
                    "clocked_out_by": item.clock_out_recorded_by.get_full_name() if item.clock_out_recorded_by else "",
                    "created_at": item.created_at,
                    "updated_at": item.updated_at,
                    **_attendance_clock_payload(item),
                }
                for item in records
            ],
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def attendance_logs_classes(request):
    """Uncapped class list for the Attendance Logs class picker - the
    existing classes_snapshot() caps at [:20], too small for a full roster."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only school administrators can view attendance logs."}, status=status.HTTP_403_FORBIDDEN)
    classes = _scope_to_user_tenant(Class.objects.all(), user).order_by("name", "section")
    return Response(
        {
            "success": True,
            "classes": [{"id": item.id, "name": item.name, "section": item.section, "label": _class_label(item)} for item in classes],
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def attendance_logs_class_students(request, class_id):
    """Uncapped student roster for one class - feeds the Attendance Logs
    student picker once a class is selected."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only school administrators can view attendance logs."}, status=status.HTTP_403_FORBIDDEN)
    students = (
        StudentProfile.objects.filter(current_class_id=class_id, user__tenant=user.tenant)
        .select_related("user")
        .order_by("user__first_name", "user__last_name")
    )
    return Response(
        {
            "success": True,
            "students": [{"id": item.user_id, "student_id": item.student_id, "name": item.user.get_full_name() or item.user.email} for item in students],
        }
    )


def _student_attendance_log_row(record):
    """Shared row-shaping for the Attendance Logs JSON endpoint and its CSV
    export, so the two can never drift out of sync on the derivation rules
    below (time_marked/marked_by/method have no dedicated field on
    AttendanceRecord and must be derived the same way everywhere)."""
    student_profile = getattr(record.student, "student_profile", None)
    if record.clock_in_at:
        time_marked = record.clock_in_at
        method = "QR / ID card scan"
    else:
        time_marked = record.created_at
        method = "Teacher marked" if record.noted_by_id else "-"
    if record.noted_by_id:
        marked_by = record.noted_by.get_full_name() or record.noted_by.email
    elif record.clock_in_at:
        marked_by = "QR / ID scan"
    else:
        marked_by = "-"
    return {
        "date": record.date,
        "student_name": record.student.get_full_name() or record.student.email,
        "student_id": student_profile.student_id if student_profile else "",
        "class_name": _class_label(record.class_group) if record.class_group else "Unassigned",
        "status": record.status,
        "time_marked": time_marked,
        "marked_by": marked_by,
        "method": method,
        "remarks": record.remarks,
    }


def _student_attendance_logs_queryset(request, user):
    """student_id is optional: with none given, this returns every student's
    attendance instead of one person's (optionally narrowed to one class via
    class_id). With no date range either, that all-students view defaults to
    today only - the single-student view still defaults to full history."""
    student_id = str(request.query_params.get("student_id") or "").strip()
    class_id = str(request.query_params.get("class_id") or "").strip()
    qs = _scope_to_user_tenant(
        AttendanceRecord.objects.select_related("class_group", "noted_by", "student__student_profile"),
        user,
    )
    if student_id:
        qs = qs.filter(student_id=student_id)
    elif class_id:
        qs = qs.filter(class_group_id=class_id)
    start_date = parse_date(str(request.query_params.get("start_date") or "").strip())
    end_date = parse_date(str(request.query_params.get("end_date") or "").strip())
    if not student_id and not start_date and not end_date:
        start_date = end_date = timezone.localdate()
    if start_date:
        qs = qs.filter(date__gte=start_date)
    if end_date:
        qs = qs.filter(date__lte=end_date)
    status_filter = str(request.query_params.get("status") or "").strip().lower()
    if status_filter:
        qs = qs.filter(status=status_filter)
    term_id = str(request.query_params.get("term_id") or "").strip()
    if term_id:
        qs = qs.filter(term_id=term_id)
    search = str(request.query_params.get("search") or "").strip()
    if search:
        search_q = (
            Q(noted_by__first_name__icontains=search)
            | Q(noted_by__last_name__icontains=search)
            | Q(remarks__icontains=search)
        )
        if not student_id:
            search_q |= Q(student__first_name__icontains=search) | Q(student__last_name__icontains=search)
        qs = qs.filter(search_q)
    return qs


_ATTENDANCE_LOG_SORT_FIELDS = {
    "date": "date",
    "-date": "-date",
    "status": "status",
    "-status": "-status",
}


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_attendance_logs(request):
    """Full historical attendance for one student, across every term/session
    ever recorded unless start_date/end_date/term_id narrow it. With no
    student_id, returns every student's attendance for today instead (or a
    date range/class, if given) - see _student_attendance_logs_queryset."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only school administrators can view attendance logs."}, status=status.HTTP_403_FORBIDDEN)
    qs = _student_attendance_logs_queryset(request, user)

    totals = qs.aggregate(
        present=Count("id", filter=Q(status="present")),
        absent=Count("id", filter=Q(status="absent")),
        late=Count("id", filter=Q(status="late")),
        excused=Count("id", filter=Q(status="excused")),
        total=Count("id"),
    )
    present_and_late = totals["present"] + totals["late"]
    percentage = round(present_and_late / totals["total"] * 100, 1) if totals["total"] else 0.0

    sort_field = _ATTENDANCE_LOG_SORT_FIELDS.get(str(request.query_params.get("sort") or "-date"), "-date")
    limit = max(1, min(int(request.query_params.get("limit") or 20), 100))
    page = max(1, int(request.query_params.get("page") or 1))
    offset = (page - 1) * limit
    page_rows = list(qs.order_by(sort_field)[offset: offset + limit])

    return Response(
        {
            "success": True,
            "count": totals["total"],
            "page": page,
            "limit": limit,
            "summary": {
                "total_school_days": totals["total"],
                "days_present": totals["present"],
                "days_absent": totals["absent"],
                "days_late": totals["late"],
                "days_excused": totals["excused"],
                "attendance_percentage": percentage,
            },
            "results": [_student_attendance_log_row(record) for record in page_rows],
            "term_options": [
                {"id": item.id, "name": item.name}
                for item in _scope_to_user_tenant(Term.objects.all(), user).order_by("-start_date")[:20]
            ],
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_attendance_logs_export(request):
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only school administrators can export attendance logs."}, status=status.HTTP_403_FORBIDDEN)
    qs = _student_attendance_logs_queryset(request, user)

    sort_field = _ATTENDANCE_LOG_SORT_FIELDS.get(str(request.query_params.get("sort") or "-date"), "-date")
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "Student Name", "Student ID", "Class", "Status", "Time Marked", "Marked By", "Method", "Remarks"])
    for record in qs.order_by(sort_field).iterator():
        row = _student_attendance_log_row(record)
        writer.writerow([
            row["date"], row["student_name"], row["student_id"], row["class_name"], row["status"],
            row["time_marked"], row["marked_by"], row["method"], row["remarks"],
        ])
    response = HttpResponse(output.getvalue(), content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="student_attendance_logs.csv"'
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_question_prompt(request):
    user = request.user
    if user.role != "teacher":
        return Response(
            {"success": False, "message": "Only teachers can create question prompts."},
            status=status.HTTP_403_FORBIDDEN,
        )

    title = str(request.data.get("title", "")).strip()
    body = str(request.data.get("body", "")).strip()
    if not title or not body:
        return Response(
            {"success": False, "message": "Title and body are required for a prompt."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    class_id = request.data.get("class_id")
    class_group = None
    if class_id:
        class_group = get_object_or_404(
            _scope_to_user_tenant(Class.objects.all(), user),
            id=class_id,
        )

    due_date_raw = request.data.get("due_date")
    due_date = parse_date(str(due_date_raw)) if due_date_raw else None

    tenant_obj = _tenant_for_model(QuestionPrompt, user)
    if not tenant_obj:
        return Response(
            {"success": False, "message": "Unable to resolve tenant for question prompts."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    prompt = QuestionPrompt.objects.create(
        title=title,
        body=body,
        class_group=class_group,
        due_date=due_date,
        created_by=user,
        tenant=tenant_obj,
    )

    return Response(
        {
            "success": True,
            "message": "Question prompt created.",
            "prompt": {
                "id": str(prompt.id),
                "title": prompt.title,
                "body": prompt.body,
                "class_name": _class_label(prompt.class_group) if prompt.class_group else "General",
                "due_date": prompt.due_date,
                "created_at": prompt.created_at,
            },
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def answer_question_prompt(request):
    user = request.user
    if user.role != "student":
        return Response(
            {"success": False, "message": "Only students can answer prompts."},
            status=status.HTTP_403_FORBIDDEN,
        )

    prompt_id = request.data.get("prompt_id")
    response_text = str(request.data.get("response_text", "")).strip()
    if not prompt_id:
        return Response(
            {"success": False, "message": "prompt_id is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not response_text:
        return Response(
            {"success": False, "message": "response_text is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    prompt = get_object_or_404(
        _scope_to_user_tenant(QuestionPrompt.objects.filter(is_active=True), user),
        id=prompt_id,
    )

    response, created = QuestionResponse.objects.update_or_create(
        prompt=prompt,
        student=user,
        defaults={"response_text": response_text},
    )

    return Response(
        {
            "success": True,
            "message": "Response saved.",
            "response": {
                "id": str(response.id),
                "prompt_id": str(prompt.id),
                "response_text": response.response_text,
                "updated_at": response.updated_at,
            },
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def notify_exam_update(request, exam_id):
    user = request.user
    if user.role not in {"teacher", "school_admin"}:
        return Response(
            {"success": False, "message": "Only teachers or administrators can notify students."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not InAppMessage:
        return Response(
            {"success": False, "message": "Messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    exams_qs = _scope_to_user_tenant(Exam.objects.select_related("class_group"), user)
    if user.role == "teacher":
        exams_qs = exams_qs.filter(teacher=user)
    exam = get_object_or_404(exams_qs, id=exam_id)

    message = str(request.data.get("message", "")).strip()
    subject = str(request.data.get("subject", "")).strip() or f"Upcoming exam: {exam.title}"
    if not message:
        message = f"Reminder: {subject} is scheduled on {exam.start_date.strftime('%b %d, %Y %I:%M %p')}."

    student_profiles = StudentProfile.objects.filter(
        user__tenant=user.tenant,
        user__is_active=True,
        current_class=exam.class_group,
    ).select_related("user")
    if exam.class_group is None:
        student_profiles = StudentProfile.objects.filter(
            user__tenant=user.tenant,
            user__is_active=True,
        ).select_related("user")

    recipients = [profile.user for profile in student_profiles]
    messages = [
        InAppMessage(
            tenant=user.tenant,
            sender=user,
            recipient=student,
            subject=subject,
            body=message,
        )
        for student in recipients
    ]
    InAppMessage.objects.bulk_create(messages)

    return Response(
        {
            "success": True,
            "message": "Students notified.",
            "sent": len(messages),
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def teacher_dashboard(request):
    user = request.user
    if user.role != "teacher":
        return Response(
            {"success": False, "message": "Only teacher accounts can access this dashboard."},
            status=status.HTTP_403_FORBIDDEN,
        )

    school = _resolve_school_tenant_for_user(user)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    now = timezone.now()
    teacher_profile = TeacherProfile.objects.select_related("user").filter(user=user).first()

    staff_profile = StaffProfile.objects.filter(tenant=school, user=user).first() if StaffProfile is not None else None
    salary_balance = staff_profile.salary_balance if staff_profile else None
    pending_advances_count = (
        staff_profile.salary_advances.filter(status=HrSalaryAdvanceRequest.PENDING).count()
        if staff_profile and HrSalaryAdvanceRequest is not None
        else 0
    )
    if staff_profile and HrSalaryAdvanceRequest is not None:
        from django.db.models import Sum as _Sum
        _advances_agg = staff_profile.salary_advances.filter(
            status__in=[HrSalaryAdvanceRequest.APPROVED, HrSalaryAdvanceRequest.PAID]
        ).aggregate(total=_Sum("amount"))
        advances_received = float(_advances_agg["total"] or 0)
    else:
        advances_received = 0

    exams_qs = _scope_to_user_tenant(
        Exam.objects.select_related("subject", "class_group", "exam_type"),
        user,
    ).filter(teacher=user)
    attempts_qs = _scope_to_user_tenant(
        ExamAttempt.objects.select_related("exam", "exam__subject", "exam__class_group", "student"),
        user,
    ).filter(exam__teacher=user)
    pending_theory_answers = StudentAnswer.objects.filter(
        attempt=OuterRef("pk"), question__question_type__in=Question.THEORY_TYPES, score__isnull=True,
    )
    submitted_attempts_qs = (
        attempts_qs.filter(is_submitted=True)
        .annotate(needs_theory_grading=Exists(pending_theory_answers))
        .order_by("-end_time")
    )
    submitted_attempts = list(submitted_attempts_qs[:5000])
    average_percentage = submitted_attempts_qs.aggregate(value=Avg("percentage")).get("value") or 0
    announcements = _visible_announcements_for_user(user, now=now)
    # Pre-fetch grade scale once to avoid N+1 in the cbt_results loop below
    _gs_tenant = _tenant_for_model(GradeScale, user)
    _grade_scales_teacher = (
        list(GradeScale.objects.filter(tenant=_gs_tenant, is_active=True).order_by("-min_percentage"))
        if _grading_enabled_for_user(user)
        else []
    )

    def _teacher_grade_label(pct):
        for gs in _grade_scales_teacher:
            if gs.min_percentage <= float(pct or 0) <= gs.max_percentage:
                return gs.letter
        return ""
    inbox_qs = _tenant_inbox_for_user(user).order_by("-created_at") if InAppMessage else []
    unread_notifications = _tenant_notifications_for_user(user).filter(is_read=False).count() if Notification else 0
    if teacher_profile:
        classes_qs = _teacher_assigned_classes(user).order_by("name", "section")
        subjects_qs = _scope_to_user_tenant(teacher_profile.subjects.all(), user).order_by("name")
    else:
        classes_qs = Class.objects.none()
        subjects_qs = Subject.objects.none()

    question_prompt_qs = _scope_to_user_tenant(
        QuestionPrompt.objects.filter(is_active=True),
        user,
    ).select_related("class_group").prefetch_related(
        Prefetch(
            "responses",
            queryset=QuestionResponse.objects.select_related("student").order_by("-updated_at"),
            to_attr="ordered_responses",
        )
    )
    question_prompts_list = list(question_prompt_qs[:8])

    upcoming_assessments = exams_qs.filter(start_date__gte=now).order_by("start_date")
    subject_names = _subjects_taught_for_teacher(user)
    subjects_payload = (
        [
            {"id": subject.id, "name": subject.name, "code": subject.code}
            for subject in (teacher_profile.subjects.all() if teacher_profile else [])
        ]
        if teacher_profile
        else []
    )
    recipient_contacts = _message_recipient_queryset_for_user(user).order_by("role", "first_name", "last_name", "email")

    return Response(
        {
            "success": True,
            "profile": {
                "id": str(user.id),
                "name": user.get_full_name(),
                "email": user.email,
                "phone": user.phone,
                "profile_picture": _profile_picture_url(request, user),
                "employee_id": teacher_profile.employee_id if teacher_profile else "",
                "specialization": teacher_profile.specialization if teacher_profile else "",
                "qualification": teacher_profile.qualification if teacher_profile else "",
                "subjects_text": teacher_profile.subjects_text if teacher_profile else "",
                "employment_type": teacher_profile.employment_type if teacher_profile else "",
                "years_of_experience": teacher_profile.years_of_experience if teacher_profile else 0,
                "subjects_taught": subject_names,
                "subjects": subjects_payload,
                "salary_balance": salary_balance,
                "advances_received": advances_received,
                "monthly_salary": float(teacher_profile.monthly_salary) if teacher_profile and teacher_profile.monthly_salary else None,
            },
            "school": _school_payload(school, request),
            "metrics": {
                "total_assessments": exams_qs.count(),
                "published_assessments": exams_qs.filter(is_published=True).count(),
                "upcoming_assessments": upcoming_assessments.count(),
                "pending_submissions": attempts_qs.filter(is_submitted=False).count(),
                "unread_inbox": inbox_qs.filter(is_read=False).count() if InAppMessage else 0,
                "unread_notifications": unread_notifications,
                "tests_created": exams_qs.filter(exam_type__name__iexact="Test").count(),
                "exams_created": exams_qs.exclude(exam_type__name__iexact="Test").count(),
                "submitted_results": submitted_attempts_qs.count(),
                "average_cbt_score": round(float(average_percentage), 1),
                "pending_advances": pending_advances_count,
            },
            "cbt_results": [
                {
                    "id": attempt.id,
                    "attempt_id": attempt.id,
                    "exam_id": attempt.exam_id,
                    "exam_title": attempt.exam.title,
                    "exam_format": attempt.exam.exam_format,
                    "student_name": attempt.student.get_full_name() or attempt.student.email,
                    "student_email": attempt.student.email,
                    "student_id": getattr(getattr(attempt.student, "student_profile", None), "student_id", ""),
                    "admission_number": getattr(getattr(attempt.student, "student_profile", None), "admission_number", ""),
                    "subject": attempt.exam.subject.name if attempt.exam.subject else "General",
                    "subject_id": attempt.exam.subject_id,
                    "class_name": _class_label(attempt.exam.class_group) if attempt.exam.class_group else "All classes",
                    "class_id": attempt.exam.class_group_id,
                    "score": attempt.score,
                    "total_points": attempt.total_points,
                    "total_marks": attempt.total_points,
                    "percentage": round(float(attempt.percentage or 0), 1),
                    "grade_letter": _teacher_grade_label(attempt.percentage or 0),
                    "submitted_at": attempt.end_time,
                    "is_offline": attempt.is_offline,
                    "sync_status": attempt.sync_status,
                    "needs_theory_grading": attempt.needs_theory_grading,
                }
                for attempt in submitted_attempts
            ],
            "upcoming_assessments": [
                {
                    "id": exam.id,
                    "title": exam.title,
                    "assessment_type": _assessment_type_for_exam(exam),
                    "subject": exam.subject.name if exam.subject else "General",
                    "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
                    "start_date": exam.start_date,
                    "end_date": exam.end_date,
                    "is_published": exam.is_published,
                }
                for exam in upcoming_assessments[:10]
            ],
            "announcements": [
                {
                    "id": str(item.id),
                    "title": item.title,
                    "priority": item.priority,
                    "published_at": item.publish_from,
                    # The mobile home cards show a one-line preview; the full
                    # text stays on the announcements endpoint, so only send
                    # a bounded slice of it here.
                    "summary": item.summary or "",
                    "content": (item.content or "")[:400],
                }
                for item in announcements[:4]
            ],
            "inbox": [
                _message_payload(item, request=request, viewer=user)
                for item in inbox_qs[:6]
            ],
            "options": {
                "classes": [
                    {
                        "id": item.id,
                        "name": item.name,
                        "section": item.section or "",
                        "label": _class_label(item),
                    }
                    for item in classes_qs[:100]
                ],
                "subjects": [
                    {
                        "id": item.id,
                        "name": item.name,
                        "code": item.code,
                    }
                    for item in subjects_qs[:100]
                ],
            },
            "recipients": [
                {
                    "id": str(item.id),
                    "name": item.get_full_name(),
                    "email": item.email,
                    "role": item.role,
                    "profile_picture": _profile_picture_url(request, item),
                }
                for item in recipient_contacts[:100]
            ],
            "question_prompts": [
                {
                    "id": str(prompt.id),
                    "title": prompt.title,
                    "class_name": _class_label(prompt.class_group) if prompt.class_group else "General",
                    "class_id": prompt.class_group_id,
                    "due_date": prompt.due_date,
                    "created_at": prompt.created_at,
                    "response_count": len(getattr(prompt, "ordered_responses", [])),
                    "latest_responses": [
                        {
                            "student": response.student.get_full_name(),
                            "updated_at": response.updated_at,
                        }
                        for response in getattr(prompt, "ordered_responses", [])[:3]
                    ],
                }
                for prompt in question_prompts_list
            ],
            "ongoing_meetings": _ongoing_meeting_invites_for_user(user, now=now),
            "activities_today": _activities_today_for_user(user),
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def students_snapshot(request):
    user = request.user
    students = (
        StudentProfile.objects.select_related("user", "current_class", "extra_curricular_activity_title")
        .prefetch_related("subjects")
        .filter(user__tenant=user.tenant)
        # "-id" breaks ties: students created in the same instant (bulk imports)
        # would otherwise come back in an unstable order, so offset pages could
        # repeat some students and skip others.
        .order_by("-created_at", "-id")
    )
    classes_qs = _scope_to_user_tenant(Class.objects.all(), user).order_by("name", "section")
    activity_titles_qs = _student_activity_title_queryset(user, include_inactive=True).annotate(student_count=Count("students"))

    total = students.count()
    with_guardian_phone = students.exclude(guardian_phone="").count()
    without_class = students.filter(current_class__isnull=True).count()
    # User.gender stores single-char codes ('M'/'F'/'O'/'N'), not full words.
    male_count = students.filter(user__gender__iexact="M").count()
    female_count = students.filter(user__gender__iexact="F").count()

    # Optional filters for the admin app's Students screen (By Class / By
    # Status tabs) - unused/no-op for any existing caller that doesn't pass
    # them, so this stays backward compatible.
    listed = students
    class_id = str(request.query_params.get("class_id") or "").strip()
    if class_id:
        listed = listed.filter(current_class_id=class_id)
    status_filter = str(request.query_params.get("status") or "").strip().lower()
    if status_filter == "active":
        listed = listed.filter(user__is_active=True)
    elif status_filter == "inactive":
        listed = listed.filter(user__is_active=False)
    elif status_filter == "unassigned":
        listed = listed.filter(current_class__isnull=True)

    # ?q= searches the whole tenant (before pagination), not just the page the
    # admin has already loaded - the Student Directory's search box used to
    # only filter the ~15 rows already fetched, so a student further down the
    # list (or in another class, with the class filter on "All") was
    # invisible to it even though they existed. Same match rules as the
    # admin's other student search (report cards etc.) - see
    # _fuzzy_student_filter.
    search_query = str(request.query_params.get("q") or "").strip()
    if search_query:
        listed = _fuzzy_student_filter(listed, search_query)

    page_size = 15
    try:
        # ?limit=N lets a refresh re-fetch everything already opened with "View
        # more" in one request, instead of collapsing back to the first page.
        page_size = min(max(int(request.query_params.get("limit") or page_size), 1), 500)
    except (TypeError, ValueError):
        pass
    try:
        offset = max(int(request.query_params.get("offset") or 0), 0)
    except (TypeError, ValueError):
        offset = 0
    page = list(listed[offset:offset + page_size])

    return Response(
        {
            "success": True,
            "school": _school_payload(user.tenant, request),
            "summary": {
                "total_students": total,
                "with_guardian_phone": with_guardian_phone,
                "without_class": without_class,
                "male_count": male_count,
                "female_count": female_count,
            },
            "students": [_student_payload(student, request=request) for student in page],
            "has_more": listed[offset + page_size:offset + page_size + 1].exists(),
            "options": {
                "classes": [
                    {
                        "id": class_obj.id,
                        "label": _class_label(class_obj),
                    }
                    for class_obj in classes_qs[:100]
                ],
                "student_activity_titles": [
                    _student_activity_title_payload(title)
                    for title in activity_titles_qs[:100]
                ],
                "subjects": [
                    {
                        "id": subject.id,
                        "name": subject.name,
                        "code": subject.code,
                        # Which department(s)/class(es) already offer this subject by
                        # default - lets the elective picker group subjects instead of
                        # showing one flat list. A subject on no class's list yet
                        # (newly created, not assigned anywhere) falls under "Unassigned".
                        "group_label": ", ".join(_class_label(c) for c in subject.classes.all()) or "Unassigned",
                    }
                    for subject in _scope_to_user_tenant(Subject.objects.all(), user).prefetch_related("classes").order_by("name")[:200]
                ],
            },
        }
    )


INACTIVITY_WINDOW_DAYS = 14


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def inactive_students(request):
    """Active students with no present/late attendance in the last
    INACTIVITY_WINDOW_DAYS days - surfaced to admins as suspend candidates
    (e.g. a student who has stopped showing up without being formally
    withdrawn). Newly admitted students are excluded since they haven't had
    the full window to establish an attendance pattern yet."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response(
            {"success": False, "message": "Only administrators can view inactive students."},
            status=status.HTTP_403_FORBIDDEN,
        )

    # Opportunistic trigger for the automatic follow-up SMS job - there's no
    # confirmed Celery worker in production (see config/celery.py's
    # flag-inactive-students-style beat entries), so this view load (the
    # dashboard's Inactive Students widget and the Attendance page both hit
    # it) is what actually guarantees the job runs, the same pattern
    # finance.services.generate_due_subscription_invoices relies on. A cron
    # entry for `manage.py send_inactive_student_follow_up_sms` covers
    # schools too, so a quiet school with no admin logins still gets it.
    try:
        send_automatic_inactivity_follow_up_sms(user.tenant)
    except Exception:
        logger.exception("Automatic inactivity follow-up SMS failed for tenant %s", user.tenant_id)

    today = timezone.localdate()
    cutoff_date = today - timedelta(days=INACTIVITY_WINDOW_DAYS)

    candidates = (
        StudentProfile.objects.select_related("user", "current_class")
        .filter(
            user__tenant=user.tenant,
            user__role="student",
            user__is_active=True,
            admission_date__lte=cutoff_date,
        )
        .order_by("user__first_name", "user__last_name")
    )

    attendance_tenant = _tenant_for_model(AttendanceRecord, user)
    last_active_by_user_id = dict(
        AttendanceRecord.objects.filter(
            tenant=attendance_tenant,
            student_id__in=candidates.values_list("user_id", flat=True),
            status__in=["present", "late"],
        )
        .values("student_id")
        .annotate(last_active=Max("date"))
        .values_list("student_id", "last_active")
    )

    inactive = []
    for profile in candidates:
        last_active = last_active_by_user_id.get(profile.user_id)
        if last_active is not None and last_active >= cutoff_date:
            continue
        inactive.append(
            {
                "id": str(profile.id),
                "user_id": str(profile.user_id),
                "name": profile.user.get_full_name() or profile.user.email,
                "student_id": profile.student_id,
                "class_name": _class_label(profile.current_class) if profile.current_class else "Unassigned",
                "admission_date": profile.admission_date,
                "last_active_date": last_active,
                "days_inactive": (today - last_active).days if last_active else None,
            }
        )

    return Response(
        {
            "success": True,
            "window_days": INACTIVITY_WINDOW_DAYS,
            "students": inactive,
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def send_inactive_student_follow_up_sms(request, student_id):
    """Nudge an inactive student's guardian by SMS straight from the
    suspend-candidates list (see inactive_students above) - gives an admin
    a way to follow up before suspending outright, rather than only being
    able to suspend."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response(
            {"success": False, "message": "Only administrators can send this SMS."},
            status=status.HTTP_403_FORBIDDEN,
        )

    profile = StudentProfile.objects.select_related("user").filter(
        id=student_id, user__tenant=user.tenant, user__role="student",
    ).first()
    if profile is None:
        return Response({"success": False, "message": "Student not found."}, status=status.HTTP_404_NOT_FOUND)

    from finance.models import SmsMessageLog
    from finance.services import (
        InsufficientSmsCreditsError,
        SmsWalletLockedError,
        normalize_phone_number,
        send_wallet_sms,
        sms_failure_reason,
    )

    phone = normalize_phone_number(profile.guardian_phone) if profile.guardian_phone else ""
    if not phone:
        return Response(
            {"success": False, "message": "No guardian phone number is on file for this student."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    attendance_tenant = _tenant_for_model(AttendanceRecord, user)
    last_active = AttendanceRecord.objects.filter(
        tenant=attendance_tenant, student_id=profile.user_id, status__in=["present", "late"],
    ).aggregate(last=Max("date"))["last"]
    school_name = getattr(user.tenant, "name", "the school")
    message = _inactive_student_follow_up_message(profile, last_active, school_name)

    try:
        log = send_wallet_sms(
            user.tenant, phone, message, category=SmsMessageLog.PARENT_ALERT, actor=user,
            narration="Inactive student follow-up",
        )
    except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_402_PAYMENT_REQUIRED)

    if log.delivery_status not in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
        return Response(
            {"success": False, "message": sms_failure_reason(log)}, status=status.HTTP_502_BAD_GATEWAY,
        )
    # This manual send counts as this streak's follow-up too, so the
    # automatic job (see send_automatic_inactivity_follow_up_sms) doesn't
    # text the same guardian again a day later for the same absence.
    profile.inactivity_follow_up_sms_sent_for = (
        last_active if last_active is not None else _NEVER_ACTIVE_FOLLOW_UP_MARKER
    )
    profile.save(update_fields=["inactivity_follow_up_sms_sent_for"])
    return Response(
        {"success": True, "message": f"Follow-up SMS sent to {profile.guardian_name or 'guardian'}."},
        status=status.HTTP_201_CREATED,
    )


INACTIVITY_FOLLOW_UP_SMS_DAYS = 14

# Stand-in for "last_active is None" (never attended at all) when recording
# which streak a follow-up SMS was sent for - distinguishes that case from a
# brand-new StudentProfile's inactivity_follow_up_sms_sent_for, which is also
# None by default but means "no SMS sent yet".
_NEVER_ACTIVE_FOLLOW_UP_MARKER = date(1900, 1, 1)


def _inactive_student_follow_up_message(profile, last_active, school_name):
    since_text = f"since {last_active.strftime('%d %b')}" if last_active else "this term"
    student_name = profile.user.get_full_name() or profile.user.email
    return (
        f"Dear {profile.guardian_name or 'Parent/Guardian'}, we hope all is well. {student_name} "
        f"hasn't been seen at {school_name} {since_text}. We are concerned. Kindly check in. Thank you."
    )


def send_automatic_inactivity_follow_up_sms(school):
    """Nudge guardians of students who have gone INACTIVITY_FOLLOW_UP_SMS_DAYS
    (two weeks) with no present/late attendance, as long as the admin hasn't already
    suspended the account (see InactiveStudentsPanel's Suspend button, which
    sets user.is_active=False) - one SMS per inactivity streak, tracked via
    StudentProfile.inactivity_follow_up_sms_sent_for so a student who keeps
    not showing up isn't texted again every day this job runs. Gated by
    settings.INACTIVITY_FOLLOW_UP_SMS_ENABLED so this can be paused during a
    school break without code changes - see that setting's comment."""
    if not getattr(settings, "INACTIVITY_FOLLOW_UP_SMS_ENABLED", True):
        return 0

    from rfid_attendance.services import _legacy_tenant_for_attendance

    from finance.models import SmsMessageLog
    from finance.services import (
        InsufficientSmsCreditsError,
        SmsWalletLockedError,
        normalize_phone_number,
        send_wallet_sms,
    )

    today = timezone.localdate()
    cutoff_date = today - timedelta(days=INACTIVITY_FOLLOW_UP_SMS_DAYS)

    candidates = StudentProfile.objects.select_related("user").filter(
        user__tenant=school,
        user__role="student",
        user__is_active=True,
        admission_date__lte=cutoff_date,
    )
    if not candidates.exists():
        return 0

    attendance_tenant = _legacy_tenant_for_attendance(school)
    last_active_by_user_id = dict(
        AttendanceRecord.objects.filter(
            tenant=attendance_tenant,
            student_id__in=candidates.values_list("user_id", flat=True),
            status__in=["present", "late"],
        )
        .values("student_id")
        .annotate(last_active=Max("date"))
        .values_list("student_id", "last_active")
    )

    school_name = getattr(school, "name", "the school")
    sent = 0
    for profile in candidates:
        last_active = last_active_by_user_id.get(profile.user_id)
        if last_active is not None and last_active >= cutoff_date:
            continue
        streak_marker = last_active if last_active is not None else _NEVER_ACTIVE_FOLLOW_UP_MARKER
        if profile.inactivity_follow_up_sms_sent_for == streak_marker:
            continue
        phone = normalize_phone_number(profile.guardian_phone) if profile.guardian_phone else ""
        if not phone:
            continue

        message = _inactive_student_follow_up_message(profile, last_active, school_name)
        try:
            log = send_wallet_sms(
                school, phone, message, category=SmsMessageLog.PARENT_ALERT,
                narration="Inactive student follow-up (auto)",
            )
        except (InsufficientSmsCreditsError, SmsWalletLockedError):
            continue
        if log.delivery_status not in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
            continue

        profile.inactivity_follow_up_sms_sent_for = streak_marker
        profile.save(update_fields=["inactivity_follow_up_sms_sent_for"])
        sent += 1
    return sent


def _student_birthday_sms_message(student_name, guardian_name, school_name):
    greeting = guardian_name or "Parent/Guardian"
    return (
        f"Dear {greeting}, {school_name} wishes {student_name} a very happy birthday today! "
        f"We hope it's a wonderful, joyful day."
    )


def send_student_birthday_sms(school):
    """Text each guardian once, on the student's actual birthday (User.date_of_birth's
    month and day matching today), congratulating the family on behalf of the school.
    Skipped entirely while no Term is active for this school (see Term.is_active
    elsewhere in this codebase, e.g. attendance_analytics.services.active_term) -
    a birthday during a school break/holiday shouldn't trigger a text any more than
    attendance should. One SMS per student per calendar year, tracked via
    StudentProfile.last_birthday_sms_year so re-running this job later the same day
    (or any day before next year) never double-texts. Gated by
    settings.BIRTHDAY_SMS_ENABLED so this can be paused without a code change, same
    as every other daily SMS cron in this file."""
    if not getattr(settings, "BIRTHDAY_SMS_ENABLED", True):
        return 0

    from rfid_attendance.services import _legacy_tenant_for_attendance
    from finance.models import SmsMessageLog
    from finance.services import (
        InsufficientSmsCreditsError,
        SmsWalletLockedError,
        normalize_phone_number,
        send_wallet_sms,
    )

    legacy_tenant = _legacy_tenant_for_attendance(school)
    if not Term.objects.filter(tenant=legacy_tenant, is_active=True).exists():
        return 0

    today = timezone.localdate()
    candidates = StudentProfile.objects.select_related("user").filter(
        user__tenant=school, user__role="student", user__is_active=True,
        user__date_of_birth__isnull=False,
    )

    school_name = getattr(school, "name", "the school")
    sent = 0
    for profile in candidates:
        dob = profile.user.date_of_birth
        if (dob.month, dob.day) != (today.month, today.day):
            continue
        if profile.last_birthday_sms_year == today.year:
            continue
        phone = normalize_phone_number(profile.guardian_phone) if profile.guardian_phone else ""
        if not phone:
            continue

        student_name = profile.user.get_full_name() or profile.user.email
        message = _student_birthday_sms_message(student_name, profile.guardian_name, school_name)
        try:
            log = send_wallet_sms(
                school, phone, message, category=SmsMessageLog.BIRTHDAY,
                narration="Student birthday",
            )
        except (InsufficientSmsCreditsError, SmsWalletLockedError):
            continue
        if log.delivery_status not in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
            continue

        profile.last_birthday_sms_year = today.year
        profile.save(update_fields=["last_birthday_sms_year"])
        sent += 1
    return sent


def _school_guardian_directory(school):
    """{normalized_phone: display_name} for every distinct guardian phone at
    this school (first or second guardian on any active student), built from
    StudentProfile - the same source every other parent-facing SMS/WhatsApp
    feature in this codebase reads from (see finance.services.parent_identity),
    not a separate role="parent" User account. A phone shared by siblings, or
    recorded as both a student's first and second guardian, appears once;
    display_name is "" when the only name on file for that phone is a
    placeholder like "Parent" rather than an actual name."""
    from finance.services import _PLACEHOLDER_GUARDIAN_NAMES, normalize_phone_number

    directory = {}
    students = StudentProfile.objects.select_related("user").filter(
        user__tenant=school, user__role="student", user__is_active=True,
    ).only(
        "guardian_phone", "guardian_name", "second_guardian_phone", "second_guardian_name", "user__id",
    )
    for profile in students:
        for phone, name in (
            (profile.guardian_phone, profile.guardian_name),
            (profile.second_guardian_phone, profile.second_guardian_name),
        ):
            phone = (phone or "").strip()
            if not phone:
                continue
            normalized = normalize_phone_number(phone)
            if not normalized or normalized in directory:
                continue
            clean_name = (name or "").strip()
            is_placeholder = clean_name.lower().strip(".") in _PLACEHOLDER_GUARDIAN_NAMES
            directory[normalized] = "" if is_placeholder else clean_name
    return directory


def _activity_day_reminder_message(activity, school_name, guardian_name=""):
    greeting = guardian_name or "Parent/Guardian"
    return (
        f"Dear {greeting}, this is a reminder that \"{activity.title}\" is taking place "
        f"today at {school_name}. Thank you."
    )


ACTIVITY_REMINDER_SMS_ENABLED_SETTING = "ACTIVITY_REMINDER_SMS_ENABLED"


def send_activity_day_parent_reminders(school):
    """Text every parent once, the day a SchoolActivityCalendar entry's date
    (or date range for a multi-day entry) covers today, about that activity.
    Skips any activity already recorded in ActivityReminderLog for today (see
    that model's docstring for why a separate table, rather than a flag on
    SchoolActivityCalendar itself, is needed to stay correct across a full
    calendar resave) - this also means a one-off broadcast that logs the same
    (tenant, title, today) row itself (e.g. a manually sent Christmas message)
    is never duplicated by this daily job. One SMS per distinct guardian
    phone - siblings at the same school who share a guardian number are only
    texted once per activity, not once per child. Gated by
    settings.ACTIVITY_REMINDER_SMS_ENABLED so this can be paused without a
    code change, same as the inactivity follow-up job above."""
    if not getattr(settings, ACTIVITY_REMINDER_SMS_ENABLED_SETTING, True):
        return 0

    from rfid_attendance.services import _legacy_tenant_for_attendance
    from finance.models import SmsMessageLog
    from finance.services import InsufficientSmsCreditsError, SmsWalletLockedError, send_wallet_sms

    today = timezone.localdate()
    legacy_tenant = _legacy_tenant_for_attendance(school)

    todays_activities = list(
        SchoolActivityCalendar.objects.filter(tenant=legacy_tenant, activity_date__lte=today).filter(
            Q(end_date__gte=today) | Q(end_date__isnull=True, activity_date=today)
        )
    )
    if not todays_activities:
        return 0

    already_sent = set(
        ActivityReminderLog.objects.filter(tenant=legacy_tenant, activity_date=today).values_list("title", flat=True)
    )
    pending = [activity for activity in todays_activities if activity.title not in already_sent]
    if not pending:
        return 0

    guardians = _school_guardian_directory(school)
    if not guardians:
        return 0
    school_name = getattr(school, "name", "the school")

    total_sent = 0
    for activity in pending:
        sent_for_activity = 0
        for phone, name in guardians.items():
            message = _activity_day_reminder_message(activity, school_name, name)
            try:
                log = send_wallet_sms(
                    school, phone, message, category=SmsMessageLog.ACTIVITY,
                    narration=f"Activity reminder: {activity.title}",
                )
            except (InsufficientSmsCreditsError, SmsWalletLockedError):
                continue
            if log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
                sent_for_activity += 1
        ActivityReminderLog.objects.update_or_create(
            tenant=legacy_tenant, title=activity.title, activity_date=today,
            defaults={"recipients_sent": sent_for_activity},
        )
        total_sent += sent_for_activity
    return total_sent


def _reconcile_stuck_child_monitor_payments(parents):
    """
    Self-heal Child Monitor subscriptions that were paid for but never activated
    (e.g. the popup callback never fired and the webhook was missed). Only checks
    parents with a pending reference and no active subscription — a small, bounded
    set — so this stays cheap on every parent-directory page load.
    """
    from finance.services import verify_paystack_transaction

    for parent in parents:
        try:
            sub = parent.kids_monitor
        except KidsMonitorSubscription.DoesNotExist:
            continue
        if sub.is_active or not sub.paystack_ref:
            continue
        try:
            tx = verify_paystack_transaction(sub.paystack_ref)
        except Exception:
            continue
        if tx.get("status") in ("success", "successful"):
            from finance.services import activate_kids_monitor_subscription
            activate_kids_monitor_subscription(sub.parent, sub.school, reference=sub.paystack_ref)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def parents_snapshot(request):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can view the parent directory."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    parents = (
        ParentProfile.objects.select_related("user", "kids_monitor")
        .prefetch_related("children__user", "children__current_class")
        .filter(user__tenant=user.tenant)
        .order_by("user__last_name", "user__first_name", "created_at")
    )
    total = parents.count()
    with_children = parents.filter(children__isnull=False).distinct().count()

    parents_list = list(parents[:200])
    _reconcile_stuck_child_monitor_payments(parents_list)

    # Fee-defaulter status for every listed parent, computed in one batch
    # pass rather than per-parent (bulk_fee_paid_amounts amortizes to a
    # fixed handful of queries regardless of how many students are involved -
    # see its docstring) so the Bulk Messaging "defaulters only" filter has
    # something real to filter on without an N+1 per page load.
    from finance.models import SchoolFee
    from finance.services import bulk_fee_paid_amounts, total_outstanding_for_fees

    all_student_ids = [child.id for parent in parents_list for child in parent.children.all()]
    outstanding_student_ids = set()
    if all_student_ids:
        unpaid_fees = list(
            SchoolFee.objects.filter(
                student_id__in=all_student_ids,
                status__in=[SchoolFee.STATUS_PENDING, SchoolFee.STATUS_PARTIAL, SchoolFee.STATUS_OVERDUE],
            )
        )
        paid_amounts = bulk_fee_paid_amounts(unpaid_fees)
        fees_by_student = {}
        for fee in unpaid_fees:
            fees_by_student.setdefault(fee.student_id, []).append(fee)
        outstanding_student_ids = {
            student_id
            for student_id, fees in fees_by_student.items()
            if total_outstanding_for_fees(fees, paid_amounts) > 0
        }

    return Response(
        {
            "success": True,
            "school": _school_payload(user.tenant, request),
            "summary": {
                "total_parents": total,
                "linked_parents": with_children,
                "without_children": max(total - with_children, 0),
            },
            "paystack_public_key": getattr(settings, "PAYSTACK_PUBLIC_KEY", ""),
            "child_monitor_price": KIDS_MONITOR_PRICE,
            "parents": [
                _parent_payload(parent, request=request, outstanding_student_ids=outstanding_student_ids)
                for parent in parents_list
            ],
        }
    )


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def parent_detail(request, parent_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can manage the parent directory."},
            status=status.HTTP_403_FORBIDDEN,
        )
    parent_profile = get_object_or_404(
        ParentProfile.objects.select_related("user").prefetch_related("children__user", "children__current_class").filter(user__tenant=user.tenant),
        id=parent_id,
    )
    parent_user = parent_profile.user

    if request.method == "DELETE":
        label = parent_user.get_full_name() or parent_user.email
        parent_user.delete()
        return Response({"success": True, "message": f"{label} deleted from parent directory."})

    user_update_fields = []
    for field in ("first_name", "middle_name", "last_name"):
        if field in request.data:
            next_value = str(request.data.get(field) or "").strip()
            if getattr(parent_user, field) != next_value:
                setattr(parent_user, field, next_value)
                user_update_fields.append(field)

    if "phone" in request.data:
        next_phone = str(request.data.get("phone") or "").strip()
        if next_phone:
            try:
                User.phone_regex(next_phone)
            except DjangoValidationError as exc:
                return Response(
                    {"success": False, "message": " ".join(exc.messages)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if parent_user.phone != next_phone:
            parent_user.phone = next_phone
            user_update_fields.append("phone")

    if "email" in request.data:
        next_email = str(request.data.get("email") or "").strip().lower()
        if not next_email:
            return Response({"success": False, "message": "email cannot be blank."}, status=status.HTTP_400_BAD_REQUEST)
        duplicate = User.objects.filter(email__iexact=next_email).exclude(id=parent_user.id).exists()
        if duplicate:
            return Response({"success": False, "message": "A user with this email already exists."}, status=status.HTTP_400_BAD_REQUEST)
        if parent_user.email != next_email:
            parent_user.email = next_email
            user_update_fields.append("email")

    if "is_active" in request.data:
        next_active = _to_bool(request.data.get("is_active"), default=parent_user.is_active)
        if parent_user.is_active != next_active:
            parent_user.is_active = next_active
            user_update_fields.append("is_active")

    profile_update_fields = []
    for field in ("occupation", "company"):
        if field in request.data:
            next_value = str(request.data.get(field) or "").strip()
            if getattr(parent_profile, field) != next_value:
                setattr(parent_profile, field, next_value)
                profile_update_fields.append(field)

    if "preferred_contact" in request.data:
        next_contact = str(request.data.get("preferred_contact") or "").strip() or "email"
        valid_contacts = {choice[0] for choice in ParentProfile.PREFERENCE_CHOICES}
        if next_contact not in valid_contacts:
            return Response({"success": False, "message": "preferred_contact is invalid."}, status=status.HTTP_400_BAD_REQUEST)
        if parent_profile.preferred_contact != next_contact:
            parent_profile.preferred_contact = next_contact
            profile_update_fields.append("preferred_contact")

    if user_update_fields:
        parent_user.save(update_fields=sorted(set(user_update_fields)))
    if profile_update_fields:
        parent_profile.save(update_fields=[*sorted(set(profile_update_fields)), "updated_at"])

    parent_profile.refresh_from_db()
    return Response(
        {
            "success": True,
            "message": "Parent updated.",
            "parent": _parent_payload(parent_profile, request=request),
        }
    )


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def student_activity_titles(request):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can manage student activity titles."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if _is_non_k12_school(user):
        return Response(
            {"success": False, "message": "Student activity titles are only available for K-12 schools."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if request.method == "POST":
        name = str(request.data.get("name") or "").strip()
        if not name:
            return Response({"success": False, "message": "Title name is required."}, status=status.HTTP_400_BAD_REQUEST)
        sort_order_raw = request.data.get("sort_order")
        try:
            sort_order = int(sort_order_raw) if sort_order_raw not in (None, "") else 0
        except (TypeError, ValueError):
            return Response({"success": False, "message": "sort_order must be a number."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            star_rating = _normalize_student_activity_stars(request.data.get("star_rating"))
        except ValueError as exc:
            return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        existing = StudentActivityTitle.objects.filter(tenant=user.tenant, name__iexact=name).first()
        if existing:
            existing.name = name
            existing.star_rating = star_rating
            existing.is_active = True
            if sort_order:
                existing.sort_order = sort_order
            existing.save(update_fields=["name", "star_rating", "is_active", "sort_order", "updated_at"])
            title = existing
            message = "Student activity title reactivated."
        else:
            title = StudentActivityTitle.objects.create(
                tenant=user.tenant,
                name=name,
                star_rating=star_rating,
                sort_order=sort_order,
                is_active=_to_bool(request.data.get("is_active"), default=True),
            )
            message = "Student activity title created."
        return Response(
            {"success": True, "message": message, "title": _student_activity_title_payload(title)},
            status=status.HTTP_201_CREATED,
        )

    titles = _student_activity_title_queryset(user, include_inactive=True).annotate(student_count=Count("students"))
    return Response({"success": True, "titles": [_student_activity_title_payload(title) for title in titles[:100]]})


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def student_activity_title_detail(request, title_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can manage student activity titles."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if _is_non_k12_school(user):
        return Response(
            {"success": False, "message": "Student activity titles are only available for K-12 schools."},
            status=status.HTTP_403_FORBIDDEN,
        )
    title = get_object_or_404(StudentActivityTitle.objects.filter(tenant=user.tenant), id=title_id)

    if request.method == "DELETE":
        title.is_active = False
        title.save(update_fields=["is_active", "updated_at"])
        return Response({"success": True, "message": "Student activity title deactivated.", "title": _student_activity_title_payload(title)})

    update_fields = []
    if "name" in request.data:
        name = str(request.data.get("name") or "").strip()
        if not name:
            return Response({"success": False, "message": "Title name cannot be blank."}, status=status.HTTP_400_BAD_REQUEST)
        duplicate = StudentActivityTitle.objects.filter(tenant=user.tenant, name__iexact=name).exclude(id=title.id).exists()
        if duplicate:
            return Response({"success": False, "message": "A title with this name already exists."}, status=status.HTTP_400_BAD_REQUEST)
        if title.name != name:
            title.name = name
            update_fields.append("name")
    if "sort_order" in request.data:
        try:
            sort_order = int(request.data.get("sort_order") or 0)
        except (TypeError, ValueError):
            return Response({"success": False, "message": "sort_order must be a number."}, status=status.HTTP_400_BAD_REQUEST)
        if title.sort_order != sort_order:
            title.sort_order = sort_order
            update_fields.append("sort_order")
    if "star_rating" in request.data:
        try:
            star_rating = _normalize_student_activity_stars(request.data.get("star_rating"))
        except ValueError as exc:
            return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if title.star_rating != star_rating:
            title.star_rating = star_rating
            update_fields.append("star_rating")
    if "is_active" in request.data:
        is_active = _to_bool(request.data.get("is_active"), default=title.is_active)
        if title.is_active != is_active:
            title.is_active = is_active
            update_fields.append("is_active")

    if update_fields:
        title.save(update_fields=[*update_fields, "updated_at"])
    return Response({"success": True, "message": "Student activity title updated.", "title": _student_activity_title_payload(title)})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def documents_snapshot(request):
    from finance.services import get_or_create_activation_credit_pool
    
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can manage transcripts and testimonials."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    students = (
        StudentProfile.objects.select_related("user", "current_class")
        .filter(user__tenant=user.tenant)
        .order_by("user__last_name", "user__first_name")
    )
    eligible_count = 0
    student_payloads = []
    for student in students[:200]:
        payload = _student_document_payload(student, request=request)
        if payload["is_testimonial_eligible"]:
            eligible_count += 1
        student_payloads.append(payload)

    # Get credit balance for document generation
    credit_pool = get_or_create_activation_credit_pool(user.tenant)
    credit_balance = credit_pool.balance if credit_pool else 0

    return Response(
        {
            "success": True,
            "school": _school_payload(user.tenant, request),
            "summary": {
                "total_students": students.count(),
                "testimonial_eligible": eligible_count,
                "transcripts_ready": students.count(),
            },
            "credit_balance": credit_balance,
            "students": student_payloads,
        }
    )


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def transcript_detail(request, student_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can generate transcripts."},
            status=status.HTTP_403_FORBIDDEN,
        )
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related("user", "current_class"),
        id=student_id,
        user__tenant=user.tenant,
    )
    
    should_generate = request.method == "GET" and request.query_params.get("generate") == "true"
    
    if request.method == "PATCH":
        records = request.data.get("scores")
        if not isinstance(records, list):
            return Response(
                {"success": False, "message": "scores must be a list of transcript rows."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        for record in records:
            if not isinstance(record, dict) or not record.get("id"):
                continue
            score_obj = StudentSubjectScore.objects.filter(
                id=record.get("id"),
                student=student_profile,
                student__user__tenant=user.tenant,
            ).first()
            if not score_obj:
                continue
            update_fields = []
            if "score" in record:
                try:
                    score_obj.score = Decimal(str(record.get("score") or 0))
                except (InvalidOperation, TypeError, ValueError):
                    return Response({"success": False, "message": "score must be a valid number."}, status=status.HTTP_400_BAD_REQUEST)
                update_fields.append("score")
            if "max_score" in record:
                try:
                    max_score = Decimal(str(record.get("max_score") or 0))
                except (InvalidOperation, TypeError, ValueError):
                    return Response({"success": False, "message": "max_score must be a valid number."}, status=status.HTTP_400_BAD_REQUEST)
                if max_score <= 0:
                    return Response({"success": False, "message": "max_score must be greater than zero."}, status=status.HTTP_400_BAD_REQUEST)
                score_obj.max_score = max_score
                update_fields.append("max_score")
            if "grade" in record and _grading_enabled_for_user(user):
                score_obj.grade = str(record.get("grade") or "").strip()[:5]
                update_fields.append("grade")
            if "remark" in record or "remarks" in record:
                remark = str(record.get("remark", record.get("remarks", "")) or "").strip()
                score_obj.performance_remark = remark[:120]
                score_obj.remarks = remark
                update_fields.extend(["performance_remark", "remarks"])
            if "score" in record or "max_score" in record:
                percentage = score_obj.percentage
                if percentage is not None and "grade" not in record and "remark" not in record and "remarks" not in record:
                    grade_letter, grade_remark = _grade_for_percentage(user, percentage)
                    score_obj.grade = grade_letter
                    score_obj.performance_remark = grade_remark
                    update_fields.extend(["grade", "performance_remark"])
            if update_fields:
                score_obj.save(update_fields=sorted(set([*update_fields, "updated_at"])))
        return Response(
            {
                "success": True,
                "message": "Transcript details saved.",
                "transcript": _transcript_payload(student_profile, request=request),
            }
        )
    return Response({
        "success": True,
        "message": "Transcript generated." if should_generate else "Transcript preview loaded.",
        "token_used": False,
        "tokens_used": 0,
        "document_type": "transcript",
        "transcript": _transcript_payload(student_profile, request=request),
    })


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def testimonial_detail(request, student_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can manage testimonials."},
            status=status.HTTP_403_FORBIDDEN,
        )
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related("user", "current_class"),
        id=student_id,
        user__tenant=user.tenant,
    )

    should_generate = request.method == "GET" and request.query_params.get("generate") == "true"

    record = StudentTestimonial.objects.filter(student=student_profile, school=user.tenant).first()
    if request.method == "PATCH":
        record, created = StudentTestimonial.objects.get_or_create(
            student=student_profile,
            defaults={"school": user.tenant, "created_by": user},
        )
        field_names = [
            "class_of_admission",
            "class_of_leaving",
            "reason_for_leaving",
            "educational_attainment",
            "subjects_offered",
            "co_curricular_activities",
            "prizes_and_honors",
            "office_held",
            "administrator_remarks",
            "principal_name",
        ]
        for field_name in field_names:
            if field_name in request.data:
                setattr(record, field_name, str(request.data.get(field_name) or "").strip())
        for field_name in ["date_of_leaving", "issue_date"]:
            if field_name in request.data:
                raw_value = str(request.data.get(field_name) or "").strip()
                setattr(record, field_name, parse_date(raw_value) if raw_value else None)
        record.school = user.tenant
        record.updated_by = user
        record.save()

    payload = {
        "school": _school_payload(user.tenant, request),
        "student": _student_document_payload(student_profile, request=request),
        "testimonial": _testimonial_payload(record, student_profile, request=request),
    }
    return Response({
        "success": True,
        "message": "Testimonial generated." if should_generate else ("Testimonial preview loaded." if request.method == "GET" else "Testimonial details saved."),
        "token_used": False,
        "tokens_used": 0,
        "document_type": "testimonial",
        **payload,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_student(request):
    user = request.user
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    student_email = str(request.data.get("student_email") or request.data.get("email") or "").strip().lower()
    if not student_email:
        return Response(
            {"success": False, "message": "student_email is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Resolved before _ensure_student_profile_for_tenant runs, since that
    # helper silently returns an existing profile instead of creating one -
    # only a genuinely new student should get an activation token auto-
    # assigned below, never a repeat save of an existing one.
    existing_user_for_email = User.objects.filter(email__iexact=student_email).first()
    is_new_student = not (existing_user_for_email and StudentProfile.objects.filter(user=existing_user_for_email).exists())

    first_name = str(request.data.get("first_name", "")).strip()
    middle_name = str(request.data.get("middle_name", "")).strip()
    last_name = str(request.data.get("last_name", "")).strip()
    guardian_name = str(request.data.get("guardian_name", "")).strip()
    guardian_phone = str(request.data.get("guardian_phone", "")).strip()
    guardian_email = str(request.data.get("guardian_email", "")).strip()
    guardian_relation = str(request.data.get("guardian_relation", "")).strip() or "Guardian"
    second_guardian_name = str(request.data.get("second_guardian_name", "")).strip()
    second_guardian_phone = str(request.data.get("second_guardian_phone", "")).strip()
    second_guardian_email = str(request.data.get("second_guardian_email", "")).strip()
    second_guardian_relation = str(request.data.get("second_guardian_relation", "")).strip()
    state_of_origin = str(request.data.get("state_of_origin", "")).strip()
    local_government = str(request.data.get("local_government", "")).strip()
    gender = str(request.data.get("gender", "")).strip()
    disability = str(request.data.get("disability", "no")).strip() or "no"
    medical_records = str(request.data.get("medical_records", "")).strip()
    blood_group = str(request.data.get("blood_group", "")).strip()
    student_type = str(request.data.get("student_type", "")).strip()
    extra_curricular_activity_title_id = request.data.get("extra_curricular_activity_title_id")
    home_address = str(request.data.get("home_address", "")).strip()
    date_of_birth_raw = str(request.data.get("date_of_birth", "")).strip()
    if gender and gender not in {"M", "F", "O", "N"}:
        return Response(
            {"success": False, "message": "gender must be one of M, F, O, or N."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    student_password = str(request.data.get("student_password", "")).strip()
    confirm_student_password = str(request.data.get("confirm_student_password", "")).strip()
    profile_picture = request.FILES.get("profile_picture")
    class_id = request.data.get("class_id")
    admission_date_raw = str(request.data.get("admission_date", "")).strip()
    try:
        extra_curricular_activity_title = _resolve_student_activity_title(user, extra_curricular_activity_title_id)
        student_profile = _ensure_student_profile_for_tenant(
            user=user,
            email=student_email,
            first_name=first_name,
            middle_name=middle_name,
            last_name=last_name,
            guardian_name=guardian_name,
            guardian_phone=guardian_phone,
            guardian_email=guardian_email,
            guardian_relation=guardian_relation,
            second_guardian_name=second_guardian_name,
            second_guardian_phone=second_guardian_phone,
            second_guardian_email=second_guardian_email,
            second_guardian_relation=second_guardian_relation,
            state_of_origin=state_of_origin,
            local_government=local_government,
            disability=disability,
            medical_records=medical_records,
            blood_group=blood_group,
            student_type=student_type,
            extra_curricular_activity_title=extra_curricular_activity_title,
            home_address=home_address,
            profile_picture=profile_picture,
            student_password=student_password,
            confirm_student_password=confirm_student_password,
        )
        try:
            ensure_student_wallet(student_profile.user)
        except Exception:
            pass
    except ValueError as exc:
        return Response(
            {"success": False, "message": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    student_user = student_profile.user
    user_update_fields = []
    if first_name and student_user.first_name != first_name:
        student_user.first_name = first_name
        user_update_fields.append("first_name")
    if "middle_name" in request.data and student_user.middle_name != middle_name:
        student_user.middle_name = middle_name
        user_update_fields.append("middle_name")
    if last_name and student_user.last_name != last_name:
        student_user.last_name = last_name
        user_update_fields.append("last_name")
    if gender in {"M", "F", "O", "N"} and student_user.gender != gender:
        student_user.gender = gender
        user_update_fields.append("gender")
    if date_of_birth_raw:
        date_of_birth = parse_date(date_of_birth_raw)
        if not date_of_birth:
            return Response(
                {"success": False, "message": "date_of_birth must be in YYYY-MM-DD format."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if student_user.date_of_birth != date_of_birth:
            student_user.date_of_birth = date_of_birth
            user_update_fields.append("date_of_birth")
    if user_update_fields:
        student_user.save(update_fields=user_update_fields)

    profile_update_fields = []
    if guardian_name and student_profile.guardian_name != guardian_name:
        student_profile.guardian_name = guardian_name
        profile_update_fields.append("guardian_name")
    if guardian_phone and student_profile.guardian_phone != guardian_phone:
        student_profile.guardian_phone = guardian_phone
        profile_update_fields.append("guardian_phone")
    if guardian_email and student_profile.guardian_email != guardian_email:
        student_profile.guardian_email = guardian_email
        profile_update_fields.append("guardian_email")
    if guardian_relation and student_profile.guardian_relation != guardian_relation:
        student_profile.guardian_relation = guardian_relation
        profile_update_fields.append("guardian_relation")
    secondary_guardian_values = {
        "second_guardian_name": second_guardian_name,
        "second_guardian_phone": second_guardian_phone,
        "second_guardian_email": second_guardian_email,
        "second_guardian_relation": second_guardian_relation,
    }
    for field_name, next_value in secondary_guardian_values.items():
        if next_value and getattr(student_profile, field_name) != next_value:
            setattr(student_profile, field_name, next_value)
            profile_update_fields.append(field_name)
    if state_of_origin and student_profile.state_of_origin != state_of_origin:
        student_profile.state_of_origin = state_of_origin
        profile_update_fields.append("state_of_origin")
    if local_government and student_profile.local_government != local_government:
        student_profile.local_government = local_government
        profile_update_fields.append("local_government")
    for field, value in {
        "disability": disability,
        "medical_conditions": medical_records,
        "blood_group": blood_group,
        "student_type": student_type,
        "home_address": home_address,
    }.items():
        if value and getattr(student_profile, field) != value:
            setattr(student_profile, field, value)
            profile_update_fields.append(field)

    if extra_curricular_activity_title_id not in (None, ""):
        extra_curricular_activity_title = _resolve_student_activity_title(user, extra_curricular_activity_title_id)
        new_activity_title_id = extra_curricular_activity_title.id if extra_curricular_activity_title else None
        if student_profile.extra_curricular_activity_title_id != new_activity_title_id:
            student_profile.extra_curricular_activity_title = extra_curricular_activity_title
            profile_update_fields.append("extra_curricular_activity_title")

    if class_id not in (None, ""):
        assigned_class = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)
        if student_profile.current_class_id != assigned_class.id:
            student_profile.current_class = assigned_class
            profile_update_fields.append("current_class")

    if admission_date_raw:
        admission_date = parse_date(admission_date_raw)
        if not admission_date:
            return Response(
                {"success": False, "message": "admission_date must be in YYYY-MM-DD format."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if student_profile.admission_date != admission_date:
            student_profile.admission_date = admission_date
            profile_update_fields.append("admission_date")

    if profile_update_fields:
        student_profile.save(update_fields=profile_update_fields)

    if "subject_ids" in request.data:
        subject_ids = _parse_id_list(_request_multi_value(request, "subject_ids"))
        subjects = _scope_to_user_tenant(Subject.objects.all(), user).filter(id__in=subject_ids)
        student_profile.subjects.set(subjects)
    elif student_profile.current_class_id and not student_profile.subjects.exists():
        # New student (or a class just assigned for the first time) with no
        # explicit subject list given - default to the class's own shared
        # subjects, so an admin only has to open this student's own list if
        # it needs to differ from their classmates'.
        student_profile.subjects.set(student_profile.current_class.subjects.all())

    _sync_student_finance_for_class(student_profile, actor=user)
    student_profile.refresh_from_db()
    guardians = _sync_student_guardians_to_parent_directory(student_profile)

    token_assigned = False
    token_message = ""
    if is_new_student:
        from finance.services import assign_monthly_activation_credits

        try:
            assign_monthly_activation_credits(
                user.tenant, scope="student", months=1, actor=user, student_id=str(student_profile.id)
            )
            token_assigned = True
        except ValueError as exc:
            token_message = str(exc)

        # A sibling added to a family that already has a virtual account -
        # provision_parent_dva's own welcome text (finance/services.py) only
        # fires when a *new* parent/account is created, which this is not.
        # Fire it here instead, synchronously, since the account already
        # exists and there is nothing to wait on.
        from finance.models import ParentVirtualAccount
        from finance.services import send_parent_virtual_account_sms

        student_name = student_user.get_full_name() or student_user.email
        for guardian_profile in guardians:
            vac = ParentVirtualAccount.objects.filter(parent=guardian_profile.user, is_active=True).first()
            if not vac:
                continue
            try:
                send_parent_virtual_account_sms(vac, student_names=[student_name])
            except Exception:
                logger.exception("Virtual account welcome SMS failed for student %s", student_profile.id)

    return Response(
        {
            "success": True,
            "message": "Student saved.",
            "student": _student_payload(student_profile, request=request),
            "token_assigned": token_assigned,
            "token_message": token_message,
        },
        status=status.HTTP_201_CREATED,
    )


def _student_import_request(request):
    """Shared by the preview and commit endpoints: the admin check, the rows and
    the options that change what a row becomes. Returns (rows, options, error)."""
    from users import student_import

    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return None, None, Response(
            {"success": False, "message": "Only school admins can import students."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not user.tenant:
        return None, None, Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    class_map = request.data.get("class_map") or {}
    if isinstance(class_map, str):
        try:
            class_map = json.loads(class_map)
        except ValueError:
            class_map = {}
    options = {
        "default_class_id": str(request.data.get("default_class_id") or "").strip(),
        "class_map": class_map if isinstance(class_map, dict) else {},
        "email_domain": str(request.data.get("email_domain") or "").strip(),
    }

    uploaded = request.FILES.get("file")
    try:
        if uploaded:
            rows = student_import.read_upload(uploaded)
        else:
            raw_rows = request.data.get("rows")
            if not isinstance(raw_rows, list) or not raw_rows:
                raise student_import.ImportFileError("Attach a CSV file of students.")
            if len(raw_rows) > student_import.MAX_ROWS:
                raise student_import.ImportFileError("Too many students in one import.")
            allowed = set(student_import.TEMPLATE_COLUMNS) | {"line"}
            rows = [
                {key: value for key, value in item.items() if key in allowed}
                for item in raw_rows
                if isinstance(item, dict)
            ]
    except student_import.ImportFileError as exc:
        return None, None, Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return rows, options, None


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def student_import_preview(request):
    """Check a student spreadsheet and report what importing it would do,
    without saving anything. Send `file` the first time; send back `rows`
    (the `source_rows` of the first answer) plus a `class_map` to re-check."""
    from users import student_import

    rows, options, error = _student_import_request(request)
    if error:
        return error
    result = student_import.build_preview(request.user, rows, **options)

    from finance.services import get_or_create_activation_credit_pool

    try:
        available_tokens = int(get_or_create_activation_credit_pool(request.user.tenant).balance)
    except Exception:
        available_tokens = 0
    payload = {
        "success": True,
        **result,
        "activation_tokens": {"available": available_tokens, "needed": result["counts"]["create"]},
    }
    if request.FILES.get("file"):
        payload["source_rows"] = rows
    return Response(payload)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def student_import_commit(request):
    """Create one small batch of the previewed students. The browser calls this
    repeatedly; each answer lists the new students with their first passwords,
    which are not stored anywhere in readable form."""
    from users import student_import

    rows, options, error = _student_import_request(request)
    if error:
        return error
    assign_tokens = str(request.data.get("assign_tokens") or "").strip().lower() in {"1", "true", "yes", "on"}
    try:
        result = student_import.commit_rows(request.user, rows, assign_tokens=assign_tokens, **options)
    except student_import.ImportFileError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"success": True, **result})


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def student_detail(request, student_id):
    user = request.user
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related("user", "current_class", "extra_curricular_activity_title").filter(user__tenant=user.tenant),
        id=student_id,
    )
    student_user = student_profile.user

    if request.method == "DELETE":
        from finance.models import Wallet

        wallet = Wallet.objects.filter(user=student_user).first()
        if wallet and wallet.balance > 0 and not _to_bool(request.data.get("confirm_wallet_forfeit"), default=False):
            # Wallet.user is CASCADE - deleting the student silently destroys
            # any credit balance (overpayment, etc.) with it, with no refund,
            # no alert, and nothing in the archive to show it ever existed.
            return Response(
                {
                    "success": False,
                    "message": (
                        f"{student_user.get_full_name() or student_user.email} has a wallet credit balance of "
                        f"₦{wallet.balance} - deleting them forfeits it permanently with no record. "
                        "Refund or resolve it first, or resend with confirm_wallet_forfeit=true to delete anyway."
                    ),
                    "wallet_balance": str(wallet.balance),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        student_user.delete()
        return Response({"success": True, "message": "Student deleted."})

    user_update_fields = []
    profile_update_fields = []

    if "email" in request.data:
        new_email = str(request.data.get("email", "")).strip().lower()
        if not new_email:
            return Response(
                {"success": False, "message": "email cannot be blank."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        email_taken = User.objects.filter(email__iexact=new_email).exclude(id=student_user.id).exists()
        if email_taken:
            return Response(
                {"success": False, "message": "A user with this email already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if student_user.email != new_email:
            student_user.email = new_email
            user_update_fields.append("email")

    if "gender" in request.data:
        gender = str(request.data.get("gender") or "").strip()
        if gender and gender not in {"M", "F", "O", "N"}:
            return Response(
                {"success": False, "message": "gender must be one of M, F, O, or N."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        normalized_gender = gender or None
        if student_user.gender != normalized_gender:
            student_user.gender = normalized_gender
            user_update_fields.append("gender")

    for field in ("first_name", "middle_name", "last_name"):
        if field in request.data:
            new_value = str(request.data.get(field) or "").strip()
            if getattr(student_user, field) != new_value:
                setattr(student_user, field, new_value)
                user_update_fields.append(field)

    if "phone" in request.data:
        new_phone = str(request.data.get("phone") or "").strip()
        if new_phone:
            try:
                User.phone_regex(new_phone)
            except DjangoValidationError as exc:
                return Response(
                    {"success": False, "message": " ".join(exc.messages)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if student_user.phone != new_phone:
            student_user.phone = new_phone
            user_update_fields.append("phone")

    if "is_active" in request.data:
        new_active = _to_bool(request.data.get("is_active"), default=student_user.is_active)
        if student_user.is_active != new_active:
            student_user.is_active = new_active
            user_update_fields.append("is_active")

    if "student_password" in request.data or "confirm_student_password" in request.data:
        new_password = str(request.data.get("student_password") or "").strip()
        confirm_password = str(request.data.get("confirm_student_password") or "").strip()
        if not new_password and not confirm_password:
            return Response(
                {"success": False, "message": "student_password is required when updating a password."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            validated_password = _validate_student_password(new_password, confirm_password)
        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        student_user.set_password(validated_password)
        user_update_fields.append("password")

    profile_picture = request.FILES.get("profile_picture")
    if profile_picture:
        student_user.profile_picture = profile_picture
        user_update_fields.append("profile_picture")

    if "guardian_name" in request.data:
        new_guardian_name = str(request.data.get("guardian_name") or "").strip()
        if not new_guardian_name:
            return Response(
                {"success": False, "message": "guardian_name cannot be blank."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if student_profile.guardian_name != new_guardian_name:
            student_profile.guardian_name = new_guardian_name
            profile_update_fields.append("guardian_name")

    if "guardian_phone" in request.data:
        new_guardian_phone = str(request.data.get("guardian_phone") or "").strip()
        if student_profile.guardian_phone != new_guardian_phone:
            student_profile.guardian_phone = new_guardian_phone
            profile_update_fields.append("guardian_phone")

    guardian_optional_fields = [
        "guardian_email",
        "guardian_relation",
        "second_guardian_name",
        "second_guardian_phone",
        "second_guardian_email",
        "second_guardian_relation",
    ]
    for field_name in guardian_optional_fields:
        if field_name in request.data:
            new_value = str(request.data.get(field_name) or "").strip()
            if field_name == "guardian_relation" and not new_value:
                new_value = "Guardian"
            if getattr(student_profile, field_name) != new_value:
                setattr(student_profile, field_name, new_value)
                profile_update_fields.append(field_name)

    if "state_of_origin" in request.data:
        new_state_of_origin = str(request.data.get("state_of_origin") or "").strip()
        if student_profile.state_of_origin != new_state_of_origin:
            student_profile.state_of_origin = new_state_of_origin
            profile_update_fields.append("state_of_origin")

    if "local_government" in request.data:
        new_local_government = str(request.data.get("local_government") or "").strip()
        if student_profile.local_government != new_local_government:
            student_profile.local_government = new_local_government
            profile_update_fields.append("local_government")

    if "date_of_birth" in request.data:
        raw_date_of_birth = str(request.data.get("date_of_birth") or "").strip()
        date_of_birth = parse_date(raw_date_of_birth) if raw_date_of_birth else None
        if raw_date_of_birth and not date_of_birth:
            return Response(
                {"success": False, "message": "date_of_birth must be in YYYY-MM-DD format."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if student_user.date_of_birth != date_of_birth:
            student_user.date_of_birth = date_of_birth
            user_update_fields.append("date_of_birth")

    profile_field_map = {
        "disability": "disability",
        "medical_records": "medical_conditions",
        "blood_group": "blood_group",
        "student_type": "student_type",
        "home_address": "home_address",
    }
    for payload_field, model_field in profile_field_map.items():
        if payload_field in request.data:
            next_value = str(request.data.get(payload_field) or "").strip()
            if getattr(student_profile, model_field) != next_value:
                setattr(student_profile, model_field, next_value)
                profile_update_fields.append(model_field)

    if "extra_curricular_activity_title_id" in request.data:
        raw_title_id = request.data.get("extra_curricular_activity_title_id")
        if raw_title_id in (None, ""):
            if student_profile.extra_curricular_activity_title_id is not None:
                student_profile.extra_curricular_activity_title = None
                profile_update_fields.append("extra_curricular_activity_title")
        else:
            activity_title = _resolve_student_activity_title(user, raw_title_id)
            new_activity_title_id = activity_title.id if activity_title else None
            if student_profile.extra_curricular_activity_title_id != new_activity_title_id:
                student_profile.extra_curricular_activity_title = activity_title
                profile_update_fields.append("extra_curricular_activity_title")

    if "class_id" in request.data:
        raw_class_id = request.data.get("class_id")
        if raw_class_id in (None, ""):
            if student_profile.current_class_id is not None:
                student_profile.current_class = None
                profile_update_fields.append("current_class")
        else:
            assigned_class = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=raw_class_id)
            if student_profile.current_class_id != assigned_class.id:
                student_profile.current_class = assigned_class
                profile_update_fields.append("current_class")

    if "admission_date" in request.data:
        raw_admission_date = str(request.data.get("admission_date") or "").strip()
        if not raw_admission_date:
            return Response(
                {"success": False, "message": "admission_date cannot be blank."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        admission_date = parse_date(raw_admission_date)
        if not admission_date:
            return Response(
                {"success": False, "message": "admission_date must be in YYYY-MM-DD format."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if student_profile.admission_date != admission_date:
            student_profile.admission_date = admission_date
            profile_update_fields.append("admission_date")

    if "subject_ids" in request.data:
        subject_ids = _parse_id_list(_request_multi_value(request, "subject_ids"))
        subjects = _scope_to_user_tenant(Subject.objects.all(), user).filter(id__in=subject_ids)
        student_profile.subjects.set(subjects)
    elif student_profile.current_class_id and not student_profile.subjects.exists():
        # A class just assigned for the first time, with no explicit subject
        # list given - default to the class's own shared subjects.
        student_profile.subjects.set(student_profile.current_class.subjects.all())

    try:
        _check_phone_lengths(
            phone=student_user.phone,
            guardian_phone=student_profile.guardian_phone,
            second_guardian_phone=student_profile.second_guardian_phone,
        )
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    if user_update_fields:
        student_user.save(update_fields=sorted(set(user_update_fields)))
    if profile_update_fields:
        student_profile.save(update_fields=sorted(set(profile_update_fields)))

    if "current_class" in profile_update_fields:
        _sync_student_finance_for_class(student_profile, actor=user)

    student_profile.refresh_from_db()
    _sync_student_guardians_to_parent_directory(student_profile)
    return Response(
        {
            "success": True,
            "message": "Student updated.",
            "student": _student_payload(student_profile, request=request),
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def enrollments_snapshot(request):
    user = request.user
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    enrollments = (
        StudentEnrollment.objects.filter(school=user.tenant)
        .select_related("student__user", "assigned_class", "created_by", "school", "enrollment_message")
        .prefetch_related("exams")
        .order_by("-created_at")
    )
    classes_qs = _scope_to_user_tenant(Class.objects.all(), user)
    exams_qs = _scope_to_user_tenant(Exam.objects.all(), user)
    students_qs = StudentProfile.objects.filter(user__tenant=user.tenant).select_related("user").order_by("user__email")

    return Response(
        {
            "success": True,
            "summary": {
                "total_enrollments": enrollments.count(),
                "students_with_enrollment": enrollments.values("student_id").distinct().count(),
                "enrollments_with_class": enrollments.exclude(assigned_class__isnull=True).count(),
                "enrollments_with_exam": enrollments.filter(exams__isnull=False).distinct().count(),
            },
            "enrollments": [_enrollment_payload(item, request=request) for item in enrollments[:25]],
            "options": {
                "students": [
                    {
                        "id": str(student.id),
                        "name": student.user.get_full_name(),
                        "email": student.user.email,
                        "profile_picture": _profile_picture_url(request, student.user),
                        "student_id": student.student_id,
                    }
                    for student in students_qs[:100]
                ],
                "classes": [
                    {
                        "id": class_obj.id,
                        "label": _class_label(class_obj),
                    }
                    for class_obj in classes_qs.order_by("name", "section")[:100]
                ],
                "exams": [
                    {
                        "id": exam.id,
                        "title": exam.title,
                    }
                    for exam in exams_qs.order_by("-start_date", "title")[:100]
                ],
            },
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_enrollment(request):
    user = request.user
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    student_profile = None
    profile_picture = request.FILES.get("profile_picture")
    student_id = request.data.get("student_id")
    if student_id:
        student_profile = get_object_or_404(
            StudentProfile.objects.select_related("user").filter(user__tenant=user.tenant),
            id=student_id,
        )
        if profile_picture:
            student_profile.user.profile_picture = profile_picture
            student_profile.user.save(update_fields=["profile_picture"])
    else:
        email = str(request.data.get("student_email", "")).strip().lower()
        if not email:
            return Response(
                {"success": False, "message": "student_id or student_email is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        student_password = str(request.data.get("student_password", "")).strip()
        confirm_student_password = str(request.data.get("confirm_student_password", "")).strip()

        try:
            student_profile = _ensure_student_profile_for_tenant(
                user=user,
                email=email,
                first_name=str(request.data.get("first_name", "")).strip(),
                middle_name=str(request.data.get("middle_name", "")).strip(),
                last_name=str(request.data.get("last_name", "")).strip(),
                guardian_name=str(request.data.get("guardian_name", "")).strip(),
                guardian_phone=str(request.data.get("guardian_phone", "")).strip(),
                guardian_email=str(request.data.get("guardian_email", "")).strip(),
                guardian_relation=str(request.data.get("guardian_relation", "")).strip() or "Guardian",
                second_guardian_name=str(request.data.get("second_guardian_name", "")).strip(),
                second_guardian_phone=str(request.data.get("second_guardian_phone", "")).strip(),
                second_guardian_email=str(request.data.get("second_guardian_email", "")).strip(),
                second_guardian_relation=str(request.data.get("second_guardian_relation", "")).strip(),
                profile_picture=profile_picture,
                student_password=student_password,
                confirm_student_password=confirm_student_password,
            )
        except ValueError as exc:
            return Response(
                {"success": False, "message": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

    assigned_class = None
    class_id = request.data.get("class_id")
    if class_id not in (None, ""):
        assigned_class = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)

    exam_ids = request.data.get("exam_ids")
    if hasattr(request.data, "getlist"):
        listed = [item for item in request.data.getlist("exam_ids") if str(item).strip()]
        if listed:
            exam_ids = listed
    if exam_ids in (None, ""):
        exam_ids = []
    if isinstance(exam_ids, str):
        exam_ids = [item.strip() for item in exam_ids.split(",") if item.strip()]
    if not isinstance(exam_ids, list):
        return Response(
            {"success": False, "message": "exam_ids must be an array or comma-separated string."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    normalized_exam_ids = []
    for raw_exam_id in exam_ids:
        try:
            normalized_exam_ids.append(int(str(raw_exam_id).strip()))
        except Exception:
            return Response(
                {"success": False, "message": "exam_ids must contain numeric exam IDs."},
                status=status.HTTP_400_BAD_REQUEST,
            )
    normalized_exam_ids = sorted(set(normalized_exam_ids))

    valid_exam_qs = _scope_to_user_tenant(Exam.objects.all(), user).filter(id__in=normalized_exam_ids)
    valid_exam_ids = list(valid_exam_qs.values_list("id", flat=True))
    if normalized_exam_ids and len(valid_exam_ids) != len(normalized_exam_ids):
        return Response(
            {"success": False, "message": "One or more exam_ids are invalid for this school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    enrollment = StudentEnrollment.objects.create(
        school=user.tenant,
        student=student_profile,
        assigned_class=assigned_class,
        created_by=user,
        welcome_subject=str(request.data.get("welcome_subject", "")).strip() or "Enrollment update",
        welcome_message=str(request.data.get("welcome_message", "")).strip(),
    )
    if valid_exam_ids:
        enrollment.exams.set(valid_exam_ids)

    enrollment.apply_links()
    enrollment.refresh_from_db()
    enrollment = (
        StudentEnrollment.objects.filter(pk=enrollment.pk)
        .select_related("student__user", "assigned_class", "created_by", "school", "enrollment_message")
        .prefetch_related("exams")
        .first()
    )

    return Response(
        {
            "success": True,
            "message": "Enrollment created and linked successfully.",
            "enrollment": _enrollment_payload(enrollment, request=request),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def teachers_snapshot(request):
    user = request.user
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    teachers = (
        TeacherProfile.objects.select_related("user")
        .prefetch_related("subjects", "assigned_classes")
        .filter(user__tenant=user.tenant)
        .order_by("-created_at")
    )

    return Response(
        {
            "success": True,
            "summary": {
                "total_teachers": teachers.count(),
                "active_teachers": teachers.filter(user__is_active=True).count(),
                "full_time_teachers": teachers.filter(employment_type="full_time").count(),
                "with_specialization": teachers.exclude(specialization="").exclude(
                    specialization__iexact="Not specified"
                ).count(),
            },
            "teachers": [_teacher_payload(item, request=request) for item in teachers[:25]],
            "options": {
                "employment_types": [
                    {"value": value, "label": label}
                    for value, label in TeacherProfile.EMPLOYMENT_TYPES
                ],
                "subjects": [
                    {"id": item.id, "name": item.name, "code": item.code}
                    for item in _scope_to_user_tenant(Subject.objects.all(), user)[:200]
                ],
                "classes": [
                    {"id": item.id, "name": item.name, "section": item.section, "label": _class_label(item)}
                    for item in _scope_to_user_tenant(Class.objects.all(), user).order_by("name", "section")[:200]
                ],
            },
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def id_cards_snapshot(request):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can generate ID cards."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    students = (
        StudentProfile.objects.select_related("user", "current_class")
        .filter(user__tenant=user.tenant)
        .order_by("user__first_name", "user__last_name")[:500]
    )
    card_assigned_user_ids = set(
        CardAssignment.objects.filter(tenant=user.tenant, status="active").values_list("holder_id", flat=True)
    )
    teachers = (
        TeacherProfile.objects.select_related("user")
        .prefetch_related("subjects", "assigned_classes")
        .filter(user__tenant=user.tenant)
        .order_by("user__first_name", "user__last_name")[:500]
    )
    teacher_user_ids = {item.user_id for item in teachers}
    staff_people = []
    if StaffProfile is not None:
        staff_people = [
            _id_card_staff_payload(item, request=request)
            for item in StaffProfile.objects.select_related("user")
            .filter(tenant=user.tenant)
            .exclude(user_id__in=teacher_user_ids)
            .order_by("first_name", "last_name")[:500]
        ]
    admin_people = [
        _id_card_admin_payload(item, request=request)
        for item in User.objects.filter(tenant=user.tenant, role__in=ADMIN_ROLES).order_by("first_name", "last_name")
    ]

    people = [
        *[
            _id_card_student_payload(item, request=request, card_assigned=item.user_id in card_assigned_user_ids)
            for item in students
        ],
        *[_id_card_teacher_payload(item, request=request) for item in teachers],
        *staff_people,
        *admin_people,
    ]

    return Response(
        {
            "success": True,
            "school": _school_identity_payload(user.tenant, request=request),
            "summary": {
                "students": len([item for item in people if item["person_type"] == "student"]),
                "teaching_staff": len([item for item in people if item["person_type"] == "teacher"]),
                "other_staff": len([item for item in people if item["person_type"] == "staff"]),
                "admins": len(admin_people),
                "total": len(people),
            },
            "people": people,
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def id_card_qr_code(request):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only administrators can generate ID card QR codes."},
            status=status.HTTP_403_FORBIDDEN,
        )
    person = _resolve_id_card_person(
        user,
        request.query_params.get("person_type"),
        request.query_params.get("person_id"),
        request=request,
    )
    if not person:
        return Response({"success": False, "message": "ID card profile not found."}, status=status.HTTP_404_NOT_FOUND)

    is_download = request.query_params.get("download") == "true"

    qr_payload = _id_card_qr_data_url(request, user.tenant, person)
    verify_url = qr_payload["verify_url"]

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=3)
    qr.add_data(verify_url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#08111f", back_color="white")
    image_io = io.BytesIO()
    image.save(image_io, "PNG")
    image_io.seek(0)
    response = FileResponse(image_io, content_type="image/png")
    response["Content-Disposition"] = f'inline; filename="{person["unique_id"]}_id_card_qr.png"'
    if is_download:
        if person["person_type"] == "student":
            StudentProfile.objects.filter(id=person["id"], user__tenant=user.tenant).update(id_card_generated_at=timezone.now())
        response["X-Token-Used"] = "0"
        response["X-Token-Message"] = "ID card generated."
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def id_card_bulk_export_pdf(request):
    """Bulk ID card ZIP export for AdminIdCardsScreen's handleBulkExport.
    Renders each selected person's card to a real, text-based PDF via a
    headless-Chromium print (see id_card_pdf.py) - visually matching the
    live design while also producing genuinely selectable/editable text,
    the same quality a browser's own "Save as PDF" gives a single card,
    just batched server-side so it works for many people in one zip."""
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only administrators can export ID cards."}, status=status.HTTP_403_FORBIDDEN)
    if not user.tenant:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    requested = request.data.get("people")
    if not isinstance(requested, list) or not requested:
        return Response({"success": False, "message": "Select at least one person to export."}, status=status.HTTP_400_BAD_REQUEST)
    if len(requested) > id_card_pdf.BULK_EXPORT_LIMIT:
        return Response(
            {
                "success": False,
                "message": f"You can export up to {id_card_pdf.BULK_EXPORT_LIMIT} cards at once - please select fewer and try again.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    people = []
    for item in requested:
        if not isinstance(item, dict):
            continue
        try:
            # _resolve_id_card_person raises Http404 (get_object_or_404) for
            # a well-shaped but nonexistent id - one bad/stale entry in a
            # large selection must not abort the whole export.
            person = _resolve_id_card_person(user, item.get("person_type"), item.get("person_id"), request=request)
        except Http404:
            continue
        if person:
            people.append(person)
    if not people:
        return Response({"success": False, "message": "None of the selected people could be found."}, status=status.HTTP_404_NOT_FOUND)

    brand = _school_identity_payload(user.tenant, request=request)
    theme = brand.get("document_theme") or {}
    qr_data_urls = {}
    generated_student_ids = []
    for person in people:
        key = f'{person["person_type"]}:{person["id"]}'
        qr_data_urls[key] = _id_card_qr_data_url(request, user.tenant, person)["qr_data_url"]
        if person["person_type"] == "student":
            generated_student_ids.append(person["id"])
    if generated_student_ids:
        StudentProfile.objects.filter(id__in=generated_student_ids, user__tenant=user.tenant).update(id_card_generated_at=timezone.now())

    try:
        zip_bytes, exported = id_card_pdf.generate_id_cards_zip(people, brand, theme, qr_data_urls)
    except Exception:
        logger.exception("ID card bulk PDF export failed for tenant %s", user.tenant_id)
        return Response(
            {"success": False, "message": "Could not generate the ID cards. Please try again, or contact support if this keeps happening."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    if not exported:
        return Response({"success": False, "message": "Could not render any of the selected cards."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    response = HttpResponse(zip_bytes, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="id-cards-{timezone.now().date().isoformat()}.zip"'
    return response


@api_view(["GET", "POST"])
@permission_classes([AllowAny])
def id_card_verify(request):
    token = str(request.query_params.get("token") or request.data.get("token") or "").strip()
    if not token:
        return Response({"success": False, "message": "Verification token is required."}, status=status.HTTP_400_BAD_REQUEST)
    try:
        payload = signing.loads(token, salt=ID_CARD_SIGNING_SALT, max_age=60 * 60 * 24 * 365 * 10)
    except SignatureExpired:
        return Response({"success": False, "message": "This ID card verification token has expired."}, status=status.HTTP_400_BAD_REQUEST)
    except BadSignature:
        return Response({"success": False, "message": "Invalid ID card verification token."}, status=status.HTTP_400_BAD_REQUEST)
    tenant = SchoolTenant.objects.filter(id=payload.get("tenant_id"), is_active=True).first()
    if not tenant:
        return Response({"success": False, "message": "School could not be verified."}, status=status.HTTP_404_NOT_FOUND)
    person = _resolve_id_card_person_for_tenant(
        tenant,
        payload.get("person_type"),
        payload.get("person_id"),
        request=request,
    )
    if not person or str(person.get("unique_id") or "") != str(payload.get("unique_id") or ""):
        return Response({"success": False, "message": "ID card profile could not be verified."}, status=status.HTTP_404_NOT_FOUND)

    if request.method == "GET":
        return Response(
            {
                "success": True,
                "challenge_required": True,
                "verified": False,
                "message": "Enter the email and ID on the card to verify this profile.",
                "school": _school_identity_payload(tenant, request=request),
                "challenge": _id_card_challenge_payload(person),
            }
        )

    email = str(request.data.get("email") or "").strip()
    unique_id = str(request.data.get("unique_id") or request.data.get("student_id") or request.data.get("staff_id") or "").strip()
    if not email or not unique_id:
        return Response(
            {"success": False, "message": "Email and ID are required to verify this card."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not _id_card_credentials_match(person, email, unique_id):
        return Response(
            {"success": False, "message": "Email and ID do not match this card."},
            status=status.HTTP_403_FORBIDDEN,
        )

    is_active = bool(person.get("is_active"))
    return Response(
        {
            "success": True,
            "verified": True,
            "active": is_active,
            "valid": is_active,
            "status": "active" if is_active else "inactive",
            "message": "ID card verified." if is_active else "ID card belongs to this school, but the profile is inactive.",
            "school": _school_identity_payload(tenant, request=request),
            "person": _public_id_card_verification_person(person),
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_my_id_card(request):
    user = request.user
    if user.role != "student":
        return Response(
            {"success": False, "message": "Only student accounts can view their ID card."},
            status=status.HTTP_403_FORBIDDEN,
        )
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    student_profile = StudentProfile.objects.select_related("user", "current_class").filter(user=user).first()
    if not student_profile:
        return Response(
            {"success": False, "message": "Your student profile is not ready."},
            status=status.HTTP_404_NOT_FOUND,
        )
    if not student_profile.id_card_generated_at:
        return Response(
            {
                "success": True,
                "available": False,
                "was_new": False,
                "school": _school_identity_payload(user.tenant, request=request),
                "message": "Your school admin has not generated your ID card yet.",
            }
        )

    person = _id_card_student_payload(student_profile, request=request)
    qr_payload = _id_card_qr_data_url(request, user.tenant, person)
    was_new = bool(
        student_profile.id_card_generated_at
        and (
            not student_profile.id_card_viewed_at
            or student_profile.id_card_generated_at > student_profile.id_card_viewed_at
        )
    )
    if was_new:
        student_profile.id_card_viewed_at = timezone.now()
        student_profile.save(update_fields=["id_card_viewed_at", "updated_at"])

    return Response(
        {
            "success": True,
            "available": True,
            "was_new": was_new,
            "school": _school_identity_payload(user.tenant, request=request),
            "person": person,
            **qr_payload,
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def id_card_scan_attendance(request):
    user = request.user
    if user.role not in {"teacher", *ADMIN_ROLES}:
        return Response(
            {"success": False, "message": "Only teachers and school administrators can scan student ID cards for attendance."},
            status=status.HTTP_403_FORBIDDEN,
        )
    school = _resolve_school_tenant_for_user(user)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    token = _id_card_token_from_request(request)
    if not token:
        return Response(
            {"success": False, "message": "Scan a valid student ID card QR code."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        payload = signing.loads(token, salt=ID_CARD_SIGNING_SALT, max_age=60 * 60 * 24 * 365 * 10)
    except SignatureExpired:
        return Response({"success": False, "message": "This ID card QR code has expired."}, status=status.HTTP_400_BAD_REQUEST)
    except BadSignature:
        return Response({"success": False, "message": "Invalid ID card QR code."}, status=status.HTTP_400_BAD_REQUEST)

    if str(payload.get("tenant_id") or "") != str(school.id):
        return Response(
            {"success": False, "message": "This ID card does not belong to your school."},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if str(payload.get("person_type") or "").lower() != "student":
        return Response(
            {"success": False, "message": "Only student ID cards can be used for student attendance."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    student_profile = StudentProfile.objects.select_related("user", "current_class").filter(
        id=payload.get("person_id"),
        user__tenant=school,
    ).first()
    if (
        not student_profile
        or str(student_profile.student_id or "") != str(payload.get("unique_id") or "")
        or not student_profile.user.is_active
    ):
        return Response(
            {"success": False, "message": "Student ID card could not be verified as active."},
            status=status.HTTP_404_NOT_FOUND,
        )

    if user.role == "teacher" and not _is_non_k12_school(user):
        assigned_class_ids = set(_teacher_assigned_classes(user).values_list("id", flat=True))
        if not student_profile.current_class_id or student_profile.current_class_id not in assigned_class_ids:
            return Response(
                {"success": False, "message": "You can only scan attendance for students in your assigned classes."},
                status=status.HTTP_403_FORBIDDEN,
            )

    try:
        location = _attendance_location_payload(request, require_location=False)
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    attendance_date = parse_date(str(request.data.get("date") or "")) or timezone.localdate()
    tenant_obj = _tenant_for_model(AttendanceRecord, user)
    try:
        attendance, action, message = _record_attendance_clock(
            student_user=student_profile.user,
            student_profile=student_profile,
            tenant_obj=tenant_obj,
            actor=user,
            location=location,
            attendance_date=attendance_date,
            requested_action=request.data.get("action"),
            school_name=school.name,
            school=school,
        )
    except AttendanceClockError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    return Response(
        {
            "success": True,
            "message": message,
            "action": action,
            "created": action == ATTENDANCE_EVENT_CLOCK_IN,
            "attendance": {
                "id": str(attendance.id),
                "student_id": student_profile.student_id,
                "student_name": student_profile.user.get_full_name(),
                "class_name": _class_label(attendance.class_group) if attendance.class_group else "Unassigned",
                "date": attendance.date,
                "status": attendance.status,
                **_attendance_clock_payload(attendance),
            },
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def scanner_attendance_history(request):
    """Attendance history for the SchoolDom Scanner app's History page.

    Deliberately separate from student_attendance_list, which is gated to
    Non-K12 schools only for its own unrelated QR-list feature - this one
    backs "Scan Student" (id_card_scan_attendance), which works at every
    school type, so its history view needs to as well. Scoped the same way
    id_card_scan_attendance itself scopes a scan: the whole school for
    admins, only assigned classes for a teacher at a K12 school.
    """
    user = request.user
    if user.role not in {"teacher", *ADMIN_ROLES}:
        return Response(
            {"success": False, "message": "Only teachers and school administrators can view attendance history."},
            status=status.HTTP_403_FORBIDDEN,
        )
    school = _resolve_school_tenant_for_user(user)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    date_raw = str(request.query_params.get("date") or "").strip()
    attendance_date = parse_date(date_raw) if date_raw else timezone.localdate()
    if not attendance_date:
        return Response({"success": False, "message": "Attendance date is invalid."}, status=status.HTTP_400_BAD_REQUEST)

    class_options_qs = _scope_to_user_tenant(Class.objects.all(), user).order_by("name", "section")
    teacher_scoped = user.role == "teacher" and not _is_non_k12_school(user)
    if teacher_scoped:
        class_options_qs = class_options_qs.filter(id__in=_teacher_assigned_classes(user).values_list("id", flat=True))

    records_qs = AttendanceRecord.objects.select_related("student", "class_group", "noted_by").filter(
        student__tenant=school, date=attendance_date,
    )
    if teacher_scoped:
        records_qs = records_qs.filter(class_group_id__in=class_options_qs.values_list("id", flat=True))

    class_id = str(request.query_params.get("class_id") or "").strip()
    if class_id:
        records_qs = records_qs.filter(class_group_id=class_id)

    records = list(records_qs.order_by("-updated_at", "student__first_name", "student__last_name")[:500])

    def _student_code(student_user):
        try:
            return student_user.student_profile.student_id
        except Exception:
            return ""

    return Response(
        {
            "success": True,
            "date": attendance_date,
            "total_present": sum(1 for item in records if item.status in {"present", "late"}),
            "total_on_site": sum(
                1 for item in records if item.clock_in_at is not None and item.clock_out_at is None
            ),
            "total_clocked_out": sum(1 for item in records if item.clock_out_at is not None),
            "class_options": [
                {"id": item.id, "name": item.name, "section": item.section or "", "label": _class_label(item)}
                for item in class_options_qs
            ],
            "records": [
                {
                    "id": item.id,
                    "student_id": str(item.student_id),
                    "student_name": item.student.get_full_name() or item.student.email,
                    "student_code": _student_code(item.student),
                    "profile_picture": _profile_picture_url(request, item.student),
                    "class_id": item.class_group_id,
                    "class_name": _class_label(item.class_group) if item.class_group else "Unassigned",
                    "date": item.date,
                    "status": item.status,
                    "marked_by": item.noted_by.get_full_name() if item.noted_by else "Self scan",
                    **_attendance_clock_payload(item),
                }
                for item in records
            ],
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def admin_attendance_summary(request):
    """Present/Absent/Late/Not-Marked counts across the whole school for one
    day, for the admin app's Attendance tab. Separate from
    scanner_attendance_history (which is per-class-filterable, per-record
    detail) - this is a school-wide, single-day rollup only."""
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can view the attendance summary."},
            status=status.HTTP_403_FORBIDDEN,
        )
    school = _resolve_school_tenant_for_user(user)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    date_raw = str(request.query_params.get("date") or "").strip()
    attendance_date = parse_date(date_raw) if date_raw else timezone.localdate()
    if not attendance_date:
        return Response({"success": False, "message": "Attendance date is invalid."}, status=status.HTTP_400_BAD_REQUEST)

    total_students = User.objects.filter(tenant=school, role="student", is_active=True).count()
    records_qs = AttendanceRecord.objects.filter(student__tenant=school, date=attendance_date)
    present = records_qs.filter(status="present").count()
    absent = records_qs.filter(status="absent").count()
    late = records_qs.filter(status="late").count()
    excused = records_qs.filter(status="excused").count()
    marked = present + absent + late + excused
    not_marked = max(total_students - marked, 0)

    return Response(
        {
            "success": True,
            "date": attendance_date,
            "total_students": total_students,
            "present": present,
            "absent": absent,
            "late": late,
            "excused": excused,
            "not_marked": not_marked,
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_teacher(request):
    user = request.user
    if not user.tenant:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    teacher_email = str(request.data.get("teacher_email") or request.data.get("email") or "").strip().lower()
    if not teacher_email:
        return Response(
            {"success": False, "message": "teacher_email is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    _EMAIL_RE = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]{2,}$')
    if not _EMAIL_RE.match(teacher_email):
        return Response(
            {"success": False, "message": "Enter a valid email address (e.g. teacher@gmail.com)."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    _FAKE_SUFFIXES = (".local", "@schooldom.", "@example.", "@test.", "@fake.")
    if any(teacher_email.endswith(s) or (s.startswith("@") and s in teacher_email) for s in _FAKE_SUFFIXES):
        return Response(
            {"success": False, "message": "Use a real email address. Placeholder or internal domains are not allowed."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    first_name = str(request.data.get("first_name", "")).strip()
    middle_name = str(request.data.get("middle_name") or "").strip() if "middle_name" in request.data else None
    last_name = str(request.data.get("last_name", "")).strip()
    phone = str(request.data.get("phone", "")).strip()
    if phone:
        try:
            User.phone_regex(phone)
        except DjangoValidationError as exc:
            return Response(
                {"success": False, "message": " ".join(exc.messages)},
                status=status.HTTP_400_BAD_REQUEST,
            )
    gender = str(request.data.get("gender", "")).strip()
    if gender and gender not in {"M", "F", "O", "N"}:
        return Response(
            {"success": False, "message": "gender must be one of M, F, O, or N."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    profile_picture = request.FILES.get("profile_picture")
    teacher_password = request.data.get("teacher_password", request.data.get("password"))
    confirm_teacher_password = request.data.get("confirm_teacher_password", request.data.get("confirm_password"))
    teacher_password = str(teacher_password or "").strip() or None
    confirm_teacher_password = str(confirm_teacher_password or "").strip() or None

    try:
        teacher_user = _ensure_teacher_user_for_tenant(
            user=user,
            email=teacher_email,
            first_name=first_name,
            middle_name=middle_name,
            last_name=last_name,
            phone=phone,
            profile_picture=profile_picture,
            teacher_password=teacher_password,
            confirm_teacher_password=confirm_teacher_password,
        )
    except ValueError as exc:
        return Response(
            {"success": False, "message": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if gender and teacher_user.gender != gender:
        teacher_user.gender = gender
        teacher_user.save(update_fields=["gender"])

    if TeacherProfile.objects.filter(user=teacher_user).exists():
        return Response(
            {"success": False, "message": "Teacher profile already exists for this account."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    employment_type = str(request.data.get("employment_type", "full_time")).strip() or "full_time"
    valid_types = {value for value, _ in TeacherProfile.EMPLOYMENT_TYPES}
    if employment_type not in valid_types:
        return Response(
            {
                "success": False,
                "message": f"employment_type must be one of: {', '.join(sorted(valid_types))}.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    years_raw = request.data.get("years_of_experience", 0)
    try:
        years_of_experience = int(str(years_raw).strip() or 0)
    except Exception:
        return Response(
            {"success": False, "message": "years_of_experience must be a number."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if years_of_experience < 0:
        return Response(
            {"success": False, "message": "years_of_experience cannot be negative."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        monthly_salary = _parse_money_amount(request.data.get("monthly_salary"), "monthly_salary")
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    hire_date_raw = request.data.get("hire_date")
    if hire_date_raw:
        hire_date = parse_date(str(hire_date_raw).strip())
        if not hire_date:
            return Response(
                {"success": False, "message": "hire_date must be in YYYY-MM-DD format."},
                status=status.HTTP_400_BAD_REQUEST,
            )
    else:
        hire_date = timezone.now().date()

    employee_id = str(request.data.get("employee_id", "")).strip() or generate_short_teacher_id(teacher_user.id.hex, user.tenant)
    if TeacherProfile.objects.filter(employee_id__iexact=employee_id).exists():
        return Response(
            {"success": False, "message": "employee_id already exists."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    teacher_profile = TeacherProfile.objects.create(
        user=teacher_user,
        employee_id=employee_id,
        qualification=str(request.data.get("qualification", "")).strip() or "Not specified",
        specialization=str(request.data.get("specialization", "")).strip() or "Not specified",
        subjects_text=str(request.data.get("subjects_text", "")).strip(),
        years_of_experience=years_of_experience,
        hire_date=hire_date,
        monthly_salary=monthly_salary,
        employment_type=employment_type,
        emergency_contact_name=str(request.data.get("emergency_contact_name", "")).strip() or "Not provided",
        emergency_contact_phone=str(request.data.get("emergency_contact_phone", "")).strip() or "Not provided",
        emergency_contact_relation=str(request.data.get("emergency_contact_relation", "")).strip() or "Not provided",
    )

    subject_ids = _parse_id_list(_request_multi_value(request, "subject_ids"))
    if subject_ids:
        subjects = _scope_to_user_tenant(Subject.objects.all(), user).filter(id__in=subject_ids)
        teacher_profile.subjects.set(subjects)

    class_ids = _parse_id_list(_request_multi_value(request, "class_ids"))
    if class_ids:
        classes = _scope_to_user_tenant(Class.objects.all(), user).filter(id__in=class_ids)
        teacher_profile.assigned_classes.set(classes)

    _sync_teacher_hr_salary(teacher_profile, actor=user)

    return Response(
        {
            "success": True,
            "message": "Teacher created.",
            "teacher": _teacher_payload(teacher_profile, request=request),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def teacher_detail(request, teacher_id):
    user = request.user
    teacher_profile = get_object_or_404(
        TeacherProfile.objects.select_related("user").prefetch_related("subjects", "assigned_classes").filter(user__tenant=user.tenant),
        id=teacher_id,
    )
    teacher_user = teacher_profile.user

    if request.method == "DELETE":
        teacher_user.delete()
        return Response({"success": True, "message": "Teacher deleted."})

    user_update_fields = []
    profile_update_fields = []

    if "email" in request.data:
        new_email = str(request.data.get("email", "")).strip().lower()
        if not new_email:
            return Response(
                {"success": False, "message": "email cannot be blank."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        email_taken = User.objects.filter(email__iexact=new_email).exclude(id=teacher_user.id).exists()
        if email_taken:
            return Response(
                {"success": False, "message": "A user with this email already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if teacher_user.email != new_email:
            teacher_user.email = new_email
            user_update_fields.append("email")

    for field in ("first_name", "middle_name", "last_name"):
        if field in request.data:
            new_value = str(request.data.get(field) or "").strip()
            if getattr(teacher_user, field) != new_value:
                setattr(teacher_user, field, new_value)
                user_update_fields.append(field)

    if "phone" in request.data:
        new_phone = str(request.data.get("phone") or "").strip()
        if new_phone:
            try:
                User.phone_regex(new_phone)
            except DjangoValidationError as exc:
                return Response(
                    {"success": False, "message": " ".join(exc.messages)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if teacher_user.phone != new_phone:
            teacher_user.phone = new_phone
            user_update_fields.append("phone")

    if "gender" in request.data:
        gender = str(request.data.get("gender") or "").strip()
        if gender and gender not in {"M", "F", "O", "N"}:
            return Response(
                {"success": False, "message": "gender must be one of M, F, O, or N."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if teacher_user.gender != gender:
            teacher_user.gender = gender
            user_update_fields.append("gender")

    teacher_password = str(request.data.get("teacher_password") or request.data.get("password") or "").strip()
    confirm_teacher_password = str(request.data.get("confirm_teacher_password") or request.data.get("confirm_password") or "").strip()
    if teacher_password or confirm_teacher_password:
        try:
            validated_password = _validate_teacher_password(teacher_password, confirm_teacher_password)
        except ValueError as exc:
            return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        teacher_user.set_password(validated_password)
        user_update_fields.append("password")

    if "is_active" in request.data:
        new_active = _to_bool(request.data.get("is_active"), default=teacher_user.is_active)
        if teacher_user.is_active != new_active:
            teacher_user.is_active = new_active
            user_update_fields.append("is_active")

    profile_picture = request.FILES.get("profile_picture")
    if profile_picture:
        teacher_user.profile_picture = profile_picture
        user_update_fields.append("profile_picture")

    if "employee_id" in request.data:
        new_employee_id = str(request.data.get("employee_id") or "").strip()
        if not new_employee_id:
            return Response(
                {"success": False, "message": "employee_id cannot be blank."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        employee_id_taken = (
            TeacherProfile.objects.filter(employee_id__iexact=new_employee_id).exclude(id=teacher_profile.id).exists()
        )
        if employee_id_taken:
            return Response(
                {"success": False, "message": "employee_id already exists."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if teacher_profile.employee_id != new_employee_id:
            teacher_profile.employee_id = new_employee_id
            profile_update_fields.append("employee_id")

    if "employment_type" in request.data:
        employment_type = str(request.data.get("employment_type") or "").strip()
        valid_types = {value for value, _ in TeacherProfile.EMPLOYMENT_TYPES}
        if employment_type not in valid_types:
            return Response(
                {
                    "success": False,
                    "message": f"employment_type must be one of: {', '.join(sorted(valid_types))}.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if teacher_profile.employment_type != employment_type:
            teacher_profile.employment_type = employment_type
            profile_update_fields.append("employment_type")

    if "years_of_experience" in request.data:
        years_raw = request.data.get("years_of_experience")
        try:
            years_of_experience = int(str(years_raw).strip() or 0)
        except Exception:
            return Response(
                {"success": False, "message": "years_of_experience must be a number."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if years_of_experience < 0:
            return Response(
                {"success": False, "message": "years_of_experience cannot be negative."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if teacher_profile.years_of_experience != years_of_experience:
            teacher_profile.years_of_experience = years_of_experience
            profile_update_fields.append("years_of_experience")

    if "hire_date" in request.data:
        raw_hire_date = str(request.data.get("hire_date") or "").strip()
        if not raw_hire_date:
            return Response(
                {"success": False, "message": "hire_date cannot be blank."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        hire_date = parse_date(raw_hire_date)
        if not hire_date:
            return Response(
                {"success": False, "message": "hire_date must be in YYYY-MM-DD format."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if teacher_profile.hire_date != hire_date:
            teacher_profile.hire_date = hire_date
            profile_update_fields.append("hire_date")

    if "monthly_salary" in request.data:
        try:
            monthly_salary = _parse_money_amount(request.data.get("monthly_salary"), "monthly_salary")
        except ValueError as exc:
            return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if teacher_profile.monthly_salary != monthly_salary:
            teacher_profile.monthly_salary = monthly_salary
            profile_update_fields.append("monthly_salary")

    for field in ("qualification", "specialization", "emergency_contact_name", "emergency_contact_phone", "emergency_contact_relation"):
        if field in request.data:
            new_value = str(request.data.get(field) or "").strip()
            if getattr(teacher_profile, field) != new_value:
                setattr(teacher_profile, field, new_value)
                profile_update_fields.append(field)

    if "subjects_text" in request.data:
        new_subjects_text = str(request.data.get("subjects_text") or "").strip()
        if teacher_profile.subjects_text != new_subjects_text:
            teacher_profile.subjects_text = new_subjects_text
            profile_update_fields.append("subjects_text")

    if "subject_ids" in request.data:
        subject_ids = _parse_id_list(_request_multi_value(request, "subject_ids"))
        subjects = _scope_to_user_tenant(Subject.objects.all(), user).filter(id__in=subject_ids)
        teacher_profile.subjects.set(subjects)

    if "class_ids" in request.data:
        class_ids = _parse_id_list(_request_multi_value(request, "class_ids"))
        classes = _scope_to_user_tenant(Class.objects.all(), user).filter(id__in=class_ids)
        teacher_profile.assigned_classes.set(classes)

    if user_update_fields:
        teacher_user.save(update_fields=sorted(set(user_update_fields)))
    if profile_update_fields:
        teacher_profile.save(update_fields=sorted(set(profile_update_fields)))
    if "monthly_salary" in profile_update_fields:
        _sync_teacher_hr_salary(teacher_profile, actor=user)

    teacher_profile.refresh_from_db()
    return Response(
        {
            "success": True,
            "message": "Teacher updated.",
            "teacher": _teacher_payload(teacher_profile, request=request),
        }
    )


_DOCUMENT_THEME_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _parse_document_theme_hex(raw_color, default):
    value = str(raw_color or "").strip()
    if not _DOCUMENT_THEME_HEX_RE.match(value):
        raise ValueError("Enter a valid color as #rrggbb.")
    return value


def _document_theme_payload(theme):
    return {
        "orientation": theme.orientation,
        "id_card_orientation": theme.id_card_orientation,
        "page_size": theme.page_size,
        "margin_mm": theme.margin_mm,
        "font_family": theme.font_family,
        "font_size_body": theme.font_size_body,
        "font_size_heading": theme.font_size_heading,
        "primary_color": theme.primary_color,
        "secondary_color": theme.secondary_color,
        "accent_color": theme.accent_color,
        "table_style": theme.table_style,
        "border_style": theme.border_style,
        "border_width": theme.border_width,
        "header_note": theme.header_note,
        "footer_text": theme.footer_text,
        "show_logo": theme.show_logo,
        "show_signature": theme.show_signature,
        "watermark_enabled": theme.watermark_enabled,
        "watermark_source": theme.watermark_source,
        "watermark_text": theme.watermark_text,
        "watermark_opacity": theme.watermark_opacity,
    }


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def document_theme(request):
    user = request.user
    school = getattr(user, "tenant", None)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    theme, _created = DocumentTheme.objects.get_or_create(school_tenant=school)

    if request.method == "PATCH":
        if not _can_manage_school_settings(user):
            return Response(
                {"success": False, "message": "Only school administrators can update document customization."},
                status=status.HTTP_403_FORBIDDEN,
            )

        data = request.data
        update_fields = []

        for field, choices in (
            ("orientation", {"portrait", "landscape"}),
            ("id_card_orientation", {"portrait", "landscape"}),
            ("page_size", {"A4", "letter"}),
            ("table_style", {"bordered", "striped", "minimal"}),
            ("border_style", {"solid", "double", "dashed", "none"}),
            ("watermark_source", {"text", "logo"}),
        ):
            if field in data:
                new_value = str(data.get(field) or "").strip()
                if new_value not in choices:
                    return Response(
                        {"success": False, "message": f"Invalid value for {field}."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if getattr(theme, field) != new_value:
                    setattr(theme, field, new_value)
                    update_fields.append(field)

        for field in ("primary_color", "secondary_color", "accent_color"):
            if field in data:
                try:
                    new_value = _parse_document_theme_hex(data.get(field), getattr(theme, field))
                except ValueError as exc:
                    return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
                if getattr(theme, field) != new_value:
                    setattr(theme, field, new_value)
                    update_fields.append(field)

        for field, minimum, maximum in (
            ("margin_mm", 0, 50),
            ("font_size_body", 8, 30),
            ("font_size_heading", 10, 48),
            ("border_width", 0, 6),
            ("watermark_opacity", 1, 40),
        ):
            if field in data:
                try:
                    new_value = int(data.get(field))
                except (TypeError, ValueError):
                    return Response(
                        {"success": False, "message": f"{field} must be a number."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                new_value = max(minimum, min(maximum, new_value))
                if getattr(theme, field) != new_value:
                    setattr(theme, field, new_value)
                    update_fields.append(field)

        if "font_family" in data:
            new_value = str(data.get("font_family") or "").strip()[:100] or "Segoe UI"
            if theme.font_family != new_value:
                theme.font_family = new_value
                update_fields.append("font_family")

        if "header_note" in data:
            new_value = str(data.get("header_note") or "").strip()[:255]
            if theme.header_note != new_value:
                theme.header_note = new_value
                update_fields.append("header_note")

        if "footer_text" in data:
            new_value = str(data.get("footer_text") or "").strip()
            if theme.footer_text != new_value:
                theme.footer_text = new_value
                update_fields.append("footer_text")

        if "watermark_text" in data:
            new_value = str(data.get("watermark_text") or "").strip()[:60]
            if theme.watermark_text != new_value:
                theme.watermark_text = new_value
                update_fields.append("watermark_text")

        for field in ("show_logo", "show_signature", "watermark_enabled"):
            if field in data:
                new_value = bool(data.get(field))
                if getattr(theme, field) != new_value:
                    setattr(theme, field, new_value)
                    update_fields.append(field)

        if update_fields:
            theme.save(update_fields=sorted(set(update_fields)))

    return Response({"success": True, "theme": _document_theme_payload(theme)})


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def school_settings(request):
    user = request.user
    school = getattr(user, "tenant", None)
    if not school:
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if request.method == "PATCH":
        if not _can_manage_school_settings(user):
            return Response(
                {"success": False, "message": "Only school administrators can update school settings."},
                status=status.HTTP_403_FORBIDDEN,
            )

        update_fields = []
        old_schema_name = school.schema_name
        name_changed = False
        linked_code_counts = None
        raw_name = request.data.get("name")
        if raw_name is not None:
            cleaned_name = str(raw_name).strip()
            if len(cleaned_name) < 3:
                return Response(
                    {"success": False, "message": "School name must be at least 3 characters."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if cleaned_name != school.name:
                school.name = cleaned_name
                school.schema_name = _unique_school_code_for_name(school, cleaned_name)
                update_fields.append("name")
                update_fields.append("schema_name")
                name_changed = True

        # The school email is printed on report cards, transcripts, invoices,
        # payslips, ID cards and receipts, and used for the school's own
        # notifications - so refuse something that isn't an email address
        # (blank is fine: it clears the email and hides it from documents).
        # Only checked when it changes - the settings form re-sends the current
        # value on every save, and an old malformed one must not block saving
        # unrelated settings.
        raw_school_email = request.data.get("email")
        new_school_email = str(raw_school_email).strip() if raw_school_email is not None else ""
        if new_school_email and new_school_email != (school.email or ""):
            try:
                validate_email(new_school_email)
            except DjangoValidationError:
                return Response(
                    {"success": False, "message": "Enter a valid school email address, for example info@yourschool.edu."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        for field in ("email", "phone", "address"):
            if field in request.data:
                new_value = str(request.data.get(field) or "").strip() or None
                if getattr(school, field) != new_value:
                    setattr(school, field, new_value)
                    update_fields.append(field)

        raw_country = request.data.get("country")
        if raw_country is not None:
            new_country = str(raw_country or "").strip().upper()[:2]
            if str(getattr(school, "country", "") or "") != new_country:
                school.country = new_country
                update_fields.append("country")

        raw_state = request.data.get("state")
        if raw_state is not None:
            new_state = str(raw_state or "").strip()
            if (getattr(school, "state", "") or "") != new_state:
                school.state = new_state
                update_fields.append("state")

        raw_motto = request.data.get("motto", request.data.get("tagline", None))
        if raw_motto is not None:
            new_motto = str(raw_motto or "").strip()
            if getattr(school, "motto", "") != new_motto:
                school.motto = new_motto
                update_fields.append("motto")

        for field in ("student_rules", "staff_rules", "parent_faq"):
            if field in request.data:
                new_value = str(request.data.get(field) or "").strip()
                if getattr(school, field, "") != new_value:
                    setattr(school, field, new_value)
                    update_fields.append(field)

        # Letter grades on/off. Only Non K-12 schools may turn them off;
        # K-12 schools always grade (saving "on" is a harmless no-op).
        if "grading_enabled" in request.data:
            wants_grading = _to_bool(request.data.get("grading_enabled"), default=school.grading_enabled)
            if school.school_type != SchoolTenant.NON_K12:
                if not wants_grading:
                    return Response(
                        {"success": False, "message": "Only Non K-12 schools can turn the grading system off."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            elif school.grading_enabled != wants_grading:
                school.grading_enabled = wants_grading
                update_fields.append("grading_enabled")

        logo_file = request.FILES.get("logo")
        if logo_file:
            school.logo = logo_file
            update_fields.append("logo")

        favicon_file = request.FILES.get("favicon")
        if favicon_file:
            school.favicon = favicon_file
            update_fields.append("favicon")

        for field in ("currency", "timezone"):
            if field in request.data:
                new_value = str(request.data.get(field) or "").strip()
                if new_value and getattr(school, field) != new_value:
                    setattr(school, field, new_value)
                    update_fields.append(field)

        for field in ("cac_registered_name", "ministry_approval_number"):
            if field in request.data:
                new_value = str(request.data.get(field) or "").strip()
                if getattr(school, field, "") != new_value:
                    setattr(school, field, new_value)
                    update_fields.append(field)

        for field in ("cac_certificate", "entrance_photo", "proof_of_address"):
            uploaded_file = request.FILES.get(field)
            if uploaded_file:
                setattr(school, field, uploaded_file)
                update_fields.append(field)

        user_update_fields = []
        for field, attr in (
            ("admin_first_name", "first_name"),
            ("admin_middle_name", "middle_name"),
            ("admin_last_name", "last_name"),
        ):
            raw = request.data.get(field)
            if raw is not None:
                new_value = str(raw).strip()
                if getattr(user, attr) != new_value:
                    setattr(user, attr, new_value)
                    user_update_fields.append(attr)

        raw_admin_gender = request.data.get("admin_gender")
        if raw_admin_gender is not None:
            new_gender = str(raw_admin_gender or "").strip()
            allowed_genders = {value for value, _label in User.GENDER_CHOICES}
            if new_gender and new_gender not in allowed_genders:
                return Response(
                    {"success": False, "message": "gender must be one of M, F, O, or N."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if (user.gender or "") != new_gender:
                user.gender = new_gender
                user_update_fields.append("gender")

        raw_admin_date_of_birth = request.data.get("admin_date_of_birth")
        if raw_admin_date_of_birth is not None:
            cleaned_date_of_birth = str(raw_admin_date_of_birth or "").strip()
            new_date_of_birth = parse_date(cleaned_date_of_birth) if cleaned_date_of_birth else None
            if cleaned_date_of_birth and not new_date_of_birth:
                return Response(
                    {"success": False, "message": "admin_date_of_birth must be in YYYY-MM-DD format."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if user.date_of_birth != new_date_of_birth:
                user.date_of_birth = new_date_of_birth
                user_update_fields.append("date_of_birth")

        raw_director_address = request.data.get("director_address")
        if raw_director_address is not None:
            new_value = str(raw_director_address or "").strip()
            if user.director_address != new_value:
                user.director_address = new_value
                user_update_fields.append("director_address")

        raw_director_id_type = request.data.get("director_id_type")
        if raw_director_id_type is not None:
            new_value = str(raw_director_id_type or "").strip()
            allowed_id_types = {value for value, _label in User.DIRECTOR_ID_TYPE_CHOICES}
            if new_value and new_value not in allowed_id_types:
                return Response(
                    {"success": False, "message": "Select a valid director ID type."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if user.director_id_type != new_value:
                user.director_id_type = new_value
                user_update_fields.append("director_id_type")

        for field in ("director_proof_of_address", "director_id_document", "director_signature", "profile_picture"):
            uploaded_file = request.FILES.get(field)
            if uploaded_file:
                setattr(user, field, uploaded_file)
                user_update_fields.append(field)

        if user_update_fields:
            user.save(update_fields=sorted(set(user_update_fields)))

        if update_fields:
            with db_transaction.atomic():
                school.save(update_fields=sorted(set(update_fields)))
                if name_changed:
                    legacy_tenant = Tenant.objects.filter(slug__iexact=old_schema_name).first()
                    if legacy_tenant:
                        legacy_tenant.slug = school.schema_name
                        legacy_tenant.name = school.name
                        legacy_tenant.save(update_fields=["slug", "name"])
                    else:
                        Tenant.objects.update_or_create(slug=school.schema_name, defaults={"name": school.name})

                    primary_domain = Domain.objects.filter(tenant=school, is_primary=True).order_by("id").first()
                    next_domain = _unique_school_domain(school.schema_name, school)
                    if primary_domain:
                        primary_domain.domain = next_domain
                        primary_domain.save(update_fields=["domain"])
                    else:
                        Domain.objects.create(tenant=school, domain=next_domain, is_primary=True)

                    linked_code_counts = _regenerate_school_linked_codes(school)

        if school.compliance_status in ("not_submitted", "rejected") and school.compliance_documents_complete():
            school.compliance_status = "submitted"
            school.compliance_submitted_at = timezone.now()
            school.save(update_fields=["compliance_status", "compliance_submitted_at"])
            _send_compliance_submitted_emails(school, user)

        activity_items = None
        if "activity_calendar" in request.data:
            try:
                activity_items = _activity_calendar_items_from_request(request)
            except ValueError as exc:
                return Response(
                    {"success": False, "message": str(exc)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            activity_tenant = _tenant_for_model(SchoolActivityCalendar, user)
            if activity_tenant is None:
                return Response(
                    {"success": False, "message": "Could not resolve the school calendar tenant."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                with db_transaction.atomic():
                    SchoolActivityCalendar.objects.filter(tenant=activity_tenant).delete()
                    SchoolActivityCalendar.objects.bulk_create(
                        [
                            SchoolActivityCalendar(
                                tenant=activity_tenant,
                                created_by=user,
                                **item,
                            )
                            for item in (activity_items or [])
                        ]
                    )
            except Exception as exc:
                return Response(
                    {"success": False, "message": f"Could not save the activity calendar: {exc}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        active_year = _active_academic_year(user)
        year_name = str(request.data.get("academic_year_name") or "").strip()
        year_start = request.data.get("academic_year_start_date")
        year_end = request.data.get("academic_year_end_date")
        year_fields_touched = any([year_name, year_start, year_end])
        if year_fields_touched:
            if not (year_name and year_start and year_end):
                return Response(
                    {
                        "success": False,
                        "message": "Provide the academic year name, start date, and end date together to save it.",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            tenant_obj = _tenant_for_model(AcademicYear, user)
            if not tenant_obj:
                return Response(
                    {"success": False, "message": "Could not resolve the school tenant for the academic year."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            parsed_start = parse_date(str(year_start))
            parsed_end = parse_date(str(year_end))
            if not parsed_start or not parsed_end or parsed_end <= parsed_start:
                return Response(
                    {"success": False, "message": "Academic year dates are invalid."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                with db_transaction.atomic():
                    AcademicYear.objects.filter(tenant=tenant_obj, is_active=True).update(is_active=False)
                    active_year, _ = AcademicYear.objects.update_or_create(
                        tenant=tenant_obj,
                        name=year_name,
                        defaults={"start_date": parsed_start, "end_date": parsed_end, "is_active": True},
                    )
            except Exception as exc:
                return Response(
                    {"success": False, "message": f"Could not save the academic year: {exc}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        active_term = _active_term(user)
        term_name = str(request.data.get("term_name") or "").strip()
        term_start = request.data.get("term_start_date")
        term_end = request.data.get("term_end_date")
        term_fields_touched = any([term_name, term_start, term_end])
        if term_fields_touched:
            if not (term_name and term_start and term_end):
                return Response(
                    {
                        "success": False,
                        "message": "Provide the term name, start date, and end date together to save it.",
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            term_tenant = _tenant_for_model(Term, user)
            if not term_tenant:
                return Response(
                    {"success": False, "message": "Could not resolve the school tenant for the term."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            parsed_start = parse_date(str(term_start))
            parsed_end = parse_date(str(term_end))
            if not parsed_start or not parsed_end or parsed_end <= parsed_start:
                return Response(
                    {"success": False, "message": "Term dates are invalid."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # Not term_tenant.school_type: term_tenant is the legacy
            # tenants.Tenant Term.tenant actually points to (via
            # TenantAwareModel), which has no school_type field at all -
            # _is_non_k12_school(user) correctly reads it off user.tenant
            # (the real core.SchoolTenant), same as every other k12/non_k12
            # branch in this file.
            if not _is_non_k12_school(user):
                max_end = _add_months_and_days(parsed_start, TERM_MAX_MONTHS, TERM_MAX_EXTRA_DAYS)
                if parsed_end > max_end:
                    return Response(
                        {
                            "success": False,
                            "message": (
                                f"A term cannot be longer than {TERM_MAX_MONTHS} months and "
                                f"{TERM_MAX_EXTRA_DAYS} days. For this start date, the latest "
                                f"allowed end date is {max_end.isoformat()}."
                            ),
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            if not active_year:
                active_year = _active_academic_year(user)
            # Captured before the switch so we can tell "a genuinely new term
            # was created" apart from "the admin just corrected this term's
            # own dates" - only the former should close finance below.
            previous_active_term = Term.objects.filter(tenant=term_tenant, is_active=True).first()
            try:
                with db_transaction.atomic():
                    Term.objects.filter(tenant=term_tenant, is_active=True).update(is_active=False)
                    active_term, _ = Term.objects.update_or_create(
                        tenant=term_tenant,
                        name=term_name,
                        academic_year=active_year,
                        defaults={"start_date": parsed_start, "end_date": parsed_end, "is_active": True},
                    )
            except Exception as exc:
                return Response(
                    {"success": False, "message": f"Could not save the term: {exc}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # Any pending "no next term configured" TermTransitionState is
            # now stale - a new active term exists - and self-heals the next
            # time anything reads it (see _pending_term_transition).
            if previous_active_term and previous_active_term.pk != active_term.pk:
                from finance.services import close_term_finance

                try:
                    close_term_finance(previous_active_term, active_term, school=school)
                except Exception:
                    import logging

                    logging.getLogger(__name__).exception(
                        "close_term_finance failed for %s -> %s (tenant %s)",
                        previous_active_term, active_term, term_tenant,
                    )

        return Response(
            {
                "success": True,
                "message": "School settings updated.",
                "school": _school_payload(school, request),
                "director": _director_payload(user, request),
                "academic_year": _academic_year_payload(active_year),
                "term": _term_payload(active_term),
                "activity_calendar": [
                    _activity_calendar_payload(item)
                    for item in _scope_to_user_tenant(SchoolActivityCalendar.objects.all(), user).order_by("year", "month", "activity_date", "title")[:300]
                ],
                "support_tickets": [_support_ticket_payload(item, request) for item in SupportTicket.objects.filter(school=school)[:8]],
                "can_edit": True,
                "account_deletion": _account_deletion_payload(user),
                "renamed": name_changed,
                "linked_code_counts": linked_code_counts or {},
            }
        )

    active_year = _active_academic_year(user)
    active_term = _active_term(user)
    return Response(
        {
            "success": True,
            "school": _school_payload(school, request),
            "director": _director_payload(user, request),
            "academic_year": _academic_year_payload(active_year),
            "term": _term_payload(active_term),
            "academic_years": [_academic_year_payload(item) for item in _scope_to_user_tenant(AcademicYear.objects.all(), user)[:20]],
            "terms": [_term_payload(item) for item in _scope_to_user_tenant(Term.objects.select_related("academic_year"), user)[:20]],
            "activity_calendar": [
                _activity_calendar_payload(item)
                for item in _scope_to_user_tenant(SchoolActivityCalendar.objects.all(), user).order_by("year", "month", "activity_date", "title")[:300]
            ],
            "support_tickets": [_support_ticket_payload(item, request) for item in SupportTicket.objects.filter(school=school)[:8]],
            "can_edit": _can_manage_school_settings(user),
            "account_deletion": _account_deletion_payload(user),
        }
    )


def _account_deletion_payload(user):
    requested_at = getattr(user, "account_deletion_requested_at", None)
    scheduled_for = getattr(user, "account_deletion_scheduled_for", None)
    return {
        "requested": bool(requested_at and scheduled_for),
        "requested_at": requested_at.isoformat() if requested_at else None,
        "scheduled_for": scheduled_for.isoformat() if scheduled_for else None,
        "days": 30,
    }


@api_view(["POST", "DELETE"])
@permission_classes([IsAuthenticated])
def account_deletion_request(request):
    user = request.user
    if request.method == "DELETE":
        user.account_deletion_requested_at = None
        user.account_deletion_scheduled_for = None
        user.save(update_fields=["account_deletion_requested_at", "account_deletion_scheduled_for", "updated_at"])
        return Response(
            {
                "success": True,
                "message": "Account deletion request cancelled.",
                "account_deletion": _account_deletion_payload(user),
            }
        )

    now = timezone.now()
    if not user.account_deletion_scheduled_for:
        user.account_deletion_requested_at = now
        user.account_deletion_scheduled_for = now + timedelta(days=30)
        user.save(update_fields=["account_deletion_requested_at", "account_deletion_scheduled_for", "updated_at"])

    return Response(
        {
            "success": True,
            "message": "Account deletion requested. Your account will be permanently deleted within 30 days unless you cancel this request.",
            "account_deletion": _account_deletion_payload(user),
        }
    )


def _support_email():
    return str(getattr(settings, "SCHOOLDOM_SUPPORT_EMAIL", "") or "support@schooldom.academy").strip()


def _compliance_notification_email():
    return str(getattr(settings, "SCHOOLDOM_SUPPORT_EMAIL", "") or "support@schooldom.academy").strip()


def _send_compliance_submitted_emails(school, user):
    support_email = _compliance_notification_email()
    director_email = str(user.email or school.email or "").strip()
    try:
        send_mail(
            f"Compliance documents submitted: {school.name}",
            (
                f"{school.name} ({school.schema_name}) has submitted its compliance documents for review.\n\n"
                "Open the Super Admin Dashboard > Compliance to review and approve."
            ),
            settings.DEFAULT_FROM_EMAIL,
            [support_email],
            fail_silently=False,
        )
    except Exception:
        logger.warning("Compliance submission notice to support failed for %s.", school.schema_name, exc_info=True)

    if director_email:
        try:
            send_mail(
                "SchoolDom compliance documents received",
                (
                    f"Thanks for completing your school's compliance documents for {school.name}.\n\n"
                    "Our team will review them shortly. We'll email you once they're approved."
                ),
                settings.DEFAULT_FROM_EMAIL,
                [director_email],
                fail_silently=False,
            )
        except Exception:
            logger.warning("Compliance submission confirmation to director failed for %s.", school.schema_name, exc_info=True)


def _support_ticket_payload(ticket, request=None):
    attachment_url = ""
    if ticket.attachment:
        try:
            attachment_url = ticket.attachment.url
            if request:
                attachment_url = request.build_absolute_uri(attachment_url)
        except Exception:
            attachment_url = ""
    return {
        "id": str(ticket.id),
        "category": ticket.category,
        "category_label": ticket.get_category_display(),
        "subject": ticket.subject,
        "description": ticket.description,
        "status": ticket.status,
        "status_label": ticket.get_status_display(),
        "requester_email": ticket.requester_email,
        "school": {
            "id": str(ticket.school_id),
            "name": getattr(ticket.school, "name", ""),
            "school_code": getattr(ticket.school, "schema_name", ""),
            "email": getattr(ticket.school, "email", ""),
            "phone": getattr(ticket.school, "phone", ""),
        },
        "submitted_by": ticket.submitted_by.get_full_name() if ticket.submitted_by_id else "",
        "submitted_by_email": ticket.submitted_by.email if ticket.submitted_by_id else "",
        "attachment": attachment_url,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
    }


def _send_support_ticket_email(ticket, kind="created"):
    support_email = _support_email()
    requester_email = ticket.requester_email or (ticket.submitted_by.email if ticket.submitted_by_id else "")
    school = ticket.school
    subject_prefix = "SchoolDom support ticket"
    if kind == "status":
        subject = f"{subject_prefix} update: {ticket.get_status_display()} - {ticket.subject}"
        body = (
            f"Your SchoolDom support ticket status is now {ticket.get_status_display()}.\n\n"
            f"Ticket: {ticket.subject}\n"
            f"Category: {ticket.get_category_display()}\n"
            f"School: {school.name} ({school.schema_name})\n\n"
            "We will continue tracking this request in your School Settings support center."
        )
        recipients = [requester_email] if requester_email else []
    else:
        subject = f"{subject_prefix}: {ticket.subject}"
        body = (
            "A new SchoolDom support ticket was submitted.\n\n"
            f"School: {school.name}\n"
            f"School code: {school.schema_name}\n"
            f"School email: {school.email or '-'}\n"
            f"School phone: {school.phone or '-'}\n"
            f"Submitted by: {ticket.submitted_by.get_full_name() if ticket.submitted_by_id else '-'}\n"
            f"Requester email: {requester_email or '-'}\n"
            f"Category: {ticket.get_category_display()}\n"
            f"Status: {ticket.get_status_display()}\n\n"
            f"{ticket.description}"
        )
        recipients = [support_email]
        if requester_email and requester_email.lower() != support_email.lower():
            recipients.append(requester_email)

    if not recipients:
        return False

    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, recipients, fail_silently=False)
    except Exception:
        logger.exception("Failed to send support ticket email (ticket=%s, kind=%s)", ticket.id, kind)
        return False
    return True


def _loan_application_payload(loan, request=None):
    document_url = ""
    if loan.supporting_document:
        try:
            document_url = loan.supporting_document.url
            if request:
                document_url = request.build_absolute_uri(document_url)
        except Exception:
            document_url = ""
    return {
        "id": str(loan.id),
        "amount_requested": str(loan.amount_requested),
        "purpose": loan.purpose,
        "repayment_period_months": loan.repayment_period_months,
        "additional_notes": loan.additional_notes,
        "status": loan.status,
        "status_label": loan.get_status_display(),
        "requester_email": loan.requester_email,
        "requester_phone": loan.requester_phone,
        "submitted_by": loan.submitted_by.get_full_name() if loan.submitted_by_id else "",
        "supporting_document": document_url,
        "created_at": loan.created_at,
        "updated_at": loan.updated_at,
    }


def _send_loan_application_email(loan, kind="created"):
    support_email = _support_email()
    requester_email = loan.requester_email or (loan.submitted_by.email if loan.submitted_by_id else "")
    school = loan.school
    subject_prefix = "SchoolDom loan application"
    if kind == "status":
        subject = f"{subject_prefix} update: {loan.get_status_display()}"
        body = (
            f"Your SchoolDom loan application status is now {loan.get_status_display()}.\n\n"
            f"Amount requested: {loan.amount_requested}\n"
            f"Purpose: {loan.purpose}\n"
            f"School: {school.name} ({school.schema_name})\n\n"
            "We will continue tracking this request in your School Settings."
        )
        recipients = [requester_email] if requester_email else []
    else:
        subject = f"{subject_prefix}: {school.name}"
        body = (
            "A new loan application was submitted.\n\n"
            f"School: {school.name}\n"
            f"School code: {school.schema_name}\n"
            f"School email: {school.email or '-'}\n"
            f"School phone: {school.phone or '-'}\n"
            f"Submitted by: {loan.submitted_by.get_full_name() if loan.submitted_by_id else '-'}\n"
            f"Requester email: {requester_email or '-'}\n"
            f"Requester phone: {loan.requester_phone or '-'}\n"
            f"Amount requested: {loan.amount_requested}\n"
            f"Repayment period: {loan.repayment_period_months} months\n"
            f"Purpose: {loan.purpose}\n\n"
            f"Additional notes:\n{loan.additional_notes or '-'}"
        )
        recipients = [support_email]
        if requester_email and requester_email.lower() != support_email.lower():
            recipients.append(requester_email)

    if not recipients:
        return False

    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, recipients, fail_silently=False)
    except Exception:
        logger.exception("Failed to send loan application email (loan=%s, kind=%s)", loan.id, kind)
        return False
    return True


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def loan_applications(request):
    user = request.user
    school = getattr(user, "tenant", None)
    if not school:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only school administrators can submit loan applications."}, status=status.HTTP_403_FORBIDDEN)

    if request.method == "GET":
        loans = LoanApplication.objects.filter(school=school)[:20]
        return Response({"success": True, "loans": [_loan_application_payload(item, request) for item in loans]})

    try:
        amount_requested = Decimal(str(request.data.get("amount_requested") or "0"))
    except InvalidOperation:
        return Response({"success": False, "message": "Enter a valid loan amount."}, status=status.HTTP_400_BAD_REQUEST)
    if amount_requested <= 0:
        return Response({"success": False, "message": "Enter a loan amount greater than zero."}, status=status.HTTP_400_BAD_REQUEST)

    purpose = str(request.data.get("purpose") or "").strip()
    if len(purpose) < 3:
        return Response({"success": False, "message": "Enter the purpose of the loan."}, status=status.HTTP_400_BAD_REQUEST)

    try:
        repayment_period_months = int(request.data.get("repayment_period_months") or 0)
    except (TypeError, ValueError):
        return Response({"success": False, "message": "Enter a valid repayment period in months."}, status=status.HTTP_400_BAD_REQUEST)
    if repayment_period_months <= 0:
        return Response({"success": False, "message": "Repayment period must be at least 1 month."}, status=status.HTTP_400_BAD_REQUEST)

    loan = LoanApplication.objects.create(
        school=school,
        submitted_by=user,
        amount_requested=amount_requested,
        purpose=purpose[:255],
        repayment_period_months=repayment_period_months,
        additional_notes=str(request.data.get("additional_notes") or "").strip(),
        supporting_document=request.FILES.get("supporting_document"),
        requester_email=str(request.data.get("requester_email") or user.email or school.email or "").strip(),
        requester_phone=str(request.data.get("requester_phone") or school.phone or "").strip(),
    )
    notified = _send_loan_application_email(loan, kind="created")
    now = timezone.now()
    if notified:
        loan.support_notified_at = now
        loan.requester_notified_at = now
        loan.save(update_fields=["support_notified_at", "requester_notified_at"])

    return Response(
        {
            "success": True,
            "message": "Loan application submitted. We'll review it and follow up by email.",
            "loan": _loan_application_payload(loan, request),
        },
        status=status.HTTP_201_CREATED,
    )


def _service_agreement_payload(agreement, request=None):
    def _file_url(file_field):
        if not file_field:
            return ""
        try:
            url = file_field.url
            return request.build_absolute_uri(url) if request else url
        except Exception:
            return ""

    return {
        "id": str(agreement.id),
        "agreement_date": agreement.agreement_date,
        "school_legal_name": agreement.school_legal_name,
        "school_registered_address": agreement.school_registered_address,
        "representative_name": agreement.representative_name,
        "representative_title": agreement.representative_title,
        "notice_days": agreement.notice_days,
        "cure_period_days": agreement.cure_period_days,
        "negotiation_days": agreement.negotiation_days,
        "signature_url": _file_url(agreement.signature),
        "document_url": _file_url(agreement.document),
        "submitted_by": agreement.submitted_by.get_full_name() if agreement.submitted_by_id else "",
        "created_at": agreement.created_at,
    }


def _render_service_agreement_html(agreement, request=None):
    from django.template.loader import render_to_string

    signature_url = ""
    if agreement.signature:
        try:
            signature_url = request.build_absolute_uri(agreement.signature.url) if request else agreement.signature.url
        except Exception:
            signature_url = ""
    return render_to_string(
        "users/service_agreement_document.html",
        {"agreement": agreement, "signature_url": signature_url},
    )


def _send_service_agreement_email(agreement, html_body):
    support_email = _support_email()
    school = agreement.school
    subject = f"Signed service agreement: {school.name}"
    body = (
        "A school completed and saved its SchoolDom Service Agreement.\n\n"
        f"School: {school.name}\n"
        f"School code: {school.schema_name}\n"
        f"Agreement date: {agreement.agreement_date}\n"
        f"School legal name: {agreement.school_legal_name}\n"
        f"School registered address: {agreement.school_registered_address}\n"
        f"Representative: {agreement.representative_name} ({agreement.representative_title})\n"
        f"Submitted by: {agreement.submitted_by.get_full_name() if agreement.submitted_by_id else '-'}\n"
    )
    try:
        from django.core.mail import EmailMultiAlternatives

        em = EmailMultiAlternatives(subject=subject, body=body, from_email=settings.DEFAULT_FROM_EMAIL, to=[support_email])
        em.attach_alternative(html_body, "text/html")
        em.attach("service-agreement.html", html_body, "text/html")
        em.send()
    except Exception:
        logger.exception("Failed to send service agreement email (agreement=%s)", agreement.id)
        return False
    return True


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def service_agreement_view(request):
    user = request.user
    school = getattr(user, "tenant", None)
    if not school:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only school administrators can manage the service agreement."}, status=status.HTTP_403_FORBIDDEN)

    if request.method == "GET":
        agreements = ServiceAgreement.objects.filter(school=school)[:20]
        return Response({
            "success": True,
            "agreements": [_service_agreement_payload(item, request) for item in agreements],
            "school_prefill": {"name": school.name, "address": school.address or ""},
        })

    agreement_date = parse_date(str(request.data.get("agreement_date") or ""))
    if not agreement_date:
        return Response({"success": False, "message": "Enter a valid agreement date."}, status=status.HTTP_400_BAD_REQUEST)

    school_legal_name = str(request.data.get("school_legal_name") or "").strip()
    school_registered_address = str(request.data.get("school_registered_address") or "").strip()
    representative_name = str(request.data.get("representative_name") or "").strip()
    representative_title = str(request.data.get("representative_title") or "").strip()
    if not all([school_legal_name, school_registered_address, representative_name, representative_title]):
        return Response(
            {"success": False, "message": "School legal name, address, representative name, and title are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    signature = request.FILES.get("signature")
    if not signature:
        return Response({"success": False, "message": "A signature is required to save the agreement."}, status=status.HTTP_400_BAD_REQUEST)

    def _positive_int(key, default_value):
        try:
            value = int(request.data.get(key) or default_value)
        except (TypeError, ValueError):
            return default_value
        return value if value > 0 else default_value

    agreement = ServiceAgreement.objects.create(
        school=school,
        submitted_by=user,
        agreement_date=agreement_date,
        school_legal_name=school_legal_name,
        school_registered_address=school_registered_address,
        representative_name=representative_name,
        representative_title=representative_title,
        notice_days=_positive_int("notice_days", 14),
        cure_period_days=_positive_int("cure_period_days", 14),
        negotiation_days=_positive_int("negotiation_days", 30),
        signature=signature,
    )

    html_body = _render_service_agreement_html(agreement, request)
    agreement.document.save(
        f"service-agreement-{agreement.id}.html",
        ContentFile(html_body.encode("utf-8")),
        save=False,
    )
    agreement.save(update_fields=["document"])

    if _send_service_agreement_email(agreement, html_body):
        agreement.support_notified_at = timezone.now()
        agreement.save(update_fields=["support_notified_at"])

    return Response(
        {
            "success": True,
            "message": "Service agreement saved.",
            "agreement": _service_agreement_payload(agreement, request),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET", "POST", "PATCH"])
@permission_classes([IsAuthenticated])
def support_tickets(request):
    user = request.user
    school = getattr(user, "tenant", None)
    if not school:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only school administrators can manage support tickets."}, status=status.HTTP_403_FORBIDDEN)

    if request.method == "GET":
        tickets = SupportTicket.objects.filter(school=school)[:20]
        return Response({"success": True, "tickets": [_support_ticket_payload(item, request) for item in tickets]})

    if request.method == "PATCH":
        ticket_id = request.data.get("id") or request.data.get("ticket_id")
        ticket = get_object_or_404(SupportTicket, id=ticket_id, school=school)
        next_status = str(request.data.get("status") or "").strip()
        allowed_statuses = {value for value, _label in SupportTicket.STATUS_CHOICES}
        if next_status not in allowed_statuses:
            return Response({"success": False, "message": "Select a valid ticket status."}, status=status.HTTP_400_BAD_REQUEST)
        status_changed = ticket.status != next_status
        if status_changed:
            ticket.status = next_status
            ticket.save(update_fields=["status", "updated_at"])
            if _send_support_ticket_email(ticket, kind="status"):
                ticket.last_status_email_at = timezone.now()
                ticket.save(update_fields=["last_status_email_at"])
        return Response({"success": True, "message": "Support ticket updated.", "ticket": _support_ticket_payload(ticket, request)})

    category = str(request.data.get("category") or "").strip()
    allowed_categories = {value for value, _label in SupportTicket.CATEGORY_CHOICES}
    if category not in allowed_categories:
        return Response({"success": False, "message": "Select a support category."}, status=status.HTTP_400_BAD_REQUEST)

    subject = str(request.data.get("subject") or "").strip()
    description = str(request.data.get("description") or "").strip()
    if len(subject) < 3:
        return Response({"success": False, "message": "Enter a support ticket subject."}, status=status.HTTP_400_BAD_REQUEST)
    if len(description) < 10:
        return Response({"success": False, "message": "Enter a brief description of the issue."}, status=status.HTTP_400_BAD_REQUEST)

    ticket = SupportTicket.objects.create(
        school=school,
        submitted_by=user,
        category=category,
        subject=subject[:180],
        description=description,
        attachment=request.FILES.get("attachment"),
        requester_email=str(request.data.get("requester_email") or user.email or school.email or "").strip(),
    )
    notified = _send_support_ticket_email(ticket, kind="created")
    now = timezone.now()
    if notified:
        ticket.support_notified_at = now
        ticket.requester_notified_at = now
        ticket.save(update_fields=["support_notified_at", "requester_notified_at"])

    return Response(
        {
            "success": True,
            "message": "Support ticket submitted. Email notifications will be sent as the ticket is updated.",
            "ticket": _support_ticket_payload(ticket, request),
        },
        status=status.HTTP_201_CREATED,
    )


def _database_imports_summary(school):
    jobs = DatabaseImportJob.objects.filter(tenant=school)
    return {
        "total_imports": jobs.count(),
        "validated": jobs.filter(status="validated").count(),
        "needs_review": jobs.filter(status="needs_review").count(),
        "failed": jobs.filter(status="failed").count(),
        "latest_import_at": jobs.order_by("-created_at").values_list("created_at", flat=True).first(),
    }


@api_view(["GET", "POST", "DELETE"])
@permission_classes([IsAuthenticated])
def database_imports(request):
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school admins can access database imports."}, status=status.HTTP_403_FORBIDDEN)

    school = _resolve_school_tenant_for_user(user, school_code=request.data.get("school_code") if request.method == "POST" else "")
    if not school:
        return Response({"success": False, "message": "Could not resolve your school for this import."}, status=status.HTTP_400_BAD_REQUEST)

    if request.method == "POST":
        uploaded_files = request.FILES.getlist("file") or request.FILES.getlist("files")
        if not uploaded_files:
            return Response(
                {"success": False, "message": "Attach one or more CSV, Excel, JSON, SQL, ZIP, image, or document files."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        import_type = str(request.data.get("import_type") or "full_school").strip()
        allowed_types = {value for value, _label in DatabaseImportJob.IMPORT_TYPES}
        if import_type not in allowed_types:
            return Response({"success": False, "message": "Select a valid import category."}, status=status.HTTP_400_BAD_REQUEST)

        jobs = []
        all_errors = []
        applied_student_count = 0
        for uploaded_file in uploaded_files:
            summary, errors = _summarize_database_import_upload(uploaded_file)
            applied_students = []
            if not errors and import_type in {"full_school", "students"}:
                applied_students, apply_errors = _apply_student_image_database_import(user, school, uploaded_file, summary)
                errors = [*errors, *apply_errors]
                applied_student_count += len(applied_students)
            job = DatabaseImportJob.objects.create(
                tenant=school,
                uploaded_by=user,
                import_type=import_type,
                source_platform=str(request.data.get("source_platform") or "").strip(),
                link_key=str(request.data.get("link_key") or "admission_number").strip(),
                notes=str(request.data.get("notes") or "").strip(),
                upload=uploaded_file,
                original_filename=(uploaded_file.name or "migration-upload")[:255],
                file_size=uploaded_file.size,
                status="needs_review" if errors else "validated",
                summary=summary,
                errors=errors,
            )
            jobs.append(job)
            all_errors.extend(errors)
        history = DatabaseImportJob.objects.filter(tenant=school).select_related("uploaded_by")
        message = f"{len(jobs)} import file{'s' if len(jobs) != 1 else ''} uploaded and validated." if not all_errors else f"{len(jobs)} import file{'s' if len(jobs) != 1 else ''} uploaded; some need review."
        if applied_student_count and not all_errors:
            message = f"{applied_student_count} student image import{'s' if applied_student_count != 1 else ''} created or updated from {len(jobs)} file{'s' if len(jobs) != 1 else ''}."
        return Response(
            {
                "success": not all_errors,
                "message": message,
                "job": _database_import_job_payload(jobs[0], request) if jobs else None,
                "jobs": [_database_import_job_payload(item, request) for item in jobs],
                "summary": _database_imports_summary(school),
                "history": [_database_import_job_payload(item, request) for item in history[:20]],
            },
            status=status.HTTP_201_CREATED,
        )

    if request.method == "DELETE":
        old_jobs = DatabaseImportJob.objects.filter(tenant=school)
        for job in old_jobs:
            try:
                job.upload.delete(save=False)
            except Exception:
                pass
        deleted_count = old_jobs.count()
        old_jobs.delete()
        return Response({"success": True, "message": f"{deleted_count} import record{'s' if deleted_count != 1 else ''} cleared.", "summary": _database_imports_summary(school), "history": []})

    jobs = DatabaseImportJob.objects.filter(tenant=school).select_related("uploaded_by")
    return Response(
        {
            "success": True,
            "summary": _database_imports_summary(school),
            "history": [_database_import_job_payload(item, request) for item in jobs[:20]],
            "options": {
                "import_types": [{"value": value, "label": label} for value, label in DatabaseImportJob.IMPORT_TYPES],
                "link_keys": [
                    {"value": "admission_number", "label": "Admission number"},
                    {"value": "student_id", "label": "Student ID"},
                    {"value": "employee_id", "label": "Employee ID"},
                    {"value": "email", "label": "Email address"},
                    {"value": "filename", "label": "Filename convention"},
                ],
                "formats": ["CSV", "Excel", "JSON", "SQL backup", "ZIP", "Images", "Documents"],
            },
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def classes_snapshot(request):
    user = request.user
    classes = _scope_to_user_tenant(Class.objects.prefetch_related("subjects"), user)
    terms = _scope_to_user_tenant(Term.objects.select_related("academic_year"), user).order_by("-start_date", "name")
    academic_years = _scope_to_user_tenant(AcademicYear.objects.all(), user).order_by("-start_date", "name")

    student_counts = (
        StudentProfile.objects.filter(user__tenant=user.tenant)
        .values("current_class")
        .annotate(total=Count("id"))
    )
    by_class_id = {entry["current_class"]: entry["total"] for entry in student_counts if entry["current_class"]}

    classes_list = []
    for class_obj in classes.order_by("name", "section")[:20]:
        classes_list.append(_class_payload(class_obj, student_count=by_class_id.get(class_obj.id, 0)))

    return Response(
        {
            "success": True,
            "summary": {
                "total_classes": classes.count(),
                "unsectioned_classes": classes.filter(section__isnull=True).count()
                + classes.filter(section="").count(),
            },
            "classes": classes_list,
            "subjects": [
                _subject_payload(subject)
                for subject in _scope_to_user_tenant(Subject.objects.all(), user).order_by("name")[:500]
            ],
            "terms": [_term_payload(term) for term in terms[:100]],
            "academic_years": [_academic_year_payload(year) for year in academic_years[:50]],
            "promotion_history": _recent_promotion_history(user),
        }
    )


def _recent_promotion_history(user, batch_limit=10):
    """The frontend collapses this list into one row per class moved, so a
    batch (one bulk-promotion action, all sharing a batch_reference) must
    never be cut off mid-way through - otherwise a collapsed group would
    understate its own student count. Find the most recently touched
    batches first, then return every row belonging to them in full, rather
    than the most recent N rows regardless of which batch they fall in."""
    tenant_obj = _tenant_for_model(StudentClassPromotion, user)
    recent_batches = (
        StudentClassPromotion.objects.filter(tenant=tenant_obj)
        .values("batch_reference")
        .annotate(latest=Max("created_at"))
        .order_by("-latest")[:batch_limit]
    )
    batch_refs = [row["batch_reference"] for row in recent_batches]
    if not batch_refs:
        return []
    promotions = (
        StudentClassPromotion.objects.select_related(
            "student__user",
            "from_class",
            "to_class",
            "from_term",
            "to_term",
            "from_academic_year",
            "to_academic_year",
            "promoted_by",
        )
        .filter(tenant=tenant_obj, batch_reference__in=batch_refs)
        .order_by("-created_at")
    )
    return [_promotion_payload(item) for item in promotions]


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def class_promotions(request):
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can promote classes."},
            status=status.HTTP_403_FORBIDDEN,
        )

    action = str(request.data.get("action") or "preview").strip().lower()
    if action not in {"preview", "apply"}:
        return Response(
            {"success": False, "message": "action must be preview or apply."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        preview = _build_promotion_preview(user, request.data)
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    if action == "preview":
        return Response({"success": True, "message": "Promotion preview ready.", "preview": preview})

    if not _to_bool(request.data.get("confirm"), default=False):
        return Response(
            {"success": False, "message": "Confirmation is required before applying a bulk promotion."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant_obj = _tenant_for_model(StudentClassPromotion, user)
    if not tenant_obj:
        return Response(
            {"success": False, "message": "Could not resolve tenant for class promotion."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    eligible_ids = [item["id"] for item in preview["students"]]
    if not eligible_ids:
        return Response(
            {"success": False, "message": "No eligible students to promote."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    to_alumni = bool(preview.get("to_alumni"))
    target_class = (
        None if to_alumni
        else get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=preview["target_class"]["id"])
    )
    target_term = None
    if preview.get("target_term"):
        target_term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=preview["target_term"]["id"])
    source_class = None
    if preview.get("source_class"):
        source_class = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=preview["source_class"]["id"])
    source_term = None
    if preview.get("source_term"):
        source_term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=preview["source_term"]["id"])
    source_year = None
    if preview.get("source_academic_year"):
        source_year = get_object_or_404(_scope_to_user_tenant(AcademicYear.objects.all(), user), id=preview["source_academic_year"]["id"])
    target_year = None
    if preview.get("target_academic_year"):
        target_year = get_object_or_404(_scope_to_user_tenant(AcademicYear.objects.all(), user), id=preview["target_academic_year"]["id"])

    batch_reference = timezone.now().strftime("PROMO-%Y%m%d%H%M%S")
    note = str(request.data.get("note") or "").strip()

    with db_transaction.atomic():
        students = list(
            StudentProfile.objects.select_related("user", "current_class", "current_term")
            .filter(id__in=eligible_ids, user__tenant=user.tenant)
            .order_by("user__first_name", "user__last_name")
        )
        StudentClassPromotion.objects.bulk_create(
            [
                StudentClassPromotion(
                    tenant=tenant_obj,
                    student=student,
                    from_class=source_class or student.current_class,
                    to_class=target_class,
                    from_term=source_term or student.current_term,
                    to_term=target_term,
                    from_academic_year=source_year,
                    to_academic_year=target_year,
                    scope=preview["scope"],
                    scope_value=preview["scope_value"],
                    batch_reference=batch_reference,
                    promoted_by=user,
                    note=note,
                )
                for student in students
            ],
            ignore_conflicts=True,
        )
        if to_alumni:
            # Graduating archives each student's full history and takes them off
            # the active roll. Inside the same transaction as the promotion rows,
            # so a student is never left half-graduated.
            from alumni.services import graduate_student_to_alumni

            for student in students:
                graduate_student_to_alumni(student, actor=user, note=note)
        else:
            for student in students:
                student.current_class = target_class
                if target_term:
                    student.current_term = target_term
                student.save(update_fields=["current_class", "current_term"] if target_term else ["current_class"])

    # Carry forward any credit balance (from overpayment) into the new term's
    # fees, so a family sees it already applied instead of needing to first
    # visit the Fees screen. Kept outside the promotion's own atomic block -
    # each student's own sync+sweep is independent, and a failure here must
    # never undo or block the promotion itself, which has already committed.
    # Skipped for graduates: they have left the school, so billing them for a
    # new term would be wrong.
    if not to_alumni:
        from finance.services import drop_stale_fees_for_class_change

        for student in students:
            try:
                sync_student_class_fees(student, actor=user)
                process_due_fees(student, actor=user)
                drop_stale_fees_for_class_change(student, actor=user)
            except Exception:
                logger.exception(
                    "Post-promotion fee sync/sweep failed for student %s (batch %s).",
                    student.id, batch_reference,
                )

    applied_preview = _build_promotion_preview(user, request.data)
    destination = "Alumni" if to_alumni else _class_label(target_class)
    return Response(
        {
            "success": True,
            "message": f"Promoted {len(students)} student(s) to {destination}.",
            "batch_reference": batch_reference,
            "applied_count": len(students),
            "preview": applied_preview,
        }
    )


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def lesson_planning(request):
    user = request.user
    active_year = _active_academic_year(user)
    active_term = _active_term(user)

    if request.method == "POST":
        if user.role != "teacher":
            return Response(
                {"success": False, "message": "Only teachers can create lesson plans."},
                status=status.HTTP_403_FORBIDDEN,
            )

        subject = get_object_or_404(_scope_to_user_tenant(Subject.objects.all(), user), id=request.data.get("subject_id"))
        class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=request.data.get("class_id"))
        try:
            week_number = int(request.data.get("week_number") or 1)
        except Exception:
            week_number = 1
        week_number = max(1, min(week_number, 20))

        if request.data.get("term_id"):
            active_term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=request.data.get("term_id"))
        if request.data.get("academic_year_id"):
            active_year = get_object_or_404(_scope_to_user_tenant(AcademicYear.objects.all(), user), id=request.data.get("academic_year_id"))

        tenant_obj = _tenant_for_model(LessonPlan, user)
        title = str(request.data.get("title") or "").strip()
        if not title:
            return Response({"success": False, "message": "Lesson title is required."}, status=status.HTTP_400_BAD_REQUEST)

        defaults = {
            "title": title,
            "objectives": str(request.data.get("objectives") or "").strip(),
            "activities": str(request.data.get("activities") or "").strip(),
            "resources": str(request.data.get("resources") or "").strip(),
            "assessment": str(request.data.get("assessment") or "").strip(),
            "notes": str(request.data.get("notes") or "").strip(),
            "status": str(request.data.get("status") or LessonPlan.PLANNED).strip() or LessonPlan.PLANNED,
        }
        # Only touch the attachment when the request actually carries a change
        # for it - update_or_create also runs when a teacher is just editing
        # this week's text sections, and that must never wipe out a file
        # already attached to the plan.
        new_attachment = request.FILES.get("attachment")
        if new_attachment:
            defaults["attachment"] = new_attachment
        elif _to_bool(request.data.get("remove_attachment"), default=False):
            defaults["attachment"] = None

        plan, _ = LessonPlan.objects.update_or_create(
            tenant=tenant_obj,
            teacher=user,
            academic_year=active_year,
            term=active_term,
            class_group=class_group,
            subject=subject,
            week_number=week_number,
            defaults=defaults,
        )
        return Response({"success": True, "message": "Lesson plan saved.", "lesson_plan": _lesson_plan_payload(plan, request)}, status=status.HTTP_201_CREATED)

    plans_qs = _scope_to_user_tenant(
        LessonPlan.objects.select_related("teacher", "subject", "class_group", "term", "academic_year"),
        user,
    )
    if active_year:
        plans_qs = plans_qs.filter(academic_year=active_year)
    if active_term:
        plans_qs = plans_qs.filter(term=active_term)

    # Narrows the actual scheme-of-work list itself, not just the students
    # roster below - the frontend already sends these whenever a class+
    # subject is selected (expecting exactly this), but until now they were
    # only ever used for the roster, so a teacher handling more than one
    # class/subject saw every one of their own schemes mixed together
    # regardless of which class/subject was selected.
    class_id = request.query_params.get("class_id")
    subject_id = request.query_params.get("subject_id")
    if class_id:
        plans_qs = plans_qs.filter(class_group_id=class_id)
    if subject_id:
        plans_qs = plans_qs.filter(subject_id=subject_id)
    # Admin-only: browse a specific teacher's schemes. A teacher's own
    # request is already hard-locked to teacher=user below regardless of
    # this param, so this can never be used to see another teacher's work.
    teacher_id = request.query_params.get("teacher_id")
    if teacher_id and user.role in ADMIN_ROLES:
        plans_qs = plans_qs.filter(teacher_id=teacher_id)

    students = []
    if user.role == "teacher":
        plans_qs = plans_qs.filter(teacher=user)
        # Classes/subjects offered here must actually match each other -
        # assigned_classes and subjects used to be shown as two unrelated
        # dropdowns, so a teacher could plan a lesson for a class that
        # doesn't even take that subject.
        class_options = _teacher_eligible_classes(user)
        subject_options = _teacher_eligible_subjects(user)

        if class_id and subject_id:
            class_obj = _scope_to_user_tenant(Class.objects.all(), user).filter(id=class_id).first()
            subject_obj = _scope_to_user_tenant(Subject.objects.all(), user).filter(id=subject_id).first()
            if class_obj and subject_obj and _teacher_is_eligible_for_class_subject(user, class_obj, subject_obj):
                students = [
                    {
                        "id": str(item.id),
                        "student_id": item.student_id,
                        "name": item.user.get_full_name(),
                        "profile_picture": _profile_picture_url(request, item.user),
                    }
                    for item in StudentProfile.objects.select_related("user")
                    .filter(user__tenant=user.tenant, current_class=class_obj)
                    .order_by("user__first_name", "user__last_name")[:200]
                ]
    elif user.role == "student":
        student_class = _current_student_class(user)
        plans_qs = plans_qs.filter(class_group=student_class) if student_class else plans_qs.none()
        class_options = Class.objects.filter(id=student_class.id) if student_class else Class.objects.none()
        student_profile_for_subjects = StudentProfile.objects.filter(user=user).first()
        subject_options = student_profile_for_subjects.effective_subjects() if student_profile_for_subjects else Subject.objects.none()
    else:
        class_options = _scope_to_user_tenant(Class.objects.all(), user)
        subject_options = _scope_to_user_tenant(Subject.objects.all(), user)

    total = plans_qs.count()
    completed = plans_qs.filter(status=LessonPlan.COMPLETED).count()
    latest_week = plans_qs.order_by("-week_number").values_list("week_number", flat=True).first() or 0
    return Response(
        {
            "success": True,
            "school": _school_payload(getattr(user, "tenant", None), request),
            "active_year": _academic_year_payload(active_year),
            "active_term": _term_payload(active_term),
            "progress": {
                "total_plans": total,
                "completed": completed,
                "latest_week": latest_week,
                "completion_percent": round((completed / total) * 100, 1) if total else 0,
            },
            "lesson_plans": [_lesson_plan_payload(plan, request) for plan in plans_qs[:100]],
            "options": {
                "classes": [{"id": item.id, "label": _class_label(item)} for item in class_options[:100]],
                "subjects": [{"id": item.id, "name": item.name, "code": item.code} for item in subject_options[:100]],
            },
            "students": students,
        }
    )


GLOBAL_LESSON_BANK_TENANT_SLUG = "schooldom-global-lesson-bank"


def _global_lesson_bank_tenant():
    """The dedicated (non-school) Tenant that owns platform-curated lesson plan
    resources, populated only via the import_lesson_resources management
    command. Returns None if none have been imported yet, in which case
    callers should simply show no templates rather than error."""
    return Tenant.objects.filter(slug=GLOBAL_LESSON_BANK_TENANT_SLUG).first()


def _lesson_resource_summary_payload(resource):
    return {
        "id": resource.id,
        "title": resource.title,
        "subject_id": resource.subject_id,
        "subject": resource.subject.name if resource.subject_id else "",
        "grade_level": resource.grade_level,
        "description": resource.description,
        "has_attachment": bool(resource.attachment),
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def lesson_resource_list(request):
    """Lists platform-curated lesson plan templates a teacher can browse before
    writing their own - matched to the requester's own subject by NAME, since
    the global bank's Subject rows are separate database rows from every
    school's own (same trick as the central CBT question bank)."""
    if request.user.role != "teacher":
        return Response({"success": False, "message": "Only teachers can browse the resource library."}, status=status.HTTP_403_FORBIDDEN)

    global_tenant = _global_lesson_bank_tenant()
    if not global_tenant:
        return Response({"success": True, "resources": []})

    resources_qs = LessonPlanResource.objects.select_related("subject").filter(tenant=global_tenant)

    subject_id = request.query_params.get("subject_id")
    if subject_id:
        requested_subject_name = str(
            _scope_to_user_tenant(Subject.objects.all(), request.user).filter(id=subject_id).values_list("name", flat=True).first() or ""
        ).strip()
        resources_qs = resources_qs.filter(subject__name__iexact=requested_subject_name) if requested_subject_name else LessonPlanResource.objects.none()

    search = str(request.query_params.get("q") or "").strip()
    if search:
        resources_qs = resources_qs.filter(Q(title__icontains=search) | Q(description__icontains=search) | Q(grade_level__icontains=search))

    # The picker fetches the whole catalog unfiltered (to group by subject
    # client-side), so this cap just needs to comfortably cover the entire
    # global bank rather than a single subject's worth.
    resources = list(resources_qs.order_by("subject__name", "title")[:2000])
    return Response({"success": True, "resources": [_lesson_resource_summary_payload(resource) for resource in resources]})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def lesson_resource_detail(request, resource_id):
    """Full content of one global-bank resource, for the teacher to use as a
    starting template - never resolves an id outside the global bank, so this
    can never leak another school's lesson plan."""
    if request.user.role != "teacher":
        return Response({"success": False, "message": "Only teachers can use the resource library."}, status=status.HTTP_403_FORBIDDEN)

    global_tenant = _global_lesson_bank_tenant()
    resource = (
        get_object_or_404(LessonPlanResource.objects.select_related("subject"), id=resource_id, tenant=global_tenant)
        if global_tenant
        else None
    )
    if not resource:
        return Response({"success": False, "message": "Template not found."}, status=status.HTTP_404_NOT_FOUND)

    return Response(
        {
            "success": True,
            "resource": {
                **_lesson_resource_summary_payload(resource),
                "objectives": resource.objectives,
                "activities": resource.activities,
                "resources": resource.resources,
                "assessment": resource.assessment,
                "attachment_url": _media_url(request, resource.attachment),
                "attachment_name": os.path.basename(resource.attachment.name) if resource.attachment else "",
            },
        }
    )


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def teacher_notes(request):
    user = request.user
    if user.role != "teacher":
        return Response({"success": False, "message": "Only teachers can use the academic notepad."}, status=status.HTTP_403_FORBIDDEN)

    active_year = _active_academic_year(user)
    active_term = _active_term(user)
    if request.method == "POST":
        title = str(request.data.get("title") or "Quick note").strip() or "Quick note"
        note = TeacherNote.objects.create(
            tenant=_tenant_for_model(TeacherNote, user),
            teacher=user,
            academic_year=active_year,
            term=active_term,
            title=title,
            body=str(request.data.get("body") or "").strip(),
            pinned=_to_bool(request.data.get("pinned"), default=False),
        )
        return Response({"success": True, "message": "Note saved.", "note": _teacher_note_payload(note)}, status=status.HTTP_201_CREATED)

    notes = _scope_to_user_tenant(TeacherNote.objects.select_related("term", "academic_year"), user).filter(teacher=user)
    return Response({"success": True, "notes": [_teacher_note_payload(note) for note in notes[:30]]})


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def teacher_note_detail(request, note_id):
    """Edit or delete a single note - teacher_notes only ever supported list
    + create, there was no way to change or remove one already saved."""
    user = request.user
    if user.role != "teacher":
        return Response({"success": False, "message": "Only teachers can use the academic notepad."}, status=status.HTTP_403_FORBIDDEN)

    note = get_object_or_404(TeacherNote, id=note_id, teacher=user)

    if request.method == "DELETE":
        note.delete()
        return Response({"success": True, "message": "Note deleted."})

    update_fields = []
    if "title" in request.data:
        title = str(request.data.get("title") or "").strip()
        if not title:
            return Response({"success": False, "message": "Title cannot be empty."}, status=status.HTTP_400_BAD_REQUEST)
        note.title = title
        update_fields.append("title")
    if "body" in request.data:
        note.body = str(request.data.get("body") or "").strip()
        update_fields.append("body")
    if "pinned" in request.data:
        note.pinned = _to_bool(request.data.get("pinned"), default=note.pinned)
        update_fields.append("pinned")
    if update_fields:
        note.save(update_fields=update_fields + ["updated_at"])
    return Response({"success": True, "message": "Note updated.", "note": _teacher_note_payload(note)})


NOTIFICATION_EVENT_CATEGORIES = ("messages", "attendance", "assessments", "announcements")


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def notification_preferences(request):
    """Read/update the caller's own notification settings.

    `allow_push` is a real, already-wired master switch (see
    notifications/push.py and notifications/fcm.py's _user_allows_push,
    checked before every push send). The four event_preferences categories
    are stored and returned faithfully, but nothing in the platform's
    notification-creation call sites (exams, quizzes, finance, messages,
    attendance) filters by them yet - that would mean touching every one of
    those call sites, well beyond this settings screen. They're real,
    persisted settings, just not yet enforced per-category everywhere.
    """
    if not NotificationPreference:
        return Response({"success": False, "message": "Notifications module is not available."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    user = request.user
    preference, _ = NotificationPreference.objects.get_or_create(
        user=user,
        defaults={"tenant": getattr(user, "tenant", None)},
    )

    if request.method == "PATCH":
        update_fields = []
        if "allow_push" in request.data:
            preference.allow_push = _to_bool(request.data.get("allow_push"), default=preference.allow_push)
            update_fields.append("allow_push")
        if "disable_all" in request.data:
            preference.disable_all = _to_bool(request.data.get("disable_all"), default=preference.disable_all)
            update_fields.append("disable_all")
        incoming_events = request.data.get("event_preferences")
        if isinstance(incoming_events, dict):
            merged = dict(preference.event_preferences or {})
            for key in NOTIFICATION_EVENT_CATEGORIES:
                if key in incoming_events:
                    merged[key] = _to_bool(incoming_events.get(key), default=True)
            preference.event_preferences = merged
            update_fields.append("event_preferences")
        if update_fields:
            preference.save(update_fields=update_fields + ["updated_at"])

    events = dict(preference.event_preferences or {})
    return Response(
        {
            "success": True,
            "allow_push": preference.allow_push,
            "disable_all": preference.disable_all,
            "event_preferences": {key: events.get(key, True) for key in NOTIFICATION_EVENT_CATEGORIES},
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def exams_snapshot(request):
    user = request.user
    now = timezone.now()

    exams = _scope_to_user_tenant(
        Exam.objects.select_related("subject", "class_group", "exam_type", "group", "term", "academic_year").prefetch_related("questions"),
        user,
    ).order_by("-start_date")
    term_id = request.query_params.get("term_id")
    if term_id and user.role in ADMIN_ROLES:
        exams = exams.filter(term_id=term_id)
    if user.role == "teacher":
        exams = exams.filter(teacher=user)
    elif user.role == "student":
        # Students may only ever see exams that are actually published and
        # actually assigned to them (their class, or an explicit enrollment) -
        # mirrors the scoping used by student_dashboard's upcoming_exams_qs so
        # the mobile Exams tab matches what the web dashboard considers "theirs".
        exams = exams.filter(is_published=True)
        school = _resolve_school_tenant_for_user(user)
        student_profile = StudentProfile.objects.filter(user=user).first()
        enrolled_exam_ids = []
        if student_profile and school:
            enrolled_exam_ids = list(
                StudentEnrollment.objects.filter(school=school, student=student_profile)
                .values_list("exams__id", flat=True)
            )
            enrolled_exam_ids = [exam_id for exam_id in enrolled_exam_ids if exam_id]
        if student_profile and student_profile.current_class_id:
            exams = exams.filter(
                Q(class_group_id=student_profile.current_class_id)
                | Q(class_group__isnull=True)
                | Q(id__in=enrolled_exam_ids)
            )
        elif enrolled_exam_ids:
            exams = exams.filter(Q(class_group__isnull=True) | Q(id__in=enrolled_exam_ids))
        else:
            exams = exams.filter(class_group__isnull=True)
        exams = exams.distinct()

    attempts = _scope_to_user_tenant(
        ExamAttempt.objects.select_related("exam", "exam__subject", "exam__class_group", "student"),
        user,
    )
    monitor_attempts = attempts
    if user.role == "teacher":
        attempts = attempts.filter(exam__teacher=user)
        monitor_attempts = monitor_attempts.filter(exam__teacher=user)
    elif user.role in ADMIN_ROLES:
        attempts = attempts.distinct()
        monitor_attempts = monitor_attempts.distinct()
    pending_theory_answers = StudentAnswer.objects.filter(
        attempt=OuterRef("pk"), question__question_type__in=Question.THEORY_TYPES, score__isnull=True,
    )
    submitted_attempts_qs = (
        attempts.filter(is_submitted=True)
        .annotate(needs_theory_grading=Exists(pending_theory_answers))
        .order_by("-end_time")
    )
    # Admins/teachers filter and search this list client-side by exam/class/subject,
    # so a school whose total submitted attempts exceed this cap would otherwise see
    # an exam's results silently vanish from the web the moment enough newer
    # submissions (from any OTHER exam) pushed it past the cutoff - the exam is still
    # fully synced, just invisible, which looks identical to a real data-loss bug.
    # 5000 is a sanity ceiling against a runaway dataset, not a normal operating limit.
    submitted_attempts = list(submitted_attempts_qs[:5000])
    auto_submitted_attempts_qs = monitor_attempts.filter(auto_submitted=True, is_submitted=True).order_by("-end_time")
    auto_submitted_attempts = list(auto_submitted_attempts_qs[:50])
    average_percentage = submitted_attempts_qs.aggregate(value=Avg("percentage")).get("value") or 0
    # Pre-fetch grade scale once to avoid N+1 in the submitted_results loop below
    _gs_tenant_admin = _tenant_for_model(GradeScale, user)
    _grade_scales_admin = (
        list(GradeScale.objects.filter(tenant=_gs_tenant_admin, is_active=True).order_by("-min_percentage"))
        if _grading_enabled_for_user(user)
        else []
    )

    def _admin_grade_label(pct):
        for gs in _grade_scales_admin:
            if gs.min_percentage <= float(pct or 0) <= gs.max_percentage:
                return gs.letter
        return ""

    class_options = _scope_to_user_tenant(Class.objects.all(), user).order_by("name", "section")
    subject_options = _scope_to_user_tenant(Subject.objects.all(), user).order_by("name")

    attempts_by_exam = {
        item["exam"]: item["total"]
        for item in attempts.values("exam").annotate(total=Count("id"))
        if item["exam"] is not None
    }
    submissions_by_exam = {
        item["exam"]: item["total"]
        for item in attempts.filter(is_submitted=True).values("exam").annotate(total=Count("id"))
        if item["exam"] is not None
    }

    exam_rows = []
    for exam in exams[:100]:
        exam_row = {
            "id": exam.id,
            "title": exam.title,
            "assessment_type": _assessment_type_for_exam(exam),
            "exam_format": exam.exam_format,
            "subject": exam.subject.name if exam.subject else "General",
            "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
            "class_id": exam.class_group_id,
            "subject_id": exam.subject_id,
            "start_date": exam.start_date,
            "end_date": exam.end_date,
            "is_published": exam.is_published,
            "question_count": exam.questions.count(),
            "attempts": attempts_by_exam.get(exam.id, 0),
            "submissions": submissions_by_exam.get(exam.id, 0),
            "group_id": exam.group_id,
            "group_title": exam.group.title if exam.group_id else "",
            "term_id": exam.term_id,
            "term_name": exam.term.name if exam.term_id else "",
            "academic_year_id": exam.academic_year_id,
        }
        exam_row.update(_exam_pin_summary_for_user(exam, user))
        exam_rows.append(exam_row)

    exam_groups = []
    if user.role in ADMIN_ROLES:
        exam_groups = [
            _exam_group_summary_payload(group, user)
            for group in _exam_group_scope_for_user(user).prefetch_related("group_exams__subject", "pins").order_by("-start_date")[:100]
        ]

    # Soft check only - the page still gets its data either way, and the
    # frontend renders a lock screen + activation modal instead of the exam
    # list when license.is_active is false. The endpoints that actually let
    # a student START an exam (StudentCbtEntryView/StartExamView in
    # exams/exam_views.py) hard-403 on this same check, so a bypassed
    # frontend lock can't be used to route around it.
    school_license = current_license_for(getattr(user, "tenant", None))
    license_payload = (
        {
            "status": school_license.status,
            "expires_at": school_license.expires_at,
            "days_remaining": school_license.days_remaining,
            "is_active": school_license.is_currently_active,
        }
        if school_license else {"status": "none", "expires_at": None, "days_remaining": None, "is_active": False}
    )

    return Response(
        {
            "success": True,
            "school": _school_payload(getattr(user, "tenant", None), request),
            "license": license_payload,
            "summary": {
                "total_exams": exams.count(),
                "published_exams": exams.filter(is_published=True).count(),
                "upcoming_exams": exams.filter(start_date__gte=now).count(),
                "pending_attempts": attempts.filter(is_submitted=False).count(),
                "tests_count": exams.filter(exam_type__name__iexact="Test").count(),
                "exams_count": exams.exclude(exam_type__name__iexact="Test").count(),
                "submitted_results": submitted_attempts_qs.count(),
                "auto_submitted_exams": auto_submitted_attempts_qs.count(),
                "average_cbt_score": round(float(average_percentage), 1),
            },
            "exams": exam_rows,
            "exam_groups": exam_groups,
            "downloads": {
                "admin_app": request.build_absolute_uri(reverse("admin_app_download")),
                "student_cbt": request.build_absolute_uri(reverse("student_cbt_app_download")),
                "admin_app_available": bool(admin_app_installer_path()),
                "student_cbt_available": bool(offline_cbt_installer_path()),
            },
            "submitted_results": [
                {
                    "id": attempt.id,
                    "attempt_id": attempt.id,
                    "exam_id": attempt.exam_id,
                    "exam_title": attempt.exam.title,
                    "exam_format": attempt.exam.exam_format,
                    "student_name": attempt.student.get_full_name() or attempt.student.email,
                    "student_email": attempt.student.email,
                    "student_id": getattr(getattr(attempt.student, "student_profile", None), "student_id", ""),
                    "admission_number": getattr(getattr(attempt.student, "student_profile", None), "admission_number", ""),
                    "subject": attempt.exam.subject.name if attempt.exam.subject else "General",
                    "class_name": _class_label(attempt.exam.class_group) if attempt.exam.class_group else "All classes",
                    "class_id": attempt.exam.class_group_id,
                    "score": attempt.score,
                    "total_points": attempt.total_points,
                    "total_marks": attempt.total_points,
                    "percentage": round(float(attempt.percentage or 0), 1),
                    "grade_letter": _admin_grade_label(attempt.percentage or 0),
                    "submitted_at": attempt.end_time,
                    "is_offline": attempt.is_offline,
                    "sync_status": attempt.sync_status,
                    "needs_theory_grading": attempt.needs_theory_grading,
                }
                for attempt in submitted_attempts
            ],
            "auto_submitted_exams": [
                _exam_auto_submission_payload(attempt)
                for attempt in auto_submitted_attempts
            ],
            "options": {
                "classes": [
                    {
                        "id": item.id,
                        "name": item.name,
                        "section": item.section or "",
                        "label": _class_label(item),
                    }
                    for item in class_options[:100]
                ],
                "subjects": [
                    {
                        "id": item.id,
                        "name": item.name,
                        "code": item.code,
                    }
                    for item in subject_options[:100]
                ],
                "assessment_types": [
                    {"value": "exam", "label": "Exam"},
                    {"value": "test", "label": "Test"},
                ],
                "terms": [
                    {"id": item.id, "name": item.name}
                    for item in _scope_to_user_tenant(Term.objects.all(), user).order_by("-start_date")[:20]
                ] if user.role in ADMIN_ROLES else [],
            },
        },
    )


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_exam_attempt_result(request, attempt_id):
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school admins can delete student exam results."}, status=status.HTTP_403_FORBIDDEN)

    attempt_qs = _scope_to_user_tenant(
        ExamAttempt.objects.select_related("exam", "student"),
        user,
    )
    attempt = get_object_or_404(attempt_qs, id=attempt_id)
    student_name = attempt.student.get_full_name() or attempt.student.email
    exam_title = attempt.exam.title
    with db_transaction.atomic():
        attempt.delete()
    return Response(
        {
            "success": True,
            "message": f"Deleted {student_name}'s result for {exam_title}. The student can retake the exam.",
            "attempt_id": attempt_id,
        }
    )


def _question_group_payload(group, request=None):
    if not group:
        return None
    return {
        "id": group.id,
        "title": group.title,
        "group_type": group.group_type,
        "passage_text": group.passage_text,
        "image": _media_url(request, group.image),
    }


def _can_manage_exam_pins(user):
    return getattr(user, "role", None) in ADMIN_ROLES


def _exam_pin_summary_for_user(exam, user):
    if not _can_manage_exam_pins(user):
        return {
            "pin_required": False,
            "active_pin_count": 0,
            "active_pin_preview": "",
        }
    active_pin = exam.pins.filter(is_active=True).order_by("-created_at").first()
    return {
        "pin_required": bool(active_pin),
        "active_pin_count": exam.pins.filter(is_active=True).count(),
        "active_pin_preview": active_pin.pin_preview if active_pin else "",
        "active_pin_plain": getattr(active_pin, "plain_pin", "") if active_pin else "",
    }


def _exam_group_pin_summary_for_user(group, user):
    if not _can_manage_exam_pins(user):
        return {
            "pin_required": False,
            "active_pin_count": 0,
            "active_pin_preview": "",
        }
    active_pin = group.pins.filter(is_active=True).order_by("-created_at").first()
    return {
        "pin_required": bool(active_pin),
        "active_pin_count": group.pins.filter(is_active=True).count(),
        "active_pin_preview": active_pin.pin_preview if active_pin else "",
        "active_pin_plain": getattr(active_pin, "plain_pin", "") if active_pin else "",
    }


def _exam_group_summary_payload(group, user):
    members = list(group.group_exams.select_related("subject").order_by("id"))
    payload = {
        "id": group.id,
        "title": group.title,
        "class_name": _class_label(group.class_group) if group.class_group else "All classes",
        "class_id": group.class_group_id,
        "timing_mode": group.timing_mode,
        "duration_minutes": group.duration_minutes,
        "start_date": group.start_date,
        "end_date": group.end_date,
        "instructions": group.instructions,
        "shuffle_questions": group.shuffle_questions,
        "is_published": group.is_published,
        "interface_style": group.interface_style,
        "subject_count": len(members),
        "subjects": [
            {
                "exam_id": member.id,
                "subject_id": member.subject_id,
                "subject": member.subject.name if member.subject else "General",
                "exam_format": member.exam_format,
                "duration_minutes": member.duration_minutes,
                "question_count": member.questions.count(),
            }
            for member in members
        ],
    }
    payload.update(_exam_group_pin_summary_for_user(group, user))
    return payload


def _exam_editor_payload(exam, request=None):
    questions = list(exam.questions.all())
    user = getattr(request, "user", None)
    payload = {
        "id": exam.id,
        "title": exam.title,
        "assessment_type": _assessment_type_for_exam(exam),
        "exam_format": exam.exam_format,
        "subject": exam.subject.name if exam.subject else "General",
        "subject_id": exam.subject_id,
        "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
        "class_id": exam.class_group_id,
        "start_date": exam.start_date,
        "end_date": exam.end_date,
        "duration_minutes": exam.duration_minutes,
        "instructions": exam.instructions,
        "shuffle_questions": exam.shuffle_questions,
        "show_results_immediately": exam.show_results_immediately,
        "is_published": exam.is_published,
        "interface_style": exam.interface_style,
        "updated_at": exam.updated_at,
        "question_count": len(questions),
        "questions": [
            {
                "id": question.id,
                "question_type": question.question_type,
                "text": question.text,
                "points": question.points,
                "options": question.options or [],
                "correct_answer": question.correct_answer or "",
                "explanation": question.explanation or "",
                "image": _media_url(request, question.image),
                "attachment": _media_url(request, question.attachment),
                "group_order": question.group_order,
                "group": _question_group_payload(question.group, request),
                "source_question_id": question.id if question.question_banks.exists() else None,
            }
            for question in questions
        ],
    }
    payload.update(_exam_pin_summary_for_user(exam, user))
    return payload


def _clean_exam_questions_payload(raw_questions, exam_format="objective", allow_empty=False):
    if isinstance(raw_questions, str):
        try:
            raw_questions = json.loads(raw_questions)
        except Exception:
            return None, "Questions payload must be valid JSON."
    if not isinstance(raw_questions, list):
        return None, "Add at least one question before saving the exam."
    if not raw_questions:
        # Auto-save must tolerate a transient zero-question state (e.g. the user
        # just deleted their only question mid-edit) without erroring - only the
        # final manual Save/Publish enforces "at least one question."
        return ([], "") if allow_empty else (None, "Add at least one question before saving the exam.")

    allowed_types = {
        "objective": set(Question.OBJECTIVE_TYPES),
        "theory": set(Question.THEORY_TYPES),
        "mixed": set(Question.OBJECTIVE_TYPES) | set(Question.THEORY_TYPES),
    }.get(exam_format, set(Question.OBJECTIVE_TYPES))

    cleaned_questions = []
    for index, item in enumerate(raw_questions, start=1):
        text = str(item.get("text", "")).strip() if isinstance(item, dict) else ""
        question_type = str(item.get("question_type") or "mcq").strip() if isinstance(item, dict) else "mcq"
        if question_type not in dict(Question.QUESTION_TYPES):
            question_type = "mcq"
        if question_type not in allowed_types:
            return None, f"Question {index}'s type does not match this exam's Objective/Theory/Mixed setting."
        is_theory = question_type in Question.THEORY_TYPES

        raw_options = item.get("options", []) if isinstance(item, dict) else []
        options = [str(option).strip() for option in raw_options if str(option).strip()]
        correct_answer = str(item.get("correct_answer", "")).strip() if isinstance(item, dict) else ""
        try:
            points = int(item.get("points", 1))
        except Exception:
            points = 1
        try:
            source_question_id = int(item.get("source_question_id") or 0) or None
        except Exception:
            source_question_id = None
        try:
            question_id = int(item.get("id")) if isinstance(item, dict) and item.get("id") not in (None, "") else None
        except (TypeError, ValueError):
            question_id = None
        group_payload = item.get("group") if isinstance(item.get("group"), dict) else {}
        group_key = str(item.get("group_key") or group_payload.get("key") or "").strip()
        group_type = str(group_payload.get("group_type") or item.get("group_type") or "").strip() or "passage"
        if group_type not in {choice[0] for choice in QuestionGroup.GROUP_TYPES}:
            group_type = "passage"

        if len(text) < 3:
            return None, f"Question {index} must include the question text."
        if is_theory:
            # Theory questions are free-text and manually graded - no
            # options/correct-answer requirement, unlike objective questions.
            options = []
            correct_answer = ""
        else:
            if len(options) < 2:
                return None, f"Question {index} must include at least two answer options."
            if correct_answer not in options:
                return None, f"Question {index} must have a correct answer selected from its options."
        if points <= 0:
            points = 1

        cleaned_questions.append(
            {
                "id": question_id,
                "text": text,
                "question_type": question_type,
                "options": options,
                "correct_answer": correct_answer,
                "points": points,
                "explanation": str(item.get("explanation", "")).strip() if isinstance(item, dict) else "",
                "source_question_id": source_question_id,
                # Opt-in: save this question into the teacher's own reusable
                # per-subject bank (see _save_questions_to_teacher_bank) so
                # it can be picked into a future exam instead of being
                # retyped - never set on theory questions, which the bank
                # picker (cbt_question_bank) only ever surfaces as mcq.
                "save_to_bank": bool(isinstance(item, dict) and item.get("save_to_bank")) and not is_theory,
                "question_image_field": str(item.get("question_image_field") or "").strip(),
                "question_attachment_field": str(item.get("question_attachment_field") or "").strip(),
                "group_key": group_key,
                "group": {
                    "title": str(group_payload.get("title") or "").strip(),
                    "group_type": group_type,
                    "passage_text": str(group_payload.get("passage_text") or "").strip(),
                    "image_field": str(group_payload.get("image_field") or "").strip(),
                } if group_key else None,
            }
        )
    return cleaned_questions, ""


def _save_questions_to_teacher_bank(tenant_obj, teacher, subject, questions, school_class=None):
    """Add questions to the teacher's own reusable bank for this exact
    (subject, class) pair, creating it the first time - one bank per
    (tenant, teacher, subject, class) that accumulates over every exam they
    ever opt a question into, so "save for reuse" actually means something
    across exams, not just within the one being created. Separating by
    class (not just subject) keeps a JSS1 Mathematics question from being
    offered as reusable content for an SS3 Mathematics exam and vice versa;
    question_type already separates further within a bank (the picker only
    ever surfaces mcq - see cbt_question_bank). `board=""` in the lookup is
    deliberate: it's what keeps this strictly apart from a central
    (JAMB/WAEC/...) bank, which always has `board` set and lives under a
    different, non-school Tenant entirely - see cbt_question_bank's own
    separate global_banks_qs. No-ops (returns None) without a subject, since
    QuestionBank.subject isn't nullable and a question typed under "no
    subject selected" has nothing sensible to file itself under."""
    if not subject or not questions:
        return None
    name = f"{subject.name} ({school_class.name}{f' {school_class.section}' if getattr(school_class, 'section', '') else ''}) - {teacher.get_full_name() or teacher.email}" if school_class else f"{subject.name} - {teacher.get_full_name() or teacher.email}"
    bank, _ = QuestionBank.objects.get_or_create(
        tenant=tenant_obj,
        teacher=teacher,
        subject=subject,
        school_class=school_class,
        board="",
        defaults={"name": name},
    )
    bank.questions.add(*questions)
    return bank


def _exam_question_from_payload(item, tenant_obj, user, request=None, groups_by_key=None, group_order=0, existing=None):
    image_file = request.FILES.get(item.get("question_image_field")) if request and item.get("question_image_field") else None
    attachment_file = request.FILES.get(item.get("question_attachment_field")) if request and item.get("question_attachment_field") else None

    if existing is not None:
        # Update in place - this is the upsert path used when a payload item's id
        # already matches a question attached to this exam (see
        # _sync_exam_questions). Never clear an existing image/attachment just
        # because this save didn't re-attach a file.
        existing.question_type = item.get("question_type") or "mcq"
        existing.text = item["text"]
        existing.options = item["options"]
        existing.correct_answer = item["correct_answer"]
        existing.points = item["points"]
        existing.explanation = item["explanation"]
        existing.group = (groups_by_key or {}).get(item.get("group_key"))
        existing.group_order = group_order
        if image_file:
            existing.image = image_file
        if attachment_file:
            existing.attachment = attachment_file
        existing.save()
        return existing

    source_question_id = item.get("source_question_id")
    # Question bank entries are always objective (mcq) - only worth checking
    # for reuse when this item is objective too.
    if source_question_id and item.get("question_type", "mcq") not in Question.THEORY_TYPES:
        source_qs = _scope_to_user_tenant(
            Question.objects.filter(question_banks__isnull=False).distinct(),
            user,
        )
        source_question = source_qs.filter(id=source_question_id).first()
        if (
            source_question
            and source_question.text == item["text"]
            and (source_question.options or []) == item["options"]
            and (source_question.correct_answer or "") == item["correct_answer"]
            and int(source_question.points or 1) == int(item["points"] or 1)
        ):
            return source_question
    return Question.objects.create(
        tenant=tenant_obj,
        question_type=item.get("question_type") or "mcq",
        text=item["text"],
        image=image_file,
        attachment=attachment_file,
        options=item["options"],
        correct_answer=item["correct_answer"],
        points=item["points"],
        explanation=item["explanation"],
        group=(groups_by_key or {}).get(item.get("group_key")),
        group_order=group_order,
    )


def _question_groups_from_payload(cleaned_questions, tenant_obj, user, request=None):
    groups_by_key = {}
    for item in cleaned_questions:
        group_key = item.get("group_key")
        group_payload = item.get("group") or {}
        if not group_key or group_key in groups_by_key:
            continue
        group = QuestionGroup.objects.create(
            tenant=tenant_obj,
            title=group_payload.get("title") or "",
            group_type=group_payload.get("group_type") or "passage",
            passage_text=group_payload.get("passage_text") or "",
            image=request.FILES.get(group_payload.get("image_field")) if request and group_payload.get("image_field") else None,
            teacher=user,
        )
        groups_by_key[group_key] = group
    return groups_by_key


def _sync_exam_questions(exam, cleaned_questions, tenant_obj, user, request=None):
    """Upsert-by-id sync of an exam's question set. A payload item whose id
    already matches a question attached to this exam is updated in place instead
    of recreated - critical for auto-save, which would otherwise create fresh
    Question/QuestionGroup rows and orphan the previous ones on every tick (the
    same thing exam.questions.set(...) with freshly-created rows always did, even
    for a single manual re-save - this fixes that too, not just auto-save).
    Questions detached by this sync are hard-deleted only if they aren't shared
    with any other exam or question bank."""
    previously_attached = {question.id: question for question in exam.questions.all()}
    groups_by_key = _question_groups_from_payload(cleaned_questions, tenant_obj, user, request)

    synced_questions = []
    for index, item in enumerate(cleaned_questions, start=1):
        existing = previously_attached.get(item.get("id")) if item.get("id") else None
        synced_questions.append(
            _exam_question_from_payload(item, tenant_obj, user, request, groups_by_key, index, existing=existing)
        )

    exam.questions.set(synced_questions)

    kept_ids = {question.id for question in synced_questions}
    for question_id, question in previously_attached.items():
        if question_id in kept_ids:
            continue
        if not question.exams.exclude(id=exam.id).exists() and not question.question_banks.exists():
            question.delete()

    return synced_questions


def _cbt_bank_question_payload(question, bank=None):
    return {
        "id": question.id,
        "bank_id": bank.id if bank else None,
        "bank_name": bank.name if bank else "",
        "question_type": question.question_type,
        "text": question.text,
        "points": question.points,
        "options": question.options or [],
        "correct_answer": question.correct_answer or "",
        "explanation": question.explanation or "",
        "image": _media_url(None, question.image),
        "group_order": question.group_order,
        "group": _question_group_payload(question.group),
        "subject_id": bank.subject_id if bank else None,
        "subject_name": bank.subject.name if bank and bank.subject else "",
        "class_id": bank.school_class_id if bank else None,
        "class_name": _class_label(bank.school_class) if bank and bank.school_class else "",
    }


def _exam_group_scope_for_user(user):
    groups = _scope_to_user_tenant(ExamGroup.objects.select_related("class_group", "teacher"), user)
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return groups.none()
    return groups


def _admin_exam_pin_queryset(user):
    pins = _scope_to_user_tenant(
        ExamPin.objects.select_related(
            "exam",
            "exam__subject",
            "exam__class_group",
            "exam__exam_type",
            "group",
            "group__class_group",
            "created_by",
        ).prefetch_related("usages", "group__group_exams__subject"),
        user,
    )
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return pins.none()
    return pins


def _generate_unique_exam_pin():
    for _ in range(20):
        plain_pin = ExamPin.generate_plain_pin()
        if not ExamPin.objects.filter(pin_digest=ExamPin.digest_pin(plain_pin)).exists():
            return plain_pin
    raise RuntimeError("Could not generate a unique exam PIN.")


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def cbt_exam_pins(request):
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only authorized administrators can manage exam PINs."}, status=status.HTTP_403_FORBIDDEN)

    if request.method == "GET":
        pins = _admin_exam_pin_queryset(user)
        exam_id = request.query_params.get("exam_id")
        if exam_id:
            pins = pins.filter(exam_id=exam_id)
        group_id = request.query_params.get("group_id")
        if group_id:
            pins = pins.filter(group_id=group_id)
        return Response({"success": True, "pins": [_exam_pin_payload(pin, include_usage=True) for pin in pins[:100]]})

    exam_id = request.data.get("exam_id")
    group_id = request.data.get("group_id")
    if bool(exam_id) == bool(group_id):
        return Response({"success": False, "message": "Provide exactly one of exam_id or group_id."}, status=status.HTTP_400_BAD_REQUEST)

    if exam_id:
        exam = get_object_or_404(
            _scope_to_user_tenant(Exam.objects.select_related("subject", "class_group", "exam_type"), user),
            id=exam_id,
        )
        if exam.group_id:
            return Response(
                {"success": False, "message": "This exam belongs to an Exam Group - generate the PIN on the group instead."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        owner_tenant, owner_kwargs = exam.tenant, {"exam": exam, "group": None}
    else:
        group = get_object_or_404(_exam_group_scope_for_user(user), id=group_id)
        owner_tenant, owner_kwargs = group.tenant, {"exam": None, "group": group}

    usage_policy = str(request.data.get("usage_policy") or ExamPin.USE_ONE_TIME).strip()
    if usage_policy not in {ExamPin.USE_ONE_TIME, ExamPin.USE_REUSABLE}:
        return Response({"success": False, "message": "usage_policy must be one_time or reusable."}, status=status.HTTP_400_BAD_REQUEST)

    expires_at = None
    expires_raw = request.data.get("expires_at")
    if expires_raw:
        expires_at = parse_datetime(expires_raw)
        if not expires_at:
            return Response({"success": False, "message": "expires_at must be a valid date-time."}, status=status.HTTP_400_BAD_REQUEST)

    plain_pin = _generate_unique_exam_pin()
    pin = ExamPin(
        tenant=owner_tenant,
        usage_policy=usage_policy,
        expires_at=expires_at,
        created_by=user,
        **owner_kwargs,
    )
    pin.set_pin(plain_pin)
    pin.save()
    return Response(
        {
            "success": True,
            "message": "Exam PIN generated.",
            "pin": _exam_pin_payload(pin, include_usage=True),
            "plain_pin": plain_pin,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET", "PATCH", "POST"])
@permission_classes([IsAuthenticated])
def cbt_exam_pin_detail(request, pin_id):
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only authorized administrators can manage exam PINs."}, status=status.HTTP_403_FORBIDDEN)

    pin = get_object_or_404(_admin_exam_pin_queryset(user), id=pin_id)
    if request.method == "GET":
        return Response({"success": True, "pin": _exam_pin_payload(pin, include_usage=True)})

    action = str(request.data.get("action") or "").strip().lower()
    if request.method == "PATCH":
        action = action or "update"
    if action == "regenerate":
        plain_pin = _generate_unique_exam_pin()
        pin.set_pin(plain_pin)
        pin.is_active = True
        pin.deactivated_at = None
        pin.deactivated_by = None
        pin.last_regenerated_at = timezone.now()
        pin.last_regenerated_by = user
        pin.save(update_fields=["pin_digest", "pin_hash", "pin_preview", "plain_pin", "is_active", "deactivated_at", "deactivated_by", "last_regenerated_at", "last_regenerated_by", "updated_at"])
        ExamPinUsage.objects.create(tenant=pin.tenant, pin=pin, exam=pin.exam, group=pin.group, student=user, status=ExamPinUsage.STATUS_REGENERATED, message="PIN regenerated by administrator.")
        return Response({"success": True, "message": "Exam PIN regenerated.", "pin": _exam_pin_payload(pin, include_usage=True), "plain_pin": plain_pin})

    if action == "deactivate":
        pin.is_active = False
        pin.deactivated_at = timezone.now()
        pin.deactivated_by = user
        pin.save(update_fields=["is_active", "deactivated_at", "deactivated_by", "updated_at"])
        ExamPinUsage.objects.create(tenant=pin.tenant, pin=pin, exam=pin.exam, group=pin.group, student=user, status=ExamPinUsage.STATUS_DEACTIVATED, message="PIN deactivated by administrator.")
        return Response({"success": True, "message": "Exam PIN deactivated.", "pin": _exam_pin_payload(pin, include_usage=True)})

    if action == "reset":
        pin.reset_at = timezone.now()
        pin.reset_by = user
        pin.is_active = True
        pin.deactivated_at = None
        pin.deactivated_by = None
        pin.save(update_fields=["reset_at", "reset_by", "is_active", "deactivated_at", "deactivated_by", "updated_at"])
        ExamPinUsage.objects.create(tenant=pin.tenant, pin=pin, exam=pin.exam, group=pin.group, student=user, status=ExamPinUsage.STATUS_RESET, message="PIN usage reset by administrator.")
        return Response({"success": True, "message": "Exam PIN reset.", "pin": _exam_pin_payload(pin, include_usage=True)})

    if action in {"update", ""}:
        update_fields = []
        if "usage_policy" in request.data:
            usage_policy = str(request.data.get("usage_policy") or "").strip()
            if usage_policy not in {ExamPin.USE_ONE_TIME, ExamPin.USE_REUSABLE}:
                return Response({"success": False, "message": "usage_policy must be one_time or reusable."}, status=status.HTTP_400_BAD_REQUEST)
            pin.usage_policy = usage_policy
            update_fields.append("usage_policy")
        if "expires_at" in request.data:
            raw_value = request.data.get("expires_at")
            pin.expires_at = parse_datetime(raw_value) if raw_value else None
            if raw_value and not pin.expires_at:
                return Response({"success": False, "message": "expires_at must be a valid date-time."}, status=status.HTTP_400_BAD_REQUEST)
            update_fields.append("expires_at")
        if "is_active" in request.data:
            pin.is_active = _to_bool(request.data.get("is_active"), default=pin.is_active)
            if pin.is_active:
                pin.deactivated_at = None
                pin.deactivated_by = None
                update_fields.extend(["deactivated_at", "deactivated_by"])
            update_fields.append("is_active")
        if update_fields:
            update_fields.append("updated_at")
            pin.save(update_fields=list(dict.fromkeys(update_fields)))
        return Response({"success": True, "message": "Exam PIN updated.", "pin": _exam_pin_payload(pin, include_usage=True)})

    return Response({"success": False, "message": "Unsupported PIN action."}, status=status.HTTP_400_BAD_REQUEST)


GLOBAL_QUESTION_BANK_TENANT_SLUG = "schooldom-global-question-bank"


def _global_question_bank_tenant():
    """The dedicated (non-school) Tenant that owns platform-wide question banks like
    JAMB/WAEC, set up via the seed_global_question_bank_tenant management command.
    Returns None if that command hasn't been run yet, in which case callers should
    simply show no global banks rather than error."""
    return Tenant.objects.filter(slug=GLOBAL_QUESTION_BANK_TENANT_SLUG).first()


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def cbt_question_bank(request):
    user = request.user
    banks_qs = _scope_to_user_tenant(
        QuestionBank.objects.select_related("subject", "teacher", "school_class").prefetch_related("questions"),
        user,
    )
    if getattr(user, "role", None) == "teacher":
        banks_qs = banks_qs.filter(Q(teacher=user) | Q(is_shared=True))
        teacher_profile = TeacherProfile.objects.filter(user=user).prefetch_related("subjects").first()
        assigned_subject_ids = []
        if teacher_profile:
            assigned_subject_ids = list(teacher_profile.subjects.values_list("id", flat=True))
        if assigned_subject_ids:
            banks_qs = banks_qs.filter(Q(teacher=user) | Q(subject_id__in=assigned_subject_ids))
        else:
            banks_qs = banks_qs.filter(teacher=user)
    elif getattr(user, "role", None) in ADMIN_ROLES:
        banks_qs = banks_qs.exclude(
            Q(subject__code__iexact="PHY")
            | Q(subject__code__iexact="CHEM")
            | Q(subject__name__iexact="Physics")
            | Q(subject__name__iexact="Chemistry")
        )

    subject_id = request.query_params.get("subject_id")
    if subject_id:
        banks_qs = banks_qs.filter(subject_id=subject_id)

    class_id = request.query_params.get("class_id")
    if class_id:
        # Global/central banks have no class_group at all (board-wide
        # content isn't scoped to one school's classes) - this filter only
        # ever narrows a school's own banks_qs, same as subject_id above.
        banks_qs = banks_qs.filter(school_class_id=class_id)

    # JAMB/WAEC-style banks live under a dedicated non-school Tenant rather than any
    # real school's tenant, since every school's own Subject rows are separate database
    # rows even for the "same" subject name - no single subject_id could ever match
    # every school at once. Matched here by subject NAME instead, so a global bank shows
    # up for every school without changing how per-school banks/subjects work at all.
    global_banks_qs = QuestionBank.objects.none()
    global_tenant = _global_question_bank_tenant()
    if global_tenant:
        global_banks_qs = (
            QuestionBank.objects.select_related("subject", "teacher")
            .prefetch_related("questions")
            .filter(tenant=global_tenant)
        )
        if subject_id:
            requested_subject_name = str(
                Subject.objects.filter(id=subject_id).values_list("name", flat=True).first() or ""
            ).strip()
            global_banks_qs = (
                global_banks_qs.filter(subject__name__iexact=requested_subject_name)
                if requested_subject_name
                else QuestionBank.objects.none()
            )

    search = str(request.query_params.get("q") or "").strip()
    if search:
        banks_qs = banks_qs.filter(Q(name__icontains=search) | Q(questions__text__icontains=search)).distinct()
        global_banks_qs = global_banks_qs.filter(
            Q(name__icontains=search) | Q(questions__text__icontains=search)
        ).distinct()

    try:
        limit = max(1, min(int(request.query_params.get("limit", 200)), 500))
    except Exception:
        limit = 200

    combined_banks = list(banks_qs.order_by("subject__name", "name")[:100]) + list(
        global_banks_qs.order_by("name")[:20]
    )

    question_rows = []
    bank_rows = []
    seen_question_ids = set()
    for bank in combined_banks:
        bank_questions = list(bank.questions.filter(question_type="mcq").order_by("id")[:limit])
        bank_rows.append(
            {
                "id": bank.id,
                "name": bank.name,
                "subject_id": bank.subject_id,
                "subject_name": bank.subject.name if bank.subject else "",
                "class_id": bank.school_class_id,
                "class_name": _class_label(bank.school_class) if bank.school_class else "",
                "question_count": len(bank_questions),
                "is_shared": bank.is_shared,
                "is_central": bool(bank.board),
                "is_mine": bank.teacher_id == user.id,
                "nominated_for_central_bank": bank.nominated_for_central_bank,
            }
        )
        for question in bank_questions:
            if question.id in seen_question_ids:
                continue
            if search and search.lower() not in question.text.lower() and search.lower() not in bank.name.lower():
                continue
            seen_question_ids.add(question.id)
            question_rows.append(_cbt_bank_question_payload(question, bank))
            if len(question_rows) >= limit:
                break
        if len(question_rows) >= limit:
            break

    return Response(
        {
            "success": True,
            "banks": bank_rows,
            "questions": question_rows,
        }
    )


def _owned_teacher_bank_or_404(request, bank_id):
    """A teacher's own, non-central bank - never a bank belonging to a
    colleague (even a shared one) or to the platform's central tenant.
    Sharing/nominating is an action only the bank's own author can take."""
    return get_object_or_404(
        _scope_to_user_tenant(QuestionBank.objects.all(), request.user),
        id=bank_id,
        teacher=request.user,
        board="",
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def cbt_question_bank_toggle_shared(request, bank_id):
    """Share (or unshare) one of the teacher's own banks with colleagues at
    the same school. cbt_question_bank's own tenant-scoped query is what
    actually enforces this never crosses schools - this endpoint only ever
    flips the flag on a bank this teacher already owns."""
    bank = _owned_teacher_bank_or_404(request, bank_id)
    bank.is_shared = _to_bool(request.data.get("is_shared"), default=not bank.is_shared)
    bank.save(update_fields=["is_shared", "updated_at"])
    return Response({"success": True, "is_shared": bank.is_shared})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def cbt_question_bank_toggle_nominate(request, bank_id):
    """A teacher's opt-in signal that this bank's content is worth the
    SchoolDom team reviewing for inclusion in the real central bank -
    never promotes anything automatically (see QuestionBank.
    nominated_for_central_bank's own docstring)."""
    bank = _owned_teacher_bank_or_404(request, bank_id)
    bank.nominated_for_central_bank = _to_bool(
        request.data.get("nominated"), default=not bank.nominated_for_central_bank
    )
    bank.nominated_at = timezone.now() if bank.nominated_for_central_bank else None
    bank.save(update_fields=["nominated_for_central_bank", "nominated_at", "updated_at"])
    return Response({"success": True, "nominated_for_central_bank": bank.nominated_for_central_bank})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def cbt_question_bank_sections(request):
    """Boards (JAMB/WAEC/NECO) that currently have at least one topic with at least one
    question - never a count, just which boards are worth showing at all."""
    global_tenant = _global_question_bank_tenant()
    if not global_tenant:
        return Response({"success": True, "boards": []})

    boards = (
        QuestionBank.objects.filter(tenant=global_tenant)
        .exclude(board="")
        .filter(topics__topic_questions__isnull=False)
        .order_by("board")
        .values_list("board", flat=True)
        .distinct()
    )
    # Keep BOARD_CHOICES order (JAMB, WAEC, NECO) rather than whatever order the DB returns.
    board_order = [choice for choice, _label in QuestionBank.BOARD_CHOICES]
    present = set(boards)
    ordered_boards = [board for board in board_order if board in present]
    return Response({"success": True, "boards": ordered_boards})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def cbt_question_bank_section_subjects(request):
    """Subject names (not ids - global Subject rows are separate DB rows from every
    school's own, matched by name elsewhere in this file too) that have content for the
    given board."""
    board = str(request.query_params.get("board") or "").strip().upper()
    if not board:
        return Response({"success": False, "message": "A board is required."}, status=status.HTTP_400_BAD_REQUEST)

    global_tenant = _global_question_bank_tenant()
    if not global_tenant:
        return Response({"success": True, "subjects": []})

    subjects = (
        QuestionBank.objects.filter(tenant=global_tenant, board=board)
        .filter(topics__topic_questions__isnull=False)
        .select_related("subject")
        .order_by("subject__name")
        .values_list("subject__name", flat=True)
        .distinct()
    )
    return Response({"success": True, "subjects": [name for name in subjects if name]})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def cbt_question_bank_section_topics(request):
    """Topic id + name for the given board/subject - deliberately never includes how many
    questions each topic has, per the "don't reveal availability" requirement."""
    board = str(request.query_params.get("board") or "").strip().upper()
    subject_name = str(request.query_params.get("subject") or "").strip()
    if not board or not subject_name:
        return Response({"success": False, "message": "A board and subject are required."}, status=status.HTTP_400_BAD_REQUEST)

    global_tenant = _global_question_bank_tenant()
    if not global_tenant:
        return Response({"success": True, "topics": []})

    topics = (
        Topic.objects.filter(
            bank__tenant=global_tenant,
            bank__board=board,
            bank__subject__name__iexact=subject_name,
            topic_questions__isnull=False,
        )
        .order_by("order", "name")
        .distinct()
    )
    return Response({"success": True, "topics": [{"id": topic.id, "name": topic.name} for topic in topics]})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def cbt_question_bank_import(request):
    """Randomly samples `count` questions from a central-bank Topic, excluding any ids the
    caller already has (so re-importing into the same exam draft can't duplicate a question),
    and never reveals how many questions were actually available - just accepts or rejects
    the requested count."""
    board = str(request.data.get("board") or "").strip().upper()
    subject_name = str(request.data.get("subject") or "").strip()
    topic_id = request.data.get("topic_id")
    exclude_ids = request.data.get("exclude_ids") or []

    try:
        count = int(request.data.get("count"))
    except (TypeError, ValueError):
        count = 0
    if count < 1:
        return Response({"success": False, "message": "Enter how many questions you want."}, status=status.HTTP_400_BAD_REQUEST)

    if not board or not subject_name or not topic_id:
        return Response({"success": False, "message": "A board, subject, and topic are required."}, status=status.HTTP_400_BAD_REQUEST)

    global_tenant = _global_question_bank_tenant()
    topic = (
        Topic.objects.filter(
            id=topic_id,
            bank__tenant=global_tenant,
            bank__board=board,
            bank__subject__name__iexact=subject_name,
        )
        .select_related("bank")
        .first()
        if global_tenant
        else None
    )
    if not topic:
        return Response({"success": False, "message": "That topic is no longer available."}, status=status.HTTP_400_BAD_REQUEST)

    try:
        clean_exclude_ids = [int(value) for value in exclude_ids if value is not None]
    except (TypeError, ValueError):
        clean_exclude_ids = []

    available = Question.objects.filter(topic=topic).exclude(id__in=clean_exclude_ids)
    if available.count() < count:
        return Response(
            {"success": False, "message": "Only a limited number of questions are available for this topic. Try a smaller number."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    selected = list(available.order_by("?")[:count])
    return Response({"success": True, "questions": [_cbt_bank_question_payload(question, topic.bank) for question in selected]})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def messages_snapshot(request):
    user = request.user
    now = timezone.now()

    notifications = _tenant_notifications_for_user(user).order_by("-created_at") if Notification else []
    inbox = _tenant_inbox_for_user(user).order_by("-created_at") if InAppMessage else []
    announcements = _visible_announcements_for_user(user, now=now)
    recipients = _message_recipient_queryset_for_user(user).order_by("role", "first_name", "last_name", "email")
    can_manage_messages = _can_manage_school_settings(user)
    guardian_sms_recipients = _guardian_sms_contacts_for_school(user.tenant) if can_manage_messages else []
    sms_config = _kudisms_config_for_school(user.tenant) if can_manage_messages else {}
    class_options = []
    if can_manage_messages:
        class_options = [
            {"id": item.id, "name": item.name, "section": item.section or "", "label": _class_label(item)}
            for item in _scope_to_user_tenant(Class.objects.all(), user).order_by("name", "section")[:200]
        ]

    groups_payload = []
    if MessageGroup:
        if can_manage_messages:
            groups_qs = MessageGroup.objects.filter(tenant=user.tenant).distinct().order_by("-updated_at")
        else:
            groups_qs = (
                MessageGroup.objects.filter(tenant=user.tenant, memberships__user=user, is_active=True)
                .distinct()
                .order_by("-updated_at")
            )
        groups_payload = [_group_payload(group, viewer=user, request=request) for group in groups_qs[:50]]

    return Response(
        {
            "success": True,
            "summary": {
                "unread_notifications": notifications.filter(is_read=False).count() if Notification else 0,
                "unread_inbox": inbox.filter(is_read=False).count() if InAppMessage else 0,
                "unread_groups": sum(item["unread"] for item in groups_payload),
                "active_announcements": len(announcements),
            },
            "notifications": [
                {
                    "id": str(item.id),
                    "title": item.title,
                    "message": item.message,
                    "type": item.notification_type,
                    "is_read": item.is_read,
                    "created_at": item.created_at,
                }
                for item in notifications[:8]
            ],
            "inbox": [
                _message_payload(item, request=request, viewer=user)
                for item in inbox[:20]
            ],
            "announcements": [
                {
                    "id": str(item.id),
                    "title": item.title,
                    "priority": item.priority,
                    "published_at": item.publish_from,
                }
                for item in announcements[:5]
            ],
            "recipients": [
                {
                    "id": str(item.id),
                    "name": item.get_full_name(),
                    "email": item.email,
                    "role": item.role,
                    "school_id": getattr(item, "tenant_id", None),
                    "profile_picture": _profile_picture_url(request, item),
                }
                for item in recipients[:100]
            ],
            "groups": groups_payload,
            "can_manage_groups": can_manage_messages,
            "class_options": class_options,
            "guardian_sms_recipients": guardian_sms_recipients,
            "sms_configured": bool(sms_config.get("token") and sms_config.get("is_active")) if can_manage_messages else False,
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def message_conversations(request):
    """One row per person the caller has ever exchanged a direct message
    with, aggregated server-side - unlike messages_snapshot's `inbox`
    (capped at the 20 most recent messages tenant-wide), this looks at every
    message the caller is a sender or recipient of, so a conversation can
    never silently vanish just because other people sent messages more
    recently. Backs the SchoolDom Scanner app's Messages tab conversation
    list."""
    user = request.user
    if not InAppMessage:
        return Response({"success": True, "conversations": []})

    messages_qs = (
        InAppMessage.objects.filter(Q(sender=user) | Q(recipient=user), tenant=user.tenant)
        .exclude(Q(sender=user, deleted_by_sender=True) | Q(recipient=user, deleted_by_recipient=True))
        .select_related("sender", "recipient")
        .order_by("-created_at")[:2000]
    )

    conversations = {}
    for message in messages_qs:
        partner = message.recipient if message.sender_id == user.id else message.sender
        key = partner.email
        entry = conversations.get(key)
        if entry is None:
            first_attachment = (message.attachments or [{}])[0] if message.attachments else {}
            entry = {
                "partner_email": partner.email,
                "partner_name": partner.get_full_name() or partner.email,
                "partner_role": partner.role,
                "partner_profile_picture": _profile_picture_url(request, partner),
                "last_body": message.body,
                "last_has_attachment": bool(message.attachments),
                "last_attachment_type": first_attachment.get("content_type", "") if isinstance(first_attachment, dict) else "",
                "last_at": message.created_at,
                "unread_count": 0,
            }
            conversations[key] = entry
        if message.recipient_id == user.id and not message.is_read:
            entry["unread_count"] += 1

    ordered = sorted(conversations.values(), key=lambda item: item["last_at"], reverse=True)
    return Response({"success": True, "conversations": ordered})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def message_thread(request):
    """Full message history between the caller and one specific partner
    (most recent 200, chronological), independent of messages_snapshot's
    tenant-wide 20-message cap. Backs the SchoolDom Scanner app's chat
    thread view."""
    user = request.user
    partner_email = str(request.query_params.get("email") or "").strip().lower()
    if not partner_email:
        return Response({"success": False, "message": "email is required."}, status=status.HTTP_400_BAD_REQUEST)
    partner = get_object_or_404(User, email__iexact=partner_email, tenant=user.tenant)

    if not InAppMessage:
        return Response({"success": True, "messages": []})

    messages_qs = (
        InAppMessage.objects.filter(
            Q(sender=user, recipient=partner) | Q(sender=partner, recipient=user),
            tenant=user.tenant,
        )
        .exclude(Q(sender=user, deleted_by_sender=True) | Q(recipient=user, deleted_by_recipient=True))
        .select_related("sender", "recipient")
        .order_by("-created_at")[:200]
    )
    recent = list(messages_qs)
    recent.reverse()
    return Response(
        {
            "success": True,
            "partner": {
                "email": partner.email,
                "name": partner.get_full_name() or partner.email,
                "role": partner.role,
                "profile_picture": _profile_picture_url(request, partner),
            },
            "messages": [_message_payload(item, request=request, viewer=user) for item in recent],
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_class(request):
    name = str(request.data.get("name", "")).strip()
    section = str(request.data.get("section", "")).strip()
    subject_ids = _parse_id_list(request.data.get("subject_ids"))

    if len(name) < 2:
        return Response(
            {"success": False, "message": "Class name must be at least 2 characters."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant_obj = _tenant_for_model(Class, request.user, school_code=request.data.get("school_code"))
    if not tenant_obj:
        return Response(
            {
                "success": False,
                "message": "Could not resolve tenant for class creation. Use a valid school code when signing in.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    class_obj = Class.objects.create(
        name=name,
        section=section or None,
        tenant=tenant_obj,
    )
    if subject_ids:
        subjects = _scope_to_user_tenant(Subject.objects.all(), request.user).filter(id__in=subject_ids)
        class_obj.subjects.set(subjects)
    class_obj = Class.objects.prefetch_related("subjects").get(id=class_obj.id)
    return Response(
        {
            "success": True,
            "message": "Class created.",
            "class": _class_payload(class_obj),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_subject(request):
    user = request.user
    name = str(request.data.get("name", "")).strip()
    code = (str(request.data.get("code", "")).strip() or name[:5]).upper()

    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can create subjects."},
            status=status.HTTP_403_FORBIDDEN,
        )

    if len(name) < 2:
        return Response(
            {"success": False, "message": "Subject name must be at least 2 characters."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant_obj = _tenant_for_model(Subject, user, school_code=request.data.get("school_code"))
    if not tenant_obj:
        return Response(
            {"success": False, "message": "Could not resolve tenant for subject creation."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    existing_subjects = _scope_to_user_tenant(Subject.objects.all(), user)
    if existing_subjects.filter(name__iexact=name).exists():
        return Response(
            {"success": False, "message": "Subject with this name already exists."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if existing_subjects.filter(code__iexact=code).exists():
        return Response(
            {"success": False, "message": "Subject with this code already exists."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    subject = Subject.objects.create(name=name, code=code, tenant=tenant_obj)
    return Response(
        {
            "success": True,
            "message": "Subject created.",
            "subject": {
                "id": subject.id,
                "name": subject.name,
                "code": subject.code,
                "tenant_id": subject.tenant_id,
            },
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def subject_detail(request, subject_id):
    subject_qs = _scope_to_user_tenant(Subject.objects.all(), request.user)
    subject = get_object_or_404(subject_qs, id=subject_id)

    if request.method == "DELETE":
        subject.delete()
        return Response({"success": True, "message": "Subject deleted."})

    name = request.data.get("name")
    code = request.data.get("code")
    update_fields = []

    if name is not None:
        cleaned = str(name).strip()
        if len(cleaned) < 2:
            return Response(
                {"success": False, "message": "Subject name must be at least 2 characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        subject.name = cleaned
        update_fields.append("name")

    if code is not None:
        cleaned_code = str(code).strip()
        subject.code = cleaned_code or subject.code
        update_fields.append("code")

    if update_fields:
        subject.save(update_fields=update_fields)

    return Response(
        {
            "success": True,
            "message": "Subject updated.",
            "subject": {"id": subject.id, "name": subject.name, "code": subject.code},
        }
    )

@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def class_detail(request, class_id):
    classes_qs = _scope_to_user_tenant(Class.objects.prefetch_related("subjects"), request.user)
    class_obj = get_object_or_404(classes_qs, id=class_id)

    if request.method == "DELETE":
        class_obj.delete()
        return Response({"success": True, "message": "Class deleted."})

    name = request.data.get("name")
    section = request.data.get("section")

    update_fields = []
    if name is not None:
        cleaned = str(name).strip()
        if len(cleaned) < 2:
            return Response(
                {"success": False, "message": "Class name must be at least 2 characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        class_obj.name = cleaned
        update_fields.append("name")

    if section is not None:
        cleaned_section = str(section).strip()
        class_obj.section = cleaned_section or None
        update_fields.append("section")

    if update_fields:
        class_obj.save(update_fields=update_fields)

    if "subject_ids" in request.data:
        subject_ids = _parse_id_list(request.data.get("subject_ids"))
        subjects = _scope_to_user_tenant(Subject.objects.all(), request.user).filter(id__in=subject_ids)
        class_obj.subjects.set(subjects)

    class_obj = Class.objects.prefetch_related("subjects").get(id=class_obj.id)
    return Response(
        {
            "success": True,
            "message": "Class updated.",
            "class": _class_payload(class_obj),
        }
    )


def _timetable_entry_payload(entry):
    subject_name = entry.subject.name if entry.subject_id else ""
    return {
        "id": entry.id,
        "class_id": entry.class_group_id,
        "class_name": _class_label(entry.class_group) if entry.class_group_id else "",
        "subject_id": entry.subject_id,
        "subject_name": subject_name,
        "title": entry.title or "",
        "display_label": entry.title or subject_name,
        "teacher_id": str(entry.teacher_id) if entry.teacher_id else None,
        "teacher_name": entry.teacher.get_full_name() if entry.teacher_id else "",
        "day_of_week": entry.day_of_week,
        "day_label": entry.get_day_of_week_display(),
        "start_time": entry.start_time.strftime("%H:%M") if entry.start_time else "",
        "end_time": entry.end_time.strftime("%H:%M") if entry.end_time else "",
        "room": entry.room or "",
        "term_id": entry.term_id,
        "academic_year_id": entry.academic_year_id,
    }


def _parse_time_value(raw):
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    return None


def _get_timetable_settings(user):
    """The tenant's timetable settings, or a sensible unsaved default if none
    has been configured yet - never writes on a read, so loading the
    timetable (by any role, on every page view) can't create rows."""
    tenant_obj = _tenant_for_model(TimetableSettings, user)
    existing = TimetableSettings.objects.filter(tenant=tenant_obj).first() if tenant_obj else None
    return existing or TimetableSettings(tenant=tenant_obj)


def _timetable_settings_payload(settings_obj):
    periods = settings_obj.compute_periods()
    break_periods = settings_obj.break_periods or []
    return {
        "periods_per_day": settings_obj.periods_per_day,
        "period_duration_minutes": settings_obj.period_duration_minutes,
        "day_start_time": settings_obj.day_start_time.strftime("%H:%M"),
        "school_days": settings_obj.school_days,
        "break_periods": break_periods,
        "time_slots": [
            {
                "index": period["index"],
                "start_time": period["start_time"].strftime("%H:%M"),
                "end_time": period["end_time"].strftime("%H:%M"),
                "label": f"Period {period['index']}",
                "is_break": period["index"] in break_periods,
            }
            for period in periods
        ],
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def timetables_snapshot(request):
    user = request.user
    role = getattr(user, "role", None)
    entries_qs = _scope_to_user_tenant(
        TimetableEntry.objects.select_related("class_group", "subject", "teacher"), user
    )

    if role == "teacher":
        entries_qs = entries_qs.filter(teacher=user)
    elif role == "student":
        student_class = _current_student_class(user)
        entries_qs = entries_qs.filter(class_group=student_class) if student_class else entries_qs.none()
    elif role not in ADMIN_ROLES:
        entries_qs = entries_qs.none()

    class_id = request.query_params.get("class_id")
    if class_id and role in ADMIN_ROLES:
        entries_qs = entries_qs.filter(class_group_id=class_id)

    settings_obj = _get_timetable_settings(user)
    settings_payload = _timetable_settings_payload(settings_obj)
    configured_days = settings_obj.school_days or [value for value, _label in TimetableEntry.DAY_CHOICES]

    response = {
        "success": True,
        "entries": [_timetable_entry_payload(item) for item in entries_qs[:500]],
        "days": [
            {"value": value, "label": label}
            for value, label in TimetableEntry.DAY_CHOICES
            if value in configured_days
        ],
        "time_slots": settings_payload["time_slots"],
        "school_activities": _upcoming_school_activities(user),
    }

    if role in ADMIN_ROLES:
        response["settings"] = settings_payload
        response["classes"] = [
            _class_payload(class_obj)
            for class_obj in _scope_to_user_tenant(Class.objects.prefetch_related("subjects"), user).order_by("name", "section")[:100]
        ]
        response["subjects"] = [
            _subject_payload(subject)
            for subject in _scope_to_user_tenant(Subject.objects.all(), user).order_by("name")[:500]
        ]
        response["teachers"] = [
            {"id": str(item.user_id), "name": item.user.get_full_name() or item.user.email}
            for item in TeacherProfile.objects.select_related("user").filter(user__tenant=user.tenant).order_by("user__first_name", "user__last_name")[:200]
        ]

    return Response(response)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_timetable_entry(request):
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can manage the timetable."},
            status=status.HTTP_403_FORBIDDEN,
        )

    class_id = request.data.get("class_id")
    subject_id = request.data.get("subject_id")
    title = str(request.data.get("title") or "").strip()
    try:
        day_of_week = int(request.data.get("day_of_week"))
    except (TypeError, ValueError):
        return Response({"success": False, "message": "Select a valid day of the week."}, status=status.HTTP_400_BAD_REQUEST)
    if day_of_week not in dict(TimetableEntry.DAY_CHOICES):
        return Response({"success": False, "message": "Select a valid day of the week."}, status=status.HTTP_400_BAD_REQUEST)

    start_time = _parse_time_value(request.data.get("start_time"))
    end_time = _parse_time_value(request.data.get("end_time"))
    if not start_time or not end_time:
        return Response({"success": False, "message": "Enter a valid start and end time."}, status=status.HTTP_400_BAD_REQUEST)
    if end_time <= start_time:
        return Response({"success": False, "message": "End time must be after the start time."}, status=status.HTTP_400_BAD_REQUEST)

    class_obj = _scope_to_user_tenant(Class.objects.all(), user).filter(id=class_id).first()
    if not class_obj:
        return Response({"success": False, "message": "Select a valid class."}, status=status.HTTP_400_BAD_REQUEST)

    subject_obj = None
    if subject_id:
        subject_obj = _scope_to_user_tenant(Subject.objects.all(), user).filter(id=subject_id).first()
        if not subject_obj:
            return Response({"success": False, "message": "Select a valid subject."}, status=status.HTTP_400_BAD_REQUEST)

    if not subject_obj and not title:
        return Response(
            {"success": False, "message": "Select a subject or enter a title (e.g. Break, Assembly)."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    teacher_id = request.data.get("teacher_id")
    teacher_obj = None
    if teacher_id:
        teacher_obj = User.objects.filter(id=teacher_id, tenant=user.tenant, role="teacher").first()
        if not teacher_obj:
            return Response({"success": False, "message": "Select a valid teacher."}, status=status.HTTP_400_BAD_REQUEST)

    conflicts = _scope_to_user_tenant(TimetableEntry.objects.all(), user).filter(
        day_of_week=day_of_week, start_time__lt=end_time, end_time__gt=start_time,
    ).filter(Q(class_group=class_obj) | (Q(teacher=teacher_obj) if teacher_obj else Q(pk=None)))
    if conflicts.exists():
        return Response(
            {"success": False, "message": "This clashes with an existing timetable entry for the class or teacher."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant_obj = _tenant_for_model(TimetableEntry, user, school_code=request.data.get("school_code"))
    active_year = _active_academic_year(user)
    active_term = _active_term(user)

    entry = TimetableEntry.objects.create(
        tenant=tenant_obj,
        class_group=class_obj,
        subject=subject_obj,
        title=title,
        teacher=teacher_obj,
        day_of_week=day_of_week,
        start_time=start_time,
        end_time=end_time,
        room=str(request.data.get("room") or "").strip(),
        academic_year=active_year,
        term=active_term,
    )
    return Response(
        {"success": True, "message": "Timetable entry added.", "entry": _timetable_entry_payload(entry)},
        status=status.HTTP_201_CREATED,
    )


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def timetable_entry_detail(request, entry_id):
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can manage the timetable."},
            status=status.HTTP_403_FORBIDDEN,
        )

    entries_qs = _scope_to_user_tenant(TimetableEntry.objects.all(), user)
    entry = get_object_or_404(entries_qs, id=entry_id)

    if request.method == "DELETE":
        entry.delete()
        return Response({"success": True, "message": "Timetable entry removed."})

    update_fields = []

    if "class_id" in request.data:
        class_obj = _scope_to_user_tenant(Class.objects.all(), user).filter(id=request.data.get("class_id")).first()
        if not class_obj:
            return Response({"success": False, "message": "Select a valid class."}, status=status.HTTP_400_BAD_REQUEST)
        entry.class_group = class_obj
        update_fields.append("class_group")

    if "subject_id" in request.data:
        subject_id = request.data.get("subject_id")
        if subject_id:
            subject_obj = _scope_to_user_tenant(Subject.objects.all(), user).filter(id=subject_id).first()
            if not subject_obj:
                return Response({"success": False, "message": "Select a valid subject."}, status=status.HTTP_400_BAD_REQUEST)
            entry.subject = subject_obj
        else:
            entry.subject = None
        update_fields.append("subject")

    if "title" in request.data:
        entry.title = str(request.data.get("title") or "").strip()
        update_fields.append("title")

    if not entry.subject_id and not entry.title:
        return Response(
            {"success": False, "message": "Select a subject or enter a title (e.g. Break, Assembly)."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if "teacher_id" in request.data:
        teacher_id = request.data.get("teacher_id")
        entry.teacher = User.objects.filter(id=teacher_id, tenant=user.tenant, role="teacher").first() if teacher_id else None
        update_fields.append("teacher")

    if "day_of_week" in request.data:
        try:
            day_of_week = int(request.data.get("day_of_week"))
        except (TypeError, ValueError):
            return Response({"success": False, "message": "Select a valid day of the week."}, status=status.HTTP_400_BAD_REQUEST)
        if day_of_week not in dict(TimetableEntry.DAY_CHOICES):
            return Response({"success": False, "message": "Select a valid day of the week."}, status=status.HTTP_400_BAD_REQUEST)
        entry.day_of_week = day_of_week
        update_fields.append("day_of_week")

    if "start_time" in request.data:
        start_time = _parse_time_value(request.data.get("start_time"))
        if not start_time:
            return Response({"success": False, "message": "Enter a valid start time."}, status=status.HTTP_400_BAD_REQUEST)
        entry.start_time = start_time
        update_fields.append("start_time")

    if "end_time" in request.data:
        end_time = _parse_time_value(request.data.get("end_time"))
        if not end_time:
            return Response({"success": False, "message": "Enter a valid end time."}, status=status.HTTP_400_BAD_REQUEST)
        entry.end_time = end_time
        update_fields.append("end_time")

    if entry.end_time <= entry.start_time:
        return Response({"success": False, "message": "End time must be after the start time."}, status=status.HTTP_400_BAD_REQUEST)

    if "room" in request.data:
        entry.room = str(request.data.get("room") or "").strip()
        update_fields.append("room")

    # Re-run the same overlap check create_timetable_entry does whenever an
    # edit touches anything that affects it - otherwise moving an entry's
    # day/time/teacher/class here could introduce a clash that a fresh
    # create would have blocked outright.
    if {"class_id", "teacher_id", "day_of_week", "start_time", "end_time"} & set(request.data.keys()):
        conflicts = _scope_to_user_tenant(TimetableEntry.objects.all(), user).exclude(id=entry.id).filter(
            day_of_week=entry.day_of_week, start_time__lt=entry.end_time, end_time__gt=entry.start_time,
        ).filter(Q(class_group=entry.class_group) | (Q(teacher=entry.teacher) if entry.teacher_id else Q(pk=None)))
        if conflicts.exists():
            return Response(
                {"success": False, "message": "This clashes with an existing timetable entry for the class or teacher."},
                status=status.HTTP_400_BAD_REQUEST,
            )

    if update_fields:
        entry.save(update_fields=update_fields)

    return Response({"success": True, "message": "Timetable entry updated.", "entry": _timetable_entry_payload(entry)})


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def timetable_settings_view(request):
    """The knobs the auto-generator (and the fixed weekly grid) read from:
    how many periods a day has, how long each is, what time the day starts,
    and which days count as school days. Lazily created on first PATCH -
    GET never writes, so it's safe to call from any page load."""
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can manage the timetable."},
            status=status.HTTP_403_FORBIDDEN,
        )

    if request.method == "GET":
        return Response({"success": True, "settings": _timetable_settings_payload(_get_timetable_settings(user))})

    tenant_obj = _tenant_for_model(TimetableSettings, user)
    if not tenant_obj:
        return Response({"success": False, "message": "Could not resolve your school."}, status=status.HTTP_400_BAD_REQUEST)
    settings_obj, _created = TimetableSettings.objects.get_or_create(tenant=tenant_obj)

    if "periods_per_day" in request.data:
        try:
            periods_per_day = int(request.data.get("periods_per_day"))
        except (TypeError, ValueError):
            return Response({"success": False, "message": "Enter a valid number of periods."}, status=status.HTTP_400_BAD_REQUEST)
        if periods_per_day < 1 or periods_per_day > 20:
            return Response({"success": False, "message": "Number of periods must be between 1 and 20."}, status=status.HTTP_400_BAD_REQUEST)
        settings_obj.periods_per_day = periods_per_day

    if "period_duration_minutes" in request.data:
        try:
            period_duration_minutes = int(request.data.get("period_duration_minutes"))
        except (TypeError, ValueError):
            return Response({"success": False, "message": "Enter a valid period duration."}, status=status.HTTP_400_BAD_REQUEST)
        if period_duration_minutes < 5 or period_duration_minutes > 240:
            return Response({"success": False, "message": "Period duration must be between 5 and 240 minutes."}, status=status.HTTP_400_BAD_REQUEST)
        settings_obj.period_duration_minutes = period_duration_minutes

    if "day_start_time" in request.data:
        day_start_time = _parse_time_value(request.data.get("day_start_time"))
        if not day_start_time:
            return Response({"success": False, "message": "Enter a valid start time."}, status=status.HTTP_400_BAD_REQUEST)
        settings_obj.day_start_time = day_start_time

    if "school_days" in request.data:
        raw_days = request.data.get("school_days")
        if not isinstance(raw_days, list) or not raw_days:
            return Response({"success": False, "message": "Select at least one school day."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            school_days = sorted({int(day) for day in raw_days})
        except (TypeError, ValueError):
            return Response({"success": False, "message": "Select valid school days."}, status=status.HTTP_400_BAD_REQUEST)
        if any(day not in dict(TimetableEntry.DAY_CHOICES) for day in school_days):
            return Response({"success": False, "message": "Select valid school days."}, status=status.HTTP_400_BAD_REQUEST)
        settings_obj.school_days = school_days

    if "break_periods" in request.data:
        raw_breaks = request.data.get("break_periods")
        if not isinstance(raw_breaks, list):
            return Response({"success": False, "message": "Select valid break periods."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            break_periods = sorted({int(period) for period in raw_breaks})
        except (TypeError, ValueError):
            return Response({"success": False, "message": "Select valid break periods."}, status=status.HTTP_400_BAD_REQUEST)
        periods_per_day = settings_obj.periods_per_day
        if any(period < 1 or period > periods_per_day for period in break_periods):
            return Response({"success": False, "message": "Break periods must be within the configured number of periods."}, status=status.HTTP_400_BAD_REQUEST)
        settings_obj.break_periods = break_periods

    settings_obj.save()
    return Response({"success": True, "message": "Timetable settings saved.", "settings": _timetable_settings_payload(settings_obj)})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def generate_timetable(request):
    """Fill empty timetable slots from the configured settings - never
    touches a slot that already has an entry, whether that entry came from a
    previous generate run or was created/edited by hand. This is the only
    way "generate" can be safe to press more than once: it is purely
    additive, so an admin's manual edits can never be silently lost."""
    user = request.user
    if getattr(user, "role", None) not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only school administrators can manage the timetable."},
            status=status.HTTP_403_FORBIDDEN,
        )

    result = _generate_timetable_core(user, class_ids=request.data.get("class_ids"))
    status_code = status.HTTP_200_OK if result.get("success") else status.HTTP_400_BAD_REQUEST
    return Response(result, status=status_code)


def _generate_timetable_core(user, class_ids=None):
    """The actual slot-filling logic, split out of the generate_timetable
    view so the AI Secretary's generate_timetable tool can call the exact
    same implementation instead of re-guessing what "generated" means -
    see ai_secretary/tools.py::generate_timetable. Never touches a slot
    that already has an entry (see the view's docstring for why)."""
    settings_obj = _get_timetable_settings(user)
    break_period_indexes = set(settings_obj.break_periods or [])
    periods = [period for period in settings_obj.compute_periods() if period["index"] not in break_period_indexes]
    # settings_obj.school_days is never actually empty - the model field's
    # default callable populates it even on an unsaved instance - but guard
    # anyway in case a row was ever hand-edited to an empty list.
    school_days = settings_obj.school_days or [value for value, _label in TimetableEntry.DAY_CHOICES]
    if not periods or not school_days:
        return {"success": False, "message": "Configure timetable settings first."}

    classes_qs = _scope_to_user_tenant(Class.objects.prefetch_related("subjects"), user)
    if class_ids:
        classes_qs = classes_qs.filter(id__in=class_ids)
    classes = list(classes_qs.order_by("name", "section"))
    if not classes:
        return {"success": False, "message": "No classes to generate a timetable for."}

    tenant_obj = _tenant_for_model(TimetableEntry, user)
    active_year = _active_academic_year(user)
    active_term = _active_term(user)

    # Seeded from every entry already in the tenant (not just the classes
    # being generated for this call), so a new placement for Class A can
    # never double-book a teacher already committed to Class B at that exact
    # day and time - and so a manually-created entry with non-standard times
    # still blocks a period that would otherwise overlap it.
    existing_entries = list(_scope_to_user_tenant(TimetableEntry.objects.all(), user))
    class_slots = {}
    teacher_slots = {}
    for existing in existing_entries:
        class_slots.setdefault(existing.class_group_id, []).append(
            (existing.day_of_week, existing.start_time, existing.end_time)
        )
        if existing.teacher_id:
            teacher_slots.setdefault(existing.teacher_id, []).append(
                (existing.day_of_week, existing.start_time, existing.end_time)
            )

    def overlaps(booked, day, start, end):
        return any(d == day and s < end and e > start for d, s, e in booked)

    created_entries = []
    skipped_existing = 0

    for class_obj in classes:
        subjects = list(class_obj.subjects.all().order_by("name"))
        if not subjects:
            continue
        eligible_by_subject = {
            subject.id: [
                teacher_profile.user
                for teacher_profile in TeacherProfile.objects.select_related("user")
                .filter(user__tenant=user.tenant, subjects=subject, assigned_classes=class_obj)
                .order_by("user__first_name", "user__last_name")
            ]
            for subject in subjects
        }
        subject_cycle_index = 0
        for day in school_days:
            for period in periods:
                start_time, end_time = period["start_time"], period["end_time"]
                if overlaps(class_slots.get(class_obj.id, []), day, start_time, end_time):
                    skipped_existing += 1
                    continue

                subject_obj = subjects[subject_cycle_index % len(subjects)]
                subject_cycle_index += 1

                teacher_obj = None
                for candidate in eligible_by_subject.get(subject_obj.id, []):
                    if not overlaps(teacher_slots.get(candidate.id, []), day, start_time, end_time):
                        teacher_obj = candidate
                        break

                entry = TimetableEntry.objects.create(
                    tenant=tenant_obj,
                    class_group=class_obj,
                    subject=subject_obj,
                    teacher=teacher_obj,
                    day_of_week=day,
                    start_time=start_time,
                    end_time=end_time,
                    academic_year=active_year,
                    term=active_term,
                )
                created_entries.append(entry)
                class_slots.setdefault(class_obj.id, []).append((day, start_time, end_time))
                if teacher_obj:
                    teacher_slots.setdefault(teacher_obj.id, []).append((day, start_time, end_time))

    created_count = len(created_entries)
    message = (
        f"Generated {created_count} new timetable entr{'y' if created_count == 1 else 'ies'}. "
        "Existing entries were left unchanged."
        if created_count
        else "Every configured slot already has a timetable entry - nothing new to generate."
    )
    return {
        "success": True,
        "message": message,
        "created_count": created_count,
        "skipped_existing_count": skipped_existing,
        "entries": [_timetable_entry_payload(entry) for entry in created_entries],
    }


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_exam(request):
    title = str(request.data.get("title", "")).strip()
    if len(title) < 3:
        return Response(
            {"success": False, "message": "Exam title must be at least 3 characters."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    start_raw = request.data.get("start_date")
    end_raw = request.data.get("end_date")
    start_date = parse_datetime(start_raw) if start_raw else None
    end_date = parse_datetime(end_raw) if end_raw else None
    if not start_date or not end_date:
        return Response(
            {"success": False, "message": "Valid start_date and end_date are required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if end_date <= start_date:
        return Response(
            {"success": False, "message": "Exam end date must be after start date."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    duration_minutes = _positive_duration_minutes(request.data.get("duration_minutes"))
    if duration_minutes <= 0:
        return Response(
            {"success": False, "message": "Valid duration_minutes is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant_obj = _tenant_for_model(Exam, request.user, school_code=request.data.get("school_code"))
    if not tenant_obj:
        return Response(
            {
                "success": False,
                "message": "Could not resolve tenant for exam creation. Use a valid school code when signing in.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    # class_ids (a JSON array, matching how `questions` arrives when this
    # request is multipart/form-data for file uploads) lets one "Save"/
    # "Publish" click target several classes at once - each becomes its own
    # fully independent Exam row below (own schedule, attempts, grading),
    # sharing only the question set just submitted. class_id (singular) is
    # kept working unchanged for every existing caller that only ever sends
    # one class, including blank/omitted meaning "all classes".
    class_ids_raw = request.data.get("class_ids")
    if isinstance(class_ids_raw, str) and class_ids_raw.strip():
        try:
            class_ids_raw = json.loads(class_ids_raw)
        except ValueError:
            return Response(
                {"success": False, "message": "class_ids must be a JSON array of class ids."},
                status=status.HTTP_400_BAD_REQUEST,
            )
    class_ids = [str(cid).strip() for cid in (class_ids_raw or []) if str(cid).strip()]

    if class_ids:
        class_groups = [
            get_object_or_404(_scope_to_user_tenant(Class.objects.all(), request.user), id=cid)
            # dict.fromkeys de-dupes while keeping the order the admin picked them in.
            for cid in dict.fromkeys(class_ids)
        ]
    else:
        class_group = None
        class_id = request.data.get("class_id")
        if class_id not in (None, ""):
            class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), request.user), id=class_id)
        class_groups = [class_group]

    subject = None
    subject_id = request.data.get("subject_id")
    if subject_id not in (None, ""):
        subject = get_object_or_404(_scope_to_user_tenant(Subject.objects.all(), request.user), id=subject_id)

    assessment_type = str(request.data.get("assessment_type", "exam")).strip().lower() or "exam"
    if assessment_type not in {"exam", "test"}:
        return Response(
            {"success": False, "message": "assessment_type must be either 'exam' or 'test'."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    exam_type_name = "Test" if assessment_type == "test" else "Exam"
    exam_type = ExamType.objects.filter(tenant=tenant_obj, name__iexact=exam_type_name).first()
    if not exam_type:
        exam_type = ExamType.objects.create(tenant=tenant_obj, name=exam_type_name)

    can_publish_exam = request.user.role in ADMIN_ROLES
    is_published = _to_bool(request.data.get("is_published"), default=False) if can_publish_exam else False
    # Independent of is_published (which only ever means something for an
    # admin) - a teacher's own "Send to Admin" action sets this instead, so
    # "Save Draft" and "Send to Admin" both reach this same endpoint (when
    # auto-save hasn't created the row yet) without the draft-save path ever
    # notifying admins by accident.
    notify_admin_requested = _to_bool(request.data.get("notify_admin"), default=False)
    shuffle_questions = _to_bool(request.data.get("shuffle_questions"), default=False)
    exam_format = str(request.data.get("exam_format", "objective")).strip().lower() or "objective"
    if exam_format not in dict(Exam.EXAM_FORMATS):
        return Response(
            {"success": False, "message": "exam_format must be one of: objective, theory, mixed."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    cleaned_questions, questions_error = _clean_exam_questions_payload(request.data.get("questions") or [], exam_format)
    if questions_error:
        return Response(
            {"success": False, "message": questions_error},
            status=status.HTTP_400_BAD_REQUEST,
        )

    interface_style, interface_style_error = _resolve_interface_style(request, request.user)
    if interface_style_error:
        return interface_style_error

    # Created once and shared (via M2M) across every class's exam below,
    # rather than duplicated per class - same content, one set of uploaded
    # images/attachments read exactly once. A later edit to a shared
    # question through one class's exam does also change the others that
    # still reference it (academic.app_views._sync_exam_questions's own
    # "don't delete a question still used elsewhere" guard already assumes
    # this kind of sharing); schedule, publish state, attempts and grading
    # are what's actually independent per class.
    groups_by_key = _question_groups_from_payload(cleaned_questions, tenant_obj, request.user, request)
    created_questions = [
        _exam_question_from_payload(item, tenant_obj, request.user, request, groups_by_key, index)
        for index, item in enumerate(cleaned_questions, start=1)
    ]
    to_bank = [
        question
        for item, question in zip(cleaned_questions, created_questions)
        if item.get("save_to_bank")
    ]
    should_notify = request.user.role == "teacher" and notify_admin_requested
    term = _active_term(request.user)
    academic_year = _active_academic_year(request.user)
    instructions = str(request.data.get("instructions") or "").strip()

    created_exams = []
    for class_group in class_groups:
        exam = Exam.objects.create(
            title=title,
            subject=subject,
            class_group=class_group,
            teacher=request.user,
            exam_type=exam_type,
            exam_format=exam_format,
            start_date=start_date,
            end_date=end_date,
            duration_minutes=duration_minutes,
            instructions=instructions,
            shuffle_questions=shuffle_questions,
            show_results_immediately=False,
            is_published=is_published,
            interface_style=interface_style,
            tenant=tenant_obj,
            term=term,
            academic_year=academic_year,
        )
        exam.questions.add(*created_questions)
        if to_bank:
            _save_questions_to_teacher_bank(tenant_obj, request.user, subject, to_bank, school_class=class_group)
        if should_notify:
            _notify_admins_exam_ready(exam, request.user)
        created_exams.append(exam)

    exam_payloads = [
        {
            "id": exam.id,
            "title": exam.title,
            "start_date": exam.start_date,
            "end_date": exam.end_date,
            "duration_minutes": exam.duration_minutes,
            "is_published": exam.is_published,
            "interface_style": exam.interface_style,
            "assessment_type": assessment_type,
            "exam_format": exam.exam_format,
            "question_count": len(created_questions),
            "class_name": _class_label(exam.class_group) if exam.class_group else "All classes",
        }
        for exam in created_exams
    ]

    if len(created_exams) > 1:
        class_names = ", ".join(payload["class_name"] for payload in exam_payloads)
        message = f"Created {len(created_exams)} independent exams, one each for: {class_names}."
    else:
        message = "Exam created and published." if is_published else (
            "Exam sent to admin for publishing." if should_notify else "Draft saved successfully."
        )

    return Response(
        {
            "success": True,
            "message": message,
            # Kept singular (the first/only one) so every existing caller that
            # only ever created one exam at a time keeps working unchanged;
            # `exams` (plural) is the full list, used when class_ids produced
            # more than one.
            "exam": exam_payloads[0],
            "exams": exam_payloads,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def exam_detail(request, exam_id):
    exams_qs = _scope_to_user_tenant(
        Exam.objects.select_related("subject", "class_group", "exam_type").prefetch_related("questions"),
        request.user,
    )
    if request.user.role == "teacher":
        exams_qs = exams_qs.filter(teacher=request.user)
    exam = get_object_or_404(exams_qs, id=exam_id)

    if request.method == "GET":
        return Response({"success": True, "exam": _exam_editor_payload(exam, request)})

    if request.method == "DELETE":
        if request.user.role == "teacher" and exam.is_published:
            return Response(
                {"success": False, "message": "Published exams can only be deleted by an administrator."},
                status=status.HTTP_403_FORBIDDEN,
            )
        exam.delete()
        return Response({"success": True, "message": "Exam deleted."})

    update_fields = []

    if "title" in request.data:
        title = str(request.data.get("title", "")).strip()
        if len(title) < 3:
            return Response(
                {"success": False, "message": "Exam title must be at least 3 characters."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        exam.title = title
        update_fields.append("title")

    if "start_date" in request.data:
        start_date = parse_datetime(request.data.get("start_date"))
        if not start_date:
            return Response(
                {"success": False, "message": "Invalid start_date."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        exam.start_date = start_date
        update_fields.append("start_date")

    if "end_date" in request.data:
        end_date = parse_datetime(request.data.get("end_date"))
        if not end_date:
            return Response(
                {"success": False, "message": "Invalid end_date."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        exam.end_date = end_date
        update_fields.append("end_date")

    if "duration_minutes" in request.data:
        duration_minutes = _positive_duration_minutes(request.data.get("duration_minutes"))
        if duration_minutes <= 0:
            return Response(
                {"success": False, "message": "Valid duration_minutes is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        exam.duration_minutes = duration_minutes
        update_fields.append("duration_minutes")

    if "class_id" in request.data:
        class_id = request.data.get("class_id")
        if class_id in (None, ""):
            exam.class_group = None
        else:
            exam.class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), request.user), id=class_id)
        update_fields.append("class_group")

    if "subject_id" in request.data:
        subject_id = request.data.get("subject_id")
        if subject_id in (None, ""):
            exam.subject = None
        else:
            subject = get_object_or_404(_scope_to_user_tenant(Subject.objects.all(), request.user), id=subject_id)
            exam.subject = subject
        update_fields.append("subject")

    if "assessment_type" in request.data:
        assessment_type = str(request.data.get("assessment_type", "exam")).strip().lower() or "exam"
        if assessment_type not in {"exam", "test"}:
            return Response(
                {"success": False, "message": "assessment_type must be either 'exam' or 'test'."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        exam_type_name = "Test" if assessment_type == "test" else "Exam"
        tenant_obj = exam.tenant or _tenant_for_model(ExamType, request.user, school_code=request.data.get("school_code"))
        exam_type = ExamType.objects.filter(tenant=tenant_obj, name__iexact=exam_type_name).first()
        if not exam_type:
            exam_type = ExamType.objects.create(tenant=tenant_obj, name=exam_type_name)
        exam.exam_type = exam_type
        update_fields.append("exam_type")

    if "exam_format" in request.data:
        exam_format = str(request.data.get("exam_format", "objective")).strip().lower() or "objective"
        if exam_format not in dict(Exam.EXAM_FORMATS):
            return Response(
                {"success": False, "message": "exam_format must be one of: objective, theory, mixed."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        exam.exam_format = exam_format
        update_fields.append("exam_format")

    if "instructions" in request.data:
        exam.instructions = str(request.data.get("instructions") or "").strip()
        update_fields.append("instructions")

    if "shuffle_questions" in request.data:
        exam.shuffle_questions = _to_bool(request.data.get("shuffle_questions"), default=exam.shuffle_questions)
        update_fields.append("shuffle_questions")

    if "show_results_immediately" in request.data:
        exam.show_results_immediately = _to_bool(
            request.data.get("show_results_immediately"),
            default=exam.show_results_immediately,
        )
        update_fields.append("show_results_immediately")

    if "is_published" in request.data:
        if request.user.role not in ADMIN_ROLES:
            if _to_bool(request.data.get("is_published"), default=False):
                return Response(
                    {"success": False, "message": "Only administrators can publish exams."},
                    status=status.HTTP_403_FORBIDDEN,
                )
        else:
            exam.is_published = _to_bool(request.data.get("is_published"), default=exam.is_published)
            update_fields.append("is_published")

    if "interface_style" in request.data:
        if request.user.role not in ADMIN_ROLES:
            return Response(
                {"success": False, "message": "Only administrators can set the exam interface style."},
                status=status.HTTP_403_FORBIDDEN,
            )
        interface_style, interface_style_error = _resolve_interface_style(request, request.user, current=exam.interface_style)
        if interface_style_error:
            return interface_style_error
        exam.interface_style = interface_style
        update_fields.append("interface_style")

    teacher_update_needs_admin_review = request.user.role == "teacher"
    if teacher_update_needs_admin_review and exam.is_published:
        exam.is_published = False
        update_fields.append("is_published")

    if update_fields:
        if "start_date" in update_fields or "end_date" in update_fields:
            if not exam.start_date or not exam.end_date or exam.end_date <= exam.start_date:
                return Response(
                    {"success": False, "message": "Exam end date must be after start date."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        exam.save(update_fields=list(dict.fromkeys(update_fields)))

    # Independent of is_published (a teacher's own request would be flatly
    # rejected above if that carried `true` - "Only administrators can
    # publish exams") - a teacher's own "Send to Admin" action sets this
    # separate flag, so an ordinary "Save Draft" PATCH never notifies admins
    # by accident, and the two explicit actions stay distinguishable here.
    notify_admin_requested = _to_bool(request.data.get("notify_admin"), default=False)

    if "questions" in request.data:
        cleaned_questions, questions_error = _clean_exam_questions_payload(
            request.data.get("questions") or [], exam.exam_format
        )
        if questions_error:
            return Response(
                {"success": False, "message": questions_error},
                status=status.HTTP_400_BAD_REQUEST,
            )
        tenant_obj = exam.tenant or _tenant_for_model(Question, request.user, school_code=request.data.get("school_code"))
        synced_questions = _sync_exam_questions(exam, cleaned_questions, tenant_obj, request.user, request)
        # Draft saves and auto-save ticks all come through here (exam_create
        # only ever runs once, on the very first save) - without this, "Save
        # to my question bank" silently did nothing on every save after the
        # first, which is most of them.
        to_bank = [
            question
            for item, question in zip(cleaned_questions, synced_questions)
            if item.get("save_to_bank")
        ]
        if to_bank:
            _save_questions_to_teacher_bank(tenant_obj, request.user, exam.subject, to_bank, school_class=exam.class_group)
        if request.user.role == "teacher" and exam.is_published:
            exam.is_published = False
            exam.save(update_fields=["is_published", "updated_at"])

    exam = (
        Exam.objects.select_related("subject", "class_group", "exam_type")
        .prefetch_related("questions")
        .get(id=exam.id)
    )
    should_notify = request.user.role == "teacher" and notify_admin_requested
    if should_notify:
        _notify_admins_exam_ready(exam, request.user)

    if should_notify:
        message = "Exam sent to admin for publishing."
    elif "is_published" in request.data and exam.is_published:
        message = "Exam published successfully."
    else:
        message = "Draft saved successfully."

    return Response(
        {
            "success": True,
            "message": message,
            "exam": _exam_editor_payload(exam, request),
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def create_exam_group(request):
    if request.user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only authorized administrators can create Exam Groups."}, status=status.HTTP_403_FORBIDDEN)

    title = str(request.data.get("title", "")).strip()
    if len(title) < 3:
        return Response({"success": False, "message": "Exam Group title must be at least 3 characters."}, status=status.HTTP_400_BAD_REQUEST)

    start_raw = request.data.get("start_date")
    end_raw = request.data.get("end_date")
    start_date = parse_datetime(start_raw) if start_raw else None
    end_date = parse_datetime(end_raw) if end_raw else None
    if not start_date or not end_date:
        return Response({"success": False, "message": "Valid start_date and end_date are required."}, status=status.HTTP_400_BAD_REQUEST)
    if end_date <= start_date:
        return Response({"success": False, "message": "Exam Group end date must be after start date."}, status=status.HTTP_400_BAD_REQUEST)

    timing_mode = str(request.data.get("timing_mode") or ExamGroup.TIMING_GENERAL).strip()
    if timing_mode not in {ExamGroup.TIMING_GENERAL, ExamGroup.TIMING_PER_SUBJECT}:
        return Response({"success": False, "message": "timing_mode must be 'general' or 'per_subject'."}, status=status.HTTP_400_BAD_REQUEST)

    group_duration = None
    if timing_mode == ExamGroup.TIMING_GENERAL:
        group_duration = _positive_duration_minutes(request.data.get("duration_minutes"))
        if group_duration <= 0:
            return Response({"success": False, "message": "Valid duration_minutes is required for a general-timing exam group."}, status=status.HTTP_400_BAD_REQUEST)

    is_published = _to_bool(request.data.get("is_published"), default=False)

    interface_style, interface_style_error = _resolve_interface_style(request, request.user)
    if interface_style_error:
        return interface_style_error

    raw_subjects = request.data.get("subjects")
    if isinstance(raw_subjects, str):
        try:
            raw_subjects = json.loads(raw_subjects)
        except Exception:
            return Response({"success": False, "message": "subjects payload must be valid JSON."}, status=status.HTTP_400_BAD_REQUEST)
    if not isinstance(raw_subjects, list) or not raw_subjects:
        return Response({"success": False, "message": "Add at least one subject to the Exam Group."}, status=status.HTTP_400_BAD_REQUEST)

    tenant_obj = _tenant_for_model(ExamGroup, request.user, school_code=request.data.get("school_code"))
    if not tenant_obj:
        return Response(
            {"success": False, "message": "Could not resolve tenant for exam group creation. Use a valid school code when signing in."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    class_group = None
    class_id = request.data.get("class_id")
    if class_id not in (None, ""):
        class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), request.user), id=class_id)

    shuffle_questions = _to_bool(request.data.get("shuffle_questions"), default=False)
    group_instructions = str(request.data.get("instructions") or "").strip()

    # Validate every subject up front, before creating anything, so a bad subject
    # entry never leaves a half-created group + some member exams behind.
    seen_subject_ids = set()
    validated_subjects = []
    for index, raw_item in enumerate(raw_subjects, start=1):
        if not isinstance(raw_item, dict):
            return Response({"success": False, "message": f"Subject {index} is invalid."}, status=status.HTTP_400_BAD_REQUEST)
        subject_id = raw_item.get("subject_id")
        if subject_id in (None, ""):
            return Response({"success": False, "message": f"Subject {index} is missing a subject_id."}, status=status.HTTP_400_BAD_REQUEST)
        if subject_id in seen_subject_ids:
            return Response({"success": False, "message": "Each subject can only appear once in an Exam Group."}, status=status.HTTP_400_BAD_REQUEST)
        seen_subject_ids.add(subject_id)
        subject = get_object_or_404(_scope_to_user_tenant(Subject.objects.all(), request.user), id=subject_id)

        exam_format = str(raw_item.get("exam_format", "objective")).strip().lower() or "objective"
        if exam_format not in dict(Exam.EXAM_FORMATS):
            return Response({"success": False, "message": f"Subject {index}: exam_format must be one of objective, theory, mixed."}, status=status.HTTP_400_BAD_REQUEST)

        if timing_mode == ExamGroup.TIMING_PER_SUBJECT:
            member_duration = _positive_duration_minutes(raw_item.get("duration_minutes"))
            if member_duration <= 0:
                return Response({"success": False, "message": f"Subject {index} ({subject.name}) needs a valid duration_minutes."}, status=status.HTTP_400_BAD_REQUEST)
        else:
            member_duration = group_duration

        cleaned_questions, questions_error = _clean_exam_questions_payload(
            raw_item.get("questions") or [], exam_format, allow_empty=not is_published
        )
        if questions_error:
            return Response({"success": False, "message": f"Subject {index} ({subject.name}): {questions_error}"}, status=status.HTTP_400_BAD_REQUEST)

        validated_subjects.append({
            "subject": subject,
            "exam_format": exam_format,
            "duration_minutes": member_duration,
            "instructions": str(raw_item.get("instructions") or "").strip(),
            "cleaned_questions": cleaned_questions,
        })

    exam_type = ExamType.objects.filter(tenant=tenant_obj, name__iexact="Exam").first()
    if not exam_type:
        exam_type = ExamType.objects.create(tenant=tenant_obj, name="Exam")

    active_term = _active_term(request.user)
    active_academic_year = _active_academic_year(request.user)
    with db_transaction.atomic():
        group = ExamGroup.objects.create(
            title=title,
            class_group=class_group,
            teacher=request.user,
            timing_mode=timing_mode,
            duration_minutes=group_duration,
            start_date=start_date,
            end_date=end_date,
            instructions=group_instructions,
            shuffle_questions=shuffle_questions,
            is_published=is_published,
            interface_style=interface_style,
            tenant=tenant_obj,
        )
        for subject_item in validated_subjects:
            member = Exam.objects.create(
                title=f"{title} — {subject_item['subject'].name}",
                subject=subject_item["subject"],
                class_group=class_group,
                teacher=request.user,
                exam_type=exam_type,
                exam_format=subject_item["exam_format"],
                start_date=start_date,
                end_date=end_date,
                duration_minutes=subject_item["duration_minutes"],
                instructions=subject_item["instructions"] or group_instructions,
                shuffle_questions=shuffle_questions,
                is_published=is_published,
                interface_style=interface_style,
                tenant=tenant_obj,
                group=group,
                term=active_term,
                academic_year=active_academic_year,
            )
            groups_by_key = _question_groups_from_payload(subject_item["cleaned_questions"], tenant_obj, request.user, request)
            created_questions = [
                _exam_question_from_payload(item, tenant_obj, request.user, request, groups_by_key, idx)
                for idx, item in enumerate(subject_item["cleaned_questions"], start=1)
            ]
            member.questions.add(*created_questions)

    return Response(
        {
            "success": True,
            "message": "Exam group created and published." if is_published else "Exam group draft saved.",
            "group": _exam_group_summary_payload(group, request.user),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
def exam_group_detail(request, group_id):
    if request.user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only authorized administrators can manage Exam Groups."}, status=status.HTTP_403_FORBIDDEN)

    group = get_object_or_404(_exam_group_scope_for_user(request.user), id=group_id)

    if request.method == "GET":
        payload = _exam_group_summary_payload(group, request.user)
        payload["subjects_detail"] = [
            _exam_editor_payload(member, request)
            for member in group.group_exams.select_related("subject", "class_group", "exam_type").prefetch_related("questions").order_by("id")
        ]
        return Response({"success": True, "group": payload})

    if request.method == "DELETE":
        if group.is_published:
            return Response(
                {"success": False, "message": "Published Exam Groups can only be unpublished, not deleted. Contact support if you need to remove a live group."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with db_transaction.atomic():
            group.group_exams.all().delete()
            group.delete()
        return Response({"success": True, "message": "Exam group deleted."})

    # PATCH
    update_fields = []
    if "title" in request.data:
        title = str(request.data.get("title", "")).strip()
        if len(title) < 3:
            return Response({"success": False, "message": "Exam Group title must be at least 3 characters."}, status=status.HTTP_400_BAD_REQUEST)
        group.title = title
        update_fields.append("title")

    if "start_date" in request.data:
        start_date = parse_datetime(request.data.get("start_date"))
        if not start_date:
            return Response({"success": False, "message": "Invalid start_date."}, status=status.HTTP_400_BAD_REQUEST)
        group.start_date = start_date
        update_fields.append("start_date")

    if "end_date" in request.data:
        end_date = parse_datetime(request.data.get("end_date"))
        if not end_date:
            return Response({"success": False, "message": "Invalid end_date."}, status=status.HTTP_400_BAD_REQUEST)
        group.end_date = end_date
        update_fields.append("end_date")

    if "class_id" in request.data:
        class_id = request.data.get("class_id")
        group.class_group = None if class_id in (None, "") else get_object_or_404(_scope_to_user_tenant(Class.objects.all(), request.user), id=class_id)
        update_fields.append("class_group")

    if "timing_mode" in request.data:
        timing_mode = str(request.data.get("timing_mode") or "").strip()
        if timing_mode not in {ExamGroup.TIMING_GENERAL, ExamGroup.TIMING_PER_SUBJECT}:
            return Response({"success": False, "message": "timing_mode must be 'general' or 'per_subject'."}, status=status.HTTP_400_BAD_REQUEST)
        group.timing_mode = timing_mode
        update_fields.append("timing_mode")

    if "duration_minutes" in request.data and group.timing_mode == ExamGroup.TIMING_GENERAL:
        duration_minutes = _positive_duration_minutes(request.data.get("duration_minutes"))
        if duration_minutes <= 0:
            return Response({"success": False, "message": "Valid duration_minutes is required for a general-timing exam group."}, status=status.HTTP_400_BAD_REQUEST)
        group.duration_minutes = duration_minutes
        update_fields.append("duration_minutes")

    if "instructions" in request.data:
        group.instructions = str(request.data.get("instructions") or "").strip()
        update_fields.append("instructions")

    if "shuffle_questions" in request.data:
        group.shuffle_questions = _to_bool(request.data.get("shuffle_questions"), default=group.shuffle_questions)
        update_fields.append("shuffle_questions")

    if "is_published" in request.data:
        group.is_published = _to_bool(request.data.get("is_published"), default=group.is_published)
        update_fields.append("is_published")

    if "interface_style" in request.data:
        interface_style, interface_style_error = _resolve_interface_style(request, request.user, current=group.interface_style)
        if interface_style_error:
            return interface_style_error
        group.interface_style = interface_style
        update_fields.append("interface_style")

    if update_fields:
        if "start_date" in update_fields or "end_date" in update_fields:
            if not group.start_date or not group.end_date or group.end_date <= group.start_date:
                return Response({"success": False, "message": "Exam Group end date must be after start date."}, status=status.HTTP_400_BAD_REQUEST)
        group.save(update_fields=list(dict.fromkeys(update_fields)))
        # Cascade shared fields onto every member exam - these are the fields
        # every access-gating query (StudentCbtEntryView, ExamListView, offline
        # sync) actually reads; ExamGroup's own copies are bookkeeping only.
        member_update_fields = {}
        if "start_date" in update_fields:
            member_update_fields["start_date"] = group.start_date
        if "end_date" in update_fields:
            member_update_fields["end_date"] = group.end_date
        if "class_group" in update_fields:
            member_update_fields["class_group"] = group.class_group
        if "shuffle_questions" in update_fields:
            member_update_fields["shuffle_questions"] = group.shuffle_questions
        if "is_published" in update_fields:
            member_update_fields["is_published"] = group.is_published
        if "interface_style" in update_fields:
            member_update_fields["interface_style"] = group.interface_style
        if "duration_minutes" in update_fields and group.timing_mode == ExamGroup.TIMING_GENERAL:
            member_update_fields["duration_minutes"] = group.duration_minutes
        if member_update_fields:
            group.group_exams.update(**member_update_fields)

    if "subjects" in request.data:
        raw_subjects = request.data.get("subjects")
        if isinstance(raw_subjects, str):
            try:
                raw_subjects = json.loads(raw_subjects)
            except Exception:
                return Response({"success": False, "message": "subjects payload must be valid JSON."}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(raw_subjects, list) or not raw_subjects:
            return Response({"success": False, "message": "An Exam Group needs at least one subject."}, status=status.HTTP_400_BAD_REQUEST)

        existing_members = {member.id: member for member in group.group_exams.all()}
        incoming_ids = {item.get("exam_id") for item in raw_subjects if isinstance(item, dict) and item.get("exam_id")}
        removed_ids = set(existing_members) - incoming_ids
        for removed_id in removed_ids:
            member = existing_members[removed_id]
            if member.pin_usage_events.exists() or ExamAttempt.objects.filter(exam=member).exists():
                return Response(
                    {"success": False, "message": f"Cannot remove {member.subject.name if member.subject else member.title} - students have already attempted it."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        tenant_obj = group.tenant or _tenant_for_model(Exam, request.user, school_code=request.data.get("school_code"))
        exam_type = ExamType.objects.filter(tenant=tenant_obj, name__iexact="Exam").first()
        if not exam_type:
            exam_type = ExamType.objects.create(tenant=tenant_obj, name="Exam")

        with db_transaction.atomic():
            for removed_id in removed_ids:
                existing_members[removed_id].delete()

            for raw_item in raw_subjects:
                if not isinstance(raw_item, dict):
                    return Response({"success": False, "message": "Each subject entry must be an object."}, status=status.HTTP_400_BAD_REQUEST)
                exam_id = raw_item.get("exam_id")
                exam_format = str(raw_item.get("exam_format", "objective")).strip().lower() or "objective"
                if exam_format not in dict(Exam.EXAM_FORMATS):
                    return Response({"success": False, "message": "exam_format must be one of objective, theory, mixed."}, status=status.HTTP_400_BAD_REQUEST)

                if group.timing_mode == ExamGroup.TIMING_PER_SUBJECT:
                    member_duration = _positive_duration_minutes(raw_item.get("duration_minutes"))
                    if member_duration <= 0:
                        return Response({"success": False, "message": "Each subject needs a valid duration_minutes."}, status=status.HTTP_400_BAD_REQUEST)
                else:
                    member_duration = group.duration_minutes

                cleaned_questions, questions_error = _clean_exam_questions_payload(
                    raw_item.get("questions") or [], exam_format, allow_empty=not group.is_published
                )
                if questions_error:
                    return Response({"success": False, "message": questions_error}, status=status.HTTP_400_BAD_REQUEST)

                if exam_id and exam_id in existing_members:
                    # subject_id is intentionally immutable on an existing member -
                    # changing it would silently orphan any attempt history under a
                    # relabeled subject.
                    member = existing_members[exam_id]
                    member.exam_format = exam_format
                    member.duration_minutes = member_duration
                    member.instructions = str(raw_item.get("instructions") or "").strip() or member.instructions
                    member.save(update_fields=["exam_format", "duration_minutes", "instructions", "updated_at"])
                    synced_questions = _sync_exam_questions(member, cleaned_questions, tenant_obj, request.user, request)
                    to_bank = [
                        question
                        for item, question in zip(cleaned_questions, synced_questions)
                        if item.get("save_to_bank")
                    ]
                    if to_bank:
                        _save_questions_to_teacher_bank(tenant_obj, request.user, member.subject, to_bank, school_class=member.class_group)
                else:
                    subject_id = raw_item.get("subject_id")
                    if subject_id in (None, ""):
                        return Response({"success": False, "message": "A new subject entry needs a subject_id."}, status=status.HTTP_400_BAD_REQUEST)
                    subject = get_object_or_404(_scope_to_user_tenant(Subject.objects.all(), request.user), id=subject_id)
                    member = Exam.objects.create(
                        title=f"{group.title} — {subject.name}",
                        subject=subject,
                        class_group=group.class_group,
                        teacher=request.user,
                        exam_type=exam_type,
                        exam_format=exam_format,
                        start_date=group.start_date,
                        end_date=group.end_date,
                        duration_minutes=member_duration,
                        instructions=str(raw_item.get("instructions") or "").strip() or group.instructions,
                        shuffle_questions=group.shuffle_questions,
                        is_published=group.is_published,
                        interface_style=group.interface_style,
                        tenant=tenant_obj,
                        group=group,
                        term=_active_term(request.user),
                        academic_year=_active_academic_year(request.user),
                    )
                    groups_by_key = _question_groups_from_payload(cleaned_questions, tenant_obj, request.user, request)
                    created_questions = [
                        _exam_question_from_payload(item, tenant_obj, request.user, request, groups_by_key, idx)
                        for idx, item in enumerate(cleaned_questions, start=1)
                    ]
                    member.questions.add(*created_questions)
                    to_bank = [
                        question
                        for item, question in zip(cleaned_questions, created_questions)
                        if item.get("save_to_bank")
                    ]
                    if to_bank:
                        _save_questions_to_teacher_bank(tenant_obj, request.user, subject, to_bank, school_class=member.class_group)

    return Response({"success": True, "message": "Exam group updated.", "group": _exam_group_summary_payload(group, request.user)})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def upload_exam_results(request, exam_id):
    exams_qs = _scope_to_user_tenant(Exam.objects.all(), request.user)
    exam = get_object_or_404(exams_qs, id=exam_id)

    uploaded_file = request.FILES.get("file")
    if not uploaded_file:
        return Response(
            {"success": False, "message": "CSV file is required (field name: file)."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if not uploaded_file.name.lower().endswith(".csv"):
        return Response(
            {"success": False, "message": "Only CSV files are supported."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    tenant_obj = _tenant_for_model(ExamAttempt, request.user, school_code=request.data.get("school_code"))
    if not tenant_obj:
        return Response(
            {
                "success": False,
                "message": "Could not resolve tenant for result upload. Use a valid school code when signing in.",
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        decoded = uploaded_file.read().decode("utf-8-sig")
    except Exception:
        return Response(
            {"success": False, "message": "Could not decode CSV file. Use UTF-8."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    reader = csv.DictReader(io.StringIO(decoded))
    if not reader.fieldnames:
        return Response(
            {"success": False, "message": "CSV must include headers."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    lower_fields = {field.strip().lower() for field in reader.fieldnames if field}
    if "student_email" not in lower_fields and "email" not in lower_fields:
        return Response(
            {"success": False, "message": "CSV must contain 'student_email' (or 'email') column."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    processed = 0
    success_count = 0
    failed_count = 0
    errors = []

    for index, row in enumerate(reader, start=2):
        processed += 1
        normalized_row = {str(key).strip().lower(): value for key, value in row.items()}
        student_email = str(normalized_row.get("student_email") or normalized_row.get("email") or "").strip().lower()

        if not student_email:
            failed_count += 1
            errors.append({"row": index, "error": "Missing student email."})
            continue

        student = User.objects.filter(email__iexact=student_email, tenant=request.user.tenant, role="student").first()
        if not student:
            failed_count += 1
            errors.append({"row": index, "error": f"Student '{student_email}' not found in this school."})
            continue

        attempt = ExamAttempt.objects.filter(exam=exam, student=student).order_by("-created_at").first()
        if not attempt:
            attempt = ExamAttempt.objects.create(
                exam=exam,
                student=student,
                tenant=tenant_obj,
            )

        submitted = _to_bool(
            normalized_row.get("submitted") or normalized_row.get("is_submitted") or normalized_row.get("status"),
            default=True,
        )
        completed = _to_bool(
            normalized_row.get("completed") or normalized_row.get("is_completed") or normalized_row.get("status"),
            default=submitted,
        )

        attempt.is_submitted = submitted
        attempt.is_completed = completed
        if completed and not attempt.end_time:
            attempt.end_time = timezone.now()
        attempt.save(update_fields=["is_submitted", "is_completed", "end_time"])
        success_count += 1

    return Response(
        {
            "success": True,
            "message": "Result upload processed.",
            "summary": {
                "exam_id": exam.id,
                "exam_title": exam.title,
                "processed": processed,
                "success": success_count,
                "failed": failed_count,
            },
            "errors": errors[:20],
        }
    )


def _teacher_can_score_subject(teacher, subject):
    profile = TeacherProfile.objects.filter(user=teacher).prefetch_related("subjects").first()
    if profile and profile.subjects.filter(id=subject.id).exists():
        return True

    return _scope_to_user_tenant(
        Exam.objects.filter(teacher=teacher, subject=subject),
        teacher,
    ).exists()


def _student_result_report(student_profile, class_group=None, term=None, request=None, include_unpublished=False):
    class_group = class_group or student_profile.current_class
    scores_qs = (
        StudentSubjectScore.objects.select_related("subject", "teacher", "class_group", "term")
        .filter(student=student_profile)
        .filter(student__user__tenant=student_profile.user.tenant)
    )
    if class_group:
        scores_qs = scores_qs.filter(class_group=class_group)
    if term:
        scores_qs = scores_qs.filter(term=term)
    if not include_unpublished:
        scores_qs = scores_qs.filter(approval_status=ResultBatch.PUBLISHED)

    grading_on = _grading_enabled_for_user(student_profile.user)
    scores = []
    total_score = 0.0
    teacher_subject_counts = {}
    for item in scores_qs:
        numeric = float(item.score or 0)
        total_score += numeric
        if item.teacher_id:
            teacher_subject_counts[item.teacher_id] = teacher_subject_counts.get(item.teacher_id, 0) + 1
        scores.append(
            {
                "id": str(item.id),
                "subject_id": item.subject_id,
                "subject": item.subject.name if item.subject else "",
                "score": numeric,
                "max_score": float(item.max_score or 0),
                "percentage": item.percentage,
                "grade": item.grade if grading_on else "",
                "performance_remark": (item.performance_remark or item.remarks) if grading_on else (item.remarks or ""),
                "approval_status": item.approval_status,
                "components": {
                    "theory": float(item.theory_score or 0),
                    "cbt": float(item.cbt_score or 0),
                    "assessment": float(item.assessment_score or 0),
                    "assignment": float(item.assignment_score or 0),
                    "attendance": float(item.attendance_score or 0),
                    "other": float(item.other_score or 0),
                },
                "class_name": _class_label(item.class_group) if item.class_group else "",
                "term": item.term.name if item.term else "",
                "teacher": item.teacher.get_full_name() if item.teacher else "",
                "teacher_email": item.teacher.email if item.teacher else "",
                "recorded_at": item.updated_at,
            }
        )

    subject_count = len(scores)
    average_score = round(total_score / subject_count, 2) if subject_count else 0.0

    # "Class teacher" isn't a modelled concept (a class has no designated
    # form/homeroom teacher field) - whichever teacher submitted the most of
    # this report's subjects is the closest real signal for who to credit
    # with the "Class Teacher's Signature" line, and matches the common case
    # of one teacher compiling and pushing the whole class's results.
    class_teacher_signature = ""
    if teacher_subject_counts:
        top_teacher_id = max(teacher_subject_counts, key=teacher_subject_counts.get)
        staff_profile = StaffProfile.objects.filter(user_id=top_teacher_id).first() if StaffProfile is not None else None
        if staff_profile and staff_profile.signature:
            class_teacher_signature = _media_url(request, staff_profile.signature)

    position = None
    class_size = 0
    if class_group:
        class_total_qs = StudentSubjectScore.objects.filter(class_group=class_group, student__user__tenant=student_profile.user.tenant)
        if not include_unpublished:
            class_total_qs = class_total_qs.filter(approval_status=ResultBatch.PUBLISHED)
        class_totals = class_total_qs.values("student").annotate(total=Sum("score")).order_by("-total", "student")
        class_size = class_totals.count()
        for idx, row in enumerate(class_totals, start=1):
            if row["student"] == student_profile.id:
                position = idx
                break

    # Affective Traits / Psychomotor Skills: whichever of the two fixed
    # catalogs the class teacher flagged for this student this term (see
    # StudentTraitRecord), each with its own optional rating - printed in
    # catalog order, not insertion order.
    trait_qs = StudentTraitRecord.objects.filter(student=student_profile)
    if term:
        trait_qs = trait_qs.filter(term=term)
    trait_ratings = dict(trait_qs.values_list("trait_name", "rating"))
    affective_traits = [
        {"name": name, "rating": trait_ratings[name]} for name in AFFECTIVE_TRAITS if name in trait_ratings
    ]
    psychomotor_skills = [
        {"name": name, "rating": trait_ratings[name]} for name in PSYCHOMOTOR_SKILLS if name in trait_ratings
    ]

    return {
        "school": _school_payload(student_profile.user.tenant, request),
        "student": {
            "id": str(student_profile.id),
            "student_id": student_profile.student_id,
            "name": student_profile.user.get_full_name(),
            "gender": student_profile.user.gender,
            "email": student_profile.user.email,
            "class_name": _class_label(class_group) if class_group else "",
            "profile_picture": _profile_picture_url(request, student_profile.user),
            "guardian_phone": student_profile.guardian_phone or "",
            "second_guardian_phone": student_profile.second_guardian_phone or "",
        },
        "scores": scores,
        "total_score": round(total_score, 2),
        "average_score": average_score,
        "class_position": position,
        "class_size": class_size,
        "class_teacher_signature": class_teacher_signature,
        "affective_traits": affective_traits,
        "psychomotor_skills": psychomotor_skills,
        # Lets the student-facing report card show the same grading key the
        # admin's copy of this report does, via the same tenant-configured
        # source of truth every other grade in this payload resolves through.
        "grade_scales": [_grade_scale_payload(item) for item in _ensure_default_grade_scales(student_profile.user)],
        "grading_enabled": grading_on,
    }


def _result_leaderboard(user, class_group=None, term=None, teacher=None, limit=25):
    scores_qs = StudentSubjectScore.objects.select_related("student__user", "class_group").filter(
        student__user__tenant=user.tenant
    )
    if class_group:
        scores_qs = scores_qs.filter(class_group=class_group)
    if term:
        scores_qs = scores_qs.filter(term=term)
    if teacher:
        scores_qs = scores_qs.filter(teacher=teacher)

    totals = (
        scores_qs.values(
            "student",
            "student__student_id",
            "student__user__first_name",
            "student__user__middle_name",
            "student__user__last_name",
            "class_group__name",
            "class_group__section",
        )
        .annotate(total_score=Sum("score"), subject_count=Count("subject", distinct=True))
        .order_by("-total_score", "student__student_id")[:limit]
    )

    leaderboard = []
    for idx, row in enumerate(totals, start=1):
        leaderboard.append(
            {
                "rank": idx,
                "student_id": row["student__student_id"],
                "student_name": " ".join(
                    part for part in (
                        row["student__user__last_name"], row["student__user__first_name"], row["student__user__middle_name"],
                    ) if part
                ).strip(),
                "class_name": _class_label(class_group) if class_group else row["class_group__name"],
                "total_score": float(row["total_score"] or 0),
                "average_score": round(float(row["total_score"] or 0) / max(row["subject_count"] or 1, 1), 2),
            }
        )
    return leaderboard


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def teacher_class_students(request):
    user = request.user
    if user.role not in {"teacher", *ADMIN_ROLES}:
        return Response({"success": False, "message": "Only teachers and school administrators can view class students."}, status=status.HTTP_403_FORBIDDEN)
    if _is_non_k12_school(user) and str(request.query_params.get("context") or "").strip().lower() != "results":
        return Response(
            {"success": False, "message": "Non K-12 schools use teacher QR attendance only."},
            status=status.HTTP_403_FORBIDDEN,
        )
    class_id = request.query_params.get("class_id")
    subject_id = request.query_params.get("subject_id")
    context = str(request.query_params.get("context") or "").strip().lower()
    attendance_date = parse_date(str(request.query_params.get("date") or "")) or timezone.localdate()
    classes_qs = _class_scope_for_attendance_marking(user)
    results_mode = False
    if context == "results" and subject_id:
        subject = get_object_or_404(_scope_to_user_tenant(Subject.objects.all(), user), id=subject_id)
        if class_id and user.role not in ADMIN_ROLES:
            # Teaching a subject somewhere never authorizes every class in
            # the school - this used to check the subject alone, which let a
            # teacher request any class's full roster by subject_id as long
            # as they taught that subject anywhere, without actually being
            # assigned to the requested class.
            class_obj = _scope_to_user_tenant(Class.objects.all(), user).filter(id=class_id).first()
            if not class_obj:
                return Response({"success": False, "message": "Select a valid class."}, status=status.HTTP_400_BAD_REQUEST)
            results_mode = _teacher_is_eligible_for_class_subject(user, class_obj, subject)
            if not results_mode:
                return Response(
                    {"success": False, "message": "You are not assigned to teach this subject for this class."},
                    status=status.HTTP_403_FORBIDDEN,
                )
        else:
            results_mode = user.role in ADMIN_ROLES or _teacher_can_score_subject(user, subject)
            if not results_mode:
                return Response(
                    {"success": False, "message": "You are not assigned to this subject."},
                    status=status.HTTP_403_FORBIDDEN,
                )
    if class_id:
        if not results_mode and not classes_qs.filter(id=class_id).exists():
            return Response(
                {"success": False, "message": "You can only mark attendance for classes assigned to you."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not results_mode:
            classes_qs = classes_qs.filter(id=class_id)
    assigned_class_ids = list(classes_qs.values_list("id", flat=True))
    students_qs = StudentProfile.objects.select_related("user", "current_class").filter(user__tenant=user.tenant)
    if not results_mode:
        students_qs = students_qs.filter(current_class_id__in=assigned_class_ids) if assigned_class_ids else students_qs.none()
    if class_id:
        students_qs = students_qs.filter(current_class_id=class_id)
    if results_mode and subject_id and class_id:
        # A student's own subjects list is the complete, authoritative
        # record of what they take (see StudentProfile.effective_subjects),
        # so entering scores for one subject only ever shows the students
        # actually on it - regardless of whether the class offers it by
        # default.
        students_qs = students_qs.filter(subjects__id=subject_id)
    attendance_qs = (
        AttendanceRecord.objects.select_related("student", "class_group", "noted_by")
        .filter(student__tenant=user.tenant, date=attendance_date, class_group_id__in=assigned_class_ids)
        .order_by("-updated_at")
    )
    if class_id:
        attendance_qs = attendance_qs.filter(class_group_id=class_id)
    return Response(
        {
            "success": True,
            "date": attendance_date,
            "classes": [{"id": item.id, "label": _class_label(item), "name": item.name} for item in classes_qs.order_by("name", "section")[:100]],
            "students": [
                {
                    "id": str(item.id),
                    "student_id": item.student_id,
                    "name": item.user.get_full_name(),
                    "email": item.user.email,
                    "class_id": item.current_class_id,
                    "class_name": _class_label(item.current_class) if item.current_class else "Unassigned",
                    "profile_picture": _profile_picture_url(request, item.user),
                }
                for item in students_qs.order_by("user__first_name", "user__last_name")[:200]
            ],
            "attendance_records": [
                {
                    "id": str(item.id),
                    "student_id": getattr(getattr(item.student, "student_profile", None), "student_id", ""),
                    "student_name": item.student.get_full_name() or item.student.email,
                    "class_id": item.class_group_id,
                    "class_name": _class_label(item.class_group) if item.class_group else "Unassigned",
                    "date": item.date,
                    "status": item.status,
                    "noted_by": item.noted_by.get_full_name() if item.noted_by else "",
                    "latitude": item.latitude,
                    "longitude": item.longitude,
                    "location_accuracy_meters": item.location_accuracy_meters,
                    "location_address": item.location_address,
                    "updated_at": item.updated_at,
                }
                for item in attendance_qs[:200]
            ],
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def teacher_mark_student_attendance(request):
    user = request.user
    if user.role not in {"teacher", *ADMIN_ROLES}:
        return Response({"success": False, "message": "Only teachers and school administrators can mark student attendance."}, status=status.HTTP_403_FORBIDDEN)
    if _is_non_k12_school(user):
        return Response(
            {"success": False, "message": "Non K-12 schools use QR attendance only. Staff cannot mark student attendance."},
            status=status.HTTP_403_FORBIDDEN,
        )
    student_code = str(
        request.data.get("student_id")
        or request.data.get("student_lookup")
        or request.data.get("student_email")
        or request.data.get("student_name")
        or ""
    ).strip()
    # A clock-out carries no status of its own - the student's present/late
    # standing was already set when they clocked in - so status is only
    # required for the ordinary marking path.
    clock_action = str(request.data.get("action") or "").strip().lower()
    if clock_action and clock_action not in ATTENDANCE_CLOCK_ACTIONS:
        return Response(
            {"success": False, "message": "action must be clock_in or clock_out."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    status_value = str(request.data.get("status") or "").strip().lower()
    if not clock_action and status_value not in {"present", "absent", "late", "excused"}:
        return Response({"success": False, "message": "status must be present, absent, late, or excused."}, status=status.HTTP_400_BAD_REQUEST)
    assigned_classes = _class_scope_for_attendance_marking(user)
    assigned_class_ids = set(assigned_classes.values_list("id", flat=True))
    student_profile = get_object_or_404(StudentProfile.objects.select_related("user", "current_class"), student_id__iexact=student_code, user__tenant=user.tenant)
    raw_class_id = request.data.get("class_id")
    if raw_class_id and str(student_profile.current_class_id) != str(raw_class_id):
        return Response(
            {"success": False, "message": "Selected student is not in that class."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not student_profile.current_class_id or student_profile.current_class_id not in assigned_class_ids:
        return Response(
            {"success": False, "message": "You can only mark attendance for classes assigned to you."},
            status=status.HTTP_403_FORBIDDEN,
        )
    try:
        location = _attendance_location_payload(request, require_location=False)
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    attendance_date = parse_date(str(request.data.get("date") or "")) or timezone.localdate()
    tenant_obj = _tenant_for_model(AttendanceRecord, user)
    school_name = user.tenant.name if user.tenant else "School"

    if not attendance_window_open(tenant_obj, attendance_date):
        return Response(
            {"success": False, "message": "Attendance is paused - the term covering this date has ended. It resumes once the next term starts."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if clock_action:
        try:
            attendance, action, message = _record_attendance_clock(
                student_user=student_profile.user,
                student_profile=student_profile,
                tenant_obj=tenant_obj,
                actor=user,
                location=location,
                attendance_date=attendance_date,
                requested_action=clock_action,
                school_name=school_name,
                status_value=status_value or "present",
                school=user.tenant,
            )
        except AttendanceClockError as exc:
            return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    else:
        # Marking a student present or late is also their arrival, so it sets
        # the clock-in when one is not already recorded. Marking them absent
        # must not - an absent student never arrived.
        previous_status = AttendanceRecord.objects.filter(
            student=student_profile.user, date=attendance_date,
        ).values_list("status", flat=True).first()
        defaults = {
            "status": status_value,
            "class_group": student_profile.current_class,
            "noted_by": user,
            "tenant": tenant_obj,
            "latitude": location["latitude"],
            "longitude": location["longitude"],
            "location_accuracy_meters": location["accuracy"],
            "location_address": location["address"],
            "device_info": location["device_info"],
        }
        if "remarks" in request.data:
            defaults["remarks"] = str(request.data.get("remarks") or "").strip()
        attendance, _created = AttendanceRecord.objects.update_or_create(
            student=student_profile.user,
            date=attendance_date,
            defaults=defaults,
        )
        if _created:
            attendance.term = _active_term(user)
            attendance.academic_year = _active_academic_year(user)
            attendance.save(update_fields=["term", "academic_year"])
        if status_value in {"present", "late"} and attendance.clock_in_at is None:
            attendance.clock_in_at = timezone.now()
            attendance.save(update_fields=["clock_in_at", "updated_at"])
        # Only the guardian's first notice of this status for this date - a
        # teacher re-marking (or re-submitting) the same date with the same
        # status it already had must not re-send the SMS (this is what was
        # spamming one family's shared number while a teacher backfilled
        # months of historical attendance one day at a time).
        if _created or previous_status != status_value:
            _notify_parents_on_attendance(
                student_profile.user, status_value, attendance_date, school_name, school=user.tenant,
            )
        action = ATTENDANCE_EVENT_STATUS
        message = f"{student_profile.user.get_full_name()} marked {status_value}."

    return Response(
        {
            "success": True,
            "message": message,
            "action": action,
            "attendance": {
                "id": str(attendance.id),
                "student_id": student_profile.student_id,
                "student_name": student_profile.user.get_full_name(),
                "class_name": _class_label(attendance.class_group) if attendance.class_group else "Unassigned",
                "date": attendance.date,
                "status": attendance.status,
                "latitude": attendance.latitude,
                "longitude": attendance.longitude,
                "location_accuracy_meters": attendance.location_accuracy_meters,
                "location_address": attendance.location_address,
                **_attendance_clock_payload(attendance),
            },
        }
    )


def _grade_scale_payload(item):
    return {
        "id": item.id,
        "letter": item.letter,
        "min_percentage": float(item.min_percentage),
        "max_percentage": float(item.max_percentage),
        "remark": item.remark,
        "grade_point": float(item.grade_point),
        "is_active": item.is_active,
    }


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def grading_scales(request):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school administrators can manage grading scales."}, status=status.HTTP_403_FORBIDDEN)
    if not _grading_enabled_for_user(user):
        if request.method == "POST":
            return Response({"success": False, "message": GRADING_OFF_MESSAGE}, status=status.HTTP_403_FORBIDDEN)
        return Response({"success": True, "message": GRADING_OFF_MESSAGE, "grading_enabled": False, "grades": []})
    _ensure_default_grade_scales(user)
    tenant_obj = _tenant_for_model(GradeScale, user)
    if request.method == "POST":
        letter = str(request.data.get("letter") or "").strip().upper()
        if not letter:
            return Response({"success": False, "message": "letter is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            min_percentage = Decimal(str(request.data.get("min_percentage", 0)))
            max_percentage = Decimal(str(request.data.get("max_percentage", 100)))
            grade_point = Decimal(str(request.data.get("grade_point", 0)))
        except (InvalidOperation, TypeError, ValueError):
            return Response({"success": False, "message": "Grade percentages and grade point must be valid numbers."}, status=status.HTTP_400_BAD_REQUEST)
        if min_percentage < 0 or max_percentage > 100 or min_percentage > max_percentage:
            return Response({"success": False, "message": "Use a valid grade percentage range between 0 and 100."}, status=status.HTTP_400_BAD_REQUEST)
        if grade_point < 0:
            return Response({"success": False, "message": "Grade point cannot be negative."}, status=status.HTTP_400_BAD_REQUEST)
        scale, _created = GradeScale.objects.update_or_create(
            tenant=tenant_obj,
            letter=letter,
            defaults={
                "min_percentage": min_percentage,
                "max_percentage": max_percentage,
                "remark": str(request.data.get("remark") or "").strip(),
                "grade_point": grade_point,
                "is_active": _to_bool(request.data.get("is_active"), True),
            },
        )
        message = f"Grade {scale.letter} saved."
    else:
        message = "Grade scales loaded."
    # Every row (including inactive ones) is returned so admins can find and
    # re-enable/edit/delete a deactivated grade band - only active rows are
    # actually used when grading a score (see grade_scale_for_percentage).
    scales = GradeScale.objects.filter(tenant=tenant_obj)
    return Response(
        {
            "success": True,
            "message": message,
            "grading_enabled": True,
            "grades": [_grade_scale_payload(item) for item in scales],
        }
    )


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def grading_scale_detail(request, scale_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school administrators can manage grading scales."}, status=status.HTTP_403_FORBIDDEN)
    if not _grading_enabled_for_user(user):
        return Response({"success": False, "message": GRADING_OFF_MESSAGE}, status=status.HTTP_403_FORBIDDEN)
    tenant_obj = _tenant_for_model(GradeScale, user)
    scale = get_object_or_404(GradeScale, id=scale_id, tenant=tenant_obj)
    letter = scale.letter
    scale.delete()
    return Response({"success": True, "message": f"Grade {letter} deleted."})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def push_results_to_admin(request):
    user = request.user
    if user.role != "teacher" and user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only teachers can push results."}, status=status.HTTP_403_FORBIDDEN)
    class_id = request.data.get("class_id")
    term_id = request.data.get("term_id")
    score_id = request.data.get("score_id")
    class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id) if class_id else None
    term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id) if term_id else None
    scores = _scope_to_user_tenant(StudentSubjectScore.objects.all(), user).filter(
        approval_status__in=[ResultBatch.DRAFT, ResultBatch.REJECTED],
    )
    # A teacher only ever pushes their own drafts; an admin oversees the
    # whole school and can push any teacher's pending drafts (e.g. one the
    # teacher saved but never got around to sending themselves).
    if user.role == "teacher":
        scores = scores.filter(teacher=user)
    if score_id:
        # A single explicit score (the per-row "Send to admin" action on an
        # already-saved draft) - skips the class/term scoping below, since
        # the caller already knows exactly which record they want sent.
        scores = scores.filter(id=score_id)
    else:
        if class_group:
            scores = scores.filter(class_group=class_group)
        if term:
            scores = scores.filter(term=term)
    if not scores.exists():
        return Response({"success": False, "message": "No draft results found to push."}, status=status.HTTP_400_BAD_REQUEST)
    for score in scores:
        percentage = score.percentage
        if percentage is None:
            continue
        grade_letter, grade_remark = _grade_for_percentage(user, percentage)
        if score.grade != grade_letter or score.performance_remark != grade_remark:
            score.grade = grade_letter
            score.performance_remark = grade_remark
            score.save(update_fields=["grade", "performance_remark", "updated_at"])
    tenant_obj = _tenant_for_model(ResultBatch, user)
    batch = ResultBatch.objects.create(
        tenant=tenant_obj,
        title=str(request.data.get("title") or f"{_class_label(class_group) if class_group else 'All classes'} results"),
        class_group=class_group,
        term=term,
        teacher=user,
        status=ResultBatch.PENDING,
        submitted_at=timezone.now(),
    )
    scores.update(result_batch=batch, approval_status=ResultBatch.PENDING, submitted_at=timezone.now())
    return Response({"success": True, "message": "Results pushed to admin for review.", "batch_id": batch.id, "count": scores.count()})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def review_result_batch(request, batch_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only admins can review results."}, status=status.HTTP_403_FORBIDDEN)
    batch = get_object_or_404(_scope_to_user_tenant(ResultBatch.objects.all(), user), id=batch_id)
    decision = str(request.data.get("status") or "").strip().lower()
    if decision not in {ResultBatch.APPROVED, ResultBatch.PUBLISHED, ResultBatch.REJECTED}:
        return Response({"success": False, "message": "status must be approved, published, or rejected."}, status=status.HTTP_400_BAD_REQUEST)
    now = timezone.now()
    batch.status = decision
    batch.reviewed_by = user
    batch.reviewed_at = now
    batch.admin_note = str(request.data.get("admin_note") or "").strip()
    if decision == ResultBatch.PUBLISHED:
        batch.published_at = now
    batch.save(update_fields=["status", "reviewed_by", "reviewed_at", "admin_note", "published_at", "updated_at"])
    update_fields = {"approval_status": decision, "approved_by": user if decision in {ResultBatch.APPROVED, ResultBatch.PUBLISHED} else None, "approved_at": now if decision in {ResultBatch.APPROVED, ResultBatch.PUBLISHED} else None}
    if decision == ResultBatch.PUBLISHED:
        update_fields["published_at"] = now
    batch.scores.update(**update_fields)
    return Response({"success": True, "message": f"Results {decision}.", "batch_id": batch.id})


def _result_batch_detail_payload(batch, requesting_user):
    """Exactly what the teacher pushed for this batch, grouped by student -
    every field here reads straight off the stored StudentSubjectScore rows
    (same ones review_result_batch/publish acts on), nothing recomputed
    except the per-student total/percentage/overall grade, which are plain
    sums of those same stored scores run through the single grading source
    of truth (grade_scale_for_percentage) - not an alternate calculation."""
    scores = list(
        batch.scores.select_related("student__user", "subject")
        .order_by("student__user__first_name", "student__user__last_name", "subject__name")
    )
    grading_on = _grading_enabled_for_user(requesting_user)
    students_by_id = {}
    order = []
    for item in scores:
        student = item.student
        if student_id := getattr(student, "id", None):
            if student_id not in students_by_id:
                students_by_id[student_id] = {
                    "student_id": student.student_id,
                    "name": student.user.get_full_name(),
                    "subjects": [],
                    "_total_score": 0.0,
                    "_total_max": 0.0,
                }
                order.append(student_id)
            entry = students_by_id[student_id]
        else:
            continue
        score = float(item.score or 0)
        max_score = float(item.max_score or 0)
        entry["_total_score"] += score
        entry["_total_max"] += max_score
        entry["subjects"].append(
            {
                "id": str(item.id),
                "subject": item.subject.name if item.subject else "",
                "score": score,
                "max_score": max_score,
                "percentage": item.percentage,
                "grade": item.grade if grading_on else "",
                "remark": (item.performance_remark or item.remarks) if grading_on else (item.remarks or ""),
                "components": {
                    "theory": float(item.theory_score or 0),
                    "cbt": float(item.cbt_score or 0),
                    "assessment": float(item.assessment_score or 0),
                    "assignment": float(item.assignment_score or 0),
                    "attendance": float(item.attendance_score or 0),
                    "other": float(item.other_score or 0),
                },
                "submitted_at": item.submitted_at,
            }
        )

    students = []
    for student_id in order:
        entry = students_by_id[student_id]
        total_max = entry["_total_max"]
        percentage = round((entry["_total_score"] / total_max) * 100, 2) if total_max else None
        grade, remark = _grade_for_percentage(requesting_user, percentage) if percentage is not None else ("", "")
        students.append(
            {
                "student_id": entry["student_id"],
                "name": entry["name"],
                "subjects": entry["subjects"],
                "subject_count": len(entry["subjects"]),
                "total_score": round(entry["_total_score"], 2),
                "total_max": round(entry["_total_max"], 2),
                "percentage": percentage,
                "grade": grade,
                "remark": remark,
            }
        )

    return {
        "id": batch.id,
        "title": batch.title,
        "class_name": _class_label(batch.class_group) if batch.class_group else "All classes",
        "term": batch.term.name if batch.term else "",
        "teacher": batch.teacher.get_full_name() if batch.teacher else "",
        "teacher_email": batch.teacher.email if batch.teacher else "",
        "status": batch.status,
        "submitted_at": batch.submitted_at,
        "reviewed_by": batch.reviewed_by.get_full_name() if batch.reviewed_by else "",
        "reviewed_at": batch.reviewed_at,
        "admin_note": batch.admin_note,
        "students": students,
        "student_count": len(students),
        "score_count": len(scores),
    }


@api_view(["GET", "DELETE"])
@permission_classes([IsAuthenticated])
def result_batch_detail(request, batch_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        message = "Only admins can review results." if request.method == "GET" else "Only admins can delete results."
        return Response({"success": False, "message": message}, status=status.HTTP_403_FORBIDDEN)
    batch = get_object_or_404(
        _scope_to_user_tenant(ResultBatch.objects.select_related("class_group", "term", "teacher", "reviewed_by").all(), user),
        id=batch_id,
    )
    if request.method == "GET":
        return Response({"success": True, "batch": _result_batch_detail_payload(batch, user)})
    score_count = batch.scores.count()
    batch.scores.all().delete()
    batch.delete()
    return Response({"success": True, "message": f"Deleted result batch and {score_count} score record(s).", "batch_id": batch_id})


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def edit_result_batch_score(request, batch_id, score_id):
    """Lets an admin correct a score within a submitted batch in place - the
    same component breakdown (theory/CBT/assessment/assignment/attendance/
    other) a teacher fills in via submit_subject_score, so a typo doesn't
    force rejecting the whole batch and making the teacher redo it. Unlike
    the teacher's own edit path, this never touches approval_status, teacher,
    or result_batch - it's a correction to the existing record, not a new
    draft submission, so a fix to an already-published score stays published
    and the original submitter is preserved."""
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only admins can edit submitted results."}, status=status.HTTP_403_FORBIDDEN)
    batch = get_object_or_404(_scope_to_user_tenant(ResultBatch.objects.all(), user), id=batch_id)
    score_obj = get_object_or_404(StudentSubjectScore.objects.filter(result_batch=batch), id=score_id)

    component_fields = {
        "theory_score": "theory",
        "cbt_score": "cbt",
        "assessment_score": "assessment",
        "assignment_score": "assignment",
        "attendance_score": "attendance",
        "other_score": "other",
    }
    components = {}
    for field, alias in component_fields.items():
        try:
            components[field] = float(request.data.get(field, request.data.get(alias, getattr(score_obj, field))) or 0)
        except Exception:
            return Response({"success": False, "message": f"{field} must be a number."}, status=status.HTTP_400_BAD_REQUEST)
    score_value = sum(components.values())

    try:
        max_score = float(request.data.get("max_score", score_obj.max_score))
    except Exception:
        return Response({"success": False, "message": "max_score must be a number."}, status=status.HTTP_400_BAD_REQUEST)

    if score_value < 0:
        return Response({"success": False, "message": "score cannot be negative."}, status=status.HTTP_400_BAD_REQUEST)
    if max_score <= 0:
        return Response({"success": False, "message": "max_score must be greater than zero."}, status=status.HTTP_400_BAD_REQUEST)
    if score_value > max_score:
        return Response({"success": False, "message": "score cannot exceed max_score."}, status=status.HTTP_400_BAD_REQUEST)

    percentage = round((score_value / max(max_score, 1)) * 100, 2)
    grade_letter, grade_remark = _grade_for_percentage(user, percentage)

    score_obj.score = score_value
    score_obj.max_score = max_score
    for field, value in components.items():
        setattr(score_obj, field, value)
    score_obj.grade = grade_letter
    score_obj.performance_remark = grade_remark
    if "remarks" in request.data:
        score_obj.remarks = str(request.data.get("remarks") or "").strip()
    score_obj.save(update_fields=[
        "score", "max_score", "theory_score", "cbt_score", "assessment_score",
        "assignment_score", "attendance_score", "other_score", "grade",
        "performance_remark", "remarks", "updated_at",
    ])

    return Response({"success": True, "message": "Score updated.", "batch": _result_batch_detail_payload(batch, user)})


def _fuzzy_student_filter(queryset, code):
    """Match a free-text student search term against ID, email, or name (either
    "First Last" or "Last First" word order). `queryset` must already be scoped
    to a tenant. Shared by the teacher score-entry lookup and the admin student
    search endpoint."""
    name_terms = [term for term in re.split(r"\s+", code) if term]
    name_query = (
        Q(user__first_name__icontains=code)
        | Q(user__middle_name__icontains=code)
        | Q(user__last_name__icontains=code)
    )
    if len(name_terms) >= 2:
        name_query |= Q(user__first_name__icontains=name_terms[0], user__last_name__icontains=name_terms[-1])
        name_query |= Q(user__first_name__icontains=name_terms[-1], user__last_name__icontains=name_terms[0])
        # "Ada Grace" / "Grace Obi": the middle name with either neighbour.
        name_query |= Q(user__first_name__icontains=name_terms[0], user__middle_name__icontains=name_terms[-1])
        name_query |= Q(user__middle_name__icontains=name_terms[0], user__last_name__icontains=name_terms[-1])
    return queryset.filter(
        Q(student_id__icontains=code)
        | Q(user__email__iexact=code)
        | name_query
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def submit_subject_score(request):
    user = request.user
    if user.role != "teacher" and user.role not in ADMIN_ROLES:
        return Response(
            {"success": False, "message": "Only teachers can submit subject scores."},
            status=status.HTTP_403_FORBIDDEN,
        )

    student_code = str(request.data.get("student_id") or "").strip()
    subject_id = request.data.get("subject_id") or request.data.get("subject")
    class_id = request.data.get("class_id")
    term_id = request.data.get("term_id")
    remarks = str(request.data.get("remarks", "")).strip()

    if not student_code:
        return Response(
            {"success": False, "message": "student_id is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not subject_id:
        return Response(
            {"success": False, "message": "subject_id is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    component_fields = {
        "theory_score": "theory",
        "cbt_score": "cbt",
        "assessment_score": "assessment",
        "assignment_score": "assignment",
        "attendance_score": "attendance",
        "other_score": "other",
    }
    components = {}
    has_components = any(key in request.data or alias in request.data for key, alias in component_fields.items())
    for field, alias in component_fields.items():
        try:
            components[field] = float(request.data.get(field, request.data.get(alias, 0)) or 0)
        except Exception:
            return Response(
                {"success": False, "message": f"{field} must be a number."},
                status=status.HTTP_400_BAD_REQUEST,
            )
    if has_components:
        score_value = sum(components.values())
    else:
        try:
            score_value = float(request.data.get("score"))
        except Exception:
            return Response(
                {"success": False, "message": "score must be a number."},
                status=status.HTTP_400_BAD_REQUEST,
            )

    try:
        max_score = float(request.data.get("max_score", 100))
    except Exception:
        return Response(
            {"success": False, "message": "max_score must be a number."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if score_value < 0:
        return Response(
            {"success": False, "message": "score cannot be negative."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if max_score <= 0:
        return Response(
            {"success": False, "message": "max_score must be greater than zero."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if score_value > max_score:
        return Response(
            {"success": False, "message": "score cannot exceed max_score."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    subject = get_object_or_404(_scope_to_user_tenant(Subject.objects.all(), user), id=subject_id)

    class_group = None
    if class_id not in (None, ""):
        class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)

    student_matches = StudentProfile.objects.select_related("user", "current_class").filter(
        user__tenant=user.tenant,
    )
    if class_id not in (None, ""):
        student_matches = student_matches.filter(current_class_id=class_id)
    student_matches = _fuzzy_student_filter(student_matches, student_code)
    student_profile = None
    normalized_lookup = re.sub(r"\s+", " ", student_code).strip().lower()
    for candidate in student_matches[:25]:
        candidate_name = re.sub(r"\s+", " ", candidate.user.get_full_name()).strip().lower()
        if (
            str(candidate.student_id or "").lower() == normalized_lookup
            or str(candidate.user.email or "").lower() == normalized_lookup
            or candidate_name == normalized_lookup
            or normalized_lookup in candidate_name
        ):
            student_profile = candidate
            break
    if not student_profile:
        return Response(
            {"success": False, "message": "Student not found in this school or selected class."},
            status=status.HTTP_404_NOT_FOUND,
        )

    if class_group and student_profile.current_class_id != class_group.id:
        return Response(
            {"success": False, "message": "Selected student is not in that class."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not class_group and student_profile.current_class_id:
        class_group = student_profile.current_class

    if not class_group:
        return Response(
            {"success": False, "message": "Student does not have a class assigned."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Checked here rather than right after resolving `subject`, above -
    # class_group may only be known once the student is resolved (a request
    # can omit class_id and let it fall back to the student's own class), and
    # authorization has to be against the class actually being written to,
    # not just "does this teacher teach the subject somewhere". An admin
    # oversees every class/subject in the school, so this check is
    # teacher-only - same split as _class_scope_for_attendance_marking.
    if user.role == "teacher" and not _teacher_is_eligible_for_class_subject(user, class_group, subject):
        return Response(
            {"success": False, "message": "You are not assigned to teach this subject for this class."},
            status=status.HTTP_403_FORBIDDEN,
        )

    if term_id not in (None, ""):
        term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id)
    else:
        # No term picker touched - attach to the active term (or, if the
        # school is between terms with none marked active, the most
        # recent one) rather than leaving the score floating with no term
        # at all, which previously made it invisible to any term-scoped
        # report card or broadsheet.
        term = _active_or_latest_term(user)

    tenant_obj = _tenant_for_model(StudentSubjectScore, user, school_code=request.data.get("school_code"))
    if not tenant_obj:
        return Response(
            {"success": False, "message": "Could not resolve school for this score submission."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    percentage = round((score_value / max(max_score, 1)) * 100, 2)
    grade_letter, grade_remark = _grade_for_percentage(user, percentage)

    score_obj, _created = StudentSubjectScore.objects.update_or_create(
        student=student_profile,
        subject=subject,
        class_group=class_group,
        term=term,
        defaults={
            "score": score_value,
            "max_score": max_score,
            **components,
            "grade": grade_letter,
            "performance_remark": grade_remark,
            "approval_status": ResultBatch.DRAFT,
            "teacher": user,
            "remarks": remarks,
            "tenant": tenant_obj,
        },
    )

    report = _student_result_report(student_profile, class_group=class_group, term=term, request=request, include_unpublished=True)
    return Response(
        {
            "success": True,
            "message": "Score saved as draft. Push results to admin when ready.",
            "score": {
                "id": str(score_obj.id),
                "subject": subject.name,
                "score": score_value,
                "max_score": max_score,
                "grade": grade_letter,
                "remark": grade_remark,
                "approval_status": score_obj.approval_status,
            },
            "report": report,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_search(request):
    """Find students by name or ID for an admin to disambiguate before acting
    on one (e.g. sending a report card). Returns a short ranked candidate list,
    not a single resolved match."""
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only administrators can search students."}, status=status.HTTP_403_FORBIDDEN)

    query = str(request.query_params.get("q") or "").strip()
    if len(query) < 2:
        return Response({"success": True, "results": []})

    class_id = request.query_params.get("class_id")
    candidates_qs = StudentProfile.objects.select_related("user", "current_class").filter(user__tenant=user.tenant)
    if class_id not in (None, ""):
        candidates_qs = candidates_qs.filter(current_class_id=class_id)
    candidates_qs = _fuzzy_student_filter(candidates_qs, query)

    normalized = re.sub(r"\s+", " ", query).strip().lower()

    def _rank(candidate):
        name = re.sub(r"\s+", " ", candidate.user.get_full_name()).strip().lower()
        student_id = str(candidate.student_id or "").lower()
        if student_id == normalized or name == normalized:
            return 0
        if name.startswith(normalized) or student_id.startswith(normalized):
            return 1
        return 2

    candidates = sorted(candidates_qs[:50], key=_rank)[:15]
    return Response({
        "success": True,
        "results": [
            {
                "id": str(candidate.id),
                "student_id": candidate.student_id,
                "name": candidate.user.get_full_name(),
                "class_name": _class_label(candidate.current_class) if candidate.current_class else "Unassigned",
                "guardian_phone": candidate.guardian_phone or "",
            }
            for candidate in candidates
        ],
    })


def _class_broadsheet(class_group, term, user, include_unpublished=False):
    """Every student in class_group's results for term, side by side. Unlike
    _student_result_report's own class_position/class_size (which only counts
    students who already have >=1 score row), this starts from the real class
    roster and left-joins scores, so an ungraded student still appears (with
    "-" cells) instead of silently vanishing from the list and the ranking."""
    subjects = list(_scope_to_user_tenant(Subject.objects.all(), user).order_by("name"))

    scores_qs = StudentSubjectScore.objects.select_related("subject").filter(
        class_group=class_group, term=term, student__user__tenant=user.tenant,
    )
    if not include_unpublished:
        scores_qs = scores_qs.filter(approval_status=ResultBatch.PUBLISHED)

    grading_on = _grading_enabled_for_user(user)
    by_student = {}
    for row in scores_qs:
        entry = by_student.setdefault(row.student_id, {"scores": {}, "total": 0.0})
        entry["scores"][row.subject.name] = {
            "score": float(row.score or 0),
            "max_score": float(row.max_score or 0),
            "grade": row.grade if grading_on else "",
        }
        entry["total"] += float(row.score or 0)

    roster = StudentProfile.objects.select_related("user").filter(
        current_class=class_group, user__tenant=user.tenant,
    )
    rows = []
    for student in roster:
        entry = by_student.get(student.id, {"scores": {}, "total": 0.0})
        subject_count = len(entry["scores"])
        rows.append({
            "student_uuid": str(student.id),
            "student_id": student.student_id,
            "student_name": student.user.get_full_name(),
            "scores": entry["scores"],
            "total_score": round(entry["total"], 2),
            "average_score": round(entry["total"] / subject_count, 2) if subject_count else 0.0,
        })
    rows.sort(key=lambda r: (-r["total_score"], r["student_id"]))
    for idx, r in enumerate(rows, start=1):
        r["rank"] = idx

    return {
        "class_id": class_group.id,
        "class_name": _class_label(class_group),
        "term": {"id": term.id, "name": term.name},
        "subjects": [s.name for s in subjects],
        "rows": rows,
        "class_size": len(rows),
    }


def _resolve_term_for_academic_year(user, academic_year):
    """The saved Class Results filter only exposes Year + Class - results are
    still recorded per term underneath, so pick the one term within that
    year actually worth showing: the currently active one, or (for a past
    session with none active) the last term chronologically."""
    terms = _scope_to_user_tenant(Term.objects.filter(academic_year=academic_year), user)
    return terms.filter(is_active=True).first() or terms.order_by("-end_date").first()


def _class_result_snapshot_payload(snapshot, exists=True):
    return {
        "exists": exists,
        "class_id": snapshot.class_group_id,
        "class_name": _class_label(snapshot.class_group),
        "term": {"id": snapshot.term_id, "name": snapshot.term.name},
        "subjects": snapshot.subjects,
        "rows": snapshot.rows,
        "class_size": snapshot.class_size,
        "generated_at": snapshot.updated_at,
        "generated_by": snapshot.generated_by.get_full_name() if snapshot.generated_by_id else "",
    }


def _load_class_and_year_for_snapshot(request, user, params):
    class_id = params.get("class_id")
    academic_year_id = params.get("academic_year_id")
    if not class_id or not academic_year_id:
        raise ValueError("class_id and academic_year_id are required.")
    class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)
    academic_year = get_object_or_404(_scope_to_user_tenant(AcademicYear.objects.all(), user), id=academic_year_id)
    term = _resolve_term_for_academic_year(user, academic_year)
    if not term:
        raise ValueError(f"No term is set up for {academic_year.name} yet.")
    return class_group, term


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def class_result_snapshot(request):
    """Reads whatever was last saved for this class+year - never recomputes.
    A school checking the same class's results repeatedly (the whole point
    of saving them) should never re-run the broadsheet aggregation just to
    look at what's already there."""
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school administrators can view saved class results."}, status=status.HTTP_403_FORBIDDEN)
    try:
        class_group, term = _load_class_and_year_for_snapshot(request, user, request.query_params)
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    snapshot = ClassResultSnapshot.objects.select_related("class_group", "term", "generated_by").filter(
        tenant=_tenant_for_model(ClassResultSnapshot, user), class_group=class_group, term=term,
    ).first()
    if not snapshot:
        return Response({
            "success": True, "exists": False,
            "class_id": class_group.id, "class_name": _class_label(class_group),
            "term": {"id": term.id, "name": term.name},
        })
    return Response({"success": True, **_class_result_snapshot_payload(snapshot)})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def generate_class_result_snapshot(request):
    """Computes the class's results fresh from StudentSubjectScore rows (the
    same aggregation _class_broadsheet does live) and saves it, overwriting
    any previous snapshot for this class+term - an explicit admin action,
    not something that happens on every view."""
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only school administrators can generate class results."}, status=status.HTTP_403_FORBIDDEN)
    try:
        class_group, term = _load_class_and_year_for_snapshot(request, user, request.data)
    except ValueError as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    computed = _class_broadsheet(class_group, term, user, include_unpublished=True)
    snapshot, _created = ClassResultSnapshot.objects.update_or_create(
        tenant=_tenant_for_model(ClassResultSnapshot, user), class_group=class_group, term=term,
        defaults={
            "subjects": computed["subjects"],
            "rows": computed["rows"],
            "class_size": computed["class_size"],
            "generated_by": user,
        },
    )
    return Response({"success": True, "message": "Class results generated and saved.", **_class_result_snapshot_payload(snapshot)})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def results_snapshot(request):
    user = request.user
    allowed_roles = {"school_admin", "principal", "super_admin", "teacher"}
    if user.role not in allowed_roles:
        return Response(
            {"success": False, "message": "You are not allowed to view results."},
            status=status.HTTP_403_FORBIDDEN,
        )

    class_group = None
    term = None
    class_id = request.query_params.get("class_id")
    term_id = request.query_params.get("term_id")
    student_code = request.query_params.get("student_id")
    teacher_only = user.role == "teacher" and _to_bool(request.query_params.get("teacher_only"), default=False)

    if class_id:
        class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)
    if term_id:
        term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id)

    scores_qs = StudentSubjectScore.objects.select_related("student__user", "subject", "class_group", "teacher").filter(student__user__tenant=user.tenant)
    if class_group:
        scores_qs = scores_qs.filter(class_group=class_group)
    if term:
        scores_qs = scores_qs.filter(term=term)
    if teacher_only:
        scores_qs = scores_qs.filter(teacher=user)

    grading_on = _grading_enabled_for_user(user)
    response_payload = {
        "success": True,
        "grading_enabled": grading_on,
        "summary": {
            "total_records": scores_qs.count(),
            "students_with_scores": scores_qs.values("student").distinct().count(),
            "pending_batches": ResultBatch.objects.filter(tenant=_tenant_for_model(ResultBatch, user), status=ResultBatch.PENDING).count() if user.role in ADMIN_ROLES else 0,
        },
        "results": [
            {
                "id": str(item.id),
                "student_id": item.student.student_id,
                "student_name": item.student.user.get_full_name(),
                "subject": item.subject.name if item.subject else "",
                "class_name": _class_label(item.class_group) if item.class_group else "",
                "score": float(item.score or 0),
                "max_score": float(item.max_score or 0),
                "percentage": item.percentage,
                "grade": item.grade if grading_on else "",
                "remark": (item.performance_remark or item.remarks) if grading_on else (item.remarks or ""),
                "approval_status": item.approval_status,
                "teacher": item.teacher.get_full_name() if item.teacher else "",
            }
            for item in scores_qs.order_by("-updated_at")[:200]
        ],
        "result_batches": [
            {
                "id": item.id,
                "title": item.title,
                "class_name": _class_label(item.class_group) if item.class_group else "All classes",
                "teacher": item.teacher.get_full_name() if item.teacher else "",
                "status": item.status,
                "submitted_at": item.submitted_at,
                "score_count": item.scores.count(),
            }
            for item in _scope_to_user_tenant(ResultBatch.objects.select_related("class_group", "teacher").prefetch_related("scores"), user).order_by("-updated_at")[:50]
        ] if user.role in ADMIN_ROLES else [],
        "grade_scales": [
            {"letter": item.letter, "min_percentage": float(item.min_percentage), "max_percentage": float(item.max_percentage), "remark": item.remark}
            for item in _ensure_default_grade_scales(user)
        ],
        "leaderboard": _result_leaderboard(
            user, class_group=class_group, term=term, teacher=user if teacher_only else None, limit=25
        ),
        "options": {
            "classes": [
                {"id": item.id, "label": _class_label(item)}
                for item in _scope_to_user_tenant(Class.objects.all(), user)[:100]
            ],
            "subjects": [
                {"id": item.id, "name": item.name, "code": item.code}
                for item in _scope_to_user_tenant(Subject.objects.all(), user)[:100]
            ],
            "terms": [
                {"id": item.id, "name": item.name, "is_active": item.is_active}
                for item in _scope_to_user_tenant(Term.objects.all(), user).order_by("-start_date", "name")[:20]
            ],
            "academic_years": [
                _academic_year_payload(item)
                for item in _scope_to_user_tenant(AcademicYear.objects.all(), user).order_by("-start_date", "name")[:50]
            ],
        },
    }

    if student_code:
        student_profile = get_object_or_404(
            StudentProfile.objects.select_related("user", "current_class"),
            student_id__iexact=student_code,
            user__tenant=user.tenant,
        )
        response_payload["report_card"] = _student_result_report(
            student_profile, class_group=class_group or student_profile.current_class, term=term, request=request, include_unpublished=user.role in ADMIN_ROLES
        )

    if class_group and term:
        response_payload["class_broadsheet"] = _class_broadsheet(
            class_group, term, user, include_unpublished=user.role in ADMIN_ROLES
        )

    if user.role == "teacher":
        response_payload["subjects_taught"] = _subjects_taught_for_teacher(user)

    return Response(response_payload)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def class_broadsheet_parents(request):
    """Parents eligible to receive a class's broadsheet - only those with at
    least one child actually in that class. Computed lazily (only when the
    admin opens the share panel), not folded into the continuously-polled
    results_snapshot."""
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Only administrators can view this."}, status=status.HTTP_403_FORBIDDEN)

    class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=request.query_params.get("class_id"))
    parents = (
        ParentProfile.objects.filter(children__current_class=class_group, user__tenant=user.tenant)
        .distinct()
        .select_related("user")
        .prefetch_related("children")
    )
    payload = []
    for parent in parents:
        in_class_children = [child for child in parent.children.all() if child.current_class_id == class_group.id]
        payload.append({
            "user_id": str(parent.user.id),
            "name": parent.user.get_full_name(),
            "phone": parent.user.phone or "",
            "children_in_class": [
                {"id": str(child.id), "name": child.user.get_full_name(), "student_id": child.student_id}
                for child in in_class_children
            ],
        })
    return Response({"success": True, "class_name": _class_label(class_group), "parents": payload})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def send_class_broadsheet(request):
    """Send the class broadsheet to selected parents - one PaymentReceiptLink
    per parent (never one link shared across recipients), with
    highlight_student_ids recomputed here from the parent's own children,
    never trusted from the request body."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can send the class broadsheet."}, status=status.HTTP_403_FORBIDDEN)

    class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=request.data.get("class_id"))
    term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=request.data.get("term_id"))
    parent_ids = request.data.get("parent_ids") or []
    if not parent_ids:
        return Response({"success": False, "message": "No parents selected."}, status=status.HTTP_400_BAD_REQUEST)

    broadsheet = _class_broadsheet(class_group, term, user, include_unpublished=False)
    base_link_data = {
        "school_name": user.tenant.name if user.tenant else "",
        "class_name": broadsheet["class_name"],
        "term_name": broadsheet["term"]["name"],
        "subjects": broadsheet["subjects"],
        "rows": [
            {
                **row,
                "cells": [row["scores"].get(subject, {}).get("score", "—") for subject in broadsheet["subjects"]],
            }
            for row in broadsheet["rows"]
        ],
        "generated_at": timezone.now().strftime("%d %b %Y"),
    }

    from finance.models import SmsMessageLog
    from finance.services import (
        InsufficientSmsCreditsError,
        SmsWalletLockedError,
        create_receipt_link,
        send_wallet_sms,
        sms_compact_url,
        sms_failure_reason,
    )

    # Re-filtered by class server-side - a manipulated request can't select a
    # parent who doesn't actually belong to this class.
    parents = (
        ParentProfile.objects.filter(user_id__in=parent_ids, children__current_class=class_group, user__tenant=user.tenant)
        .distinct()
        .select_related("user")
        .prefetch_related("children")
    )

    sent, failed, skipped = 0, 0, 0
    errors = []
    for parent in parents:
        phone = parent.user.phone or ""
        if not phone:
            skipped += 1
            continue

        in_class_children = [child for child in parent.children.all() if child.current_class_id == class_group.id]
        highlight_ids = [str(child.id) for child in in_class_children]
        my_rows = [row for row in broadsheet["rows"] if row["student_uuid"] in highlight_ids]

        link_data = {
            **base_link_data,
            "highlight_student_ids": highlight_ids,
            "highlight_names": [row["student_name"] for row in my_rows],
        }
        report_url = create_receipt_link(link_data, tenant=user.tenant, phone=phone, receipt_type="class_broadsheet")

        sms_parts = [f"{base_link_data['school_name']} Class Broadsheet: {broadsheet['class_name']} ({broadsheet['term']['name']})."]
        if my_rows:
            child = my_rows[0]
            sms_parts.append(f"{child['student_name']}: {child['rank']}/{broadsheet['class_size']}.")
        sms_parts.append(f"View: {sms_compact_url(report_url)}")
        sms_body = " ".join(sms_parts)

        try:
            log = send_wallet_sms(user.tenant, phone, sms_body, category=SmsMessageLog.BULK, actor=user, narration="Class broadsheet")
        except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
            failed += 1
            errors.append(f"{parent.user.get_full_name()}: {exc}")
            continue

        if log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
            sent += 1
        else:
            failed += 1
            errors.append(f"{parent.user.get_full_name()}: {sms_failure_reason(log)}")

    return Response({"success": True, "sent": sent, "failed": failed, "skipped": skipped, "errors": errors[:10]})


def _report_card_link_data(report, school):
    """The payload behind a parent's public report-card page (/r/<code>), from a
    _student_result_report() dict. One builder shared by the SMS and the
    WhatsApp report card, so both open the same page."""
    student = report.get("student") or {}
    student_name = str(student.get("name") or "").strip()
    school_name = str((report.get("school") or {}).get("name") or "").strip() or (school.name if school else "")
    class_name = str(student.get("class_name") or "").strip()
    average_score = report.get("average_score") or 0
    class_position = report.get("class_position")
    class_size = report.get("class_size") or 0
    scores = report.get("scores") or []
    # The term the *results* belong to - not the current one, which may differ.
    term_name = next((str(s.get("term") or "").strip() for s in scores if s.get("term")), "")
    link_data = {
        "school_name": school_name,
        "student_name": student_name,
        "class_name": class_name,
        "term_name": term_name,
        "total_score": report.get("total_score") or 0,
        "average_score": average_score,
        "class_position": class_position,
        "class_size": class_size,
        "generated_at": timezone.now().strftime("%d %b %Y"),
        "scores": [
            {
                "subject": s.get("subject", ""),
                "score": s.get("score", 0),
                "max_score": s.get("max_score", 100),
                "percentage": s.get("percentage"),
                "grade": s.get("grade", ""),
                "remark": s.get("performance_remark", ""),
            }
            for s in scores[:30]
        ],
    }
    return link_data


def _send_report_card_sms(user, report, phone):
    """Create the parent's secure report-card link and SMS it, billed to the
    school's SMS wallet. `report` has the shape of _student_result_report().

    Shared by the single "Send a Report Card" form and the whole-class send so
    both use the same wording, link and billing. Raises
    InsufficientSmsCreditsError / SmsWalletLockedError *before* the provider is
    called (see send_wallet_sms) - callers decide what that means for them."""
    from finance.models import SmsMessageLog
    from finance.services import create_receipt_link, send_wallet_sms, sms_compact_url

    school = getattr(user, "tenant", None)
    student = report.get("student") or {}
    student_name = str(student.get("name") or "").strip()
    school_name = str((report.get("school") or {}).get("name") or "").strip() or (school.name if school else "")
    class_name = str(student.get("class_name") or "").strip()
    average_score = report.get("average_score") or 0
    class_position = report.get("class_position")
    class_size = report.get("class_size") or 0
    link_data = _report_card_link_data(report, school)
    report_url = create_receipt_link(link_data, tenant=school, phone=phone, receipt_type="report_card")

    sms_parts = [f"{school_name} Report Card: {student_name}."]
    if class_name:
        sms_parts.append(f"Class: {class_name}.")
    sms_parts.append(f"Avg: {average_score}.")
    if class_position:
        sms_parts.append(f"Position: {class_position}/{class_size}.")
    sms_parts.append(f"View: {sms_compact_url(report_url)}")
    return send_wallet_sms(
        school,
        phone,
        " ".join(sms_parts),
        category=SmsMessageLog.RESULTS,
        actor=user,
        narration="Report card",
    )


def _report_card_sms_phone(student_profile):
    """The number a report card SMS goes to: the primary guardian, else the second."""
    return (student_profile.guardian_phone or student_profile.second_guardian_phone or "").strip()


# Each SMS is a live request to the SMS provider, so one request only carries a
# small batch (the page sends a class in chunks) - a bigger one could outlast
# nginx's ~60s proxy timeout when the provider is slow, leaving messages sent
# and charged but the page showing an error.
REPORT_CARD_SMS_MAX_BATCH = 10


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def report_card_sms_recipients(request):
    """Feeds the SMS Wallet's "Send to a whole class" panel. Without class_id
    and term_id it returns just the class/term pickers and the wallet balance;
    with both, the class's students and whether each can be sent a report card
    (published results for that term + a guardian phone number)."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can send report cards."}, status=status.HTTP_403_FORBIDDEN)
    if not getattr(user, "tenant_id", None):
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    from finance.services import get_or_create_sms_wallet

    wallet = get_or_create_sms_wallet(user.tenant)
    payload = {
        "success": True,
        "wallet": {"balance": wallet.balance, "is_locked": wallet.is_locked},
        "max_batch": REPORT_CARD_SMS_MAX_BATCH,
        "options": {
            "classes": [
                {"id": item.id, "label": _class_label(item)}
                for item in _scope_to_user_tenant(Class.objects.all(), user).order_by("name", "section")[:200]
            ],
            "terms": [
                {"id": item.id, "name": f"{item.name} ({item.academic_year.name})" if item.academic_year_id else item.name}
                for item in _scope_to_user_tenant(Term.objects.select_related("academic_year"), user).order_by("-start_date", "name")[:50]
            ],
        },
        "students": [],
    }

    class_id = request.query_params.get("class_id")
    term_id = request.query_params.get("term_id")
    if class_id and term_id:
        class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)
        term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id)
        with_results = set(
            StudentSubjectScore.objects.filter(
                class_group=class_group,
                term=term,
                approval_status=ResultBatch.PUBLISHED,
                student__user__tenant=user.tenant,
            ).values_list("student_id", flat=True)
        )
        students = (
            StudentProfile.objects.filter(current_class=class_group, user__tenant=user.tenant)
            .select_related("user")
            .order_by("user__first_name", "user__last_name")
        )
        for student in students:
            phone = _report_card_sms_phone(student)
            if student.id not in with_results:
                state = "no_results"
            elif not phone:
                state = "no_phone"
            else:
                state = "ready"
            payload["students"].append({
                "id": str(student.id),
                "student_id": student.student_id,
                "name": student.user.get_full_name(),
                "phone": phone,
                "state": state,
            })
    return Response(payload)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def send_class_report_cards(request):
    """SMS report cards to the chosen students' guardians, billed to the school's
    SMS wallet (one credit each, only for messages the provider confirms).

    Every report is built here from the database - never taken from the request
    - and only from *published* results, so a parent is never sent marks the
    school hasn't released. Students are re-filtered to this class and school
    server-side, so a manipulated request can't reach anyone else."""
    user = request.user
    if not _can_manage_school_settings(user):
        return Response({"success": False, "message": "Only administrators can send report cards."}, status=status.HTTP_403_FORBIDDEN)
    if not getattr(user, "tenant_id", None):
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=request.data.get("class_id"))
    term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=request.data.get("term_id"))

    raw_ids = request.data.get("student_ids") or []
    if not isinstance(raw_ids, (list, tuple)) or not raw_ids:
        return Response({"success": False, "message": "Select at least one student."}, status=status.HTTP_400_BAD_REQUEST)
    if len(raw_ids) > REPORT_CARD_SMS_MAX_BATCH:
        return Response(
            {"success": False, "message": f"Send at most {REPORT_CARD_SMS_MAX_BATCH} report cards per request."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    student_ids = []
    for raw_id in raw_ids:
        try:
            student_ids.append(uuid.UUID(str(raw_id)))
        except (ValueError, AttributeError):
            continue

    from finance.models import SmsMessageLog
    from finance.services import (
        InsufficientSmsCreditsError,
        SmsWalletLockedError,
        get_or_create_sms_wallet,
        sms_failure_reason,
    )

    students = (
        StudentProfile.objects.filter(id__in=student_ids, current_class=class_group, user__tenant=user.tenant)
        .select_related("user", "current_class")
        .order_by("user__first_name", "user__last_name")
    )

    sent = failed = skipped = not_sent = 0
    problems = []
    out_of_credits = False
    for student in students:
        name = student.user.get_full_name()
        if out_of_credits:
            not_sent += 1
            problems.append({"student_id": student.student_id, "name": name, "reason": "Not sent - the SMS wallet ran out of credits."})
            continue

        report = _student_result_report(student, class_group=class_group, term=term, request=request, include_unpublished=False)
        if not report.get("scores"):
            skipped += 1
            problems.append({"student_id": student.student_id, "name": name, "reason": "No published results for this term."})
            continue
        phone = _report_card_sms_phone(student)
        if not phone:
            skipped += 1
            problems.append({"student_id": student.student_id, "name": name, "reason": "No guardian phone number on record."})
            continue

        try:
            log = _send_report_card_sms(user, report, phone)
        except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
            # The wallet can't cover any further message, so stop rather than
            # attempting (and failing) every remaining student.
            out_of_credits = True
            not_sent += 1
            problems.append({"student_id": student.student_id, "name": name, "reason": str(exc)})
            continue

        if log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
            sent += 1
        else:
            failed += 1
            problems.append({"student_id": student.student_id, "name": name, "reason": sms_failure_reason(log)})

    wallet = get_or_create_sms_wallet(user.tenant)
    return Response({
        "success": True,
        "sent": sent,
        "failed": failed,
        "skipped": skipped,
        "not_sent": not_sent,
        "out_of_credits": out_of_credits,
        "balance": wallet.balance,
        "problems": problems[:50],
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_my_results(request):
    user = request.user
    if user.role != "student":
        return Response(
            {"success": False, "message": "Only students can view this report card."},
            status=status.HTTP_403_FORBIDDEN,
        )

    student_profile = StudentProfile.objects.select_related("user", "current_class").filter(user=user).first()
    if not student_profile:
        return Response(
            {"success": False, "message": "Student profile is required to view results."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    class_group = None
    term = None
    class_id = request.query_params.get("class_id")
    term_id = request.query_params.get("term_id")

    if class_id not in (None, ""):
        class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)
    if term_id not in (None, ""):
        term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id)

    report = _student_result_report(student_profile, class_group=class_group, term=term, request=request)
    return Response({"success": True, "report_card": report})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_report_card(request, student_code):
    user = request.user
    if user.role not in {"school_admin", "principal", "super_admin"}:
        return Response(
            {"success": False, "message": "Only administrators can generate report cards."},
            status=status.HTTP_403_FORBIDDEN,
        )

    class_group = None
    term = None
    class_id = request.query_params.get("class_id")
    term_id = request.query_params.get("term_id")

    if class_id:
        class_group = get_object_or_404(_scope_to_user_tenant(Class.objects.all(), user), id=class_id)
    if term_id:
        term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id)

    student_profile = get_object_or_404(
        StudentProfile.objects.select_related("user", "current_class"),
        student_id__iexact=student_code,
        user__tenant=user.tenant,
    )

    report = _student_result_report(student_profile, class_group=class_group, term=term, request=request)
    return Response({"success": True, "report_card": report})


def _require_teacher_owns_student(user, student_profile):
    """None if the teacher may manage this student's traits, else a Response
    to return as-is. Admins pass automatically; a teacher must currently be
    assigned to the student's class (same scoping teacher_class_students
    uses for everything else student-roster related)."""
    if user.role in ADMIN_ROLES:
        return None
    assigned_ids = set(_teacher_assigned_classes(user).values_list("id", flat=True))
    if not student_profile.current_class_id or student_profile.current_class_id not in assigned_ids:
        return Response(
            {"success": False, "message": "You can only manage traits for students in your own classes."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def student_trait_selection(request):
    """The two fixed report-card catalogs (AFFECTIVE_TRAITS,
    PSYCHOMOTOR_SKILLS) plus which of those are currently flagged for one
    student in one term - backs the class teacher's trait checklist and the
    admin's read of it on the single report card."""
    user = request.user
    if user.role not in {"teacher", *ADMIN_ROLES}:
        return Response({"success": False, "message": "Only teachers and school administrators can view student traits."}, status=status.HTTP_403_FORBIDDEN)

    student_code = request.query_params.get("student_id")
    if not student_code:
        return Response({"success": False, "message": "student_id is required."}, status=status.HTTP_400_BAD_REQUEST)
    student_profile = get_object_or_404(
        StudentProfile.objects.select_related("user", "current_class"),
        student_id__iexact=student_code,
        user__tenant=user.tenant,
    )
    forbidden = _require_teacher_owns_student(user, student_profile)
    if forbidden:
        return forbidden

    term_id = request.query_params.get("term_id")
    if term_id:
        term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id)
    else:
        term = _active_or_latest_term(user)

    trait_qs = StudentTraitRecord.objects.filter(student=student_profile, term=term) if term else StudentTraitRecord.objects.none()
    ratings_by_name = dict(trait_qs.values_list("trait_name", "rating"))

    return Response(
        {
            "success": True,
            "term": {"id": term.id, "name": term.name} if term else None,
            "catalog": {"affective": AFFECTIVE_TRAITS, "psychomotor": PSYCHOMOTOR_SKILLS},
            "selected": {
                "affective": [
                    {"name": name, "rating": ratings_by_name[name]} for name in AFFECTIVE_TRAITS if name in ratings_by_name
                ],
                "psychomotor": [
                    {"name": name, "rating": ratings_by_name[name]} for name in PSYCHOMOTOR_SKILLS if name in ratings_by_name
                ],
            },
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def save_student_trait_selection(request):
    user = request.user
    if user.role not in {"teacher", *ADMIN_ROLES}:
        return Response({"success": False, "message": "Only teachers and school administrators can set student traits."}, status=status.HTTP_403_FORBIDDEN)

    student_code = str(request.data.get("student_id") or "").strip()
    if not student_code:
        return Response({"success": False, "message": "student_id is required."}, status=status.HTTP_400_BAD_REQUEST)

    student_profile = get_object_or_404(
        StudentProfile.objects.select_related("user", "current_class"),
        student_id__iexact=student_code,
        user__tenant=user.tenant,
    )
    forbidden = _require_teacher_owns_student(user, student_profile)
    if forbidden:
        return forbidden

    term_id = request.data.get("term_id")
    if term_id:
        term = get_object_or_404(_scope_to_user_tenant(Term.objects.all(), user), id=term_id)
    else:
        term = _active_or_latest_term(user)
    if not term:
        return Response({"success": False, "message": "No term has been set up for your school yet - set one in School Settings first."}, status=status.HTTP_400_BAD_REQUEST)

    raw_affective = request.data.get("affective") or []
    raw_psychomotor = request.data.get("psychomotor") or []
    if not isinstance(raw_affective, (list, tuple)) or not isinstance(raw_psychomotor, (list, tuple)):
        return Response({"success": False, "message": "affective and psychomotor must be lists of trait names."}, status=status.HTTP_400_BAD_REQUEST)

    def _parse_entries(raw_items, catalog):
        # Each item is normally {"name": ..., "rating": ...} - a bare string
        # (no rating) is also accepted, so an older cached frontend bundle
        # still mid-reload right after this feature deploys doesn't just
        # start failing every save.
        parsed = {}
        for item in raw_items:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                rating = str(item.get("rating") or "").strip()[:20]
            else:
                name = str(item or "").strip()
                rating = ""
            if name in catalog:
                parsed[name] = rating
        return parsed

    affective_selected = _parse_entries(raw_affective, AFFECTIVE_TRAITS)
    psychomotor_selected = _parse_entries(raw_psychomotor, PSYCHOMOTOR_SKILLS)

    tenant_obj = _tenant_for_model(StudentTraitRecord, user)
    with db_transaction.atomic():
        StudentTraitRecord.objects.filter(student=student_profile, term=term).delete()
        StudentTraitRecord.objects.bulk_create(
            [
                StudentTraitRecord(
                    tenant=tenant_obj, student=student_profile, term=term,
                    category=StudentTraitRecord.AFFECTIVE, trait_name=name, rating=rating, teacher=user,
                )
                for name, rating in affective_selected.items()
            ]
            + [
                StudentTraitRecord(
                    tenant=tenant_obj, student=student_profile, term=term,
                    category=StudentTraitRecord.PSYCHOMOTOR, trait_name=name, rating=rating, teacher=user,
                )
                for name, rating in psychomotor_selected.items()
            ]
        )

    return Response({"success": True, "message": "Traits saved."})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def messages_inbox(request):
    if not InAppMessage:
        return Response(
            {"success": True, "summary": {"total": 0, "unread": 0}, "messages": []},
        )

    messages = _tenant_inbox_for_user(request.user).order_by("-created_at")
    return Response(
        {
            "success": True,
            "summary": {
                "total": messages.count(),
                "unread": messages.filter(is_read=False).count(),
            },
            "messages": [
                _message_payload(msg, request=request, viewer=request.user)
                for msg in messages[:20]
            ],
        }
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def send_message(request):
    target = str(request.data.get("target", "")).strip().lower()
    recipient_email = str(request.data.get("recipient_email", "")).strip().lower()
    body = str(request.data.get("body", "")).strip()
    subject = str(request.data.get("subject", "")).strip()
    try:
        attachments = _collect_message_attachments(request)
    except ValueError as exc:
        return Response(
            {"success": False, "message": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if len(body) < 1 and not attachments:
        return Response(
            {"success": False, "message": "Message body or attachment is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if target == "guardian_sms":
        if not _can_manage_school_settings(request.user):
            return Response(
                {"success": False, "message": "Only administrators can send guardian SMS."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not getattr(request.user, "tenant_id", None):
            return Response(
                {"success": False, "message": "Your account is not linked to a school."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        raw_recipients = request.data.get("recipients") or request.data.get("phone_numbers") or []
        if isinstance(raw_recipients, str):
            raw_recipients = re.split(r"[\s,;]+", raw_recipients)
        if not isinstance(raw_recipients, (list, tuple)):
            return Response(
                {"success": False, "message": "recipients must be a list of phone numbers."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        from finance.models import SmsMessageLog
        from finance.services import send_wallet_sms, normalize_phone_number, InsufficientSmsCreditsError, SmsWalletLockedError
        sent, failed = 0, 0
        seen = set()
        for raw_phone in raw_recipients:
            phone = normalize_phone_number(str(raw_phone).strip()) if raw_phone else ""
            if not phone or phone in seen:
                continue
            seen.add(phone)
            try:
                log = send_wallet_sms(request.user.tenant, phone, body, category=SmsMessageLog.BULK, actor=request.user, narration="Guardian SMS")
            except (InsufficientSmsCreditsError, SmsWalletLockedError):
                failed += 1
                continue
            if log.delivery_status in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
                sent += 1
            else:
                failed += 1

        if not seen:
            return Response(
                {"success": False, "message": "No valid phone numbers provided."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                "success": True,
                "message": f"SMS sent to {sent} guardian number(s)." + (f" {failed} failed." if failed else ""),
                "sms_data": {"sent": sent, "failed": failed},
            },
            status=status.HTTP_201_CREATED,
        )

    if target == "report_card_sms":
        if not _can_manage_school_settings(request.user):
            return Response(
                {"success": False, "message": "Only administrators can send report card SMS."},
                status=status.HTTP_403_FORBIDDEN,
            )
        phone = str(request.data.get("phone", "")).strip()
        if not phone:
            return Response(
                {"success": False, "message": "A recipient phone number is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        report_data = request.data.get("report_data") or {}

        from finance.models import SmsMessageLog
        from finance.services import InsufficientSmsCreditsError, SmsWalletLockedError, sms_failure_reason

        try:
            log = _send_report_card_sms(request.user, report_data, phone)
        except (InsufficientSmsCreditsError, SmsWalletLockedError) as exc:
            return Response({"success": False, "message": str(exc)}, status=status.HTTP_402_PAYMENT_REQUIRED)

        if log.delivery_status not in (SmsMessageLog.SENT, SmsMessageLog.DELIVERED):
            return Response(
                {"success": False, "message": sms_failure_reason(log)},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response(
            {"success": True, "message": f"Report card SMS sent to {phone}."},
            status=status.HTTP_201_CREATED,
        )

    if target in {"students_teachers_announcement", "school_broadcast"}:
        if not Announcement:
            return Response(
                {"success": False, "message": "Announcements module is not available."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        if not _can_manage_school_settings(request.user):
            return Response(
                {"success": False, "message": "Only administrators can publish announcements."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not getattr(request.user, "tenant_id", None):
            return Response(
                {"success": False, "message": "Your account is not linked to a school."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        title = (subject or body[:200] or "School announcement").strip()[:200]
        announcement = Announcement.objects.create(
            tenant=request.user.tenant,
            author=request.user,
            title=title,
            slug=_build_unique_announcement_slug(title),
            summary=body[:500],
            content=body,
            audience_type="role",
            target_roles=["student", "teacher", "staff"],
            attachments=attachments,
            publish_from=timezone.now(),
            is_published=True,
        )

        return Response(
            {
                "success": True,
                "message": "Announcement published to all staff, students, and teachers.",
                "announcement_data": {
                    "id": str(announcement.id),
                    "title": announcement.title,
                    "published_at": announcement.publish_from,
                },
            },
            status=status.HTTP_201_CREATED,
        )

    if not InAppMessage:
        return Response(
            {"success": False, "message": "Messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if target == "class":
        class_id = request.data.get("class_id") or request.data.get("school_class")
        if not class_id:
            return Response(
                {"success": False, "message": "class_id is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if getattr(request.user, "role", "") == "teacher":
            class_qs = _teacher_assigned_classes(request.user)
        elif _can_manage_school_settings(request.user):
            class_qs = _scope_to_user_tenant(Class.objects.all(), request.user)
        else:
            return Response(
                {"success": False, "message": "Only teachers and administrators can message a class."},
                status=status.HTTP_403_FORBIDDEN,
            )

        meet_link, link_error = _clean_meet_link(request.data.get("meet_link"))
        if link_error:
            return Response({"success": False, "message": link_error}, status=status.HTTP_400_BAD_REQUEST)
        meeting_expires_at = _meeting_expiry(meet_link)

        class_obj = get_object_or_404(class_qs, id=class_id)
        student_profiles = (
            StudentProfile.objects.select_related("user")
            .filter(current_class=class_obj, user__tenant=request.user.tenant, user__is_active=True)
            .exclude(user=request.user)
        )
        recipients = [profile.user for profile in student_profiles if profile.user_id]
        if not recipients:
            return Response(
                {"success": False, "message": "No active students were found in this class."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        outgoing_attachments = [dict(item) for item in attachments]
        if meet_link:
            outgoing_attachments.append(_meet_link_attachment(meet_link))
        title = subject or (f"Meeting invite: {_class_label(class_obj)}" if meet_link else f"Message for {_class_label(class_obj)}")
        messages = [
            InAppMessage(
                tenant=request.user.tenant,
                sender=request.user,
                recipient=recipient,
                subject=title,
                body=body,
                attachments=[dict(item) for item in outgoing_attachments],
            )
            for recipient in recipients
        ]
        created_messages = InAppMessage.objects.bulk_create(messages)
        if Notification:
            class_notifications = Notification.objects.bulk_create(
                [
                    Notification(
                        tenant=request.user.tenant,
                        user=msg.recipient,
                        title=title if meet_link else f"New message from {request.user.get_full_name() or request.user.email}",
                        message=body,
                        notification_type="alert" if meet_link else "info",
                        priority=3 if meet_link else 2,
                        channel="in_app",
                        is_delivered=True,
                        delivered_at=timezone.now(),
                        event_type="meeting_invite" if meet_link else "message_received",
                        reference_id=msg.id,
                        reference_model="InAppMessage",
                        action_url=meet_link or None,
                        action_text="Join Meeting" if meet_link else None,
                        deep_link="/messages",
                        expires_at=meeting_expires_at,
                    )
                    for msg in created_messages
                ]
            )
            push_for_notifications(class_notifications)
            if meet_link:
                _notify_admins_of_meeting(request.user, title, body, meet_link, meeting_expires_at)

        return Response(
            {
                "success": True,
                "message": f"{'Meeting invite' if meet_link else 'Message'} sent to {len(messages)} student(s) in {_class_label(class_obj)}.",
                "message_data": {
                    "class_id": class_obj.id,
                    "class_label": _class_label(class_obj),
                    "recipient_count": len(messages),
                    "subject": title,
                    "attachments": outgoing_attachments,
                },
            },
            status=status.HTTP_201_CREATED,
        )

    if target == "department":
        if not _can_manage_school_settings(request.user):
            return Response(
                {"success": False, "message": "Only administrators can message a department."},
                status=status.HTTP_403_FORBIDDEN,
            )
        if not StaffProfile:
            return Response(
                {"success": False, "message": "Staff module is not available."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        department = str(request.data.get("department") or "").strip()
        if not department:
            return Response({"success": False, "message": "department is required."}, status=status.HTTP_400_BAD_REQUEST)

        meet_link, link_error = _clean_meet_link(request.data.get("meet_link"))
        if link_error:
            return Response({"success": False, "message": link_error}, status=status.HTTP_400_BAD_REQUEST)
        meeting_expires_at = _meeting_expiry(meet_link)

        staff_profiles = (
            StaffProfile.objects.select_related("user")
            .filter(tenant=request.user.tenant, department__iexact=department)
            .exclude(employment_status=StaffProfile.EXITED)
        )
        recipients = [
            sp.user for sp in staff_profiles
            if sp.user_id and sp.user_id != request.user.id and sp.user.is_active
        ]
        if not recipients:
            return Response(
                {"success": False, "message": f'No active staff were found in the "{department}" department.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        outgoing_attachments = [dict(item) for item in attachments]
        if meet_link:
            outgoing_attachments.append(_meet_link_attachment(meet_link))
        title = subject or (f"Meeting invite: {department} Department" if meet_link else f"Message for {department} Department")
        messages = [
            InAppMessage(
                tenant=request.user.tenant,
                sender=request.user,
                recipient=recipient,
                subject=title,
                body=body,
                attachments=[dict(item) for item in outgoing_attachments],
            )
            for recipient in recipients
        ]
        created_messages = InAppMessage.objects.bulk_create(messages)
        if Notification:
            department_notifications = Notification.objects.bulk_create(
                [
                    Notification(
                        tenant=request.user.tenant,
                        user=msg.recipient,
                        title=title if meet_link else f"New message from {request.user.get_full_name() or request.user.email}",
                        message=body,
                        notification_type="alert" if meet_link else "info",
                        priority=3 if meet_link else 2,
                        channel="in_app",
                        is_delivered=True,
                        delivered_at=timezone.now(),
                        event_type="meeting_invite" if meet_link else "message_received",
                        reference_id=msg.id,
                        reference_model="InAppMessage",
                        action_url=meet_link or None,
                        action_text="Join Meeting" if meet_link else None,
                        deep_link="/messages",
                        expires_at=meeting_expires_at,
                    )
                    for msg in created_messages
                ]
            )
            push_for_notifications(department_notifications)
            if meet_link:
                _notify_admins_of_meeting(request.user, title, body, meet_link, meeting_expires_at)

        return Response(
            {
                "success": True,
                "message": f"{'Meeting invite' if meet_link else 'Message'} sent to {len(messages)} staff member(s) in {department}.",
                "message_data": {
                    "department": department,
                    "recipient_count": len(messages),
                    "subject": title,
                    "attachments": outgoing_attachments,
                },
            },
            status=status.HTTP_201_CREATED,
        )

    if not recipient_email:
        return Response(
            {"success": False, "message": "recipient_email is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    recipient = get_object_or_404(User, email__iexact=recipient_email, tenant=request.user.tenant)
    if not _is_allowed_message_recipient(request.user, recipient):
        return Response(
            {"success": False, "message": "You can only message approved contacts for your role."},
            status=status.HTTP_403_FORBIDDEN,
        )

    meet_link, link_error = _clean_meet_link(request.data.get("meet_link"))
    if link_error:
        return Response({"success": False, "message": link_error}, status=status.HTTP_400_BAD_REQUEST)
    meeting_expires_at = _meeting_expiry(meet_link)
    outgoing_attachments = [dict(item) for item in attachments]
    if meet_link:
        outgoing_attachments.append(_meet_link_attachment(meet_link))
    title = subject or (f"Meeting invite from {request.user.get_full_name() or request.user.email}" if meet_link else None)

    message = InAppMessage.objects.create(
        tenant=request.user.tenant,
        sender=request.user,
        recipient=recipient,
        subject=title,
        body=body,
        attachments=outgoing_attachments,
    )
    if Notification:
        Notification.objects.create(
            tenant=request.user.tenant,
            user=recipient,
            title=title or f"New message from {request.user.get_full_name() or request.user.email}",
            message=body,
            notification_type="alert" if meet_link else "info",
            priority=3 if meet_link else 2,
            channel="in_app",
            is_delivered=True,
            delivered_at=timezone.now(),
            event_type="meeting_invite" if meet_link else "message_received",
            reference_id=message.id,
            reference_model="InAppMessage",
            action_url=meet_link or None,
            action_text="Join Meeting" if meet_link else None,
            deep_link="/messages",
            expires_at=meeting_expires_at,
        )

    return Response(
        {
            "success": True,
            "message": "Message sent.",
            "message_data": {
                "id": str(message.id),
                "to": recipient.email,
                "subject": message.subject or "",
                "body": message.body,
                "attachments": _message_payload(message, request=request, viewer=request.user)["attachments"],
                "created_at": message.created_at,
            },
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mark_message_read(request, message_id):
    if not InAppMessage:
        return Response(
            {"success": False, "message": "Messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    message = get_object_or_404(_tenant_inbox_for_user(request.user), id=message_id)
    message.mark_as_read()
    return Response({"success": True, "message": "Message marked as read."})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mark_notification_read(request, notification_id):
    if not Notification:
        return Response(
            {"success": False, "message": "Notification module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    notification = get_object_or_404(_tenant_notifications_for_user(request.user), id=notification_id)
    notification.mark_as_read()
    return Response({"success": True, "message": "Notification marked as read."})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def push_vapid_public_key(request):
    return Response({"success": True, "public_key": getattr(settings, "VAPID_PUBLIC_KEY", "")})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def push_subscribe(request):
    if not PushSubscription:
        return Response(
            {"success": False, "message": "Push notifications module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    endpoint = str(request.data.get("endpoint") or "").strip()
    keys = request.data.get("keys") or {}
    p256dh = str(keys.get("p256dh") or "").strip()
    auth_key = str(keys.get("auth") or "").strip()
    user_agent = str(request.data.get("user_agent") or request.META.get("HTTP_USER_AGENT") or "").strip()[:255]

    if not (endpoint and p256dh and auth_key):
        return Response(
            {"success": False, "message": "A valid push subscription (endpoint and keys) is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not getattr(request.user, "tenant_id", None):
        return Response(
            {"success": False, "message": "Your account is not linked to a school."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            "tenant": request.user.tenant,
            "user": request.user,
            "p256dh": p256dh,
            "auth": auth_key,
            "user_agent": user_agent,
        },
    )
    return Response({"success": True, "message": "Push notifications enabled."}, status=status.HTTP_201_CREATED)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def push_unsubscribe(request):
    if not PushSubscription:
        return Response(
            {"success": False, "message": "Push notifications module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    endpoint = str(request.data.get("endpoint") or "").strip()
    if not endpoint:
        return Response({"success": False, "message": "endpoint is required."}, status=status.HTTP_400_BAD_REQUEST)

    PushSubscription.objects.filter(endpoint=endpoint, user=request.user).delete()
    return Response({"success": True, "message": "Push notifications disabled."})


@api_view(["POST", "DELETE"])
@permission_classes([IsAuthenticated])
def register_mobile_device(request):
    token = str(request.data.get("token") or "").strip()
    platform = str(request.data.get("platform") or "").strip().lower()
    provider = str(request.data.get("provider") or "expo").strip().lower()
    device_name = str(request.data.get("device_name") or "").strip()

    if not token:
        return Response(
            {"success": False, "message": "Device token is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    user = request.user
    existing_tokens = list(user.device_tokens or [])
    normalized_tokens = []
    for item in existing_tokens:
        if isinstance(item, str):
            normalized_tokens.append({"token": item, "provider": "legacy"})
        elif isinstance(item, dict) and item.get("token"):
            normalized_tokens.append(item)

    if request.method == "DELETE":
        next_tokens = [item for item in normalized_tokens if item.get("token") != token]
        user.device_tokens = next_tokens
        user.save(update_fields=["device_tokens"])
        if NotificationPreference:
            preference = NotificationPreference.objects.filter(user=user).first()
            if preference:
                preference.device_tokens = [item for item in list(preference.device_tokens or []) if item.get("token", item) != token]
                preference.save(update_fields=["device_tokens"])
        return Response({"success": True, "message": "Device removed.", "device_count": len(next_tokens)})

    device_payload = {
        "token": token,
        "platform": platform,
        "provider": provider,
        "device_name": device_name,
        "registered_at": timezone.now().isoformat(),
    }
    next_tokens = [item for item in normalized_tokens if item.get("token") != token]
    next_tokens.append(device_payload)
    user.device_tokens = next_tokens[-12:]
    user.save(update_fields=["device_tokens"])

    if NotificationPreference and getattr(user, "tenant", None):
        preference, _ = NotificationPreference.objects.get_or_create(
            user=user,
            defaults={"tenant": user.tenant},
        )
        preference.device_tokens = user.device_tokens
        preference.allow_push = True
        preference.save(update_fields=["device_tokens", "allow_push", "updated_at"])

    return Response(
        {
            "success": True,
            "message": "Device registered.",
            "device_count": len(user.device_tokens),
        }
    )


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def delete_message(request, message_id):
    if not InAppMessage:
        return Response(
            {"success": False, "message": "Messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    message = get_object_or_404(
        InAppMessage.objects.filter(tenant=request.user.tenant).filter(Q(sender=request.user) | Q(recipient=request.user)),
        id=message_id,
    )
    if message.sender_id == request.user.id:
        message.deleted_by_sender = True
        message.save(update_fields=["deleted_by_sender"])
    elif message.recipient_id == request.user.id:
        message.deleted_by_recipient = True
        message.save(update_fields=["deleted_by_recipient"])
    else:
        return Response(
            {"success": False, "message": "Not allowed."},
            status=status.HTTP_403_FORBIDDEN,
        )

    return Response({"success": True, "message": "Message deleted."})


@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
def edit_message(request, message_id):
    """Only the sender can edit their own message body - unlike delete
    (which either side can do, just for their own view), editing changes
    what the recipient sees too, so it's restricted to the person who
    actually wrote it."""
    if not InAppMessage:
        return Response(
            {"success": False, "message": "Messaging module is not available."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    message = get_object_or_404(
        InAppMessage.objects.filter(tenant=request.user.tenant, sender=request.user),
        id=message_id,
    )
    body = str(request.data.get("body") or "").strip()
    if not body:
        return Response({"success": False, "message": "Message body cannot be empty."}, status=status.HTTP_400_BAD_REQUEST)
    message.body = body
    message.save(update_fields=["body"])
    return Response(
        {
            "success": True,
            "message": "Message updated.",
            "data": _message_payload(message, request=request, viewer=request.user),
        }
    )


# ─────────────────────────────────────────────
# Kids Monitor
# ─────────────────────────────────────────────

KIDS_MONITOR_PRICE = 1000  # ₦1,000 in naira


def _kids_monitor_parent_payload(parent_profile):
    parent_user = parent_profile.user
    children = list(parent_profile.children.select_related("user", "current_class").all())
    wards = [
        {
            "name": c.user.get_full_name() or c.user.email,
            "student_id": c.student_id,
            "class_name": _class_label(c.current_class) if c.current_class else "Unassigned",
        }
        for c in children
    ]
    try:
        sub = parent_profile.kids_monitor
        monitor_active = sub.is_currently_active
        monitor_ref = sub.paystack_ref
        monitor_expires_at = sub.expires_at.isoformat() if sub.expires_at else None
    except KidsMonitorSubscription.DoesNotExist:
        monitor_active = False
        monitor_ref = ""
        monitor_expires_at = None
    return {
        "id": str(parent_profile.id),
        "name": parent_user.get_full_name() or parent_user.email,
        "phone": parent_user.phone or "",
        "email": parent_user.email,
        "wards": wards,
        "monitor_active": monitor_active,
        "monitor_ref": monitor_ref,
        "monitor_expires_at": monitor_expires_at,
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def kids_monitor_list(request):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Admin access required."}, status=status.HTTP_403_FORBIDDEN)
    if not user.tenant:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    parents = (
        ParentProfile.objects.select_related("user")
        .prefetch_related("children__user", "children__current_class", "kids_monitor")
        .filter(user__tenant=user.tenant)
        .order_by("user__last_name", "user__first_name")
    )

    from django.conf import settings as _settings
    public_key = getattr(_settings, "PAYSTACK_PUBLIC_KEY", "")

    return Response({
        "success": True,
        "paystack_public_key": public_key,
        "price": KIDS_MONITOR_PRICE,
        "parents": [_kids_monitor_parent_payload(p) for p in parents],
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def kids_monitor_initiate(request, parent_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Admin access required."}, status=status.HTTP_403_FORBIDDEN)
    if not user.tenant:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    parent_profile = get_object_or_404(
        ParentProfile.objects.select_related("user").filter(user__tenant=user.tenant),
        id=parent_id,
    )

    # If already active (and not expired), return early
    existing_sub = None
    try:
        existing_sub = parent_profile.kids_monitor
        if existing_sub.is_currently_active:
            return Response({"success": False, "message": "Kids Monitor is already active for this parent."}, status=status.HTTP_400_BAD_REQUEST)
    except KidsMonitorSubscription.DoesNotExist:
        pass

    # A previous payment may have succeeded without the popup callback firing
    # (closed tab, network drop). Verify it before charging again.
    if existing_sub and existing_sub.paystack_ref:
        from finance.services import activate_kids_monitor_subscription, verify_paystack_transaction
        try:
            prev_tx = verify_paystack_transaction(existing_sub.paystack_ref)
            if prev_tx.get("status") in ("success", "successful"):
                existing_sub = activate_kids_monitor_subscription(parent_profile, user.tenant, reference=existing_sub.paystack_ref)
                return Response({
                    "success": True,
                    "already_paid": True,
                    "monitor_active": True,
                    "reference": existing_sub.paystack_ref,
                    "message": f"Previous payment found — Kids Monitor activated for {parent_profile.user.get_full_name()} without charging again.",
                })
        except Exception:
            pass

    reference = f"km-{uuid.uuid4().hex[:16]}"

    child_count = parent_profile.children.count()
    total_price = KIDS_MONITOR_PRICE * max(1, child_count)

    # Do NOT also call Paystack's /transaction/initialize here - the
    # frontend opens this reference itself via PaystackPop.setup({ref, ...}),
    # which performs its own initialize/charge using the public key.
    # Initializing the same reference twice (once here with the secret key,
    # again from the browser) is rejected by Paystack as "Duplicate
    # transaction reference", so the popup never opens.

    # Create/update subscription record as pending
    KidsMonitorSubscription.objects.update_or_create(
        parent=parent_profile,
        defaults={
            "school": user.tenant,
            "is_active": False,
            "paystack_ref": reference,
        },
    )

    return Response({
        "success": True,
        "authorization_url": "",
        "access_code": "",
        "reference": reference,
        "amount": total_price,
        "child_count": child_count,
        "parent_name": parent_profile.user.get_full_name(),
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def kids_monitor_verify(request, parent_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Admin access required."}, status=status.HTTP_403_FORBIDDEN)
    if not user.tenant:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    reference = str(request.data.get("reference") or "").strip()
    if not reference:
        return Response({"success": False, "message": "reference is required."}, status=status.HTTP_400_BAD_REQUEST)

    parent_profile = get_object_or_404(
        ParentProfile.objects.select_related("user").filter(user__tenant=user.tenant),
        id=parent_id,
    )

    from finance.services import activate_kids_monitor_subscription, verify_paystack_transaction
    try:
        tx = verify_paystack_transaction(reference)
    except Exception as exc:
        return Response({"success": False, "message": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    if tx.get("status") not in ("success", "successful"):
        return Response({"success": False, "message": "Payment has not been completed."}, status=status.HTTP_402_PAYMENT_REQUIRED)

    sub = activate_kids_monitor_subscription(parent_profile, user.tenant, reference=reference)

    return Response({
        "success": True,
        "message": f"Kids Monitor activated for {parent_profile.user.get_full_name()}.",
        "monitor_active": True,
        "expires_at": sub.expires_at.isoformat() if sub.expires_at else None,
    })


@api_view(["DELETE"])
@permission_classes([IsAuthenticated])
def kids_monitor_deactivate(request, parent_id):
    user = request.user
    if user.role not in ADMIN_ROLES:
        return Response({"success": False, "message": "Admin access required."}, status=status.HTTP_403_FORBIDDEN)
    if not user.tenant:
        return Response({"success": False, "message": "Your account is not linked to a school."}, status=status.HTTP_400_BAD_REQUEST)

    parent_profile = get_object_or_404(
        ParentProfile.objects.select_related("user").filter(user__tenant=user.tenant),
        id=parent_id,
    )

    try:
        sub = parent_profile.kids_monitor
        sub.is_active = False
        sub.save(update_fields=["is_active", "updated_at"])
    except KidsMonitorSubscription.DoesNotExist:
        pass

    return Response({
        "success": True,
        "message": f"Kids Monitor deactivated for {parent_profile.user.get_full_name()}.",
    })


def _send_attendance_sms_batch(phones_and_messages, provider="ebulksms"):
    """Runs in a background thread — sends SMS without blocking the attendance request/response.
    Kids Monitor alerts (funded by the parent's own paid subscription, not the school's SMS
    wallet, so this intentionally calls send_ebulksms/send_kudisms directly rather than
    send_wallet_sms) pass settings.SMS_PROVIDER; rfid_attendance's SchoolGate call sites pass
    settings.SCHOOLGATE_SMS_PROVIDER - see finance.services.send_kudisms. The "ebulksms" default
    below is only what a caller gets for passing nothing at all."""
    from finance.services import send_ebulksms, send_kudisms
    sender_fn = send_kudisms if provider == "kudisms" else send_ebulksms
    for phone, message in phones_and_messages:
        try:
            # No sender is passed to either provider. KudiSMS's send_kudisms
            # uses settings.SCHOOLGATE_SMS_SENDER ("XCEL" unless changed) - that
            # sender ID is NOT approved on eBulkSMS, which rejected every send
            # while it was passed unconditionally to both - and eBulkSMS uses
            # its own ("SchoolDom") default.
            sender_fn(phone, message)
        except Exception:
            logger.exception("Attendance SMS to %s failed", phone)


class AttendanceClockError(ValueError):
    """A clock-in/out that cannot be applied (already clocked out, out before in)."""


def _record_attendance_clock(
    *,
    student_user,
    student_profile,
    tenant_obj,
    actor,
    location,
    attendance_date,
    requested_action="",
    school_name="",
    status_value="present",
    occurred_at=None,
    allow_clock_out_without_clock_in=False,
    school=None,
):
    """Clock a student in or out for one day.

    Returns (attendance, action, message). `requested_action` forces a direction
    when the caller knows it; left blank, the direction is inferred, which is
    what a gate scanner needs - it sends an identical request every scan and the
    second one of the day is the departure.

    `occurred_at`: the real moment the tap happened, when that differs from
    "now" - a kiosk that was offline queues the scan and replays it once back
    online, possibly a day or more later (see rfid_attendance.views
    attendance_scan_create's scanned_at handling). Left as None, every
    timestamp/comparison below is "now" exactly as before.

    `allow_clock_out_without_clock_in`: the gate scanner forces a direction
    from its configured time windows (see rfid_attendance.views.
    _record_student_scan) rather than this function's own toggle-inference,
    so a student who never tapped in that morning still gets clocked OUT
    during the clock-out window instead of erroring or being clocked in for
    the first time at 3pm. Every other caller leaves this False and keeps
    requiring a same-day clock-in first.

    `school`: the real core.SchoolTenant (not tenant_obj, which may be the
    legacy tenants.Tenant AttendanceRecord.tenant actually points at) to
    bill for a wallet-funded parent SMS when no linked parent's Kids
    Monitor subscription already covers one for free - see
    _notify_parents_on_attendance. Left as None (every caller except the
    three web tap/scan endpoints in this file), no wallet SMS is sent -
    the RFID/SchoolGate gate scanner already sends its own gate SMS
    (free or wallet-billed per its own plan tier, see
    rfid_attendance.views._send_gate_sms/_send_gate_sms_from_wallet) and
    would otherwise get double-charged and double-texted here too.

    Raises AttendanceClockError when the action cannot apply, so callers can turn
    it straight into a 400 rather than silently recording the wrong thing.
    """
    if not attendance_window_open(tenant_obj, attendance_date):
        raise AttendanceClockError(
            "Attendance is paused - the term covering this date has ended. "
            "It resumes once the next term starts."
        )
    now = occurred_at or timezone.now()
    requested_action = str(requested_action or "").strip().lower()
    if requested_action and requested_action not in ATTENDANCE_CLOCK_ACTIONS:
        raise AttendanceClockError("action must be clock_in or clock_out.")

    existing = AttendanceRecord.objects.filter(student=student_user, date=attendance_date).first()
    student_name = student_user.get_full_name() or getattr(student_profile, "student_id", "") or student_user.email

    if requested_action:
        action = requested_action
    elif existing is None or existing.clock_in_at is None:
        action = ATTENDANCE_EVENT_CLOCK_IN
    elif existing.clock_out_at is None:
        action = ATTENDANCE_EVENT_CLOCK_OUT
    else:
        raise AttendanceClockError(f"{student_name} has already clocked out today.")

    if action == ATTENDANCE_EVENT_CLOCK_OUT:
        if existing is None or existing.clock_in_at is None:
            if not allow_clock_out_without_clock_in:
                raise AttendanceClockError(f"{student_name} has not clocked in today.")
        else:
            if existing.clock_out_at is not None:
                raise AttendanceClockError(f"{student_name} has already clocked out today.")
            # An accidental second scan at the gate would otherwise clock the
            # child straight back out and fire a "left school" SMS seconds
            # after arrival.
            if (now - existing.clock_in_at).total_seconds() < ATTENDANCE_DOUBLE_SCAN_SECONDS:
                raise AttendanceClockError(
                    f"{student_name} just clocked in. Wait a moment before clocking out."
                )

    with db_transaction.atomic():
        if action == ATTENDANCE_EVENT_CLOCK_IN:
            attendance, _created = AttendanceRecord.objects.update_or_create(
                student=student_user,
                date=attendance_date,
                defaults={
                    "status": status_value,
                    "class_group": getattr(student_profile, "current_class", None),
                    "noted_by": actor,
                    "tenant": tenant_obj,
                    "clock_in_at": now,
                    "latitude": location["latitude"],
                    "longitude": location["longitude"],
                    "location_accuracy_meters": location["accuracy"],
                    "location_address": location["address"],
                    "device_info": location["device_info"],
                },
            )
            if _created:
                attendance.term = _active_term(actor)
                attendance.academic_year = _active_academic_year(actor)
                attendance.save(update_fields=["term", "academic_year"])
            event_time = attendance.clock_in_at
            message = f"{student_name} clocked in at {timezone.localtime(event_time).strftime('%I:%M %p').lstrip('0')}."
        else:
            if existing is not None:
                attendance = AttendanceRecord.objects.select_for_update().get(pk=existing.pk)
                if attendance.clock_out_at is not None:
                    raise AttendanceClockError(f"{student_name} has already clocked out today.")
            else:
                # allow_clock_out_without_clock_in: a clock-out with no
                # same-day clock-in record at all yet - create one outright
                # rather than updating a row that doesn't exist.
                attendance = AttendanceRecord.objects.create(
                    student=student_user,
                    date=attendance_date,
                    status=status_value,
                    class_group=getattr(student_profile, "current_class", None),
                    noted_by=actor,
                    tenant=tenant_obj,
                )
                attendance.term = _active_term(actor)
                attendance.academic_year = _active_academic_year(actor)
                attendance.save(update_fields=["term", "academic_year"])
            attendance.clock_out_at = now
            attendance.clock_out_latitude = location["latitude"]
            attendance.clock_out_longitude = location["longitude"]
            attendance.clock_out_accuracy_meters = location["accuracy"]
            attendance.clock_out_address = location["address"]
            attendance.clock_out_device_info = location["device_info"]
            attendance.clock_out_recorded_by = actor
            attendance.save(
                update_fields=[
                    "clock_out_at",
                    "clock_out_latitude",
                    "clock_out_longitude",
                    "clock_out_accuracy_meters",
                    "clock_out_address",
                    "clock_out_device_info",
                    "clock_out_recorded_by",
                    "updated_at",
                ]
            )
            event_time = attendance.clock_out_at
            message = f"{student_name} clocked out at {timezone.localtime(event_time).strftime('%I:%M %p').lstrip('0')}."

    _notify_parents_on_attendance(
        student_user,
        attendance.status,
        attendance_date,
        school_name,
        event=action,
        event_time=event_time,
        school=school,
    )
    return attendance, action, message


def _attendance_clock_payload(attendance):
    """Clock fields shared by every attendance response."""
    return {
        "clock_in_at": attendance.clock_in_at,
        "clock_out_at": attendance.clock_out_at,
        "clock_out_address": attendance.clock_out_address,
        "is_clocked_out": attendance.is_clocked_out,
        "hours_on_site": attendance.hours_on_site,
    }


def _attendance_sms_text(student_name, school_name, attendance_status, attendance_date, event, event_time):
    """The SMS a parent receives for one attendance event.

    Arrival and departure read as the plain facts a parent cares about - who,
    where, what time - rather than as a status change, because "marked present"
    tells a parent nothing about whether their child has left school yet.
    """
    date_str = attendance_date.strftime("%d/%m/%Y")
    place = f" at {school_name}" if school_name else ""
    if event in {ATTENDANCE_EVENT_CLOCK_IN, ATTENDANCE_EVENT_CLOCK_OUT} and event_time:
        time_str = timezone.localtime(event_time).strftime("%I:%M %p").lstrip("0")
        verb = "arrived at school" if event == ATTENDANCE_EVENT_CLOCK_IN else "left school"
        return f"{student_name} {verb}{place} at {time_str} on {date_str}. -SchoolDom"

    status_label = {"present": "present", "absent": "ABSENT", "late": "late"}.get(attendance_status, attendance_status)
    return f"{student_name} was marked {status_label} on {date_str}. -SchoolDom"


def _notify_parents_on_attendance(
    student_user,
    attendance_status,
    attendance_date,
    school_name,
    event=ATTENDANCE_EVENT_STATUS,
    event_time=None,
    school=None,
):
    """
    One SMS per attendance event, billed to the school's own SMS wallet and
    sent to the student's best guardian contact - see
    _send_wallet_billed_attendance_sms. Free only for a premium SchoolGate
    school, exactly like that plan's own gate terminal SMS (see
    rfid_attendance.views._send_gate_sms/_send_gate_sms_from_wallet).

    A parent's Kids Monitor subscription does not change this anymore: it
    used to make this same text free instead of wallet-billed, which left
    every web tap/scan endpoint (QR self-scan, ID-card scan, teacher
    clock-in/out and manual mark) not actually charging the wallet whenever
    the family happened to have Kids Monitor active - not what "attendance
    should charge a wallet SMS per student" was asking for. Kids Monitor
    still gates its own separate features; it just no longer decides whether
    this particular text is free.

    An "absent" status never sends anything - a product decision to stop
    the marked-absent text entirely (every other status/event still sends
    as before), covering every caller: the mark_absentees cron, manual
    teacher marking, and the shared clock helper.

    A backdated attendance_date (anything before today) never sends anything
    either - a teacher backfilling weeks/months of historical attendance one
    date at a time has no "live" event for the guardian to be told about, and
    doing so for an entire class's worth of old dates was flooding one
    family's shared number and tripping the SMS provider's own rate limit
    (see SMS_RATE_LIMIT_RETRY_DELAYS) for no real benefit to the parent.
    """
    if attendance_status == "absent":
        return
    if attendance_date < timezone.localdate():
        return
    try:
        student_profile = student_user.student_profile
    except Exception:
        return

    student_name = student_user.get_full_name() or student_user.email
    message = _attendance_sms_text(
        student_name, school_name, attendance_status, attendance_date, event, event_time
    )

    if school is not None:
        _send_wallet_billed_attendance_sms(school, student_profile, message)


def _send_wallet_billed_attendance_sms(school, student_profile, message):
    """Bills `school`'s own SMS wallet for one attendance notification to the
    student's best guardian contact - _notify_parents_on_attendance's only
    send path, called unconditionally (Kids Monitor coverage no longer
    matters here). Threaded and swallows a failed/locked/empty wallet
    for the same reason every other wallet-billed send in this codebase does:
    attendance must stay instant, and a school with no SMS credit left should
    just not get this one text, not have attendance itself fail.

    A premium SchoolGate school's termly fee already funds this text the same
    way it funds the gate terminal's own attendance SMS (see
    rfid_attendance.views._send_gate_sms) - charge_wallet=False still sends
    and logs the message without debiting the wallet, and require_balance=False
    alongside it means that school's wallet balance (which this text was never
    meant to draw from) can't block it either; it's funded by the subscription,
    not this per-message credit pool."""
    from finance.models import SmsMessageLog
    from finance.services import (
        InsufficientSmsCreditsError,
        SmsWalletLockedError,
        guardian_contacts_for_student,
        send_wallet_sms,
    )
    phone, _email = guardian_contacts_for_student(student_profile)
    if not phone:
        return

    charge_wallet = not (school.is_schoolgate and school.subscription_tier == "premium")

    def _send():
        try:
            send_wallet_sms(
                school, phone, message,
                category=SmsMessageLog.ATTENDANCE,
                narration="Attendance (web tap/scan)",
                charge_wallet=charge_wallet,
                require_balance=charge_wallet,
            )
        except (InsufficientSmsCreditsError, SmsWalletLockedError):
            pass

    threading.Thread(target=_send, daemon=True).start()


# Static dial-code map (ISO alpha-2 → calling code).  Covers all 249 UN-recognised
# countries; add or override entries here if a code needs correcting.
_DIAL_CODE_MAP = {
    "AC": "+247", "AD": "+376", "AE": "+971", "AF": "+93", "AG": "+1268",
    "AI": "+1264", "AL": "+355", "AM": "+374", "AO": "+244", "AQ": "+672",
    "AR": "+54", "AS": "+1684", "AT": "+43", "AU": "+61", "AW": "+297",
    "AX": "+358", "AZ": "+994", "BA": "+387", "BB": "+1246", "BD": "+880",
    "BE": "+32", "BF": "+226", "BG": "+359", "BH": "+973", "BI": "+257",
    "BJ": "+229", "BL": "+590", "BM": "+1441", "BN": "+673", "BO": "+591",
    "BQ": "+599", "BR": "+55", "BS": "+1242", "BT": "+975", "BW": "+267",
    "BY": "+375", "BZ": "+501", "CA": "+1", "CC": "+61", "CD": "+243",
    "CF": "+236", "CG": "+242", "CH": "+41", "CI": "+225", "CK": "+682",
    "CL": "+56", "CM": "+237", "CN": "+86", "CO": "+57", "CR": "+506",
    "CU": "+53", "CV": "+238", "CW": "+599", "CX": "+61", "CY": "+357",
    "CZ": "+420", "DE": "+49", "DJ": "+253", "DK": "+45", "DM": "+1767",
    "DO": "+1809", "DZ": "+213", "EC": "+593", "EE": "+372", "EG": "+20",
    "EH": "+212", "ER": "+291", "ES": "+34", "ET": "+251", "FI": "+358",
    "FJ": "+679", "FK": "+500", "FM": "+691", "FO": "+298", "FR": "+33",
    "GA": "+241", "GB": "+44", "GD": "+1473", "GE": "+995", "GF": "+594",
    "GG": "+44", "GH": "+233", "GI": "+350", "GL": "+299", "GM": "+220",
    "GN": "+224", "GP": "+590", "GQ": "+240", "GR": "+30", "GS": "+500",
    "GT": "+502", "GU": "+1671", "GW": "+245", "GY": "+592", "HK": "+852",
    "HN": "+504", "HR": "+385", "HT": "+509", "HU": "+36", "ID": "+62",
    "IE": "+353", "IL": "+972", "IM": "+44", "IN": "+91", "IO": "+246",
    "IQ": "+964", "IR": "+98", "IS": "+354", "IT": "+39", "JE": "+44",
    "JM": "+1876", "JO": "+962", "JP": "+81", "KE": "+254", "KG": "+996",
    "KH": "+855", "KI": "+686", "KM": "+269", "KN": "+1869", "KP": "+850",
    "KR": "+82", "KW": "+965", "KY": "+1345", "KZ": "+7", "LA": "+856",
    "LB": "+961", "LC": "+1758", "LI": "+423", "LK": "+94", "LR": "+231",
    "LS": "+266", "LT": "+370", "LU": "+352", "LV": "+371", "LY": "+218",
    "MA": "+212", "MC": "+377", "MD": "+373", "ME": "+382", "MF": "+590",
    "MG": "+261", "MH": "+692", "MK": "+389", "ML": "+223", "MM": "+95",
    "MN": "+976", "MO": "+853", "MP": "+1670", "MQ": "+596", "MR": "+222",
    "MS": "+1664", "MT": "+356", "MU": "+230", "MV": "+960", "MW": "+265",
    "MX": "+52", "MY": "+60", "MZ": "+258", "NA": "+264", "NC": "+687",
    "NE": "+227", "NF": "+672", "NG": "+234", "NI": "+505", "NL": "+31",
    "NO": "+47", "NP": "+977", "NR": "+674", "NU": "+683", "NZ": "+64",
    "OM": "+968", "PA": "+507", "PE": "+51", "PF": "+689", "PG": "+675",
    "PH": "+63", "PK": "+92", "PL": "+48", "PM": "+508", "PN": "+64",
    "PR": "+1787", "PS": "+970", "PT": "+351", "PW": "+680", "PY": "+595",
    "QA": "+974", "RE": "+262", "RO": "+40", "RS": "+381", "RU": "+7",
    "RW": "+250", "SA": "+966", "SB": "+677", "SC": "+248", "SD": "+249",
    "SE": "+46", "SG": "+65", "SH": "+290", "SI": "+386", "SJ": "+47",
    "SK": "+421", "SL": "+232", "SM": "+378", "SN": "+221", "SO": "+252",
    "SR": "+597", "SS": "+211", "ST": "+239", "SV": "+503", "SX": "+1721",
    "SY": "+963", "SZ": "+268", "TA": "+290", "TC": "+1649", "TD": "+235",
    "TG": "+228", "TH": "+66", "TJ": "+992", "TK": "+690", "TL": "+670",
    "TM": "+993", "TN": "+216", "TO": "+676", "TR": "+90", "TT": "+1868",
    "TV": "+688", "TW": "+886", "TZ": "+255", "UA": "+380", "UG": "+256",
    "US": "+1", "UY": "+598", "UZ": "+998", "VA": "+379", "VC": "+1784",
    "VE": "+58", "VG": "+1284", "VI": "+1340", "VN": "+84", "VU": "+678",
    "WF": "+681", "WS": "+685", "XK": "+383", "YE": "+967", "YT": "+262",
    "ZA": "+27", "ZM": "+260", "ZW": "+263",
}


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def countries_list(request):
    """Return all countries with name, ISO code, flag emoji, and dial code."""
    data = []
    for code, name in sorted(django_countries_list, key=lambda x: x[1]):
        flag = "".join(chr(0x1F1E0 + ord(c) - ord("A")) for c in code.upper())
        data.append({
            "code": code,
            "name": str(name),
            "flag": flag,
            "dial_code": _DIAL_CODE_MAP.get(code, ""),
        })
    return Response({"success": True, "countries": data})
