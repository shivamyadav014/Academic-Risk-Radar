from django.contrib.auth.models import Group
from django.db.models.signals import post_save
from django.dispatch import receiver

from profiles.models import UserProfile

from .permissions import ROLE_NAMES, role_group_name


@receiver(post_save, sender=UserProfile)
def synchronize_profile_role_group(sender, instance, raw=False, **kwargs):
    if raw:
        return
    role_group = role_group_name(instance.role)
    role_group_names = set(ROLE_NAMES.values())
    groups = Group.objects.filter(name__in=role_group_names)
    if role_group is None:
        instance.user.groups.remove(*groups)
        return
    group, _ = Group.objects.get_or_create(name=role_group)
    instance.user.groups.remove(*groups.exclude(pk=group.pk))
    instance.user.groups.add(group)
