import re
from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from alerts.models import Alert
from governance.models import AuditEntry
from interventions.models import Intervention, MentorChatRequest
from profiles.models import Course, Enrolment, FacultyMentor, Institution, Section, Student, UserProfile
from scoring.models import RiskModelVersion, RiskSnapshot

from .models import Message, Notification
from .tasks import (
    _alert_email,
    escalate_unacknowledged_hod_cases,
    escalate_unacknowledged_inbox_flags,
    send_scheduled_department_reports,
)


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

    def test_sidebar_unread_count_excludes_messages_outside_mentor_scope(self):
        other_mentor_user = User.objects.create_user(
            username='other_action_mentor',
            password='password123',
        )
        UserProfile.objects.create(
            user=other_mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        other_mentor = FacultyMentor.objects.create(
            user=other_mentor_user,
            name='Dr. Other Rao',
            email='other-rao@example.com',
            institution=self.institution,
            department='CSE',
        )
        other_student = Student.objects.create(
            student_id='INBOX-2',
            name='Other Mentee',
            email='other-student@example.com',
            institution=self.institution,
            department='CSE',
            mentor=other_mentor,
        )
        Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='Out-of-scope update',
            body='This update belongs to another mentor.',
            related_object=other_student,
            institution=self.institution,
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('mentor_interventions'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['inbox_unread_count'], 0)
        self.assertNotContains(response, 'aria-label="1 unread messages"')

    def create_hod_user(self):
        user = User.objects.create_user(username='action_hod', password='password123')
        UserProfile.objects.create(
            user=user,
            role='hod',
            institution=self.institution,
            department='CSE',
        )
        return user

    def test_mentor_escalation_shows_case_context_and_notifies_authorized_hod(self):
        hod = self.create_hod_user()
        other_hod = User.objects.create_user(username='other_department_hod', password='password123')
        UserProfile.objects.create(
            user=other_hod, role='hod', institution=self.institution, department='EEE',
        )
        original = Message.objects.create(
            recipient=self.mentor_user, sender=self.student_user,
            category='help_requests', subject='Help with attendance',
            body='Please discuss my attendance.', related_object=self.student,
            institution=self.institution,
        )
        self.client.force_login(self.mentor_user)
        response = self.client.post(reverse('inbox_message_action', args=[original.pk]), {
            'action': 'escalate_hod',
        })
        self.assertEqual(response.status_code, 302)
        case = Message.objects.get(recipient=hod, category='escalated_cases')
        notification = Notification.objects.get(user=hod, inbox_message=case, kind='staff_update')
        self.assertFalse(Message.objects.filter(recipient=other_hod, category='escalated_cases').exists())

        self.client.force_login(hod)
        dashboard = self.client.get(reverse('inbox'))
        self.assertEqual(dashboard.context['unread_notification_count'], 1)
        dropdown = self.client.get(reverse('notification_dropdown'))
        self.assertContains(dropdown, reverse('inbox_detail', args=[case.pk]))
        detail = self.client.get(reverse('inbox_detail', args=[case.pk]))
        self.assertContains(detail, self.student.name)
        self.assertContains(detail, self.student.student_id)
        self.assertContains(detail, 'Please discuss my attendance.')
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

        self.client.force_login(other_hod)
        self.assertEqual(self.client.get(reverse('inbox_detail', args=[case.pk])).status_code, 404)

    def test_admin_system_message_does_not_offer_staff_acknowledgement(self):
        admin_user = User.objects.create_user(username='action_admin', password='password123')
        system_message = Message.objects.create(
            recipient=self.mentor_user,
            sender=admin_user,
            category='system',
            subject='Admin notice',
            body='A general system announcement.',
            institution=self.institution,
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('inbox_detail', args=[system_message.pk]))

        self.assertContains(response, 'Admin notice')
        self.assertNotContains(response, 'Acknowledge')
        action_response = self.client.post(
            reverse('inbox_message_action', args=[system_message.pk]),
            {'action': 'acknowledge'},
        )
        self.assertEqual(action_response.status_code, 403)
        system_message.refresh_from_db()
        self.assertIsNone(system_message.acknowledged_at)

    def test_student_cannot_reply_to_system_broadcasts(self):
        admin_user = User.objects.create_user(username='reply_admin', password='password123')
        broadcast = Message.objects.create(
            recipient=self.student_user,
            sender=admin_user,
            category='system',
            subject='Campus notice',
            body='A general announcement for students.',
            institution=self.institution,
        )
        self.client.force_login(self.student_user)

        detail = self.client.get(reverse('inbox_detail', args=[broadcast.pk]))
        action = self.client.post(
            reverse('inbox_message_action', args=[broadcast.pk]),
            {'action': 'reply', 'note': 'I have a question.'},
        )

        self.assertNotContains(detail, 'Send reply')
        self.assertEqual(action.status_code, 403)
        self.assertFalse(Message.objects.filter(
            sender=self.student_user,
            category='help_requests',
        ).exists())

    def test_hod_reminder_creates_a_scoped_mentor_notification(self):
        hod_user = self.create_hod_user()
        original = Message.objects.create(
            recipient=self.mentor_user, sender=self.student_user, category='help_requests',
            subject='Attendance support', body='Please discuss my attendance.',
            related_object=self.student, institution=self.institution,
        )
        hod_case = Message.objects.create(
            recipient=hod_user,
            sender=self.mentor_user,
            category='escalated_cases',
            subject='A department case needs review',
            body='Please review this department case.',
            related_object=self.student,
            institution=self.institution,
            parent_message=original,
        )
        self.client.force_login(hod_user)

        response = self.client.post(
            reverse('inbox_message_action', args=[hod_case.pk]),
            {'action': 'remind_mentor'},
        )

        self.assertRedirects(response, reverse('inbox_detail', args=[hod_case.pk]))
        mentor_message = Message.objects.get(
            recipient=self.mentor_user,
            sender=hod_user,
            category='support_flags',
            subject='A department head sent a follow-up reminder',
        )
        notification = Notification.objects.get(
            user=self.mentor_user,
            kind='staff_update',
            inbox_message=mentor_message,
        )

        self.client.force_login(self.mentor_user)
        inbox_response = self.client.get(reverse('inbox'))
        poll_response = self.client.get(reverse('notification_updates'), {'after': 0})

        self.assertEqual(inbox_response.status_code, 200)
        self.assertEqual(inbox_response.context['inbox_unread_count'], 2)
        self.assertEqual(inbox_response.context['unread_notification_count'], 1)
        self.assertEqual(len(inbox_response.context['inbox_rows']), 2)
        self.assertContains(inbox_response, mentor_message.subject)
        dropdown_response = self.client.get(reverse('notification_dropdown'))
        self.assertContains(dropdown_response, mentor_message.subject)
        self.assertContains(dropdown_response, reverse('inbox_detail', args=[mentor_message.pk]))
        self.assertEqual(poll_response.status_code, 200)
        self.assertEqual(
            poll_response.json()['notifications'],
            [{
                'pk': notification.pk,
                'title': mentor_message.subject,
                'message': mentor_message.body,
            }],
        )
        detail = self.client.get(reverse('inbox_detail', args=[mentor_message.pk]))
        self.assertContains(detail, self.student.name)
        self.assertContains(detail, self.student.student_id)
        self.assertContains(detail, reverse('student_detail', args=[self.student.pk]))
        self.assertContains(detail, 'Please discuss my attendance.')
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

    def test_hod_can_send_a_custom_message_to_the_assigned_mentor(self):
        hod = self.create_hod_user()
        case = Message.objects.create(
            recipient=hod, sender=self.mentor_user, category='escalated_cases',
            subject='A department case needs review', body='Please review the case.',
            related_object=self.student, institution=self.institution,
        )
        self.client.force_login(hod)
        page = self.client.get(reverse('inbox_detail', args=[case.pk]))
        self.assertContains(page, 'Message to mentor (optional)')
        self.client.post(reverse('inbox_message_action', args=[case.pk]), {
            'action': 'remind_mentor', 'note': 'Please arrange an attendance follow-up this week.',
        })
        message = Message.objects.get(recipient=self.mentor_user, parent_message=case)
        self.assertEqual(message.body, 'Please arrange an attendance follow-up this week.')
        notification = Notification.objects.get(user=self.mentor_user, inbox_message=message)
        self.assertNotIn(message.body, notification.message)
        self.client.force_login(self.mentor_user)
        detail = self.client.get(reverse('inbox_detail', args=[message.pk]))
        self.assertContains(detail, message.body)
        self.assertContains(detail, self.student.name)

        self.client.force_login(hod)
        response = self.client.post(reverse('inbox_message_action', args=[case.pk]), {
            'action': 'remind_mentor', 'note': 'x' * 1001,
        }, follow=True)
        self.assertContains(response, 'under 1,000 characters')
        self.assertEqual(Message.objects.filter(recipient=self.mentor_user, parent_message=case).count(), 1)

    def test_hod_reassignment_notifies_the_newly_assigned_mentor(self):
        hod_user = self.create_hod_user()
        hod_case = Message.objects.create(
            recipient=hod_user,
            sender=self.mentor_user,
            category='escalated_cases',
            subject='A department case needs review',
            body='Please review this department case.',
            related_object=self.student,
            institution=self.institution,
        )
        self.client.force_login(hod_user)

        response = self.client.post(
            reverse('inbox_message_action', args=[hod_case.pk]),
            {'action': 'reassign', 'mentor_id': self.mentor.pk},
        )

        self.assertRedirects(response, reverse('inbox_detail', args=[hod_case.pk]))
        mentor_message = Message.objects.get(
            recipient=self.mentor_user,
            sender=hod_user,
            category='support_flags',
            subject='A student was assigned to your support queue',
        )
        notification = Notification.objects.get(
            user=self.mentor_user,
            kind='staff_update',
            inbox_message=mentor_message,
        )
        self.client.force_login(self.mentor_user)
        response = self.client.get(reverse('notification_updates'), {'after': 0})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['notifications'][0]['pk'], notification.pk)
        self.assertEqual(response.json()['notifications'][0]['title'], mentor_message.subject)
        detail = self.client.get(reverse('inbox_detail', args=[mentor_message.pk]))
        self.assertContains(detail, self.student.name)
        self.assertContains(detail, self.student.student_id)

    def test_staff_update_notification_is_not_visible_to_an_unassigned_mentor(self):
        other_mentor_user = User.objects.create_user(username='other_action_mentor', password='password123')
        UserProfile.objects.create(
            user=other_mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        notification_message = Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='A private support queue update',
            body='Only the assigned mentor can see this.',
            related_object=self.student,
            institution=self.institution,
        )
        Notification.objects.create(
            user=self.mentor_user,
            kind='staff_update',
            title=notification_message.subject,
            message=notification_message.body,
            inbox_message=notification_message,
        )
        self.client.force_login(other_mentor_user)

        response = self.client.get(reverse('notification_updates'), {'after': 0})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['notifications'], [])

    def test_role_categories_match_the_workspace(self):
        expected = {
            'student': ('Mentor', 'Attendance', 'Deadlines', 'System'),
            'instructor': ('Support flags', 'Help requests', 'Meetings', 'Follow-ups due'),
            'mentor': ('Support flags', 'Help requests', 'Meetings', 'Follow-ups due'),
            'hod': ('Dean messages', 'Escalated cases', 'SLA breaches', 'Mentor workload', 'Weekly summary'),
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

    def test_dean_message_is_visible_in_hod_inbox(self):
        hod_user = self.create_hod_user()
        dean_user = User.objects.create_user(username='action_dean', password='password123')
        UserProfile.objects.create(
            user=dean_user,
            role='dean',
            institution=self.institution,
        )
        request_message = Message.objects.create(
            recipient=dean_user,
            sender=hod_user,
            category='approvals',
            subject='Department request',
            body='Please review this request.',
            institution=self.institution,
        )
        self.client.force_login(dean_user)
        session = self.client.session
        session['admin_mfa_verified'] = True
        session.save()

        response = self.client.post(
            reverse('inbox_message_action', args=[request_message.pk]),
            {'action': 'message_hod', 'note': 'Please provide the updated summary.'},
        )

        self.assertRedirects(response, reverse('inbox_detail', args=[request_message.pk]))
        dean_message = Message.objects.get(
            recipient=hod_user,
            category='dean_messages',
            subject='A message from the dean',
        )
        self.client.force_login(hod_user)
        inbox_response = self.client.get(reverse('inbox') + '?category=dean_messages')
        self.assertContains(inbox_response, dean_message.subject)
        self.assertContains(inbox_response, 'Please provide the updated summary.')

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
            related_object=self.student,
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
        confirmation = Message.objects.get(
            recipient=self.mentor_user,
            parent_message=meeting,
            subject='Meeting confirmed',
            category='meetings',
        )
        self.assertEqual(confirmation.action_state, 'confirmed')
        self.assertTrue(Notification.objects.filter(
            user=self.mentor_user,
            kind='staff_update',
            inbox_message=confirmation,
        ).exists())
        self.client.force_login(self.mentor_user)
        self.assertContains(
            self.client.get(reverse('inbox'), {'category': 'meetings'}),
            'Meeting confirmed',
        )
        self.assertContains(
            self.client.get(reverse('notification_dropdown')),
            'Student confirmed a meeting',
        )
        response = self.client.post(
            reverse('inbox_message_action', args=[confirmation.pk]),
            {'action': 'acknowledge'},
        )
        self.assertRedirects(response, reverse('inbox_detail', args=[confirmation.pk]))
        confirmation.refresh_from_db()
        self.assertEqual(confirmation.action_state, 'confirmed')
        self.assertIsNotNone(confirmation.acknowledged_at)
        self.assertIsNotNone(confirmation.read_at)
        self.assertContains(
            self.client.get(reverse('inbox_detail', args=[confirmation.pk])),
            'You have reviewed this meeting update.',
        )
        self.assertContains(
            self.client.get(reverse('inbox_detail', args=[confirmation.pk])),
            'Confirmed',
        )

    def test_meeting_without_recorded_state_does_not_claim_response_is_pending(self):
        meeting = Message.objects.create(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='meetings',
            subject='Older meeting invitation',
            body='Review the proposed meeting details.',
            related_object=self.student,
            institution=self.institution,
        )
        self.client.force_login(self.student_user)

        response = self.client.get(reverse('inbox_detail', args=[meeting.pk]))

        self.assertContains(response, 'Status not recorded')
        self.assertNotContains(response, 'Awaiting response')

    def test_confirmed_thread_status_wins_over_legacy_acknowledged_reply_state(self):
        meeting = Message.objects.create(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='meetings',
            subject='Meeting invitation',
            body='Discuss a study plan.',
            related_object=self.student,
            institution=self.institution,
            action_state='confirmed',
            meeting_at=timezone.now() + timedelta(days=2),
        )
        confirmation = Message.objects.create(
            recipient=self.mentor_user,
            sender=self.student_user,
            category='meetings',
            subject='Meeting confirmed',
            body='The student confirmed the proposed meeting time.',
            related_object=self.student,
            parent_message=meeting,
            institution=self.institution,
            action_state='acknowledged',
            acknowledged_at=timezone.now(),
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('inbox_detail', args=[confirmation.pk]))

        self.assertContains(response, 'Status:</strong> Confirmed')
        self.assertContains(response, 'You have reviewed this meeting update.')
        confirmation.refresh_from_db()
        self.assertEqual(confirmation.action_state, 'acknowledged')

    def test_staff_schedules_meeting_and_student_sees_meetings_category(self):
        support_flag = Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='Check in with student',
            body='Offer a supportive conversation.',
            related_object=self.student,
            institution=self.institution,
        )
        meeting_time = timezone.localtime(
            timezone.now() + timedelta(days=2)
        ).replace(second=0, microsecond=0)
        self.client.force_login(self.mentor_user)

        self.assertContains(
            self.client.get(reverse('inbox_detail', args=[support_flag.pk])),
            'Send meeting invitation',
        )
        response = self.client.post(reverse('inbox_message_action', args=[support_flag.pk]), {
            'action': 'set_meeting',
            'meeting_at': meeting_time.strftime('%Y-%m-%dT%H:%M'),
            'meeting_location': 'Room 204',
            'note': 'Discuss a study plan.',
        })

        self.assertRedirects(response, reverse('inbox_detail', args=[support_flag.pk]))
        invitation = Message.objects.get(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='meetings',
            subject='Meeting invitation',
        )
        self.assertEqual(invitation.meeting_at, meeting_time)
        self.assertEqual(invitation.meeting_location, 'Room 204')
        self.assertTrue(invitation.is_mandatory)
        self.assertEqual(invitation.action_state, 'pending')
        self.assertTrue(Notification.objects.filter(
            user=self.student_user,
            kind='mentor_message',
            inbox_message=invitation,
        ).exists())

        self.client.force_login(self.student_user)
        inbox_response = self.client.get(reverse('inbox'), {'category': 'meetings'})
        self.assertContains(inbox_response, 'Meeting invitation')
        self.assertContains(inbox_response, 'Meetings')
        self.assertContains(
            self.client.get(reverse('notification_dropdown')),
            'Meeting invitation',
        )
        detail_response = self.client.get(reverse('inbox_detail', args=[invitation.pk]))
        self.assertContains(detail_response, 'Meeting time:')
        self.assertContains(detail_response, 'Room 204')
        self.assertContains(detail_response, 'Confirm meeting')
        self.assertContains(detail_response, 'Request a new time')

    def test_confirmed_meeting_on_inbox_item_cannot_be_invited_again(self):
        support_flag = Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='Check in with student',
            body='Offer a supportive conversation.',
            related_object=self.student,
            institution=self.institution,
        )
        invitation = Message.objects.create(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='meetings',
            subject='Meeting invitation',
            body='Discuss a study plan.',
            parent_message=support_flag,
            related_object=self.student,
            institution=self.institution,
            action_state='confirmed',
            meeting_at=timezone.now() + timedelta(days=2),
            is_mandatory=True,
        )
        self.client.force_login(self.mentor_user)

        response = self.client.get(reverse('inbox_detail', args=[support_flag.pk]))

        self.assertContains(response, 'Meeting invitation already sent.')
        self.assertContains(response, 'Status: Confirmed.')
        self.assertNotContains(response, 'Send meeting invitation')

        action_response = self.client.post(
            reverse('inbox_message_action', args=[support_flag.pk]),
            {
                'action': 'set_meeting',
                'meeting_at': timezone.localtime(
                    timezone.now() + timedelta(days=3)
                ).strftime('%Y-%m-%dT%H:%M'),
                'note': 'Discuss a follow-up plan.',
            },
            follow=True,
        )

        self.assertContains(
            action_response,
            'A meeting invitation already exists for this inbox item.',
        )
        self.assertEqual(
            Message.objects.filter(
                recipient=self.student_user,
                category='meetings',
                parent_message=support_flag,
            ).count(),
            1,
        )
        invitation.refresh_from_db()
        self.assertEqual(invitation.action_state, 'confirmed')

    def test_student_can_request_new_time_and_staff_can_send_revised_invitation(self):
        original_time = timezone.localtime(
            timezone.now() + timedelta(days=2)
        ).replace(second=0, microsecond=0)
        suggested_time = original_time + timedelta(days=1)
        meeting = Message.objects.create(
            recipient=self.student_user,
            sender=self.mentor_user,
            category='meetings',
            subject='Meeting invitation',
            body='Discuss a study plan.',
            related_object=self.student,
            institution=self.institution,
            action_state='pending',
            meeting_at=original_time,
            meeting_location='Room 204',
        )
        self.client.force_login(self.student_user)

        response = self.client.post(reverse('inbox_message_action', args=[meeting.pk]), {
            'action': 'reschedule_meeting',
            'meeting_at': suggested_time.strftime('%Y-%m-%dT%H:%M'),
            'note': 'I have a class at the proposed time.',
        })

        self.assertRedirects(response, reverse('inbox_detail', args=[meeting.pk]))
        meeting.refresh_from_db()
        self.assertEqual(meeting.action_state, 'reschedule_requested')
        request_message = Message.objects.get(
            recipient=self.mentor_user,
            parent_message=meeting,
            subject='Meeting time change requested',
        )
        self.assertEqual(request_message.meeting_at, suggested_time)
        self.assertTrue(Notification.objects.filter(
            user=self.mentor_user,
            kind='staff_update',
            inbox_message=request_message,
        ).exists())

        revised_time = suggested_time + timedelta(days=1)
        self.client.force_login(self.mentor_user)
        response = self.client.post(
            reverse('inbox_message_action', args=[request_message.pk]),
            {
                'action': 'set_meeting',
                'meeting_at': revised_time.strftime('%Y-%m-%dT%H:%M'),
                'meeting_location': 'Online, use the course meeting room',
                'note': 'Updated time as requested.',
            },
        )

        self.assertRedirects(response, reverse('inbox_detail', args=[request_message.pk]))
        meeting.refresh_from_db()
        request_message.refresh_from_db()
        self.assertEqual(meeting.action_state, 'pending')
        self.assertEqual(request_message.action_state, 'rescheduled')
        revised_invitation = Message.objects.get(
            recipient=self.student_user,
            category='meetings',
            subject='Meeting invitation',
            meeting_at=revised_time,
        )
        self.assertEqual(revised_invitation.parent_message_id, meeting.pk)
        self.assertTrue(Notification.objects.filter(
            user=self.student_user,
            kind='mentor_message',
            inbox_message=revised_invitation,
        ).exists())

        self.client.force_login(self.student_user)
        response = self.client.post(
            reverse('inbox_message_action', args=[revised_invitation.pk]),
            {'action': 'confirm_meeting'},
            follow=True,
        )
        self.assertContains(response, 'Meeting confirmed.')
        self.assertContains(response, 'Status:')
        self.assertContains(response, 'Confirmed')
        self.assertNotContains(response, 'Awaiting student response')
        meeting.refresh_from_db()
        revised_invitation.refresh_from_db()
        self.assertEqual(meeting.action_state, 'confirmed')
        self.assertEqual(revised_invitation.action_state, 'confirmed')

        # Older records may have a stale thread root despite a confirmed reply.
        meeting.action_state = 'pending'
        meeting.save(update_fields=['action_state'])
        confirmation = Message.objects.get(
            recipient=self.mentor_user,
            parent_message=revised_invitation,
            subject='Meeting confirmed',
        )
        self.client.force_login(self.mentor_user)
        response = self.client.get(reverse('inbox_detail', args=[confirmation.pk]))
        self.assertContains(response, 'Confirmed')
        self.assertNotContains(response, 'Awaiting student response')

    def test_meeting_invitation_requires_a_future_date_and_time(self):
        support_flag = Message.objects.create(
            recipient=self.mentor_user,
            category='support_flags',
            subject='Check in with student',
            body='Offer a supportive conversation.',
            related_object=self.student,
            institution=self.institution,
        )
        self.client.force_login(self.mentor_user)

        response = self.client.post(
            reverse('inbox_message_action', args=[support_flag.pk]),
            {
                'action': 'set_meeting',
                'meeting_at': '',
                'note': 'Discuss a study plan.',
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.redirect_chain,
            [(reverse('inbox_detail', args=[support_flag.pk]), 302)],
        )
        self.assertFalse(Message.objects.filter(
            recipient=self.student_user,
            category='meetings',
        ).exists())
        self.assertContains(response, 'Choose a meeting date and time.')
        past_time = timezone.localtime(
            timezone.now() - timedelta(days=1)
        ).strftime('%Y-%m-%dT%H:%M')
        past_response = self.client.post(
            reverse('inbox_message_action', args=[support_flag.pk]),
            {
                'action': 'set_meeting',
                'meeting_at': past_time,
                'note': 'Discuss a study plan.',
            },
            follow=True,
        )
        self.assertContains(past_response, 'Choose a future meeting date and time.')
        self.assertFalse(Message.objects.filter(
            recipient=self.student_user,
            category='meetings',
        ).exists())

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
        dean_user = User.objects.create_user(username='flag_dean', password='password123')
        UserProfile.objects.create(
            user=hod_user,
            role='hod',
            institution=self.institution,
            department='CSE',
        )
        UserProfile.objects.create(
            user=dean_user,
            role='dean',
            institution=self.institution,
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
        hod_message = Message.objects.get(
            recipient=hod_user,
            category='escalated_cases',
            group_key=f'unacknowledged-alert-{alert.pk}',
        )
        self.assertEqual(
            escalate_unacknowledged_hod_cases.apply().get(),
            {'escalated': 0, 'messages_created': 0},
        )
        hod_message.created_at = timezone.now() - timedelta(hours=49)
        hod_message.save(update_fields=['created_at'])
        dean_result = escalate_unacknowledged_hod_cases.apply().get()
        self.assertEqual(dean_result, {'escalated': 1, 'messages_created': 1})
        dean_message = Message.objects.get(
            recipient=dean_user,
            category='repeated_breaches',
            group_key=f'unacknowledged-hod-case-{hod_message.pk}',
        )
        self.assertTrue(dean_message.is_mandatory)
        self.assertIsNone(dean_message.related_content_type_id)
        self.assertNotIn(self.student.name, dean_message.body)
        self.assertTrue(Notification.objects.filter(
            user=dean_user,
            kind='escalation',
            inbox_message=dean_message,
        ).exists())
        self.assertEqual(
            escalate_unacknowledged_hod_cases.apply().get(),
            {'escalated': 0, 'messages_created': 0},
        )
        self.assertEqual(
            escalate_unacknowledged_inbox_flags.apply().get(),
            {'escalated': 0, 'messages_created': 0},
        )

    @override_settings(INBOX_FLAG_ESCALATION_HOURS=48)
    def test_hod_acknowledgement_prevents_escalation_to_dean(self):
        hod_user = User.objects.create_user(username='ack_hod', password='password123')
        dean_user = User.objects.create_user(username='ack_dean', password='password123')
        UserProfile.objects.create(
            user=hod_user,
            role='hod',
            institution=self.institution,
            department='CSE',
        )
        UserProfile.objects.create(
            user=dean_user,
            role='dean',
            institution=self.institution,
        )
        message = Message.objects.create(
            recipient=hod_user,
            category='escalated_cases',
            subject='A department case needs review',
            body='Please review this support case.',
            related_object=self.student,
            group_key='unacknowledged-alert-123',
            institution=self.institution,
            created_at=timezone.now() - timedelta(hours=49),
        )
        self.client.force_login(hod_user)

        detail = self.client.get(reverse('inbox_detail', args=[message.pk]))
        self.assertContains(detail, 'Acknowledge department case')

        response = self.client.post(
            reverse('inbox_message_action', args=[message.pk]),
            {'action': 'acknowledge'},
        )

        self.assertEqual(response.status_code, 302)
        message.refresh_from_db()
        self.assertIsNotNone(message.acknowledged_at)
        self.assertEqual(
            escalate_unacknowledged_hod_cases.apply().get(),
            {'escalated': 0, 'messages_created': 0},
        )
        self.assertFalse(Message.objects.filter(
            recipient=dean_user,
            category='repeated_breaches',
        ).exists())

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
            current_snapshot = RiskSnapshot.objects.create(
                student=student, model_version=model, band=band, score=80,
            )
            if index == 1:
                stale_snapshot = RiskSnapshot.objects.create(
                    student=student,
                    model_version=model,
                    band='high',
                    score=80,
                    score_date=current_snapshot.score_date - timedelta(days=1),
                    computed_at=current_snapshot.computed_at - timedelta(days=1),
                )
                self.assertGreater(stale_snapshot.pk, current_snapshot.pk)

        result = send_scheduled_department_reports.apply().get()

        self.assertEqual(result, {'reports_sent': 3})
        self.assertEqual(len(mail.outbox), 3)
        cse_report = next(message for message in mail.outbox if message.to == ['hod-cse@example.edu'])
        self.assertIn('Students with a current risk score: 2', cse_report.body)
        self.assertIn('High: 1', cse_report.body)
        self.assertIn('Low: 1', cse_report.body)
        self.assertNotIn('Private CSE Student', cse_report.body)
        self.assertNotIn('Private ECE Student', cse_report.body)
        self.assertNotIn('Foreign Student', cse_report.body)


class MentorAlertInboxTests(TestCase):
    def setUp(self):
        self.institution = Institution.objects.create(name='Mentor Alert Test University')
        self.mentor_user = User.objects.create_user(username='alert_mentor', password='password123')
        UserProfile.objects.create(
            user=self.mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        self.mentor = FacultyMentor.objects.create(
            user=self.mentor_user,
            name='Dr. Alert Mentor',
            email='alert-mentor@example.edu',
            institution=self.institution,
            department='CSE',
        )
        self.other_mentor_user = User.objects.create_user(
            username='other_alert_mentor',
            password='password123',
        )
        UserProfile.objects.create(
            user=self.other_mentor_user,
            role='mentor',
            institution=self.institution,
            department='CSE',
        )
        self.other_mentor = FacultyMentor.objects.create(
            user=self.other_mentor_user,
            name='Dr. Other Mentor',
            email='other-alert-mentor@example.edu',
            institution=self.institution,
            department='CSE',
        )
        self.model = RiskModelVersion.objects.create(
            version_name='mentor-alert-test-v1',
            institution=self.institution,
        )
        self.now = timezone.now()
        self.overdue = self.create_alert(
            'Aisha Khan', 'ALR-001', band=RiskSnapshot.RISK_HIGH,
            breach_at=self.now - timedelta(hours=1),
        )
        self.due_soon = self.create_alert(
            'Bilal Singh', 'ALR-002', band=RiskSnapshot.RISK_ELEVATED,
            breach_at=self.now + timedelta(hours=12),
        )
        self.on_track = self.create_alert(
            'Chandra Devi', 'ALR-003', status=Alert.STATUS_ESCALATED,
            band=RiskSnapshot.RISK_WATCH, breach_at=self.now + timedelta(days=3),
            escalated_at=self.now - timedelta(minutes=10),
        )
        self.acknowledged = self.create_alert(
            'Divya Patel', 'ALR-004', status=Alert.STATUS_ACKNOWLEDGED,
            band=RiskSnapshot.RISK_LOW, breach_at=self.now + timedelta(hours=2),
            acknowledged_at=self.now - timedelta(minutes=5),
        )
        self.flagged = self.create_alert(
            'Ehsan Rao', 'ALR-005', status=Alert.STATUS_RESOLVED,
            band=RiskSnapshot.RISK_LOW, false_positive=True,
        )
        self.no_deadline = self.create_alert(
            'Farah Das', 'ALR-006', band=RiskSnapshot.RISK_HIGH,
        )
        self.outside_alert = self.create_alert(
            'Outside Scope Student', 'ALR-999',
            mentor=self.other_mentor,
        )
        self.client.force_login(self.mentor_user)

    def create_alert(
        self,
        name,
        student_id,
        *,
        status=Alert.STATUS_PENDING,
        band=RiskSnapshot.RISK_HIGH,
        breach_at=None,
        acknowledged_at=None,
        escalated_at=None,
        false_positive=False,
        mentor=None,
    ):
        mentor = mentor or self.mentor
        student = Student.objects.create(
            student_id=student_id,
            name=name,
            email=f'{student_id.lower()}@example.edu',
            institution=self.institution,
            department='CSE',
            mentor=mentor,
        )
        snapshot = RiskSnapshot.objects.create(
            student=student,
            model_version=self.model,
            band=band,
            score=82,
            contributing_factors={
                'ranked': [{
                    'name': 'attendance',
                    'weighted_contribution': 12.5,
                    'observed_value': 62.0,
                    'source_record_count': 3,
                }],
            },
        )
        now = timezone.now()
        return Alert.objects.create(
            student=student,
            mentor=mentor,
            risk_snapshot=snapshot,
            message=f'{name} needs a supportive check-in.',
            status=status,
            breach_at=breach_at,
            acknowledged_at=acknowledged_at,
            escalated_at=escalated_at,
            resolved_at=now if status == Alert.STATUS_RESOLVED else None,
            false_positive_flagged_at=now if false_positive else None,
            false_positive_flagged_by=self.mentor_user if false_positive else None,
        )

    def result_ids(self, response):
        return {alert.pk for alert in response.context['page_obj'].object_list}

    def test_search_status_band_sla_and_false_positive_filters_query_records(self):
        cases = (
            ({'q': 'Aisha'}, {self.overdue.pk}),
            ({'q': 'ALR-002'}, {self.due_soon.pk}),
            ({'status': Alert.STATUS_PENDING}, {
                self.overdue.pk, self.due_soon.pk, self.no_deadline.pk,
            }),
            ({'status': Alert.STATUS_ACKNOWLEDGED}, {self.acknowledged.pk}),
            ({'status': Alert.STATUS_ESCALATED}, {self.on_track.pk}),
            ({'status': Alert.STATUS_RESOLVED}, {self.flagged.pk}),
            ({'band': RiskSnapshot.RISK_HIGH}, {self.overdue.pk, self.no_deadline.pk}),
            ({'band': RiskSnapshot.RISK_ELEVATED}, {self.due_soon.pk}),
            ({'band': RiskSnapshot.RISK_WATCH}, {self.on_track.pk}),
            ({'band': RiskSnapshot.RISK_LOW}, {self.acknowledged.pk, self.flagged.pk}),
            ({'sla': 'overdue'}, {self.overdue.pk}),
            ({'sla': 'due_24h'}, {self.due_soon.pk}),
            ({'sla': 'on_track'}, {self.on_track.pk}),
            ({'sla': 'no_deadline'}, {self.no_deadline.pk}),
            ({'false_positive': 'flagged'}, {self.flagged.pk}),
            ({'false_positive': 'unflagged'}, {
                self.overdue.pk, self.due_soon.pk, self.on_track.pk,
                self.acknowledged.pk, self.no_deadline.pk,
            }),
            ({
                'q': 'ALR-001',
                'status': Alert.STATUS_PENDING,
                'band': RiskSnapshot.RISK_HIGH,
                'sla': 'overdue',
                'false_positive': 'unflagged',
            }, {self.overdue.pk}),
        )
        for filters, expected in cases:
            with self.subTest(filters=filters):
                response = self.client.get(reverse('mentor_inbox'), filters)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.result_ids(response), expected)

    def test_page_size_controls_pagination_and_rejects_unsupported_values(self):
        for index in range(6):
            self.create_alert(f'Page Student {index}', f'PAGE-{index:03d}')

        response = self.client.get(reverse('mentor_inbox'), {'page_size': '10'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].paginator.per_page, 10)
        self.assertEqual(response.context['page_obj'].paginator.num_pages, 2)
        self.assertContains(response, 'page_size=10')
        self.assertEqual(
            self.client.get(reverse('mentor_inbox'), {'page_size': '15'}).status_code,
            400,
        )

    def test_table_and_card_views_offer_selection_and_selected_bulk_actions_are_scoped(self):
        response = self.client.get(reverse('mentor_inbox'))
        self.assertEqual(response.context['selectable_alert_count'], 5)
        self.assertContains(response, 'data-alert-select-all')
        self.assertContains(response, 'data-alert-checkbox')
        self.assertContains(response, 'Resolve selected')
        self.assertNotContains(response, 'All alerts on this page are resolved.')
        self.assertContains(response, 'data-alert-view="table"')
        self.assertContains(response, 'data-alert-view="cards"')
        self.assertContains(response, 'Leading factors · points')

        bulk_response = self.client.post(reverse('acknowledge_alerts'), {
            'alert_ids': [self.overdue.pk, self.outside_alert.pk],
        })
        self.assertRedirects(bulk_response, reverse('mentor_inbox'))
        self.overdue.refresh_from_db()
        self.outside_alert.refresh_from_db()
        self.assertEqual(self.overdue.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(self.outside_alert.status, Alert.STATUS_PENDING)
        self.assertTrue(AuditEntry.objects.filter(
            action='alert.bulk_acknowledged',
            details__alert_id=self.overdue.pk,
        ).exists())

        resolve_response = self.client.post(reverse('resolve_alerts'), {
            'alert_ids': [self.due_soon.pk],
        })
        self.assertRedirects(resolve_response, reverse('mentor_inbox'))
        self.due_soon.refresh_from_db()
        self.assertEqual(self.due_soon.status, Alert.STATUS_RESOLVED)
        self.assertTrue(AuditEntry.objects.filter(
            action='alert.bulk_resolved',
            details__alert_id=self.due_soon.pk,
        ).exists())

    def test_bulk_controls_explain_when_all_alerts_on_page_are_resolved(self):
        Alert.objects.filter(mentor=self.mentor).update(
            status=Alert.STATUS_RESOLVED,
            resolved_at=self.now,
        )

        response = self.client.get(reverse('mentor_inbox'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['selectable_alert_count'], 0)
        self.assertContains(response, 'All alerts on this page are resolved.')
        self.assertContains(response, 'data-alert-select-all disabled')
        self.assertContains(
            response,
            'data-confirm="Acknowledge the selected alerts?" disabled',
        )
        self.assertContains(
            response,
            'data-confirm="Resolve the selected alerts?" disabled',
        )

    def test_drawer_displays_alert_sla_history_factors_and_related_interventions(self):
        self.overdue.status = Alert.STATUS_ACKNOWLEDGED
        self.overdue.acknowledged_at = self.now - timedelta(minutes=20)
        self.overdue.escalated_at = self.now - timedelta(minutes=30)
        self.overdue.save(update_fields=['status', 'acknowledged_at', 'escalated_at'])
        AuditEntry.objects.create(
            action='alert.acknowledged',
            actor=self.mentor_user.username,
            details={'alert_id': self.overdue.pk},
            institution=self.institution,
        )
        AuditEntry.objects.create(
            action='inbox.flag_escalated_to_hod',
            actor='system',
            details={'alert_id': self.overdue.pk},
            institution=self.institution,
        )
        Intervention.objects.create(
            student=self.overdue.student,
            mentor=self.mentor,
            alert=self.overdue,
            summary='Agreed to review attendance together.',
            follow_up_due_at=self.now + timedelta(days=2),
        )

        response = self.client.get(reverse('mentor_alert_drawer', args=[self.overdue.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Alert created')
        self.assertContains(response, 'Acknowledgement deadline')
        self.assertContains(response, 'after deadline')
        self.assertContains(response, 'Escalated to department head')
        self.assertContains(response, 'Attendance · 12.5 points')
        self.assertContains(response, 'Agreed to review attendance together.')

    def test_foreign_alert_urls_and_api_records_are_not_disclosed_or_mutated(self):
        self.assertEqual(
            self.client.get(reverse('mentor_alert_drawer', args=[self.outside_alert.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse('acknowledge_alert', args=[self.outside_alert.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse('api_acknowledge_alert', args=[self.overdue.pk])).status_code,
            405,
        )
        api_response = self.client.get(reverse('api_alerts'))
        self.assertEqual(api_response.status_code, 200)
        self.assertNotIn(
            self.outside_alert.pk,
            {item['id'] for item in api_response.json()['alerts']},
        )
        self.outside_alert.refresh_from_db()
        self.assertEqual(self.outside_alert.status, Alert.STATUS_PENDING)

        student_user = User.objects.create_user(username='alert_student', password='password123')
        UserProfile.objects.create(
            user=student_user,
            role='student',
            institution=self.institution,
        )
        self.client.force_login(student_user)
        self.assertEqual(
            self.client.post(reverse('api_acknowledge_alert', args=[self.overdue.pk])).status_code,
            403,
        )
        self.overdue.refresh_from_db()
        self.assertEqual(self.overdue.status, Alert.STATUS_PENDING)

    def test_resolved_alert_cannot_be_flagged_or_transitioned_again(self):
        resolved_at = self.flagged.resolved_at
        self.flagged.false_positive_flagged_at = None
        self.flagged.false_positive_flagged_by = None
        self.flagged.save(update_fields=['false_positive_flagged_at', 'false_positive_flagged_by'])

        response = self.client.post(reverse('flag_false_positive', args=[self.flagged.pk]))

        self.assertRedirects(response, reverse('mentor_inbox'))
        self.flagged.refresh_from_db()
        self.assertIsNone(self.flagged.false_positive_flagged_at)
        self.assertEqual(self.flagged.resolved_at, resolved_at)
