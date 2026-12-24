from django.core.management.base import BaseCommand

from core.models import SchoolTenant
from users.app_views import send_student_birthday_sms


class Command(BaseCommand):
    help = "Text guardians a happy-birthday message for any student whose birthday is today, while a term is active."

    def handle(self, *args, **options):
        schools = SchoolTenant.objects.filter(is_active=True)
        for school in schools:
            sent = send_student_birthday_sms(school)
            if sent:
                self.stdout.write(f"{school.schema_name}: sent={sent}")
