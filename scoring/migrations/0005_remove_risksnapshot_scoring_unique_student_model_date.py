from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('scoring', '0004_alter_risksnapshot_model_version_and_more'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='risksnapshot',
            name='scoring_unique_student_model_date',
        ),
    ]
