"""Keep admin flags in step with admin access whenever an input to it changes."""

from typing import Any

from allauth.account.models import EmailAddress
from allauth.mfa import signals as mfa_signals
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from thelist.accounts.admin_access import sync_staff_flags
from thelist.accounts.models import AdminAllowlistEntry, User


@receiver(user_logged_in)
def _on_login(sender: Any, user: Any, **kwargs: Any) -> None:
    sync_staff_flags(user)


@receiver(mfa_signals.authenticator_added)
@receiver(mfa_signals.authenticator_removed)
@receiver(mfa_signals.authenticator_reset)
def _on_mfa_change(sender: Any, user: Any, **kwargs: Any) -> None:
    sync_staff_flags(user)


@receiver(post_save, sender=AdminAllowlistEntry)
@receiver(post_delete, sender=AdminAllowlistEntry)
def _on_allowlist_change(sender: Any, instance: AdminAllowlistEntry, **kwargs: Any) -> None:
    ids = EmailAddress.objects.filter(email__iexact=instance.email, verified=True).values_list(
        "user_id", flat=True
    )
    for user in User.objects.filter(pk__in=ids):
        sync_staff_flags(user)
