# Generated migration for BUG-02 fix
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0009_province_aliases_regency_aliases'),
    ]

    operations = [
        migrations.AddField(
            model_name='analystprofile',
            name='project',
            field=models.ForeignKey(
                'core.Project',
                on_delete=models.CASCADE,
                null=True,
                blank=True,
                related_name='analysts',
            ),
        ),
    ]
