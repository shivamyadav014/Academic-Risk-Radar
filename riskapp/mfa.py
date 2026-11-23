import base64
import hashlib
import hmac
import secrets
import struct
import time

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import redirect

from governance.models import TOTPDevice

from .access import user_role

TOTP_INTERVAL = 30
TOTP_DIGITS = 6


def requires_mfa(user) -> bool:
    return user_role(user) in {'admin', 'dean'}


def _fernet() -> Fernet:
    key = settings.MFA_ENCRYPTION_KEY
    if not key and settings.DEBUG:
        key = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest()).decode()
    if not key:
        raise ImproperlyConfigured('MFA_ENCRYPTION_KEY is required to protect TOTP secrets.')
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise ImproperlyConfigured('MFA_ENCRYPTION_KEY must be a valid Fernet key.') from exc


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')


def encrypt_totp_secret(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_totp_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise ImproperlyConfigured('Stored TOTP secret cannot be decrypted; check MFA_ENCRYPTION_KEY.') from exc


def _totp_at_counter(secret: str, counter: int) -> str:
    padded = secret + '=' * (-len(secret) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** TOTP_DIGITS)
    return f'{value:0{TOTP_DIGITS}d}'


def totp_code(secret: str, at_time: float | None = None) -> str:
    return _totp_at_counter(secret, int((at_time or time.time()) // TOTP_INTERVAL))


def verify_totp(device: TOTPDevice, code: str, at_time: float | None = None) -> bool:
    if len(code) != TOTP_DIGITS or not code.isascii() or not code.isdigit():
        return False
    now_counter = int((at_time or time.time()) // TOTP_INTERVAL)
    try:
        secret = decrypt_totp_secret(device.secret_ciphertext)
    except ImproperlyConfigured:
        return False
    matched_counter = next(
        (
            counter
            for counter in range(now_counter - 1, now_counter + 2)
            if hmac.compare_digest(_totp_at_counter(secret, counter), code)
        ),
        None,
    )
    if matched_counter is None:
        return False
    updated = TOTPDevice.objects.filter(
        pk=device.pk, last_verified_counter__lt=matched_counter
    ).update(last_verified_counter=matched_counter)
    if updated:
        device.last_verified_counter = matched_counter
    return updated == 1


class AdminMfaMiddleware:
    ALLOWED_PATHS = {
        '/login/',
        '/logout/',
        '/mfa/setup/',
        '/mfa/challenge/',
        '/healthz/',
        '/readyz/',
        '/oidc/login/',
        '/oidc/callback/',
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.user.is_authenticated
            and requires_mfa(request.user)
            and not request.session.get('admin_mfa_verified')
            and request.path not in self.ALLOWED_PATHS
            and not request.path.startswith('/static/')
        ):
            device = TOTPDevice.objects.filter(user=request.user, confirmed=True).exists()
            return redirect('mfa_challenge' if device else 'mfa_setup')
        return self.get_response(request)
