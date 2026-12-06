"""Forms that subclass allauth.socialaccount forms.

Kept apart from forms.py: allauth's social forms import ACCOUNT_SIGNUP_FORM_CLASS, which
lives in forms.py, so importing them there would be circular.
"""

from typing import Any

from allauth.socialaccount.adapter import get_adapter as get_social_adapter
from allauth.socialaccount.forms import DisconnectForm as SocialDisconnectForm
from django import forms


class DisconnectForm(SocialDisconnectForm):
    """allauth's form refuses to remove the last provider of any password-less user.

    Our users never have passwords, so apply the project rule instead: the last provider
    may go when the user has a passkey (SocialAccountAdapter.validate_disconnect).
    """

    def clean(self) -> dict[str, Any]:
        cleaned_data: dict[str, Any] = forms.Form.clean(self) or {}
        account = cleaned_data.get("account")
        if account:
            get_social_adapter().validate_disconnect(account, list(self.accounts))
        return cleaned_data
