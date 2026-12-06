"""Set up a face-gate terminal from the shell until there is a screen for it.

    manage.py facegate register --school <schema_name> --device <dev_id> [--label "Main gate"]
    manage.py facegate enroll   --device <dev_id> (--all | --class "JSS 1" | --student <student_id> ...)
    manage.py facegate list     --device <dev_id>
    manage.py facegate push     --device <dev_id>   (send names still waiting / failed)
    manage.py facegate synctime --device <dev_id>
    manage.py facegate schools
    manage.py facegate classes  --school <schema_name>

`list` prints each person's device number. On an FK-protocol terminal,
enrolling also pushes each name + number to the terminal, so the operator
just picks the person there and captures their face / palm / finger.
"""
from django.core.management.base import BaseCommand, CommandError

from core.models import SchoolTenant
from facegate.models import FaceGateDevice
from facegate import fk_commands
from facegate.models import FaceGateEnrollment
from facegate.services import enroll_user_on_device
from users.models import StudentProfile


class Command(BaseCommand):
    help = "Register a face-gate device, enrol students on it, and list device numbers."

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)

        sub.add_parser("schools", help="List schools and their schema names.")

        cls = sub.add_parser("classes", help="List a school's classes and student counts.")
        cls.add_argument("--school", required=True, help="School schema_name.")

        reg = sub.add_parser("register", help="Register a device to a school.")
        reg.add_argument("--school", required=True, help="School schema_name (see: facegate schools).")
        reg.add_argument("--device", required=True, help="The device's dev_id / serial.")
        reg.add_argument("--label", default="", help="A name, e.g. 'Main gate'.")

        enr = sub.add_parser("enroll", help="Allocate device numbers to students.")
        enr.add_argument("--device", required=True)
        group = enr.add_mutually_exclusive_group(required=True)
        group.add_argument("--all", action="store_true", help="Every student in the school.")
        group.add_argument("--class", dest="class_name", help="Students whose class name matches (case-insensitive).")
        group.add_argument("--student", nargs="+", help="One or more student IDs or admission numbers.")

        lst = sub.add_parser("list", help="Show who is on the device and their device numbers.")
        lst.add_argument("--device", required=True)

        push = sub.add_parser("push", help="Queue names that never reached the terminal (FK only).")
        push.add_argument("--device", required=True)
        push.add_argument(
            "--photos", action="store_true",
            help="Also send profile pictures for everyone not yet captured (experimental).",
        )

        sync = sub.add_parser("synctime", help="Set the terminal's clock from the server (FK only).")
        sync.add_argument("--device", required=True)

    def handle(self, *args, **options):
        getattr(self, f"_{options['action']}")(options)

    def _device(self, dev_id):
        device = FaceGateDevice.objects.select_related("tenant").filter(device_id=dev_id).first()
        if device is None:
            raise CommandError(f"Device {dev_id} is not registered. Run: facegate register --school ... --device {dev_id}")
        return device

    def _schools(self, options):
        for school in SchoolTenant.objects.order_by("name"):
            self.stdout.write(f"{school.schema_name:30} {school.name}")

    def _class_counts(self, school):
        from django.db.models import Count

        return (
            StudentProfile.objects.filter(user__tenant=school)
            .values("current_class__name")
            .annotate(total=Count("id"))
            .order_by("current_class__name")
        )

    def _classes(self, options):
        school = SchoolTenant.objects.filter(schema_name=options["school"]).first()
        if school is None:
            raise CommandError(f"No school with schema_name {options['school']!r}. Run: facegate schools")
        for row in self._class_counts(school):
            self.stdout.write(f"{row['total']:>5}  {row['current_class__name'] or '(no class)'}")

    def _register(self, options):
        school = SchoolTenant.objects.filter(schema_name=options["school"]).first()
        if school is None:
            raise CommandError(f"No school with schema_name {options['school']!r}. Run: facegate schools")
        dev_id = options["device"].strip()
        other = FaceGateDevice.objects.filter(device_id=dev_id).exclude(tenant=school).first()
        if other:
            raise CommandError(f"Device {dev_id} is already registered to {other.tenant.name}.")
        device, created = FaceGateDevice.objects.get_or_create(
            tenant=school, device_id=dev_id, defaults={"label": options["label"]},
        )
        if not created and options["label"]:
            FaceGateDevice.objects.filter(pk=device.pk).update(label=options["label"])
        if not device.is_active:
            FaceGateDevice.objects.filter(pk=device.pk).update(is_active=True)
        verb = "Registered" if created else "Already registered"
        self.stdout.write(self.style.SUCCESS(f"{verb}: {dev_id} -> {school.name}"))

    def _enroll(self, options):
        device = self._device(options["device"])
        students = StudentProfile.objects.filter(user__tenant=device.tenant).select_related("user", "current_class")
        if options["class_name"]:
            students = students.filter(current_class__name__iexact=options["class_name"].strip())
        elif options["student"]:
            wanted = [s.strip() for s in options["student"]]
            students = students.filter(student_id__in=wanted) | students.filter(admission_number__in=wanted)
        students = students.order_by("current_class__name", "user__last_name", "user__first_name")

        count = 0
        for student in students:
            enroll_user_on_device(device, student.user)
            count += 1
        if not count:
            names = [r["current_class__name"] or "(no class)" for r in self._class_counts(device.tenant)]
            raise CommandError(
                "No matching students found in this school. Classes it has: "
                + (", ".join(f'"{n}"' for n in names) or "none - no students at all")
            )
        self.stdout.write(self.style.SUCCESS(f"{count} student(s) are on {device.device_id}. Device numbers:"))
        self._list({"device": device.device_id})

    def _push(self, options):
        device = self._device(options["device"])
        queued = 0
        if options["photos"]:
            sent = {"synced": 0, "no_photo": 0, "waiting": 0}
            for enrollment in device.enrollments.select_related("user", "device"):
                result = fk_commands.queue_photo_push(enrollment)
                if isinstance(result, str):
                    sent[result] = sent.get(result, 0) + 1
                else:
                    queued += 1
            self.stdout.write(self.style.SUCCESS(
                f"{queued} photo(s) queued; skipped: {sent['no_photo']} without a picture, "
                f"{sent['synced']} already captured, {sent['waiting']} already waiting."
            ))
            return
        rows = device.enrollments.filter(
            status__in=[FaceGateEnrollment.STATUS_PENDING_ADD, FaceGateEnrollment.STATUS_FAILED],
        ).select_related("user", "device")
        for enrollment in rows:
            if enrollment.status == FaceGateEnrollment.STATUS_FAILED:
                command = fk_commands.retry_user_push(enrollment)
            else:
                command = fk_commands.queue_user_push(enrollment)
            queued += 1 if command else 0
        self.stdout.write(self.style.SUCCESS(f"{queued} name(s) queued; the terminal takes them on its next polls."))

    def _synctime(self, options):
        device = self._device(options["device"])
        queued = fk_commands.queue_set_time(device, force=True)
        self.stdout.write(self.style.SUCCESS("Clock sync queued." if queued else "A clock sync is already waiting."))

    def _list(self, options):
        device = self._device(options["device"])
        rows = device.enrollments.select_related("user", "user__student_profile", "user__student_profile__current_class")
        rows = rows.order_by("device_employee_number")
        self.stdout.write(f"{'No.':>5}  {'Status':12} {'Class':14} {'Captured':14} Name")
        for row in rows:
            profile = getattr(row.user, "student_profile", None)
            klass = getattr(getattr(profile, "current_class", None), "name", "") if profile else ""
            name = row.user.get_full_name() or row.user.email
            captured = (row.biometrics or "-")[:14]
            self.stdout.write(f"{row.device_employee_number:>5}  {row.status:12} {klass[:14]:14} {captured:14} {name}")
