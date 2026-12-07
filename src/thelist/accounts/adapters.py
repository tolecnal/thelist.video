"""allauth adapters: the project's rules for sign-up, social linking and MFA secrets."""

from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.models import Authenticator
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from thelist.accounts.models import User
from thelist.core import crypto
from thelist.core.ratelimit import client_ip

QUIET_MESSAGES = {"account/messages/logged_in.txt", "account/messages/logged_out.txt"}

LAST_METHOD_MESSAGE = _(
    "Add another sign-in method (a passkey or another provider) before removing this one."
)


def _has_passkey(user_id: int) -> bool:
    keys = Authenticator.objects.filter(user_id=user_id, type=Authenticator.Type.WEBAUTHN)
    return bool(keys.exists())


class AccountAdapter(DefaultAccountAdapter):
    def get_client_ip(self, request: HttpRequest) -> str:
        """allauth's own rate limits key on the same client address as ours (behind Caddy
        and any front proxy), not on Caddy's address."""
        return client_ip(request)

    def add_message(
        self,
        request: HttpRequest,
        level: int,
        message_template: str | None = None,
        message_context: dict[str, Any] | None = None,
        extra_tags: str = "",
        message: str | None = None,
    ) -> None:
        """Signing in or out is visible in the header; no banner for it."""
        if message_template in QUIET_MESSAGES:
            return
        super().add_message(request, level, message_template, message_context, extra_tags, message)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def validate_disconnect(self, account: SocialAccount, accounts: Any) -> None:
        """A user must always keep at least one way to sign in (spec §8)."""
        others = [a for a in accounts if a.pk != account.pk]
        if not others and not _has_passkey(account.user_id):
            raise ValidationError(LAST_METHOD_MESSAGE)

    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        """Release an address held by an abandoned, never-usable account.

        Someone can start a sign-up with another person's address and never confirm it.
        When the address's owner arrives with a provider that verified it, delete that
        account if it has no verified address and no way to sign in; the owner then signs
        up normally. Accounts with any sign-in method are left alone.
        """
        if sociallogin.is_existing:
            return
        verified = {e.email.lower() for e in sociallogin.email_addresses if e.verified}
        for email in verified:
            abandoned = User.objects.filter(email__iexact=email).exclude(
                Q(emailaddress__verified=True)
                | Q(socialaccount__isnull=False)
                | Q(authenticator__isnull=False)
            )
            abandoned.delete()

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
