from django.conf import settings
from django.db import migrations


ROLE_GROUPS = {
    'student': 'Student',
    'instructor': 'Instructor',
    'mentor': 'Mentor',
    'hod': 'HoD',
    'dean': 'Dean',
    'admin': 'SysAdmin',
}


def create_role_groups(apps, schema_editor):
    database = schema_editor.connection.alias
    Group = apps.get_model('auth', 'Group')
    UserProfile = apps.get_model('profiles', 'UserProfile')
    User = apps.get_model(*settings.AUTH_USER_MODEL.split('.'))
    through = User.groups.through

    group_ids = {}
    for role, name in ROLE_GROUPS.items():
        group, _ = Group.objects.using(database).get_or_create(name=name)
        group_ids[role] = group.pk

    canonical_ids = list(group_ids.values())
    for profile in UserProfile.objects.using(database).iterator():
        expected_group_id = group_ids.get(profile.role)
        if expected_group_id is None:
            continue
        through.objects.using(database).filter(
            user_id=profile.user_id,
            group_id__in=canonical_ids,
        ).exclude(group_id=expected_group_id).delete()
        through.objects.using(database).get_or_create(
            user_id=profile.user_id,
            group_id=expected_group_id,
        )


class Migration(migrations.Migration):
    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('governance', '0001_initial'),
        ('profiles', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(create_role_groups, migrations.RunPython.noop),
    ]
