"""Group-backed authorization and institution-scoped querysets."""

from __future__ import annotations

from functools import wraps

from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db.models import Q, QuerySet
from django.http import JsonResponse

from profiles.models import UserProfile

ROLE_NAMES = {
    'student': 'Student',
    'instructor': 'Instructor',
    'mentor': 'Mentor',
    'hod': 'HoD',
    'dean': 'Dean',
    'admin': 'SysAdmin',
    'sysadmin': 'SysAdmin',
}
STUDENT_RELATED_MODELS = {
    'alert',
    'assessmentrecord',
    'assignmentsubmission',
    'attendancerecord',
    'intervention',
    'lmsactivity',
    'risksnapshot',
}
SYSADMIN_MODELS = {
    'auditentry',
    'dataimportlog',
    'notificationtemplate',
    'riskmodelversion',
}


def _role_key(role: str | None) -> str:
    return 'admin' if role == 'sysadmin' else role or ''


def role_group_name(role: str | None) -> str | None:
    return ROLE_NAMES.get(_role_key(role))


def _profile(user):
    if not getattr(user, 'is_authenticated', False):
        return None
    return UserProfile.objects.filter(user_id=user.pk).only(
        'role', 'institution_id', 'department'
    ).first()


def has_role_group(user, role: str | None = None) -> bool:
    profile = _profile(user)
    if profile is None:
        return False
    profile_role = _role_key(profile.role)
    expected_role = _role_key(role) if role is not None else profile_role
    group_name = role_group_name(profile_role)
    return bool(
        group_name
        and profile_role == expected_role
        and user.groups.filter(name=group_name).exists()
    )


def user_role(user) -> str:
    profile = _profile(user)
    if profile is None:
        return ''
    group_name = role_group_name(profile.role)
    return profile.role if group_name and user.groups.filter(name=group_name).exists() else ''


def ensure_groups() -> dict[str, Group]:
    return {
        role: Group.objects.get_or_create(name=name)[0]
        for role, name in ROLE_NAMES.items()
        if role != 'sysadmin'
    }


class RolePermissionMixin:
    """Require a profile role and its matching Django auth group."""

    required_permission = None
    role_name = None
    allowed_roles = ()

    def has_permission(self, request, roles=None):
        user = getattr(request, 'user', None)
        role = user_role(user)
        allowed = roles if roles is not None else self.allowed_roles
        if self.role_name:
            allowed = (self.role_name,)
        if allowed and role not in {_role_key(item) for item in allowed}:
            return False
        if not role:
            return False
        return not self.required_permission or user.has_perm(self.required_permission)


class InstitutionRoleQuerysetMixin:
    """Scope model rows to the user's tenant and responsibilities."""

    model = None
    queryset = None

    def get_queryset(self):
        request = getattr(self, 'request', None)
        if request is None:
            raise ImproperlyConfigured('Set a request on InstitutionRoleQuerysetMixin.')
        queryset = self.queryset.all() if self.queryset is not None else None
        if queryset is None and self.model is not None:
            queryset = self.model._default_manager.all()
        if queryset is None:
            raise ImproperlyConfigured('Set a model or queryset on InstitutionRoleQuerysetMixin.')
        return self.scope_queryset(queryset, request.user)

    @classmethod
    def scope_queryset(cls, queryset: QuerySet, user) -> QuerySet:
        profile = _profile(user)
        if profile is None or not has_role_group(user, profile.role):
            return queryset.none()

        role = _role_key(profile.role)
        model_name = queryset.model._meta.model_name
        institution_id = profile.institution_id

        if role == 'admin':
            if model_name not in SYSADMIN_MODELS or not _has_field(queryset, 'institution'):
                return queryset.none()
            return _filter_institution(queryset, institution_id)

        if model_name == 'student' or model_name in STUDENT_RELATED_MODELS:
            student_path = '' if model_name == 'student' else 'student__'
            scoped = _scope_student_tenant(queryset, student_path, institution_id)
            if role == 'student':
                return scoped.filter(**{f'{student_path}user_id': user.pk})
            if role == 'mentor':
                return scoped.filter(
                    Q(**{f'{student_path}mentor__user_id': user.pk})
                    | Q(
                        **{
                            f'{student_path}mentor_assignments__mentor__user_id': user.pk,
                            f'{student_path}mentor_assignments__active': True,
                        }
                    )
                ).distinct()
            if role == 'instructor':
                return scoped.filter(
                    **{f'{student_path}enrolments__section__instructor_id': user.pk}
                ).distinct()
            if role == 'hod' and profile.department:
                return scoped.filter(**{f'{student_path}department': profile.department})
            if role == 'dean':
                return scoped
            return queryset.none()

        if model_name == 'section':
            scoped = _filter_institution(queryset, institution_id)
            if role == 'instructor':
                return scoped.filter(instructor_id=user.pk)
            if role == 'dean':
                return scoped
            if role == 'hod' and profile.department:
                return scoped.filter(course__department=profile.department)
            return queryset.none()

        if model_name == 'course':
            scoped = _filter_institution(queryset, institution_id)
            if role == 'instructor':
                return scoped.filter(sections__instructor_id=user.pk).distinct()
            if role == 'dean':
                return scoped
            if role == 'hod' and profile.department:
                return scoped.filter(department=profile.department)
            return queryset.none()

        if model_name == 'facultymentor':
            scoped = _filter_institution(queryset, institution_id)
            if role == 'mentor':
                return scoped.filter(user_id=user.pk)
            if role == 'dean':
                return scoped
            if role == 'hod' and profile.department:
                return scoped.filter(department=profile.department)
            return queryset.none()

        if model_name in {'notification', 'notificationpreference'}:
            return queryset.filter(user_id=user.pk)
        if model_name == 'auditentry' and role == 'dean':
            return _filter_institution(queryset, institution_id)
        if model_name == 'institution':
            return queryset.filter(pk=institution_id) if institution_id else queryset.none()
        return queryset.none()


def _has_field(queryset: QuerySet, field_name: str) -> bool:
    return any(field.name == field_name for field in queryset.model._meta.get_fields())


def _filter_institution(queryset: QuerySet, institution_id: int | None, prefix: str = '') -> QuerySet:
    if institution_id is None:
        return queryset.filter(**{f'{prefix}institution__isnull': True})
    return queryset.filter(**{f'{prefix}institution_id': institution_id})


def _scope_student_tenant(queryset: QuerySet, student_path: str, institution_id: int | None) -> QuerySet:
    scoped = _filter_institution(queryset, institution_id, student_path)
    if student_path and _has_field(queryset, 'institution'):
        scoped = _filter_institution(scoped, institution_id)
    return scoped


def role_required(*roles):
    def decorate(view):
        @wraps(view)
        def guarded(request, *args, **kwargs):
            is_api_request = request.path.startswith('/api/')
            if not request.user.is_authenticated:
                if is_api_request:
                    return JsonResponse({'error': 'Authentication required.'}, status=401)
                return redirect_to_login(request.get_full_path())
            if not RolePermissionMixin().has_permission(request, roles or None):
                if is_api_request:
                    return JsonResponse({'error': 'Permission denied.'}, status=403)
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return guarded

    return decorate
