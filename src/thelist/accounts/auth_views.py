"""Overrides of allauth views where the project's sign-in rules differ.

Sign-in is email + password, passkey, Google, or GitHub. Email-code login stays off,
and a user always keeps at least one way to sign in.
"""

from typing import Any

from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from allauth.mfa.webauthn.views import RemoveWebAuthnView
from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse

from thelist.accounts.adapters import LAST_METHOD_MESSAGE


def gone(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
    raise Http404


class RemovePasskeyView(RemoveWebAuthnView):
    """allauth deletes any passkey; refuse the last sign-in method."""

    def form_valid(self, form: Any) -> HttpResponse:
        if not get_mfa_adapter().can_delete_authenticator(self.get_object()):
            messages.error(self.request, LAST_METHOD_MESSAGE)
            return HttpResponseRedirect(reverse("mfa_list_webauthn"))
        response: HttpResponse = super().form_valid(form)
        return response


remove_passkey = RemovePasskeyView.as_view()
