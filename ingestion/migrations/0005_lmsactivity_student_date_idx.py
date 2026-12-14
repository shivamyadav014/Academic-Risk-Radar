from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ingestion', '0004_assignmentsubmission_assign_student_due_idx'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='lmsactivity',
            index=models.Index(fields=['student', 'activity_date'], name='lms_student_date_idx'),
        ),
    ]
