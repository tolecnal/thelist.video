"""allauth's login form, minus the email-code fallback (spec §8: no email sign-in).

With no password field, allauth's LoginForm turns an email-only POST into an email-code
login. Sign-in here is by provider or passkey, which do not use this form.
Kept out of forms.py: allauth.account.forms imports ACCOUNT_SIGNUP_FORM_CLASS from there.
"""

from typing import Any

from allauth.account.forms import LoginForm as AllauthLoginForm
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _


class LoginForm(AllauthLoginForm):
    def clean(self) -> dict[str, Any]:
        raise ValidationError(_("Sign in with Google, GitHub or a passkey."))
