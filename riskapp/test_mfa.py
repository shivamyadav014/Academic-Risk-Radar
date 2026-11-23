from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from governance.models import AuditEntry, TOTPDevice
from profiles.models import UserProfile

from .mfa import decrypt_totp_secret, encrypt_totp_secret, totp_code, verify_totp


@override_settings(DEBUG=True, MFA_ENCRYPTION_KEY='')
class AdminMfaTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='mfa-admin', password='safe-password-123', email='admin@example.edu'
        )
        UserProfile.objects.create(user=self.admin, role='admin')

    def test_admin_password_login_requires_totp_enrollment_before_dashboard(self):
        response = self.client.post(reverse('login'), {
            'username': 'mfa-admin',
            'password': 'safe-password-123',
            'role': 'admin',
        })

        self.assertRedirects(response, reverse('mfa_setup'), fetch_redirect_response=False)
        dashboard = self.client.get(reverse('dashboard'))
        self.assertRedirects(dashboard, reverse('mfa_setup'), fetch_redirect_response=False)

    def test_dean_password_login_requires_totp_enrollment_before_dashboard(self):
        dean = User.objects.create_user(
            username='mfa-dean', password='safe-password-123', email='dean@example.edu'
        )
        UserProfile.objects.create(user=dean, role='dean')

        response = self.client.post(reverse('login'), {
            'username': 'mfa-dean',
            'password': 'safe-password-123',
            'role': 'dean',
        })

        self.assertRedirects(response, reverse('mfa_setup'), fetch_redirect_response=False)
        dashboard = self.client.get(reverse('dashboard'))
        self.assertRedirects(dashboard, reverse('mfa_setup'), fetch_redirect_response=False)

    def test_dean_can_enroll_and_verify_totp(self):
        dean = User.objects.create_user(
            username='mfa-dean-enrollment', password='safe-password-123'
        )
        UserProfile.objects.create(user=dean, role='dean')
        self.client.force_login(dean)

        setup = self.client.get(reverse('mfa_setup'))
        device = TOTPDevice.objects.get(user=dean)
        secret = decrypt_totp_secret(device.secret_ciphertext)
        self.assertContains(setup, secret)

        response = self.client.post(reverse('mfa_setup'), {'code': totp_code(secret)})

        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        device.refresh_from_db()
        self.assertTrue(device.confirmed)
        self.assertTrue(self.client.session['admin_mfa_verified'])

    def test_setup_encrypts_secret_and_enables_admin_after_valid_code(self):
        self.client.force_login(self.admin)
        setup = self.client.get(reverse('mfa_setup'))
        device = TOTPDevice.objects.get(user=self.admin)
        secret = decrypt_totp_secret(device.secret_ciphertext)
        self.assertContains(setup, secret)
        self.assertNotEqual(device.secret_ciphertext, secret)

        response = self.client.post(reverse('mfa_setup'), {'code': totp_code(secret)})

        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        device.refresh_from_db()
        self.assertTrue(device.confirmed)
        self.assertTrue(self.client.session['admin_mfa_verified'])
        self.assertTrue(AuditEntry.objects.filter(action='administrator_mfa_enrolled').exists())

    def test_pending_setup_key_can_be_regenerated_and_old_key_is_invalidated(self):
        self.client.force_login(self.admin)
        self.client.get(reverse('mfa_setup'))
        device = TOTPDevice.objects.get(user=self.admin)
        previous_secret = decrypt_totp_secret(device.secret_ciphertext)

        response = self.client.post(reverse('mfa_setup'), {'action': 'regenerate'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'A new authenticator setup key was generated.')
        device.refresh_from_db()
        current_secret = decrypt_totp_secret(device.secret_ciphertext)
        self.assertNotEqual(current_secret, previous_secret)
        self.assertNotContains(response, previous_secret)
        self.assertContains(response, current_secret)
        self.assertFalse(device.confirmed)
        self.assertTrue(AuditEntry.objects.filter(
            action='administrator_mfa_setup_key_regenerated',
            actor=self.admin.username,
        ).exists())
        self.assertFalse(verify_totp(device, totp_code(previous_secret)))

    def test_stale_ciphertext_is_regenerated_during_setup(self):
        self.client.force_login(self.admin)
        device, _ = TOTPDevice.objects.get_or_create(user=self.admin)
        device.secret_ciphertext = 'not-valid-fernet-data'
        device.confirmed = False
        device.save(update_fields=['secret_ciphertext', 'confirmed'])

        response = self.client.get(reverse('mfa_setup'))

        self.assertEqual(response.status_code, 200)
        device.refresh_from_db()
        self.assertNotEqual(device.secret_ciphertext, 'not-valid-fernet-data')
        self.assertContains(response, decrypt_totp_secret(device.secret_ciphertext))

    def test_challenge_accepts_current_code_then_blocks_replay(self):
        secret = 'JBSWY3DPEHPK3PXP'
        device = TOTPDevice.objects.create(
            user=self.admin,
            secret_ciphertext=encrypt_totp_secret(secret),
            confirmed=True,
        )
        self.client.force_login(self.admin)

        response = self.client.post(reverse('mfa_challenge'), {'code': totp_code(secret)})
        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        self.assertTrue(self.client.session['admin_mfa_verified'])
        self.assertFalse(verify_totp(device, totp_code(secret)))

    def test_non_admin_cannot_enroll_authenticator(self):
        self.client.force_login(self.admin)
        self.admin.profile.role = 'student'
        self.admin.profile.save(update_fields=['role'])

        response = self.client.get(reverse('mfa_setup'))

        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        self.assertFalse(TOTPDevice.objects.filter(user=self.admin).exists())
