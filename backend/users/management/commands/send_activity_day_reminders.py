from django.core.management.base import BaseCommand

from core.models import SchoolTenant
from users.app_views import send_activity_day_parent_reminders


class Command(BaseCommand):
    help = "Text parents about any school activity whose date (or date range) covers today."

    def handle(self, *args, **options):
        schools = SchoolTenant.objects.filter(is_active=True)
        for school in schools:
            sent = send_activity_day_parent_reminders(school)
            if sent:
                self.stdout.write(f"{school.schema_name}: sent={sent}")
