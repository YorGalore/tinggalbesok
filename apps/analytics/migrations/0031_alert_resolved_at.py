# Generated migration for BUG-01 fix
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('analytics', '0030_alert_transition'),
    ]

    operations = [
        migrations.AddField(
            model_name='alert',
            name='resolved_at',
            field=models.DateTimeField(
                null=True,
                blank=True,
                db_index=True,
            ),
        ),
    ]
