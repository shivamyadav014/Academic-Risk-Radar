from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from governance.models import AuditEntry
from profiles.models import FacultyMentor, Student, UserProfile
from scoring.models import RiskModelVersion, RiskSnapshot


class AiSupportAssistantTests(TestCase):
    def setUp(self):
        self.mentor_user = User.objects.create_user(username='mentor-ai', password='safe-pass')
        UserProfile.objects.create(user=self.mentor_user, role='mentor')
        mentor = FacultyMentor.objects.create(
            user=self.mentor_user, name='Mentor AI', email='mentor-ai@example.edu',
        )
        self.student = Student.objects.create(
            student_id='AI-001', name='Private Student', email='private@example.edu', mentor=mentor,
        )
        model = RiskModelVersion.objects.create(version_name='ai-test-model')
        self.snapshot = RiskSnapshot.objects.create(
            student=self.student,
            model_version=model,
            band='watch',
            score=58.0,
            contributing_factors={
                'ranked': [
                    {'name': 'attendance', 'observed_value': 72, 'weighted_contribution': 18, 'source_record_count': 3},
                    {'name': 'assignment', 'observed_value': 60, 'weighted_contribution': 12, 'source_record_count': 2},
                ],
                'trends': {'attendance': {'drop_percentage': 14}},
            },
        )

    @override_settings(AI_ASSISTANT_ENABLED=True, AI_OPENAI_ENABLED=False)
    def test_mentor_receives_local_support_guidance_and_audit_entry(self):
        self.client.force_login(self.mentor_user)

        response = self.client.post(reverse('student_detail', args=[self.student.pk]), {
            'question': 'How should I start the next check-in?',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'AI Support Assistant')
        self.assertContains(response, 'Local evidence summary')
        audit = AuditEntry.objects.get(action='ai_support_guidance.generated')
        self.assertEqual(audit.details['student_id'], self.student.pk)
        self.assertFalse(audit.details['used_external_provider'])
        self.assertNotIn('How should I start', str(audit.details))

    @override_settings(AI_ASSISTANT_ENABLED=True, AI_OPENAI_ENABLED=False)
    def test_attendance_focus_returns_a_specific_structured_plan(self):
        self.client.force_login(self.mentor_user)

        response = self.client.post(reverse('student_detail', args=[self.student.pk]), {
            'focus_area': 'attendance',
            'question': '',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Personalised support plan')
        self.assertContains(response, 'Recorded attendance: 72.0%')
        self.assertContains(response, 'What is making it harder to attend scheduled sessions')
        audit = AuditEntry.objects.get(action='ai_support_guidance.generated')
        self.assertEqual(audit.details['focus_area'], 'attendance')

    @override_settings(AI_ASSISTANT_ENABLED=True, AI_OPENAI_ENABLED=True)
    @patch('riskapp.ai_assistant._request_openai_guidance', return_value='Offer a supportive check-in.')
    def test_external_request_uses_deidentified_summary(self, request_guidance):
        self.client.force_login(self.mentor_user)

        response = self.client.post(reverse('student_detail', args=[self.student.pk]), {
            'question': 'Discuss a plan.',
            'use_external_ai': 'on',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Offer a supportive check-in.')
        summary = request_guidance.call_args.args[0]
        self.assertNotIn(self.student.name, str(summary))
        self.assertNotIn(self.student.email, str(summary))
        self.assertNotIn(self.student.student_id, str(summary))
        self.assertTrue(AuditEntry.objects.filter(
            action='ai_support_guidance.generated',
            details__used_external_provider=True,
        ).exists())
