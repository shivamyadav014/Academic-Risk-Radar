from django.db import migrations
from django.db.models import Q


def create_unread_staff_notifications(apps, schema_editor):
    Message = apps.get_model('riskapp', 'Message')
    Notification = apps.get_model('riskapp', 'Notification')
    Student = apps.get_model('profiles', 'Student')
    database = schema_editor.connection.alias

    messages = Message.objects.using(database).filter(
        category='support_flags',
        read_at__isnull=True,
        sender__profile__role='hod',
        recipient__profile__role='mentor',
        related_content_type__app_label='profiles',
        related_content_type__model='student',
    ).order_by('pk')

    for message in messages.iterator():
        assigned_student = Student.objects.using(database).filter(
            pk=message.related_object_id,
            institution_id=message.institution_id,
        ).filter(
            Q(mentor__user_id=message.recipient_id)
            | Q(
                mentor_assignments__mentor__user_id=message.recipient_id,
                mentor_assignments__active=True,
            )
        ).exists()
        if not assigned_student:
            continue
        Notification.objects.using(database).get_or_create(
            user_id=message.recipient_id,
            kind='staff_update',
            inbox_message_id=message.pk,
            defaults={
                'title': message.subject,
                'message': message.body,
                'created_at': message.created_at,
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ('riskapp', '0008_alter_notification_kind'),
        ('profiles', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(
            create_unread_staff_notifications,
            migrations.RunPython.noop,
        ),
    ]
