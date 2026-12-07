"""Forms that subclass allauth.socialaccount forms.

Kept apart from forms.py: allauth's social forms import ACCOUNT_SIGNUP_FORM_CLASS, which
lives in forms.py, so importing them there would be circular.
"""

from typing import Any, cast

from allauth.socialaccount.adapter import get_adapter as get_social_adapter
from allauth.socialaccount.forms import DisconnectForm as SocialDisconnectForm
from django.core.exceptions import ValidationError


class DisconnectForm(SocialDisconnectForm):
    """allauth's checks, except its "no password" rule.

    allauth refuses to remove the last provider of a user without a usable password.
    Our users never have passwords, so that one rule is replaced by the project rule:
    the last provider may go when the user has a passkey
    (SocialAccountAdapter.validate_disconnect). Every other allauth check still runs;
    tests pin allauth's rules so an upgrade that changes them gets reviewed.
    """

    def clean(self) -> dict[str, Any]:
        try:
            return cast(dict[str, Any], super().clean())
        except ValidationError as e:
            if getattr(e, "code", None) != "no_password":
                raise
        cleaned_data: dict[str, Any] = self.cleaned_data
        account = cleaned_data.get("account")
        if account:
            get_social_adapter().validate_disconnect(account, list(self.accounts))
        return cleaned_data
