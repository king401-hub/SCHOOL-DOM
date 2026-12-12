"""Periodic Celery tasks for school compliance reminders and suspensions."""
from celery import shared_task
from celery.utils.log import get_task_logger

logger = get_task_logger(__name__)

# (days since signup, reminder stage) — stage is stored on the school so a re-run
# the same day (or a late run) doesn't resend a reminder already sent.
REMINDER_MILESTONES = [(7, 1), (14, 2), (21, 3), (28, 4)]
SUSPENSION_DAYS = 30


@shared_task
def send_compliance_reminders():
    """
    Daily check: nudge schools that haven't finished their compliance documents,
    and suspend sign-in for any that hit the 30-day deadline without completing them.
    Schools that have submitted (or been approved) are excluded — the clock is only
    about getting the documents in, not about how long review takes.
    """
    from django.conf import settings
    from django.core.mail import send_mail
    from django.utils import timezone

    from core.models import SchoolTenant
    from users.models import User

    now = timezone.now()
    support_email = str(getattr(settings, "SCHOOLDOM_SUPPORT_EMAIL", "") or "support@schooldom.academy").strip()
    reminders_sent = 0
    suspended = 0
    skipped_no_recipient = 0

    schools = SchoolTenant.objects.filter(is_active=True, compliance_status__in=["not_submitted", "rejected"])
    for school in schools:
        director = (
            User.objects.filter(tenant=school, role__in=["school_admin", "principal", "school_superadmin"])
            .order_by("created_at")
            .first()
        )
        recipient = (director.email if director else "") or school.email or ""
        if not recipient:
            skipped_no_recipient += 1
            continue

        days = (now - school.compliance_deadline_reference()).days

        if days >= SUSPENSION_DAYS:
            school.is_active = False
            school.compliance_suspended_at = now
            school.save(update_fields=["is_active", "compliance_suspended_at"])
            try:
                send_mail(
                    "Your SchoolDom account has been suspended",
                    (
                        f"Hello,\n\nYour school ({school.name}) has not completed its compliance documents "
                        f"{SUSPENSION_DAYS} days after signing up, so sign-in for your school has been suspended.\n\n"
                        "Please contact support@schooldom.academy to resolve this and regain access."
                    ),
                    settings.DEFAULT_FROM_EMAIL,
                    [recipient],
                    fail_silently=True,
                )
                send_mail(
                    f"School suspended for missing compliance documents: {school.name}",
                    f"{school.name} ({school.schema_name}) was auto-suspended after {SUSPENSION_DAYS} days without completing compliance documents.",
                    settings.DEFAULT_FROM_EMAIL,
                    [support_email],
                    fail_silently=True,
                )
            except Exception:
                logger.warning("Suspension email failed for school %s.", school.schema_name, exc_info=True)
            suspended += 1
            continue

        stage_due = 0
        for milestone_days, stage in REMINDER_MILESTONES:
            if days >= milestone_days:
                stage_due = stage
        if stage_due and school.compliance_reminder_stage < stage_due:
            days_left = max(SUSPENSION_DAYS - days, 0)
            try:
                send_mail(
                    "Action required: complete your SchoolDom compliance documents",
                    (
                        f"Hello,\n\nYour school ({school.name}) still needs to upload its compliance documents "
                        "(CAC certificate, school entrance photo, proof of address, and the director's ID/address/passport photo) "
                        "in School Settings.\n\n"
                        f"You have {days_left} day(s) left before sign-in for your school is suspended.\n\n"
                        "Log in and open Settings to finish this."
                    ),
                    settings.DEFAULT_FROM_EMAIL,
                    [recipient],
                    fail_silently=True,
                )
            except Exception:
                logger.warning("Compliance reminder email failed for school %s.", school.schema_name, exc_info=True)

            # In-app companion to the email, for whoever logs in before they
            # check their inbox - one per admin account, not just the
            # director, so the reminder shows up for anyone managing the school.
            from notifications.models import Notification

            for admin in User.objects.filter(tenant=school, role__in=["school_admin", "principal", "school_superadmin"], is_active=True):
                try:
                    Notification.objects.create(
                        tenant=school,
                        user=admin,
                        title="Compliance documents needed",
                        message=f"{days_left} day(s) left to submit your school's compliance documents before sign-in is suspended.",
                        notification_type="reminder",
                        priority=3,
                        channel="in_app",
                        event_type="compliance_reminder",
                        action_text="Open Settings",
                        deep_link="/settings",
                        is_delivered=True,
                        delivered_at=now,
                    )
                except Exception:
                    logger.warning("Compliance in-app notification failed for school %s.", school.schema_name, exc_info=True)

            school.compliance_reminder_stage = stage_due
            school.save(update_fields=["compliance_reminder_stage"])
            reminders_sent += 1

    return {"reminders_sent": reminders_sent, "suspended": suspended, "skipped_no_recipient": skipped_no_recipient}


# Folded into "absent" rather than given their own bucket: a student/staff
# member excused, on a half day (staff only), or never marked at all for the
# day. Matches the 3-bucket present/absent/late report that was asked for -
# see admin_attendance_summary (users/app_views.py) and
# staff_attendance_day_summary (hr/views.py) for the 4/5-bucket detailed
# version this intentionally simplifies.
ATTENDANCE_REPORT_ADMIN_ROLES = ("school_admin", "principal")


def send_daily_attendance_report(*, school_code="", today=None, dry_run=False, override_phone=""):
    """Send each school's admin(s) an SMS (settings.DAILY_ATTENDANCE_REPORT_CHANNEL,
    "whatsapp" to go back) summary of today's student and
    staff attendance - present/absent/late counts, plus a clock-in/clock-out
    line for every teacher (the only population with real scan timestamps -
    see the module docstring in attendance_analytics/services.py) and a
    present/absent/late line for every other staff member.

    Sent via send_whatsapp_message, which uses Bahasha when it's configured
    (as it is in production) and only falls back to Termii when it isn't.
    No template is passed, so this is a free-form message - it only goes
    through for an admin whose 24-hour customer-service window is currently
    open (i.e. they've messaged the school's WhatsApp number recently);
    otherwise Bahasha rejects it and that admin's row comes back "failed:
    Customer service window is closed...". An approved template removes that
    limitation (see finance/docs/whatsapp-bahasha.md) - pass it as
    template={...} here once one exists for this report. The recipient is
    each admin's own User.phone - there is no separate "admin WhatsApp
    number" setting.

    Runs once daily via cron, not Celery - see [[project-no-celery-in-production]].

    override_phone sends/previews the message to that one number instead of
    every school_admin/principal's own phone - for manually testing content
    against a number you actually control, without touching anyone's real
    settings. Only makes sense combined with school_code (one school).
    """
    from django.conf import settings as django_settings
    from django.utils import timezone

    from academic.models import AttendanceRecord
    from attendance.models import TeacherAttendance
    from attendance_analytics.services import is_late_arrival
    from finance.services import _kudisms_accepted, send_kudisms, send_whatsapp_message
    from hr.models import StaffAttendance, StaffProfile
    from rfid_attendance.services import _school_localtime
    from rfid_attendance.views import get_or_create_gate_settings
    from users.models import User

    from core.models import SchoolTenant

    report_date = today or timezone.localdate()
    channel = str(getattr(django_settings, "DAILY_ATTENDANCE_REPORT_CHANNEL", "sms")).strip().lower()
    override_phone = override_phone.strip()
    # K-12 schools only (the default type); Non K-12 schools don't get this report.
    schools = SchoolTenant.objects.filter(is_active=True, school_type=SchoolTenant.K12)
    if school_code:
        schools = schools.filter(schema_name__iexact=school_code)

    results = {}
    for school in schools:
        total_students = User.objects.filter(tenant=school, role="student", is_active=True).count()
        student_qs = AttendanceRecord.objects.filter(student__tenant=school, date=report_date)
        students_present = student_qs.filter(status="present").count()
        students_late = student_qs.filter(status="late").count()
        students_absent = max(total_students - students_present - students_late, 0)

        total_staff = StaffProfile.objects.filter(tenant=school).exclude(employment_status=StaffProfile.EXITED).count()
        staff_qs = StaffAttendance.objects.filter(staff__tenant=school, date=report_date)
        staff_present = staff_qs.filter(status=StaffAttendance.PRESENT).count()
        staff_late = staff_qs.filter(status=StaffAttendance.LATE).count()
        staff_absent = max(total_staff - staff_present - staff_late, 0)

        teachers = list(User.objects.filter(tenant=school, role="teacher", is_active=True))

        if total_students == 0 and total_staff == 0 and not teachers:
            continue

        message = (
            f"{school.name}\n"
            f"Attendance report - {report_date.strftime('%d %b %Y')}\n\n"
            f"Students ({total_students})\n"
            f"Present: {students_present}\n"
            f"Absent: {students_absent}\n"
            f"Late: {students_late}\n\n"
            f"Staff ({total_staff})\n"
            f"Present: {staff_present}\n"
            f"Absent: {staff_absent}\n"
            f"Late: {staff_late}"
        )

        # Teachers are the only population with real clock timestamps (gate/
        # facial-recognition scans land in attendance.TeacherAttendance, not
        # hr.StaffAttendance - see attendance_analytics/services.py's module
        # docstring). Every other staff member only ever has a manually-set
        # status with no reliable time, so they get a status line instead of
        # a fabricated clock-in/out.
        if teachers:
            gate_settings = get_or_create_gate_settings(school)
            attendance_by_teacher_id = {
                row.teacher_id: row
                for row in TeacherAttendance.objects.filter(tenant=school, attendance_date=report_date, teacher_id__in=[t.id for t in teachers])
            }
            teacher_lines = []
            for teacher in teachers:
                name = teacher.get_full_name() or teacher.email
                record = attendance_by_teacher_id.get(teacher.id)
                if not record:
                    teacher_lines.append(f"{name}: Absent")
                    continue
                clock_in = _school_localtime(school, record.check_in_time).strftime("%I:%M %p").lstrip("0")
                clock_out = (
                    _school_localtime(school, record.check_out_time).strftime("%I:%M %p").lstrip("0")
                    if record.check_out_time else "not yet clocked out"
                )
                late_tag = " (late)" if is_late_arrival(school, record.check_in_time, gate_settings) else ""
                teacher_lines.append(f"{name}{late_tag}: {clock_in} - {clock_out}")
            message += "\n\nTeaching staff clock-in/out:\n" + "\n".join(teacher_lines)

        # Everyone counted in the Staff totals above, except whoever already
        # appeared in the teaching clock-in/out list (matched by their linked
        # User account) - so every staff member shows up exactly once and the
        # two sections together always add back up to "Staff (total X)".
        status_labels = dict(StaffAttendance.STATUS_CHOICES)
        teacher_user_ids = {t.id for t in teachers}
        other_staff = list(
            StaffProfile.objects.filter(tenant=school).exclude(employment_status=StaffProfile.EXITED).exclude(user_id__in=teacher_user_ids)
        )
        if other_staff:
            status_by_staff_id = {row.staff_id: row.status for row in staff_qs}
            other_lines = [
                f"{staff.full_name}: {status_labels.get(status_by_staff_id.get(staff.id), 'Absent')}"
                for staff in other_staff
            ]
            message += "\n\nOther staff:\n" + "\n".join(other_lines)

        # This message is always business-initiated (sent on a schedule, not
        # in reply to anything), so WhatsApp requires an approved template for
        # it regardless of whether a given admin's 24-hour window happens to
        # be open. One body variable carries the whole report text, so this
        # template never needs re-approval as the report's own content
        # changes. Blank setting = plain free-form text (today's behavior,
        # window-dependent) until a template is approved.
        template_name = getattr(django_settings, "BAHASHA_DAILY_REPORT_TEMPLATE", "")
        template = (
            {
                "name": template_name,
                "language": getattr(django_settings, "BAHASHA_DAILY_REPORT_TEMPLATE_LANGUAGE", "en_US"),
                "variables": {"body": {"1": message}},
            }
            if template_name else None
        )
        send_kwargs = {"template": template} if template else {}

        # SMS is one 160-character text (send_kudisms cuts anything longer),
        # so it carries only the headline counts; the per-teacher clock
        # lines stay WhatsApp-only.
        sms_text = (
            f"{school.name[:40]}\n"
            f"Daily attendance report\n"
            f"Staffs {staff_present + staff_late}/{total_staff} present\n"
            f"Students {students_present + students_late}/{total_students} present"
        )

        def deliver(phone):
            if channel == "whatsapp":
                return send_whatsapp_message(phone, message, **send_kwargs)
            try:
                result = send_kudisms(phone, sms_text)
            except Exception as exc:  # a provider hiccup must not stop the other admins' rows
                return {"status": "error", "reason": str(exc)}
            accepted, reason = _kudisms_accepted(result)
            return {"status": "success"} if accepted else {"status": "error", "reason": reason}

        rows = []
        if override_phone:
            if dry_run:
                rows.append({"admin": None, "outcome": "dry_run", "phone": override_phone})
            else:
                try:
                    send_result = deliver(override_phone)
                except RuntimeError as exc:
                    rows.append({"admin": None, "outcome": f"failed: {exc}", "phone": override_phone})
                else:
                    if send_result.get("status") == "success":
                        rows.append({"admin": None, "outcome": "sent", "phone": override_phone})
                    else:
                        rows.append({"admin": None, "outcome": f"failed: {send_result.get('reason', 'unknown error')}", "phone": override_phone})
        else:
            for admin in User.objects.filter(tenant=school, role__in=ATTENDANCE_REPORT_ADMIN_ROLES, is_active=True):
                phone = (admin.phone or "").strip()
                if not phone:
                    rows.append({"admin": admin, "outcome": "skipped_no_phone"})
                    continue
                if dry_run:
                    rows.append({"admin": admin, "outcome": "dry_run", "phone": phone})
                    continue
                try:
                    send_result = deliver(phone)
                except RuntimeError as exc:
                    rows.append({"admin": admin, "outcome": f"failed: {exc}", "phone": phone})
                    continue
                if send_result.get("status") == "success":
                    rows.append({"admin": admin, "outcome": "sent", "phone": phone})
                else:
                    rows.append({"admin": admin, "outcome": f"failed: {send_result.get('reason', 'unknown error')}", "phone": phone})

        results[school.schema_name] = {
            "message": message if channel == "whatsapp" else sms_text,
            "students": {"total": total_students, "present": students_present, "absent": students_absent, "late": students_late},
            "staff": {"total": total_staff, "present": staff_present, "absent": staff_absent, "late": staff_late},
            "rows": rows,
        }

    return results
