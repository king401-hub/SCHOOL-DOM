from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0043_smsmessagelog_activity_category"),
    ]

    operations = [
        migrations.AlterField(
            model_name="smsmessagelog",
            name="category",
            field=models.CharField(
                choices=[
                    ("attendance", "Attendance"),
                    ("fee_reminder", "Fee Reminder"),
                    ("results", "Results"),
                    ("otp", "OTP"),
                    ("parent_alert", "Parent Alert"),
                    ("teacher_notice", "Teacher Notice"),
                    ("bulk", "Bulk Message"),
                    ("receipt", "Payment Receipt"),
                    ("activity", "School Activity"),
                    ("birthday", "Student Birthday"),
                    ("other", "Other"),
                ],
                default="other",
                max_length=20,
            ),
        ),
    ]
