"""Keep admin flags in step with admin access whenever an input to it changes.

Inputs: sign-in, MFA devices (allauth's signals, and deletes in Django admin), the user's
email addresses, and allowlist entries. The hourly sync_staff_flags task catches anything
else, and the admin gate re-checks access on every request.
"""

from typing import Any

from allauth.account.models import EmailAddress
from allauth.account.signals import user_logged_in as allauth_user_logged_in
from allauth.mfa import signals as mfa_signals
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from thelist.accounts import known_device
from thelist.accounts.admin_access import sync_staff_flags
from thelist.accounts.models import AdminAllowlistEntry, User, minimise_extra_data


@receiver(user_logged_in)
def _on_login(sender: Any, user: Any, request: Any = None, **kwargs: Any) -> None:
    sync_staff_flags(user)


@receiver(allauth_user_logged_in)
def _on_allauth_login(sender: Any, user: Any, request: Any = None, **kwargs: Any) -> None:
    sociallogin = kwargs.get("sociallogin")
    if request is not None and sociallogin is not None and sociallogin.account.provider == "google":
        email = sociallogin.account.extra_data.get("email") or user.email
        request.google_hint_to_set = str(email).lower()  # LoginHintMiddleware stores it


@receiver(allauth_user_logged_in)
def _remember_device(sender: Any, user: Any, response: Any = None, **kwargs: Any) -> None:
    """Any successful sign-in marks this browser as known to the account (known_device)."""
    if response is not None:
        known_device.issue(response, user.pk)


@receiver(mfa_signals.authenticator_added)
@receiver(mfa_signals.authenticator_removed)
@receiver(mfa_signals.authenticator_reset)
def _on_mfa_change(sender: Any, user: Any, **kwargs: Any) -> None:
    sync_staff_flags(user)


@receiver(pre_save, sender=AdminAllowlistEntry)
def _remember_old_email(sender: Any, instance: AdminAllowlistEntry, **kwargs: Any) -> None:
    old = AdminAllowlistEntry.objects.filter(pk=instance.pk).values_list("email", flat=True)
    instance._old_email = old.first() if instance.pk else None  # type: ignore[attr-defined]


@receiver(post_save, sender=AdminAllowlistEntry)
@receiver(post_delete, sender=AdminAllowlistEntry)
def _on_allowlist_change(sender: Any, instance: AdminAllowlistEntry, **kwargs: Any) -> None:
    emails = {instance.email, getattr(instance, "_old_email", None)} - {None}
    for email in emails:
        ids = EmailAddress.objects.filter(email__iexact=email).values_list("user_id", flat=True)
        for user in User.objects.filter(pk__in=ids):
            sync_staff_flags(user)


@receiver(post_save, sender=EmailAddress)
@receiver(post_delete, sender=EmailAddress)
@receiver(post_delete, sender=Authenticator)
def _on_user_input_change(sender: Any, instance: Any, **kwargs: Any) -> None:
    user = User.objects.filter(pk=instance.user_id).first()
    if user is not None:
        sync_staff_flags(user)


@receiver(pre_save, sender=SocialAccount)
def _minimise_social_profile(sender: Any, instance: SocialAccount, **kwargs: Any) -> None:
    """Keep only the profile fields sign-in needs (privacy policy: data minimisation)."""
    instance.extra_data = minimise_extra_data(instance.extra_data)
