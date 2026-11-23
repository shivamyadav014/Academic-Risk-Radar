from types import SimpleNamespace

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from governance.models import AuditEntry
from governance.permissions import (
    ROLE_NAMES,
    InstitutionRoleQuerysetMixin,
    RolePermissionMixin,
    has_role_group,
    user_role,
)
from ingestion.models import AssessmentRecord
from profiles.models import (
    Course,
    Enrolment,
    FacultyMentor,
    Institution,
    MentorAssignment,
    Section,
    Student,
    UserProfile,
)


class GovernancePermissionTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='North Campus')
        self.other_institution = Institution.objects.create(name='South Campus')
        self.student_user = User.objects.create_user(username='learner', password='safe-pass')
        self.other_student_user = User.objects.create_user(username='other-learner', password='safe-pass')
        self.admin_user = User.objects.create_user(username='system-admin', password='safe-pass')
        self.dean_user = User.objects.create_user(username='dean', password='safe-pass')
        UserProfile.objects.create(
            user=self.student_user, role='student', institution=self.institution, department='CSE'
        )
        UserProfile.objects.create(
            user=self.other_student_user, role='student', institution=self.institution, department='CSE'
        )
        UserProfile.objects.create(
            user=self.admin_user, role='admin', institution=self.institution, department='Administration'
        )
        UserProfile.objects.create(
            user=self.dean_user, role='dean', institution=self.institution, department='Academics'
        )
        self.student = Student.objects.create(
            student_id='N-001',
            name='Student One',
            email='student.one@example.edu',
            institution=self.institution,
            department='CSE',
            user=self.student_user,
        )
        self.other_student = Student.objects.create(
            student_id='N-002',
            name='Student Two',
            email='student.two@example.edu',
            institution=self.institution,
            department='BIO',
            user=self.other_student_user,
        )
        self.foreign_student = Student.objects.create(
            student_id='S-001',
            name='Foreign Student',
            email='foreign.student@example.edu',
            institution=self.other_institution,
            department='CSE',
        )

    def test_role_groups_gate_each_role(self):
        for role, group_name in ROLE_NAMES.items():
            if role == 'sysadmin':
                continue
            with self.subTest(role=role):
                user = User.objects.create_user(username=f'user-{role}', password='safe-pass')
                UserProfile.objects.create(user=user, role=role, institution=self.institution)
                self.assertTrue(user.groups.filter(name=group_name).exists())
                self.assertTrue(has_role_group(user, role))
                request = SimpleNamespace(user=user)
                mixin = RolePermissionMixin()
                self.assertTrue(mixin.has_permission(request, (role,)))
                other_role = 'mentor' if role == 'student' else 'student'
                self.assertFalse(mixin.has_permission(request, (other_role,)))

    def test_student_queryset_contains_only_the_authenticated_student(self):
        queryset = InstitutionRoleQuerysetMixin.scope_queryset(Student.objects.all(), self.student_user)

        self.assertEqual(list(queryset.values_list('pk', flat=True)), [self.student.pk])
        self.assertNotIn(self.other_student.pk, queryset.values_list('pk', flat=True))

    def test_instructor_mentor_and_hod_queryset_scopes(self):
        course = Course.objects.create(
            code='N101',
            name='Foundations',
            institution=self.institution,
            department='CSE',
        )
        instructor = User.objects.create_user(username='course-instructor', password='safe-pass')
        UserProfile.objects.create(
            user=instructor,
            role='instructor',
            institution=self.institution,
            department='CSE',
        )
        section = Section.objects.create(
            course=course,
            name='A',
            semester='2026-fall',
            instructor=instructor,
            institution=self.institution,
        )
        Enrolment.objects.create(
            student=self.student,
            course=course,
            section=section,
            semester='2026-fall',
            institution=self.institution,
        )
        instructor_students = InstitutionRoleQuerysetMixin.scope_queryset(
            Student.objects.all(), instructor
        )
        self.assertEqual(list(instructor_students.values_list('pk', flat=True)), [self.student.pk])

        mentor_user = User.objects.create_user(username='assigned-mentor', password='safe-pass')
        UserProfile.objects.create(
            user=mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        mentor = FacultyMentor.objects.create(
            user=mentor_user,
            name='Assigned Mentor',
            email='assigned-mentor@example.edu',
            institution=self.institution,
            department='CSE',
        )
        MentorAssignment.objects.create(
            student=self.student,
            mentor=mentor,
            institution=self.institution,
            active=True,
        )
        mentor_students = InstitutionRoleQuerysetMixin.scope_queryset(
            Student.objects.all(), mentor_user
        )
        self.assertEqual(list(mentor_students.values_list('pk', flat=True)), [self.student.pk])

        hod = User.objects.create_user(username='department-head', password='safe-pass')
        UserProfile.objects.create(
            user=hod,
            role='hod',
            institution=self.institution,
            department='CSE',
        )
        hod_students = InstitutionRoleQuerysetMixin.scope_queryset(Student.objects.all(), hod)
        self.assertEqual(list(hod_students.values_list('pk', flat=True)), [self.student.pk])

    def test_dean_scope_and_sysadmin_raw_marks_are_tenant_restricted(self):
        dean_students = InstitutionRoleQuerysetMixin.scope_queryset(Student.objects.all(), self.dean_user)
        self.assertEqual(
            set(dean_students.values_list('pk', flat=True)),
            {self.student.pk, self.other_student.pk},
        )
        self.assertNotIn(self.foreign_student.pk, dean_students.values_list('pk', flat=True))

        course = Course.objects.create(
            code='N101',
            name='Foundations',
            institution=self.institution,
            department='CSE',
        )
        assessment = AssessmentRecord.objects.create(
            student=self.student,
            course=course,
            assessment_name='Quiz',
            score=70,
            max_score=100,
            institution=self.institution,
        )
        sysadmin_marks = InstitutionRoleQuerysetMixin.scope_queryset(
            AssessmentRecord.objects.all(), self.admin_user
        )
        self.assertFalse(sysadmin_marks.filter(pk=assessment.pk).exists())

    def test_missing_role_group_denies_protected_view_and_queryset(self):
        self.student_user.groups.remove(Group.objects.get(name='Student'))
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('student_detail', args=[self.student.pk]))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(user_role(self.student_user), '')
        scoped = InstitutionRoleQuerysetMixin.scope_queryset(Student.objects.all(), self.student_user)
        self.assertFalse(scoped.exists())

    def test_sysadmin_and_other_institution_cannot_open_student_risk_page(self):
        self.client.force_login(self.admin_user)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()
        sysadmin_response = self.client.get(reverse('student_detail', args=[self.student.pk]))
        self.assertEqual(sysadmin_response.status_code, 403)

        self.client.force_login(self.dean_user)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()
        foreign_response = self.client.get(reverse('student_detail', args=[self.foreign_student.pk]))
        self.assertEqual(foreign_response.status_code, 403)


class AuditEntryImmutabilityTests(TestCase):
    def test_queryset_update_and_delete_are_rejected(self):
        entry = AuditEntry.objects.create(action='audit.appended', details={'state': 'before'})
        queryset = AuditEntry.objects.filter(pk=entry.pk)

        with self.assertRaisesMessage(ValueError, 'Audit entries are immutable.'):
            queryset.update(action='audit.changed')
        with self.assertRaisesMessage(ValueError, 'Audit entries are immutable.'):
            queryset.delete()

        entry.refresh_from_db()
        self.assertEqual(entry.action, 'audit.appended')
        self.assertEqual(entry.details, {'state': 'before'})
