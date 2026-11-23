import logging

from authlib.integrations.base_client.errors import OAuthError
from authlib.integrations.django_client import OAuth
from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.models import User
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET

from governance.models import TOTPDevice

from .mfa import requires_mfa
from .services import record_audit

logger = logging.getLogger(__name__)
OIDC_NEXT_SESSION_KEY = 'oidc_next_url'


def _oidc_client():
    if not settings.OIDC_LOGIN_ENABLED:
        return None
    oauth = OAuth()
    oauth.register(
        name='institution',
        client_id=settings.OIDC_CLIENT_ID,
        client_secret=settings.OIDC_CLIENT_SECRET,
        server_metadata_url=settings.OIDC_DISCOVERY_URL,
        client_kwargs={'scope': 'openid email profile'},
    )
    return oauth.institution


@require_GET
def oidc_login(request):
    client = _oidc_client()
    if client is None:
        return HttpResponse('Institution SSO is not configured.', status=503)
    next_url = request.GET.get('next', '')
    request.session[OIDC_NEXT_SESSION_KEY] = (
        next_url
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
        else ''
    )
    return client.authorize_redirect(request, settings.OIDC_REDIRECT_URL)


@require_GET
def oidc_callback(request):
    client = _oidc_client()
    if client is None:
        return HttpResponse('Institution SSO is not configured.', status=503)
    try:
        token = client.authorize_access_token(request)
    except OAuthError:
        logger.warning('OIDC callback rejected by identity provider or state validation.')
        return HttpResponseBadRequest('Institution identity verification failed. Start sign-in again.')

    claims = token.get('userinfo')
    if claims is None:
        claims = client.userinfo(token=token)
    email = claims.get('email', '').strip() if claims else ''
    email_verified = claims.get('email_verified') is True if claims else False
    users = (
        User.objects.filter(email__iexact=email, is_active=True)
        if email and email_verified
        else User.objects.none()
    )
    if users.count() != 1:
        logger.warning('OIDC sign-in denied: email is unverified, unknown, inactive, or ambiguous.')
        return HttpResponseBadRequest(
            'This verified institution account is not linked to one active Academic Risk Radar account.'
        )

    user = users.get()
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    destination = request.session.pop(OIDC_NEXT_SESSION_KEY, '')
    if requires_mfa(user):
        request.session['admin_mfa_verified'] = False
        destination = (
            'mfa_challenge'
            if TOTPDevice.objects.filter(user=user, confirmed=True).exists()
            else 'mfa_setup'
        )
        response = redirect(destination)
    else:
        if destination and url_has_allowed_host_and_scheme(
            destination, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            response = redirect(destination)
        else:
            response = redirect('dashboard')
    record_audit(
        'oidc_sign_in',
        actor=user.username,
        details={'issuer': settings.OIDC_ISSUER_URL or settings.OIDC_DISCOVERY_URL},
    )
    return response
