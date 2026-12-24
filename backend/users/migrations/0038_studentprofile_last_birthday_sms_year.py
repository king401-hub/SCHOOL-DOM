from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0037_studentprofile_unified_subjects'),
    ]

    operations = [
        migrations.AddField(
            model_name='studentprofile',
            name='last_birthday_sms_year',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
