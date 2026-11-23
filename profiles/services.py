"""Profile state and role services used by other apps."""

from __future__ import annotations

from itertools import islice
from typing import Iterable

from .models import Course, Student, UserProfile


def ensure_profile_role(user, role: str) -> None:
    """Keep a user profile role synced with the active Django group assignment."""
    if user and hasattr(user, 'profile'):
        user.profile.role = role
        user.profile.save(update_fields=['role'])


def list_role_users(role: str, queryset: Iterable) -> list:
    """Return user records for a specific role from a queryset-like object."""
    return [entry for entry in queryset if getattr(entry, 'role', None) == role]


def institution_import_admin_id(user) -> int | None:
    if user is None or not user.is_authenticated:
        return None
    profile = UserProfile.objects.filter(user=user).values('role', 'institution_id').first()
    if (
        profile is None
        or profile['role'] != 'admin'
        or profile['institution_id'] is None
        or not user.groups.filter(name='SysAdmin').exists()
    ):
        return None
    return profile['institution_id']


def resolve_import_entities(institution_id: int, student_ids: set[str], course_codes: set[str]):
    students = Student.objects.filter(
        institution_id=institution_id,
        student_id__in=student_ids,
    ).in_bulk(field_name='student_id')
    courses = Course.objects.filter(
        institution_id=institution_id,
        code__in=course_codes,
    ).in_bulk(field_name='code')
    return students, courses


def import_student_queryset(student_ids: set[int]):
    return Student.objects.filter(pk__in=student_ids)


def institution_ids_with_students() -> list[int | None]:
    return list(
        Student.objects.order_by().values_list('institution_id', flat=True).distinct()
    )


def count_institution_students(institution_id: int | None, department: str | None = None) -> int:
    students = Student.objects.filter(institution_id=institution_id)
    if department:
        students = students.filter(department=department)
    return students.count()


def student_id_batches(
    institution_id: int | None,
    department: str | None = None,
    batch_size: int = 500,
):
    students = Student.objects.filter(institution_id=institution_id).order_by('pk')
    if department:
        students = students.filter(department=department)
    ids = students.values_list('pk', flat=True).iterator(chunk_size=batch_size)
    while batch := list(islice(ids, batch_size)):
        yield batch
