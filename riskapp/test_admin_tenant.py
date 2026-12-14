from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from governance.models import TOTPDevice
from profiles.models import Course, FacultyMentor, Institution, Section, Student, UserProfile
from riskapp import admin as risk_admin


class AdminTenantIsolationTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.institution_a = Institution.objects.create(name='Admin Tenant A')
        self.institution_b = Institution.objects.create(name='Admin Tenant B')
        self.admin_user = user_model.objects.create_user(
            username='tenant-admin',
            email='tenant-admin@example.edu',
            password='test-password',
            is_staff=True,
        )
        self.admin_user.groups.add(Group.objects.get_or_create(name='SysAdmin')[0])
        UserProfile.objects.create(
            user=self.admin_user,
            role='admin',
            institution=self.institution_a,
        )
        TOTPDevice.objects.create(
            user=self.admin_user,
            secret_ciphertext='test-secret',
            confirmed=True,
        )
        self.admin_totp = TOTPDevice.objects.get(user=self.admin_user)
        self.course_a = Course.objects.create(
            code='TEN-A', name='Tenant A course', institution=self.institution_a
        )
        self.course_b = Course.objects.create(
            code='TEN-B', name='Tenant B course', institution=self.institution_b
        )
        self.student_a = Student.objects.create(
            student_id='ADMIN-A',
            name='Tenant A student',
            email='tenant-a-student@example.edu',
            institution=self.institution_a,
        )
        self.student_b = Student.objects.create(
            student_id='ADMIN-B',
            name='Tenant B student',
            email='tenant-b-student@example.edu',
            institution=self.institution_b,
        )
        self.factory = RequestFactory()
        self.request = self.factory.get('/admin/')
        self.request.user = self.admin_user

    def _tenant_admin_client(self):
        client = Client()
        client.force_login(self.admin_user)
        session = client.session
        session['admin_mfa_verified'] = True
        session.save()
        return client

    def test_queryset_and_object_permissions_are_tenant_scoped(self):
        model_admin = risk_admin.CourseAdmin(Course, admin.AdminSite())

        self.assertQuerySetEqual(
            model_admin.get_queryset(self.request).order_by('pk'),
            [self.course_a],
        )
        self.assertTrue(model_admin.has_view_permission(self.request, self.course_a))
        self.assertFalse(model_admin.has_view_permission(self.request, self.course_b))
        self.assertFalse(model_admin.has_change_permission(self.request, self.course_b))
        self.assertFalse(model_admin.has_delete_permission(self.request, self.course_b))
        results, _ = model_admin.get_search_results(
            self.request, Course.objects.all(), 'Tenant'
        )
        self.assertQuerySetEqual(results.order_by('pk'), [self.course_a])

    def test_related_course_and_institution_choices_are_tenant_scoped(self):
        model_admin = risk_admin.SectionAdmin(Section, admin.AdminSite())

        course_field = model_admin.formfield_for_foreignkey(
            Section._meta.get_field('course'), self.request
        )
        institution_field = model_admin.formfield_for_foreignkey(
            Section._meta.get_field('institution'), self.request
        )

        self.assertQuerySetEqual(course_field.queryset.order_by('pk'), [self.course_a])
        self.assertQuerySetEqual(
            institution_field.queryset.order_by('pk'), [self.institution_a]
        )

    def test_related_user_choices_exclude_other_tenants(self):
        other_user = get_user_model().objects.create_user(
            username='other-tenant-user',
            email='other-user@example.edu',
        )
        profileless_user = get_user_model().objects.create_user(
            username='profileless-user',
            email='profileless@example.edu',
        )
        UserProfile.objects.create(
            user=other_user,
            role='instructor',
            institution=self.institution_b,
        )
        model_admin = risk_admin.UserProfileAdmin(UserProfile, admin.AdminSite())

        user_field = model_admin.formfield_for_foreignkey(
            UserProfile._meta.get_field('user'), self.request
        )

        self.assertFalse(user_field.queryset.filter(pk=other_user.pk).exists())
        self.assertFalse(user_field.queryset.filter(pk=profileless_user.pk).exists())
        self.assertTrue(user_field.queryset.filter(pk=self.admin_user.pk).exists())

        mentor_admin = risk_admin.FacultyMentorAdmin(FacultyMentor, admin.AdminSite())
        mentor_user_field = mentor_admin.formfield_for_foreignkey(
            FacultyMentor._meta.get_field('user'), self.request
        )
        self.assertFalse(mentor_user_field.queryset.filter(pk=other_user.pk).exists())
        self.assertFalse(mentor_user_field.queryset.filter(pk=profileless_user.pk).exists())

    def test_null_institution_courses_and_mentors_are_superuser_only(self):
        unassigned_course = Course.objects.create(
            code='GLOBAL-COURSE',
            name='Unassigned course',
        )
        unassigned_mentor = FacultyMentor.objects.create(
            name='Unassigned mentor',
            email='unassigned-mentor@example.edu',
        )

        course_admin = risk_admin.CourseAdmin(Course, admin.AdminSite())
        mentor_admin = risk_admin.FacultyMentorAdmin(FacultyMentor, admin.AdminSite())
        self.assertQuerySetEqual(course_admin.get_queryset(self.request).order_by('pk'), [self.course_a])
        self.assertQuerySetEqual(mentor_admin.get_queryset(self.request), [])
        self.assertFalse(course_admin.has_view_permission(self.request, unassigned_course))
        self.assertFalse(course_admin.has_change_permission(self.request, unassigned_course))
        self.assertFalse(course_admin.has_delete_permission(self.request, unassigned_course))
        self.assertFalse(mentor_admin.has_view_permission(self.request, unassigned_mentor))
        self.assertFalse(mentor_admin.has_change_permission(self.request, unassigned_mentor))
        self.assertFalse(mentor_admin.has_delete_permission(self.request, unassigned_mentor))

        section_admin = risk_admin.SectionAdmin(Section, admin.AdminSite())
        course_field = section_admin.formfield_for_foreignkey(
            Section._meta.get_field('course'), self.request
        )
        self.assertFalse(course_field.queryset.filter(pk=unassigned_course.pk).exists())

    def test_inline_queryset_and_related_choices_are_tenant_scoped(self):
        class StudentSectionInline(risk_admin.AdminRoleOnly, admin.TabularInline):
            model = Section
            fk_name = 'course'
            extra = 0

        own_section = Section.objects.create(
            course=self.course_a,
            name='A1',
            semester='Fall 2026',
            institution=self.institution_a,
        )
        Section.objects.create(
            course=self.course_b,
            name='B1',
            semester='Fall 2026',
            institution=self.institution_b,
        )
        inline = StudentSectionInline(Course, admin.AdminSite())
        course_field = inline.formfield_for_foreignkey(
            Section._meta.get_field('course'), self.request
        )

        self.assertQuerySetEqual(inline.get_queryset(self.request), [own_section])
        self.assertQuerySetEqual(course_field.queryset.order_by('pk'), [self.course_a])
        self.assertTrue(inline.has_change_permission(self.request, self.course_a))
        self.assertFalse(inline.has_change_permission(self.request, self.course_b))
        self.assertFalse(inline.has_delete_permission(self.request, self.course_b))
        self.assertEqual(
            risk_admin.CourseAdmin(Course, admin.AdminSite()).inlines,
            (),
        )

    def test_forged_add_post_cannot_link_foreign_tenant_records(self):
        client = self._tenant_admin_client()

        response = client.post('/admin/profiles/section/add/', {
            'course': self.course_b.pk,
            'name': 'Forged section',
            'semester': 'Fall 2026',
            'instructor': '',
            'institution': self.institution_b.pk,
        })

        self.assertEqual(
            response.status_code,
            200,
            f'Redirected to {response.headers.get("Location")}; '
            f'created={Section.objects.filter(name="Forged section").exists()}',
        )
        self.assertFalse(Section.objects.filter(name='Forged section').exists())

    def test_forged_change_and_delete_posts_cannot_access_foreign_or_unassigned_records(self):
        unassigned_course = Course.objects.create(
            code='GLOBAL-COURSE',
            name='Unassigned course',
        )
        unassigned_mentor = FacultyMentor.objects.create(
            name='Unassigned mentor',
            email='unassigned-mentor@example.edu',
        )
        client = self._tenant_admin_client()
        targets = (
            (
                'admin:profiles_course_change',
                'admin:profiles_course_delete',
                self.course_b,
                {'code': 'FORGED', 'name': 'Changed foreign course'},
            ),
            (
                'admin:profiles_course_change',
                'admin:profiles_course_delete',
                unassigned_course,
                {'code': 'FORGED-GLOBAL', 'name': 'Changed global course'},
            ),
            (
                'admin:profiles_facultymentor_change',
                'admin:profiles_facultymentor_delete',
                unassigned_mentor,
                {'name': 'Changed global mentor', 'email': 'changed@example.edu'},
            ),
        )
        for change_route, delete_route, target, payload in targets:
            with self.subTest(target=target):
                before = {field: getattr(target, field) for field in payload}
                changed = client.post(reverse(change_route, args=[target.pk]), payload)
                deleted = client.post(
                    reverse(delete_route, args=[target.pk]),
                    {'post': 'yes'},
                )
                self.assertIn(changed.status_code, {302, 404})
                self.assertIn(deleted.status_code, {302, 404})
                target.refresh_from_db()
                self.assertTrue(
                    all(getattr(target, field) == value for field, value in before.items())
                )

    def test_forged_bulk_delete_post_cannot_delete_foreign_course(self):
        unassigned_course = Course.objects.create(
            code='GLOBAL-COURSE',
            name='Unassigned course',
        )
        client = self._tenant_admin_client()
        response = client.post(
            reverse('admin:profiles_course_changelist'),
            {
                'action': 'delete_selected',
                '_selected_action': [
                    str(self.course_b.pk),
                    str(unassigned_course.pk),
                ],
                'post': 'yes',
            },
        )

        self.assertIn(response.status_code, {200, 302})
        self.assertTrue(Course.objects.filter(pk=self.course_b.pk).exists())
        self.assertTrue(Course.objects.filter(pk=unassigned_course.pk).exists())

    def test_admin_action_queryset_cannot_delete_another_tenant(self):
        model_admin = risk_admin.CourseAdmin(Course, admin.AdminSite())

        model_admin.delete_queryset(
            self.request,
            Course.objects.filter(pk__in=[self.course_a.pk, self.course_b.pk]),
        )

        self.assertFalse(Course.objects.filter(pk=self.course_a.pk).exists())
        self.assertTrue(Course.objects.filter(pk=self.course_b.pk).exists())

    def test_superuser_retains_global_maintenance_access(self):
        unassigned_course = Course.objects.create(
            code='GLOBAL-COURSE',
            name='Unassigned course',
        )
        unassigned_mentor = FacultyMentor.objects.create(
            name='Unassigned mentor',
            email='unassigned-mentor@example.edu',
        )
        superuser = get_user_model().objects.create_superuser(
            username='global-maintainer',
            email='global-maintainer@example.edu',
            password='test-password',
        )
        request = self.factory.get('/admin/')
        request.user = superuser
        model_admin = risk_admin.CourseAdmin(Course, admin.AdminSite())

        self.assertSetEqual(
            set(model_admin.get_queryset(request).values_list('pk', flat=True)),
            {self.course_a.pk, self.course_b.pk, unassigned_course.pk},
        )
        self.assertTrue(model_admin.has_view_permission(request, self.course_b))
        mentor_admin = risk_admin.FacultyMentorAdmin(FacultyMentor, admin.AdminSite())
        self.assertTrue(mentor_admin.has_view_permission(request, unassigned_mentor))
        self.assertTrue(
            risk_admin.StudentAdmin(Student, admin.AdminSite()).has_view_permission(
                request, self.student_b
            )
        )

    def test_totp_admin_is_superuser_view_only(self):
        model_admin = risk_admin.TOTPDeviceAdmin(TOTPDevice, admin.AdminSite())

        self.assertFalse(model_admin.has_module_permission(self.request))
        self.assertFalse(model_admin.has_view_permission(self.request, self.admin_totp))
        self.assertFalse(model_admin.has_add_permission(self.request))
        self.assertFalse(model_admin.has_change_permission(self.request, self.admin_totp))
        self.assertFalse(model_admin.has_delete_permission(self.request, self.admin_totp))

        superuser = get_user_model().objects.create_superuser(
            username='totp-global-maintainer',
            email='totp-maintainer@example.edu',
            password='test-password',
        )
        request = self.factory.get('/admin/')
        request.user = superuser
        self.assertTrue(model_admin.has_module_permission(request))
        self.assertTrue(model_admin.has_view_permission(request, self.admin_totp))
        self.assertEqual(
            model_admin.get_fields(request, self.admin_totp),
            ('user', 'confirmed', 'created_at'),
        )
        self.assertNotIn(
            'secret_ciphertext',
            model_admin.get_fields(request, self.admin_totp),
        )
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request, self.admin_totp))
        self.assertFalse(model_admin.has_delete_permission(request, self.admin_totp))

    def test_tenant_admin_cannot_create_or_delete_institutions(self):
        model_admin = risk_admin.InstitutionAdmin(Institution, admin.AdminSite())

        self.assertFalse(model_admin.has_add_permission(self.request))
        self.assertFalse(model_admin.has_delete_permission(self.request))
        self.assertTrue(model_admin.has_view_permission(self.request, self.institution_a))
        self.assertFalse(model_admin.has_view_permission(self.request, self.institution_b))
