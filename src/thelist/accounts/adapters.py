"""allauth adapters: the project's rules for sign-up, social linking and MFA secrets."""

from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.models import Authenticator
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from thelist.core import crypto

LAST_METHOD_MESSAGE = _(
    "Add another sign-in method (a passkey or another provider) before removing this one."
)


def _has_passkey(user_id: int) -> bool:
    keys = Authenticator.objects.filter(user_id=user_id, type=Authenticator.Type.WEBAUTHN)
    return bool(keys.exists())


class AccountAdapter(DefaultAccountAdapter):
    pass


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def validate_disconnect(self, account: SocialAccount, accounts: Any) -> None:
        """A user must always keep at least one way to sign in (spec §8)."""
        others = [a for a in accounts if a.pk != account.pk]
        if not others and not _has_passkey(account.user_id):
            raise ValidationError(LAST_METHOD_MESSAGE)

    def can_authenticate_by_email(self, login: SocialLogin, email: str) -> bool:
        """Only link to an existing account whose own copy of the address is verified.

        allauth already requires the *provider* to report the address as verified; this
        also stops linking into an account someone created with an address they never
        confirmed.
        """
        if not super().can_authenticate_by_email(login, email):
            return False
        return bool(EmailAddress.objects.filter(email__iexact=email, verified=True).exists())


class MFAAdapter(DefaultMFAAdapter):
    def encrypt(self, text: str) -> str:
        return crypto.encrypt(text)

    def decrypt(self, encrypted_text: str) -> str:
        return crypto.decrypt(encrypted_text)

    def can_delete_authenticator(self, authenticator: Authenticator) -> bool:
        if authenticator.type != Authenticator.Type.WEBAUTHN:
            return bool(super().can_delete_authenticator(authenticator))
        user_id = authenticator.user_id
        other_keys = (
            Authenticator.objects.filter(user_id=user_id, type=Authenticator.Type.WEBAUTHN)
            .exclude(pk=authenticator.pk)
            .exists()
        )
        has_provider = SocialAccount.objects.filter(user_id=user_id).exists()
        return bool(other_keys or has_provider)
