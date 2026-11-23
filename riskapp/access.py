from django.db.models import QuerySet

from governance.permissions import InstitutionRoleQuerysetMixin
from governance.permissions import user_role as group_checked_role
from profiles.models import Section, Student, UserProfile


def user_role(user) -> str:
    return group_checked_role(user)


def institution_students(user) -> QuerySet[Student]:
    profile = UserProfile.objects.filter(user=user).only('institution_id').first()
    if not profile or not user_role(user):
        return Student.objects.none()
    queryset = Student.objects.all()
    if profile.institution_id is None:
        return queryset.filter(institution__isnull=True)
    return queryset.filter(institution_id=profile.institution_id)


def visible_students(user) -> QuerySet[Student]:
    return InstitutionRoleQuerysetMixin.scope_queryset(Student.objects.all(), user)


def instructor_course_ids(user):
    sections = InstitutionRoleQuerysetMixin.scope_queryset(Section.objects.all(), user)
    return sections.filter(instructor=user).values_list('course_id', flat=True)


def can_view_student(user, student: Student) -> bool:
    return visible_students(user).filter(pk=student.pk).exists()


def can_manage_student(user, student: Student) -> bool:
    if user_role(user) != 'mentor':
        return False
    return can_view_student(user, student)


def can_view_raw_assessments(user) -> bool:
    return user_role(user) in {'student', 'mentor', 'instructor', 'hod', 'dean'}


def can_export_risk_bands(user) -> bool:
    """Risk bands are never exposed to recruiters (governance constraint)."""
    role = user_role(user)
    if role == 'recruiter':
        return False
    return role in {'mentor', 'instructor', 'hod', 'dean'}


def risk_visible_to_student(student_user, target_student) -> bool:
    """Students may only view their own risk profile."""
    if not student_user.is_authenticated:
        return False
    if user_role(student_user) != 'student':
        return False
    return (
        hasattr(target_student, 'user_id')
        and target_student.user_id is not None
        and target_student.user_id == student_user.id
    )
