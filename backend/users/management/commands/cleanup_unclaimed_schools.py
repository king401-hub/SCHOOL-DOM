"""Deactivate SchoolTenant rows whose sign-up never got past step one -
create-school (public, unauthenticated, hands out 50 free activation
credits) provisions a real tenant immediately, but the admin account only
gets created later by a separate /register/ call. Nothing used to expire a
tenant stuck in that half-finished state, so it stayed active, reachable,
and holding free credits indefinitely with no one able to log into it or be
contacted about it. See [[project-ghost-school-signup-gap]].

A BRANCH (users.branch_views.create_branch) is NOT a ghost even though it
also has no admin user of its own: all of a school's branches share one
admin login, switched between tenants by re-issuing that same admin's JWT
(see users.authentication.BranchAwareJWTAuthentication) rather than by
creating a separate User row per branch. A branch is only ever flagged here
for visibility, and is never deactivated regardless of age.

    python manage.py cleanup_unclaimed_schools
        Dry run: prints every active school with no admin/principal/
        superadmin user, created at least --days days ago, without
        deactivating anything. Each one is labelled "ghost" or "branch" -
        only "ghost" rows are ever (eventually) deactivated.

    python manage.py cleanup_unclaimed_schools --commit
        Does it for real (sets is_active=False on ghosts only - never
        deletes, and never touches a branch). Meant to run once a day via a
        real OS cron entry on the VPS rather than Celery beat (see
        [[project-no-celery-in-production]]), e.g.:
            30 3 * * * cd /root/SCHOOL-DOM && ./venv/bin/python manage.py cleanup_unclaimed_schools --commit >> /var/log/schooldom-cleanup-unclaimed-schools.log 2>&1

    python manage.py cleanup_unclaimed_schools --days 7 --commit
        Use a longer grace period than the 2-day default.
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import SchoolTenant

ADMIN_ROLES = ["school_admin", "school_superadmin", "principal"]


def is_branch(school):
    """True for a branch of another tenant sharing its admin's login - see
    users.branch_views.create_branch, which is the only place branch_label
    is ever set, always alongside school_group."""
    return bool(school.school_group_id and school.branch_label)


class Command(BaseCommand):
    help = "Deactivate (never delete) active ghost schools with no admin user, past a grace period - branches are flagged but never touched (dry run unless --commit is given)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days", type=int, default=2,
            help="Only act on schools created at least this many days ago. Default 2.",
        )
        parser.add_argument(
            "--commit", action="store_true",
            help="Actually deactivate the matching ghost schools. Without this it only prints what would happen.",
        )

    def handle(self, *args, **options):
        days = options["days"]
        cutoff = timezone.now().date() - timezone.timedelta(days=days)

        candidates = (
            SchoolTenant.objects.filter(is_active=True, created_on__lte=cutoff)
            .exclude(users__role__in=ADMIN_ROLES)
            .select_related("school_group")
            .order_by("created_on")
        )

        if not candidates:
            self.stdout.write(f"No unclaimed school older than {days} day(s).")
            return

        for school in candidates:
            label = f"{school.name!r} [schema={school.schema_name}] email={school.email!r} created={school.created_on}"
            if is_branch(school):
                branch_name = school.branch_label or school.name
                self.stdout.write(
                    f'Skipped (branch "{branch_name}" of school_group={school.school_group_id}, shares its admin\'s login - never a ghost): {label}'
                )
                continue
            if options["commit"]:
                school.is_active = False
                school.save(update_fields=["is_active"])
                self.stdout.write(self.style.WARNING(f"Deactivated (ghost): {label}"))
            else:
                self.stdout.write(f"Would deactivate (ghost): {label}")

        if not options["commit"]:
            self.stdout.write(self.style.WARNING("\nDry run - nothing was deactivated. Add --commit to run for real."))
