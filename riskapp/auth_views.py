from django.contrib.auth import login
from django.contrib.auth.views import LoginView
from django.http import HttpResponseRedirect
from django.shortcuts import redirect

from governance.models import TOTPDevice

from .mfa import requires_mfa


class InstitutionLoginView(LoginView):
    def form_valid(self, form):
        user = form.get_user()
        login(self.request, user)
        if requires_mfa(user):
            self.request.session['admin_mfa_verified'] = False
            route = 'mfa_challenge' if TOTPDevice.objects.filter(user=user, confirmed=True).exists() else 'mfa_setup'
            return redirect(route)
        return HttpResponseRedirect(self.get_success_url())
