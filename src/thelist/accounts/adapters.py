"""allauth adapters: the project's rules for sign-up, social linking and MFA secrets."""

from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from allauth.mfa.models import Authenticator
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.http import HttpRequest
from django.utils.crypto import get_random_string
from django.utils.translation import gettext_lazy as _

from thelist.accounts import known_device
from thelist.accounts.admin_access import MFA_ADMIN_TYPES
from thelist.accounts.models import abandoned_users
from thelist.core import crypto
from thelist.core.ratelimit import client_ip

QUIET_MESSAGES = {"account/messages/logged_in.txt", "account/messages/logged_out.txt"}

LAST_METHOD_MESSAGE = _(
    "Add another sign-in method (a password, passkey, or another provider) "
    "before removing this one."
)


def _is_passkey(authenticator: Authenticator) -> bool:
    """Whether a WebAuthn authenticator can sign in passwordlessly (not a 2FA-only key)."""
    if authenticator.type != Authenticator.Type.WEBAUTHN:
        return False
    return authenticator.wrap().is_passwordless is not False


def _has_passkey(user_id: int, *, exclude_pk: int | None = None) -> bool:
    keys = Authenticator.objects.filter(user_id=user_id, type=Authenticator.Type.WEBAUTHN)
    if exclude_pk is not None:
        keys = keys.exclude(pk=exclude_pk)
    return any(_is_passkey(k) for k in keys)


class AccountAdapter(DefaultAccountAdapter):
    def get_client_ip(self, request: HttpRequest) -> str:
        """allauth's own rate limits key on the same client address as ours (behind Caddy
        and any front proxy), not on Caddy's address."""
        return client_ip(request)

    def _get_login_attempts_cache_key(self, request: HttpRequest, **credentials: Any) -> str:
        """Failed logins from a browser that signed in to this account before are counted
        apart (``known_device``), so guesses from elsewhere cannot lock its owner out.

        Overrides a private allauth hook: tests/accounts/test_password_abuse.py pins it.
        """
        key: str = super()._get_login_attempts_cache_key(request, **credentials)
        login = str(credentials.get("email") or credentials.get("username") or "")
        device = known_device.device_for(request, login)
        return f"{key}:device:{device}" if device else key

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

    def get_reauthentication_methods(self, user: Any) -> list[dict[str, Any]]:
        """MFA-enabled accounts must reauthenticate with MFA, never password or email code."""
        methods: list[dict[str, Any]] = super().get_reauthentication_methods(user)
        if user.is_authenticated and get_mfa_adapter().is_mfa_enabled(user, types=MFA_ADMIN_TYPES):
            mfa_only = [m for m in methods if str(m.get("id", "")).startswith("mfa_reauthenticate")]
            if mfa_only:
                return mfa_only
        return methods

    def send_account_already_exists_mail(self, email: str) -> None:
        """Run a dummy password hash so existing-email signups match fresh Argon2id timing."""
        make_password(get_random_string(40))
        super().send_account_already_exists_mail(email)

    def send_password_reset_mail(self, user: Any, email: str, context: dict[str, Any]) -> None:
        """Send reset links only to verified addresses of accounts that have a password.

        A reset sets a password, so for an account that signs in only with a provider or
        passkey it would turn access to the inbox into a way in. Those users add a password
        from Settings, behind re-authentication.
        """
        if not user.has_usable_password():
            return
        if not EmailAddress.objects.filter(user=user, email__iexact=email, verified=True).exists():
            return
        super().send_password_reset_mail(user, email, context)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def validate_disconnect(self, account: SocialAccount, accounts: Any) -> None:
        """A user must always keep at least one way to sign in (spec §8)."""
        others = [a for a in accounts if a.pk != account.pk]
        if (
            not others
            and not _has_passkey(account.user_id)
            and not account.user.has_usable_password()
        ):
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
            abandoned_users().filter(email__iexact=email).delete()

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
        if not _is_passkey(authenticator):
            return True
        user_id = authenticator.user_id
        other_keys = _has_passkey(user_id, exclude_pk=authenticator.pk)
        has_provider = SocialAccount.objects.filter(user_id=user_id).exists()
        return bool(other_keys or has_provider or authenticator.user.has_usable_password())
