"""Send (or preview) the daily WhatsApp attendance report to each school's
admin(s), without needing Celery.

    python manage.py send_daily_attendance_report
        Dry run: prints who would be messaged, and with what, for every
        active school. Sends nothing.

    python manage.py send_daily_attendance_report --commit
        Sends it for real, to every active school. Meant to be wired to a
        real OS cron entry on the VPS (crontab -e: 0 17 * * * cd
        /root/SCHOOL-DOM && ./venv/bin/python manage.py
        send_daily_attendance_report --commit) rather than relying on
        Celery beat - see [[project-no-celery-in-production]].

--school limits either mode to one school's code (its schema_name).
Weekends are skipped on a plain --commit run.
--date overrides which day's attendance to report (default: today) - useful
for testing against, or re-sending, a day that already has real data.
--show-message prints the exact WhatsApp text for each school (teacher
clock-in/out lines and all) instead of just the counts summary - use this
to review the message before trusting --commit, e.g. with --school.
--phone sends/previews to that one number instead of each school_admin's
own phone - for testing against a number you control without touching any
admin's real phone setting. Only makes sense together with --school.
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_date

from core.tasks import send_daily_attendance_report


class Command(BaseCommand):
    help = "Preview or send the daily WhatsApp attendance report to each school's admin(s) (dry run unless --commit is given)."

    def add_arguments(self, parser):
        parser.add_argument("--school", default="", help="Limit to one school's code (its schema_name). Every active school if omitted.")
        parser.add_argument("--date", default="", help="YYYY-MM-DD to report on. Defaults to today.")
        parser.add_argument("--commit", action="store_true", help="Actually send the WhatsApp message. Without this it only prints what would be sent.")
        parser.add_argument("--show-message", action="store_true", help="Print the exact WhatsApp message text for each school, not just the counts summary.")
        parser.add_argument("--phone", default="", help="Send/preview to this one number instead of each school_admin's own phone. Use with --school.")

    def handle(self, *args, **options):
        report_date = None
        if options["date"]:
            report_date = parse_date(options["date"])
            if not report_date:
                raise CommandError(f"--date {options['date']!r} is not a valid YYYY-MM-DD date.")

        # The scheduled run (--commit, no --date/--school/--phone) is silent on
        # Saturdays and Sundays; any explicit target or a dry run still works.
        if options["commit"] and not (options["date"] or options["school"] or options["phone"]):
            from django.utils import timezone

            if timezone.localdate().weekday() >= 5:
                self.stdout.write("Weekend - no attendance report sent.")
                return

        results = send_daily_attendance_report(
            school_code=options["school"].strip(), today=report_date, dry_run=not options["commit"],
            override_phone=options["phone"].strip(),
        )
        if not results:
            self.stdout.write(
                f'No active school matches "{options["school"]}", or it has no students or staff.' if options["school"]
                else "No active schools with any students or staff."
            )
            return

        for schema_name, result in results.items():
            s, st = result["students"], result["staff"]
            self.stdout.write(
                f"\n{schema_name}: students present={s['present']} absent={s['absent']} late={s['late']} "
                f"(of {s['total']}) | staff present={st['present']} absent={st['absent']} late={st['late']} (of {st['total']})"
            )
            if options["show_message"]:
                self.stdout.write("  --- message ---")
                for line in result["message"].splitlines():
                    self.stdout.write(f"  {line}")
                self.stdout.write("  ---------------")
            for row in result["rows"]:
                name = (row["admin"].get_full_name() or row["admin"].email) if row["admin"] else "test number"
                if row["outcome"] == "dry_run":
                    self.stdout.write(f"  {name} ({row['phone']}): would send")
                elif row["outcome"] == "sent":
                    self.stdout.write(f"  {name}: sent to {row['phone']}")
                elif row["outcome"] == "skipped_no_phone":
                    self.stdout.write(self.style.WARNING(f"  {name}: no phone number on file"))
                else:
                    self.stderr.write(self.style.ERROR(f"  {name}: {row['outcome']}"))

        if not options["commit"]:
            self.stdout.write(self.style.WARNING("\nDry run - nothing was sent. Add --commit to send for real."))
