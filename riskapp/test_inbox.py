import re
from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from alerts.models import Alert
from interventions.models import MentorChatRequest
from profiles.models import Course, Enrolment, FacultyMentor, Institution, Section, Student, UserProfile
from scoring.models import RiskModelVersion, RiskSnapshot

from .models import Message, Notification
from .tasks import _alert_email, escalate_unacknowledged_inbox_flags, send_scheduled_department_reports


class SharedInboxBaseTests(TestCase):
    def setUp(self):
        self.student = User.objects.create_user(username='inbox_student', password='password123')
        self.other_student = User.objects.create_user(username='other_inbox_student', password='password123')
        UserProfile.objects.create(user=self.student, role='student')
        UserProfile.objects.create(user=self.other_student, role='student')

    def test_inbox_only_lists_the_recipient_messages(self):
        own = Message.objects.create(
            recipient=self.student,
            category='mentor',
            subject='A check-in',
            body='Let us talk about your course plan.',
        )
        Message.objects.create(
            recipient=self.other_student,
            category='mentor',
            subject='A private check-in',
            body='This message belongs to another account.',
        )
        self.client.force_login(self.student)

        response = self.client.get(reverse('inbox'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, own.subject)
        self.assertNotContains(response, 'A private check-in')

    def test_opening_a_message_marks_only_that_recipient_message_read(self):
        own = Message.objects.create(
            recipient=self.student,
            category='mentor',
            subject='A check-in',
            body='Your mentor is ready to talk.',
        )
        self.client.force_login(self.student)

        response = self.client.get(reverse('inbox_detail', args=[own.pk]))

        self.assertEqual(response.status_code, 200)
        own.refresh_from_db()
        self.assertIsNotNone(own.read_at)

    def test_marking_a_message_unread_persists_after_the_action(self):
        message = Message.objects.create(
            recipient=self.student,
            category='mentor',
            subject='A check-in',
            body='Your mentor is ready to talk.',
            read_at=timezone.now(),
        )
        self.client.force_login(self.student)

        response = self.client.post(reverse('set_message_read_state', args=[message.pk]), {
            'state': 'unread',
        })

        self.assertRedirects(response, reverse('inbox'))
        message.refresh_from_db()
        self.assertIsNone(message.read_at)

    def test_another_users_message_detail_is_not_found(self):
        message = Message.objects.create(
            recipient=self.other_student,
            category='mentor',
            subject='Private',
            body='Not for this user.',
        )
        self.client.force_login(self.student)

        response = self.client.get(reverse('inbox_detail', args=[message.pk]))

        self.assertEqual(response.status_code, 404)

    def test_student_cannot_open_another_role_category_by_url(self):
        message = Message.objects.create(
            recipient=self.student,
            category='approvals',
            subject='Staff approval',
            body='This belongs to a different role.',
        )
        self.client.force_login(self.student)

        response = self.client.get(reverse('inbox_detail', args=[message.pk]))

        self.assertEqual(response.status_code, 404)

    def test_student_inbox_uses_supportive_copy_and_no_private_legacy_alerts(self):
        Message.objects.create(
            recipient=self.student,
            category='mentor',
            subject='Let us make a plan',
            body='We can discuss what support would help. High risks may trigger alerts.',
        )
        Notification.objects.create(
            user=self.student,
            kind='alert',
            title='Internal staff-only alert',
            message='Private staff content.',
        )
        self.client.force_login(self.student)

        response = self.client.get(reverse('inbox'))
        visible_text = re.sub(r'<[^>]+>', ' ', response.content.decode()).lower()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('risk', visible_text)
        self.assertNotIn('alert', visible_text)
        self.assertNotIn('Internal staff-only alert', response.content.decode())

    def test_inbox_is_the_only_active_sidebar_item_on_its_pages(self):
        self.client.force_login(self.student)

        response = self.client.get(reverse('inbox'))
        content = response.content.decode()
        self.assertContains(response, 'aria-current="page"')
        self.assertEqual(content.count('class="nav-link active"'), 1)

        message = Message.objects.create(
            recipient=self.student,
            category='mentor',
            subject='A check-in',
            body='A helpful note.',
        )
        detail = self.client.get(reverse('inbox_detail', args=[message.pk]))
        self.assertEqual(detail.content.decode().count('class="nav-link active"'), 1)


class RoleInboxActionTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Inbox Academy')
        self.student_user = User.objects.create_user(username='action_student', password='password123')
        self.mentor_user = User.objects.create_user(username='action_mentor', password='password123')
        UserProfile.objects.create(
            user=self.student_user,
            role='student',
            institution=self.institution,
        )
        UserProfile.objects.create(
            user=self.mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        self.mentor = FacultyMentor.objects.create(
            user=self.mentor_user,
            name='Dr. Rao',
            email='rao@example.com',
            institution=self.institution,
            department='CSE',
        )
        self.student = Student.objects.create(
            student_id='INBOX-1',
            name='Private Student Name',
            email='student@example.com',
            institution=self.institution,
            department='CSE',
            mentor=self.mentor,
            user=self.student_user,
        )

    def test_role_categories_match_the_workspace(self):
        expected = {
            'student': ('Mentor', 'Attendance', 'Deadlines', 'System'),
            'instructor': ('Support flags', 'Help requests', 'Meetings', 'Follow-ups due'),
            'mentor': ('Support flags', 'Help requests', 'Meetings', 'Follow-ups due'),
            'hod': ('Escalated cases', 'SLA breaches', 'Mentor workload', 'Weekly summary'),
            'dean': ('Cross-department summary', 'Repeated breaches', 'Approvals'),
            'admin': ('Import failures', 'Access requests', 'Consent / privacy requests', 'Audit events'),
        }
        for role, labels in expected.items():
            with self.subTest(role=role):
                user = User.objects.create_user(username=f'category_{role}', password='password123')
                UserProfile.objects.create(
                    user=user,
                    role=role,
                    institution=self.institution,
                    department='CSE' if role in {'instructor', 'mentor', 'hod'} else '',
                )
                self.client.force_login(user)
                if role in {'dean', 'admin'}:
                    session = self.client.session
                    session['admin_mfa_verified'] = True
                    session.save()
                response = self.client.get(reverse('inbox'))
                self.assertEqual(response.status_code, 200)
                for label in labels:
                    self.assertContains(response, label)

    def test_student_can_request_help_and_mentor_receives_a_message(self):
        self.client.force_login(self.student_user)

        response = self.client.post(reverse('inbox_action'), {
            'action': 'request_help',
            'note': 'Could we talk about a study plan?',
        })

        self.assertRedirects(response, reverse('inbox'))
        message = Message.objects.get(recipient=self.mentor_user, category='help_requests')
        self.assertIsInstance(message.related_object, MentorChatRequest)
        self.assertEqual(message.related_object.student, self.student)
        self.assertIn('study plan', message.body)

    def test_follow_up_note_updates_open_request_and_notifies_mentor_again(self):
        self.client.force_login(self.student_user)
        first_response = self.client.post(reverse('inbox_action'), {
            'action': 'request_help',
            'note': 'Could we talk about my study plan?',
        }, follow=True)
        self.assertEqual(first_response.redirect_chain[-1][0], reverse('inbox'))
        self.assertContains(first_response, 'Your mentor has been asked to connect with you.')
        self.assertNotContains(first_response, f'Your request is already open with {self.mentor.name}')
        self.assertNotContains(first_response, 'Latest note:')
        self.assertContains(first_response, 'Send note / reminder')

        chat_request = MentorChatRequest.objects.get(student=self.student)
        message = Message.objects.get(
            recipient=self.mentor_user,
            sender=self.student_user,
            category='help_requests',
        )
        notification = Notification.objects.get(
            user=self.mentor_user,
            kind='mentor_chat_request',
            mentor_chat_request=chat_request,
        )
        message.read_at = timezone.now()
        message.save(update_fields=['read_at'])
        notification.read_at = timezone.now()
        notification.save(update_fields=['read_at'])

        response = self.client.post(reverse('inbox_action'), {
            'action': 'request_help',
            'note': 'My class schedule changed; can we meet this week?',
        }, follow=True)

        self.assertEqual(response.redirect_chain[-1][0], reverse('inbox'))
        self.assertContains(response, 'Your note has been sent to your mentor.')
        chat_request.refresh_from_db()
        message.refresh_from_db()
        notification.refresh_from_db()
        self.assertEqual(
            MentorChatRequest.objects.filter(
                student=self.student,
                status__in=MentorChatRequest.OPEN_STATUSES,
            ).count(),
            1,
        )
        self.assertEqual(chat_request.message, 'My class schedule changed; can we meet this week?')
        self.assertEqual(message.body, chat_request.message)
        self.assertIsNone(message.read_at)
        self.assertIsNone(notification.read_at)
        self.assertEqual(Notification.objects.filter(
            user=self.mentor_user,
            kind='mentor_chat_request',
            mentor_chat_request=chat_request,
        ).count(), 1)

        self.client.force_login(self.mentor_user)
        mentor_inbox = self.client.get(reverse('inbox') + '?category=help_requests')
        self.assertContains(mentor_inbox, 'My class schedule changed; can we meet this week?')

    def test_student_and_mentor_can_exchange_inbox_messages(self):
        support_flag = Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='A student needs a check-in',
            body='Please plan a supportive conversation.',
            related_object=self.student,
            institution=self.institution,
        )
        self.client.force_login(self.mentor_user)
        response = self.client.post(reverse('inbox_message_action', args=[support_flag.pk]), {
            'action': 'message_student',
            'note': 'I am available to talk and help you plan.',
        })
        self.assertRedirects(response, reverse('inbox_detail', args=[support_flag.pk]))
        student_message = Message.objects.get(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='mentor',
        )

        self.client.force_login(self.student_user)
        self.assertContains(self.client.get(reverse('inbox')), student_message.subject)
        response = self.client.post(
            reverse('inbox_message_action', args=[student_message.pk]),
            {'action': 'reply', 'note': 'Thank you, that time works for me.'},
        )
        self.assertRedirects(response, reverse('inbox_detail', args=[student_message.pk]))
        mentor_reply = Message.objects.get(
            recipient=self.mentor_user,
            sender=self.student_user,
            parent_message=student_message,
        )

        self.client.force_login(self.mentor_user)
        mentor_inbox = self.client.get(reverse('inbox'))
        self.assertContains(mentor_inbox, mentor_reply.subject)
        self.assertContains(mentor_inbox, mentor_reply.body)

    def test_mentor_can_message_student_and_keep_staff_notes_private(self):
        incoming = Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='A student needs a check-in',
            body='Please plan a supportive conversation.',
            related_object=self.student,
            institution=self.institution,
        )
        self.client.force_login(self.mentor_user)
        response = self.client.post(reverse('inbox_message_action', args=[incoming.pk]), {
            'action': 'message_student',
            'note': 'I am available to talk and help you plan.',
        })
        self.assertRedirects(response, reverse('inbox_detail', args=[incoming.pk]))
        student_message = Message.objects.get(recipient=self.student_user, category='mentor')
        self.assertIn('available to talk', student_message.body)

        response = self.client.post(reverse('inbox_message_action', args=[incoming.pk]), {
            'action': 'write_note',
            'note': 'Mentor-only follow-up detail.',
        })
        self.assertRedirects(response, reverse('inbox_detail', args=[incoming.pk]))
        private_note = Message.objects.get(recipient=self.mentor_user, category='internal_note')
        self.client.force_login(self.student_user)
        self.assertNotContains(self.client.get(reverse('inbox')), private_note.body)

    def test_student_meeting_confirmation_is_recorded(self):
        meeting = Message.objects.create(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='meetings',
            subject='Meeting invitation',
            body='Please choose a time to meet.',
            institution=self.institution,
            is_mandatory=True,
        )
        self.client.force_login(self.student_user)

        response = self.client.post(reverse('inbox_message_action', args=[meeting.pk]), {
            'action': 'confirm_meeting',
        })

        self.assertRedirects(response, reverse('inbox_detail', args=[meeting.pk]))
        meeting.refresh_from_db()
        self.assertEqual(meeting.action_state, 'confirmed')
        self.assertIsNotNone(meeting.acknowledged_at)

    def test_student_cannot_see_messages_related_to_an_unassigned_student(self):
        other_user = User.objects.create_user(username='other-profile', password='password123')
        other_student = Student.objects.create(
            student_id='INBOX-2',
            name='Another Student',
            email='other@example.com',
            institution=self.institution,
            department='CSE',
            user=other_user,
        )
        private_message = Message.objects.create(
            recipient=self.student_user,
            category='mentor',
            subject='Private student record',
            body='Only the linked student may see this.',
            related_object=other_student,
            institution=self.institution,
        )
        self.client.force_login(self.student_user)

        list_response = self.client.get(reverse('inbox'))
        detail_response = self.client.get(reverse('inbox_detail', args=[private_message.pk]))

        self.assertNotContains(list_response, private_message.subject)
        self.assertEqual(detail_response.status_code, 404)

    def test_mentor_only_sees_assigned_student_messages(self):
        other_student = Student.objects.create(
            student_id='INBOX-4',
            name='Unassigned Student',
            email='unassigned@example.com',
            institution=self.institution,
            department='CSE',
        )
        private_message = Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='Unassigned student flag',
            body='This student is outside the mentor assignment.',
            related_object=other_student,
            institution=self.institution,
        )
        self.client.force_login(self.mentor_user)

        list_response = self.client.get(reverse('inbox'))
        detail_response = self.client.get(reverse('inbox_detail', args=[private_message.pk]))

        self.assertNotContains(list_response, private_message.subject)
        self.assertEqual(detail_response.status_code, 404)

    def test_instructor_only_sees_students_in_assigned_sections(self):
        instructor = User.objects.create_user(username='section_instructor', password='password123')
        UserProfile.objects.create(
            user=instructor,
            role='instructor',
            institution=self.institution,
            department='CSE',
        )
        course = Course.objects.create(
            code='INBOX-CSE',
            name='Inbox Course',
            institution=self.institution,
            department='CSE',
        )
        section = Section.objects.create(
            course=course,
            name='A',
            semester='2026',
            instructor=instructor,
            institution=self.institution,
        )
        Enrolment.objects.create(
            student=self.student,
            course=course,
            semester='2026',
            section=section,
            institution=self.institution,
        )
        other_student = Student.objects.create(
            student_id='INBOX-5',
            name='Unenrolled Student',
            email='unenrolled@example.com',
            institution=self.institution,
            department='CSE',
        )
        visible = Message.objects.create(
            recipient=instructor,
            category='support_flags',
            subject='Enrolled student flag',
            body='Assigned section follow-up.',
            related_object=self.student,
            institution=self.institution,
        )
        hidden = Message.objects.create(
            recipient=instructor,
            category='support_flags',
            subject='Unenrolled student flag',
            body='Outside the instructor section.',
            related_object=other_student,
            institution=self.institution,
        )
        self.client.force_login(instructor)

        response = self.client.get(reverse('inbox'))

        self.assertContains(response, visible.subject)
        self.assertNotContains(response, hidden.subject)

    def test_hod_only_sees_messages_for_their_department(self):
        hod_user = User.objects.create_user(username='inbox_hod', password='password123')
        UserProfile.objects.create(
            user=hod_user,
            role='hod',
            institution=self.institution,
            department='CSE',
        )
        other_department_student = Student.objects.create(
            student_id='INBOX-3',
            name='Other Department Student',
            email='math@example.com',
            institution=self.institution,
            department='MATH',
        )
        visible = Message.objects.create(
            recipient=hod_user,
            category='escalated_cases',
            subject='CSE summary',
            body='Department review needed.',
            related_object=self.student,
            institution=self.institution,
        )
        hidden = Message.objects.create(
            recipient=hod_user,
            category='escalated_cases',
            subject='MATH summary',
            body='Outside this department.',
            related_object=other_department_student,
            institution=self.institution,
        )
        self.client.force_login(hod_user)

        response = self.client.get(reverse('inbox'))

        self.assertContains(response, visible.subject)
        self.assertNotContains(response, hidden.subject)

    def test_dean_inbox_redacts_student_names(self):
        dean_user = User.objects.create_user(username='inbox_dean', password='password123')
        UserProfile.objects.create(
            user=dean_user,
            role='dean',
            institution=self.institution,
        )
        Message.objects.create(
            recipient=dean_user,
            category='cross_department_summary',
            subject='Weekly summary',
            body=f'{self.student.name} needs a follow-up.',
            institution=self.institution,
        )
        another_institution = Institution.objects.create(name='Other Inbox Academy')
        foreign_message = Message.objects.create(
            recipient=dean_user,
            category='cross_department_summary',
            subject='Foreign summary',
            body='This summary is outside the dean institution.',
            institution=another_institution,
        )
        self.client.force_login(dean_user)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        response = self.client.get(reverse('inbox'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.student.name)
        self.assertContains(response, 'a student')
        self.assertNotContains(response, foreign_message.subject)

    def test_administrator_only_sees_institution_messages(self):
        admin_user = User.objects.create_user(username='inbox_admin', password='password123')
        UserProfile.objects.create(
            user=admin_user,
            role='admin',
            institution=self.institution,
        )
        other_institution = Institution.objects.create(name='Admin Other Academy')
        visible = Message.objects.create(
            recipient=admin_user,
            category='system',
            subject='Local admin notice',
            body='This institution notice is visible.',
            institution=self.institution,
        )
        hidden = Message.objects.create(
            recipient=admin_user,
            category='system',
            subject='Foreign admin notice',
            body='This belongs to a different institution.',
            institution=other_institution,
        )
        self.client.force_login(admin_user)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        response = self.client.get(reverse('inbox'))

        self.assertContains(response, visible.subject)
        self.assertNotContains(response, hidden.subject)

    @override_settings(INBOX_FLAG_ESCALATION_HOURS=48)
    def test_unacknowledged_flag_is_escalated_to_hod_after_configured_hours(self):
        hod_user = User.objects.create_user(username='flag_hod', password='password123')
        UserProfile.objects.create(
            user=hod_user,
            role='hod',
            institution=self.institution,
            department='CSE',
        )
        model_version = RiskModelVersion.objects.create(
            version_name='inbox-escalation-test',
            institution=self.institution,
        )
        snapshot = RiskSnapshot.objects.create(
            student=self.student,
            model_version=model_version,
            score=25,
        )
        alert = Alert.objects.create(
            student=self.student,
            mentor=self.mentor,
            risk_snapshot=snapshot,
            message='A support flag needs review.',
            created_at=timezone.now() - timedelta(hours=47),
        )

        self.assertEqual(
            escalate_unacknowledged_inbox_flags.apply().get(),
            {'escalated': 0, 'messages_created': 0},
        )
        alert.created_at = timezone.now() - timedelta(hours=49)
        alert.save(update_fields=['created_at'])

        result = escalate_unacknowledged_inbox_flags.apply().get()

        self.assertEqual(result, {'escalated': 1, 'messages_created': 1})
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ESCALATED)
        self.assertTrue(Message.objects.filter(
            recipient=hod_user,
            category='escalated_cases',
            group_key=f'unacknowledged-alert-{alert.pk}',
        ).exists())
        self.assertEqual(
            escalate_unacknowledged_inbox_flags.apply().get(),
            {'escalated': 0, 'messages_created': 0},
        )

    def test_mandatory_message_cannot_be_deleted(self):
        message = Message.objects.create(
            recipient=self.student_user,
            category='system',
            subject='Required privacy notice',
            body='Please review this notice.',
            is_mandatory=True,
        )
        self.client.force_login(self.student_user)

        response = self.client.post(reverse('delete_inbox_message', args=[message.pk]))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Message.objects.filter(pk=message.pk).exists())
        with self.assertRaises(ValueError):
            message.delete()

    def test_non_mandatory_parent_cannot_cascade_delete_mandatory_reply(self):
        parent = Message.objects.create(
            recipient=self.student_user,
            category='mentor',
            subject='Conversation',
            body='A conversation thread.',
        )
        mandatory_reply = Message.objects.create(
            recipient=self.student_user,
            category='meetings',
            subject='Meeting change',
            body='This meeting time changed.',
            is_mandatory=True,
            parent_message=parent,
        )

        with self.assertRaises(ValueError):
            parent.delete()

        self.assertTrue(Message.objects.filter(pk=mandatory_reply.pk).exists())

    def test_alert_emails_include_only_a_generic_message_and_login_link(self):
        alert = SimpleNamespace(mentor=SimpleNamespace(email='mentor@example.com'))

        _alert_email(alert)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, 'Aapke liye naya message hai')
        self.assertIn('/login/', mail.outbox[0].body)
        self.assertNotIn('Private Student Name', mail.outbox[0].body)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_scheduled_department_reports_include_only_latest_department_aggregates(self):
        first_institution = Institution.objects.create(name='Report University')
        second_institution = Institution.objects.create(name='Other Report University')
        profiles = []
        for username, institution, department in (
            ('hod-cse', first_institution, 'CSE'),
            ('hod-ece', first_institution, 'ECE'),
            ('hod-other', second_institution, 'CSE'),
        ):
            user = User.objects.create_user(
                username=username, password='password123', email=f'{username}@example.edu'
            )
            profiles.append(UserProfile.objects.create(
                user=user, role='hod', institution=institution, department=department
            ))

        first_model = RiskModelVersion.objects.create(
            version_name='report-first', institution=first_institution
        )
        second_model = RiskModelVersion.objects.create(
            version_name='report-second', institution=second_institution
        )
        rows = (
            (first_institution, first_model, 'CSE', 'high', 'Private CSE Student'),
            (first_institution, first_model, 'CSE', 'low', 'Another CSE Student'),
            (first_institution, first_model, 'ECE', 'watch', 'Private ECE Student'),
            (second_institution, second_model, 'CSE', 'high', 'Foreign Student'),
        )
        for index, (institution, model, department, band, name) in enumerate(rows):
            student = Student.objects.create(
                student_id=f'REPORT-{index}',
                name=name,
                email=f'report-{index}@example.edu',
                institution=institution,
                department=department,
            )
            RiskSnapshot.objects.create(student=student, model_version=model, band=band, score=80)

        result = send_scheduled_department_reports.apply().get()

        self.assertEqual(result, {'reports_sent': 3})
        self.assertEqual(len(mail.outbox), 3)
        cse_report = next(message for message in mail.outbox if message.to == ['hod-cse@example.edu'])
        self.assertIn('Students with a current assessment: 2', cse_report.body)
        self.assertIn('High: 1', cse_report.body)
        self.assertIn('Low: 1', cse_report.body)
        self.assertNotIn('Private CSE Student', cse_report.body)
        self.assertNotIn('Private ECE Student', cse_report.body)
        self.assertNotIn('Foreign Student', cse_report.body)
