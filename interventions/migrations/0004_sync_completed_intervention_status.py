from django.db import migrations


def mark_recorded_follow_ups_completed(apps, schema_editor):
    Intervention = apps.get_model('interventions', 'Intervention')
    Intervention.objects.using(schema_editor.connection.alias).filter(
        followed_up_at__isnull=False,
    ).exclude(status='completed').update(status='completed')


class Migration(migrations.Migration):
    dependencies = [
        ('interventions', '0003_intervention_structured_details'),
    ]

    operations = [
        migrations.RunPython(
            mark_recorded_follow_ups_completed,
            migrations.RunPython.noop,
        ),
    ]
