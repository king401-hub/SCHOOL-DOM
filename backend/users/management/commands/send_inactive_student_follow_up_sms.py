from django.core.management.base import BaseCommand

from core.models import SchoolTenant
from users.app_views import send_automatic_inactivity_follow_up_sms


class Command(BaseCommand):
    help = "Text guardians of students inactive for INACTIVITY_FOLLOW_UP_SMS_DAYS who haven't been suspended."

    def handle(self, *args, **options):
        schools = SchoolTenant.objects.filter(is_active=True)
        for school in schools:
            sent = send_automatic_inactivity_follow_up_sms(school)
            if sent:
                self.stdout.write(f"{school.schema_name}: sent={sent}")
