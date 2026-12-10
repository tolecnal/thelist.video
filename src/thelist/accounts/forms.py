from typing import Any

from allauth.mfa.webauthn.forms import AddWebAuthnForm
from django import forms
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from thelist.accounts.consent import record_acceptance
from thelist.accounts.models import User


def _policy_label() -> SafeString:
    return format_html(
        gettext(
            'I accept the <a href="{}" class="underline">privacy policy</a> and the '
            '<a href="{}" class="underline">terms of use</a>'
        ),
        reverse("privacy"),
        reverse("terms"),
    )


class ConsentFieldsMixin(forms.Form):
    age_confirmed = forms.BooleanField(required=True, label=_("I am 13 years or older"))
    accept_policy = forms.BooleanField(required=True, label="")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields["accept_policy"].label = _policy_label()

    def full_clean(self) -> None:
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                auto_id = (
                    self.auto_id % name
                    if isinstance(self.auto_id, str) and "%s" in self.auto_id
                    else name
                )
                self.fields[name].widget.attrs["aria-invalid"] = "true"
                self.fields[name].widget.attrs["aria-describedby"] = f"{auto_id}-error"


class ConsentSignupForm(ConsentFieldsMixin):
    """Extra fields for every allauth sign-up form (ACCOUNT_SIGNUP_FORM_CLASS)."""

    def signup(self, request: HttpRequest, user: User) -> None:
        record_acceptance(user)


class ConsentForm(ConsentFieldsMixin):
    """Re-acceptance after the policy version changes."""

    def __init__(self, *args: Any, require_age: bool = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not require_age:
            self.fields.pop("age_confirmed", None)


class AddPasskeyForm(AddWebAuthnForm):
    """allauth calls a key you can sign in with "passwordless"; we call it a passkey, and
    offer that by default (a key used only as a second factor is the exception here)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields["passwordless"]
        field.label = _("Use as a passkey")
        field.help_text = _(
            "Sign in with just this device or key, unlocked with your fingerprint, face or PIN."
        )
        field.initial = True
