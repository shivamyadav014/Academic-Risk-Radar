from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from governance.models import TOTPDevice

from .mfa import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    new_totp_secret,
    requires_mfa,
    verify_totp,
)
from .services import record_audit


def _is_admin(request):
    return request.user.is_authenticated and requires_mfa(request.user)


def _regenerate_totp_secret(device, request, *, warn_message=None):
    device.secret_ciphertext = encrypt_totp_secret(new_totp_secret())
    device.confirmed = False
    device.save(update_fields=['secret_ciphertext', 'confirmed'])
    if warn_message:
        messages.warning(request, warn_message)
    record_audit('administrator_mfa_setup_key_regenerated', actor=request.user.username)
    return decrypt_totp_secret(device.secret_ciphertext)


@login_required
@require_http_methods(['GET', 'POST'])
def setup_totp(request):
    if not _is_admin(request):
        return redirect('dashboard')
    device, _ = TOTPDevice.objects.get_or_create(
        user=request.user,
        defaults={'secret_ciphertext': encrypt_totp_secret(new_totp_secret())},
    )
    if device.confirmed:
        return redirect('dashboard' if request.session.get('admin_mfa_verified') else 'mfa_challenge')
    try:
        secret = decrypt_totp_secret(device.secret_ciphertext)
    except ImproperlyConfigured:
        secret = _regenerate_totp_secret(
            device,
            request,
            warn_message=(
                'Your saved authenticator setup was invalid. A fresh one-time code was generated; '
                'please enroll again.'
            ),
        )
    if request.method == 'POST':
        if request.POST.get('action') == 'regenerate':
            secret = _regenerate_totp_secret(
                device,
                request,
                warn_message='A new authenticator setup key was generated.',
            )
        else:
            code = request.POST.get('code', '').strip()
            if verify_totp(device, code):
                device.confirmed = True
                device.save(update_fields=['confirmed'])
                request.session['admin_mfa_verified'] = True
                record_audit('administrator_mfa_enrolled', actor=request.user.username)
                messages.success(request, 'Authenticator verification is enabled for this account.')
                return redirect('dashboard')
            messages.error(request, 'That code is invalid or expired. Try the current code from your authenticator.')
    label = quote(f'Academic Risk Radar:{request.user.email or request.user.username}')
    issuer = quote('Academic Risk Radar')
    provisioning_uri = (
        f'otpauth://totp/{label}?secret={secret}&issuer={issuer}&algorithm=SHA1&digits=6&period=30'
    )
    return render(request, 'riskapp/mfa_setup.html', {
        'secret': secret,
        'provisioning_uri': provisioning_uri,
    })


@login_required
@require_http_methods(['GET', 'POST'])
def challenge_totp(request):
    if not _is_admin(request):
        return redirect('dashboard')
    if request.session.get('admin_mfa_verified'):
        return redirect('dashboard')
    device = TOTPDevice.objects.filter(user=request.user, confirmed=True).first()
    if device is None:
        return redirect('mfa_setup')
    cache_key = f'admin-mfa-failures:{request.user.pk}'
    failure_count = cache.get(cache_key, 0)
    if failure_count >= 5:
        messages.error(request, 'Too many invalid codes. Sign out and try again after 15 minutes.')
        return render(request, 'riskapp/mfa_challenge.html', {'locked': True})
    if request.method == 'POST':
        code = request.POST.get('code', '').strip()
        if verify_totp(device, code):
            cache.delete(cache_key)
            request.session['admin_mfa_verified'] = True
            record_audit('administrator_mfa_verified', actor=request.user.username)
            return redirect('dashboard')
        try:
            decrypt_totp_secret(device.secret_ciphertext)
        except ImproperlyConfigured:
            device.secret_ciphertext = encrypt_totp_secret(new_totp_secret())
            device.confirmed = False
            device.save(update_fields=['secret_ciphertext', 'confirmed'])
            request.session.pop('admin_mfa_verified', None)
            messages.warning(
                request,
                'Your stored authenticator secret was invalid. Create a fresh setup code to continue.',
            )
            return redirect('mfa_setup')
        cache.add(cache_key, 0, timeout=900)
        cache.incr(cache_key)
        messages.error(request, 'That authenticator code is invalid or has already been used.')
    return render(request, 'riskapp/mfa_challenge.html', {'locked': False})
