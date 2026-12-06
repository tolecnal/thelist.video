"""Overrides of allauth views where the project's sign-in rules differ (spec §8).

Sign-in is Google, GitHub or a passkey. allauth's email-only sign-up and email-code login
are switched off, and a user keeps at least one way to sign in.
"""

from typing import Any

from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from allauth.mfa.webauthn.views import RemoveWebAuthnView
from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse

from thelist.accounts.adapters import LAST_METHOD_MESSAGE


def signup(request: HttpRequest) -> HttpResponse:
    """Plain email sign-up is not offered: new accounts start with a passkey or provider."""
    return HttpResponseRedirect(reverse("account_signup_by_passkey"))


def gone(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
    raise Http404


class RemovePasskeyView(RemoveWebAuthnView):
    """allauth deletes any passkey; refuse the last one when no provider is linked."""

    def form_valid(self, form: Any) -> HttpResponse:
        if not get_mfa_adapter().can_delete_authenticator(self.get_object()):
            messages.error(self.request, LAST_METHOD_MESSAGE)
            return HttpResponseRedirect(reverse("mfa_list_webauthn"))
        response: HttpResponse = super().form_valid(form)
        return response


remove_passkey = RemovePasskeyView.as_view()
