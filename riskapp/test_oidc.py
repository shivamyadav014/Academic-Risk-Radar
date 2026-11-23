from unittest.mock import patch

from django.contrib.auth.models import User
from django.http import HttpResponseRedirect
from django.test import TestCase, override_settings
from django.urls import reverse

from governance.models import AuditEntry, TOTPDevice
from profiles.models import UserProfile


@override_settings(
    OIDC_LOGIN_ENABLED=True,
    OIDC_CLIENT_ID='test-client',
    OIDC_CLIENT_SECRET='test-secret',
    OIDC_DISCOVERY_URL='https://id.example.edu/.well-known/openid-configuration',
    OIDC_REDIRECT_URL='https://risk.example.edu/oidc/callback/',
    OIDC_ISSUER_URL='https://id.example.edu',
)
class OidcLoginTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='linked-student', email='student@example.edu', password='safe-password-123'
        )
        UserProfile.objects.create(user=self.user, role='student')

    @patch('riskapp.oidc_views._oidc_client')
    def test_verified_existing_user_is_signed_in_and_audited(self, client_factory):
        oidc_client = client_factory.return_value
        oidc_client.authorize_redirect.return_value = HttpResponseRedirect('/identity-provider/')
        oidc_client.authorize_access_token.return_value = {
            'userinfo': {'email': self.user.email, 'email_verified': True},
        }
        started = self.client.get(reverse('oidc_login'), {'next': reverse('analytics')})
        self.assertRedirects(started, '/identity-provider/', fetch_redirect_response=False)

        response = self.client.get(reverse('oidc_callback'))

        self.assertRedirects(response, reverse('analytics'), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)
        self.assertTrue(AuditEntry.objects.filter(action='oidc_sign_in', actor=self.user.username).exists())

    @patch('riskapp.oidc_views._oidc_client')
    def test_unverified_email_is_not_authenticated(self, client_factory):
        client_factory.return_value.authorize_access_token.return_value = {
            'userinfo': {'email': self.user.email, 'email_verified': False},
        }

        response = self.client.get(reverse('oidc_callback'))

        self.assertEqual(response.status_code, 400)
        self.assertNotIn('_auth_user_id', self.client.session)

    @patch('riskapp.oidc_views._oidc_client')
    def test_unknown_email_is_not_auto_provisioned(self, client_factory):
        client_factory.return_value.authorize_access_token.return_value = {
            'userinfo': {'email': 'unknown@example.edu', 'email_verified': True},
        }

        response = self.client.get(reverse('oidc_callback'))

        self.assertEqual(response.status_code, 400)
        self.assertEqual(User.objects.count(), 1)

    @patch('riskapp.oidc_views._oidc_client')
    def test_oidc_admin_sign_in_is_gated_by_totp(self, client_factory):
        admin = User.objects.create_user(username='linked-admin', email='admin@example.edu')
        UserProfile.objects.create(user=admin, role='admin')
        TOTPDevice.objects.create(user=admin, secret_ciphertext='not-used', confirmed=True)
        client_factory.return_value.authorize_access_token.return_value = {
            'userinfo': {'email': admin.email, 'email_verified': True},
        }

        response = self.client.get(reverse('oidc_callback'))

        self.assertRedirects(response, reverse('mfa_challenge'), fetch_redirect_response=False)
        self.assertFalse(self.client.session['admin_mfa_verified'])
