from typing import Any

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import HttpRequest

from thelist.accounts.admin_access import _verified_admin_email


@receiver(user_logged_in)
def sync_staff_flags(sender: Any, request: HttpRequest, user: Any, **kwargs: Any) -> None:
    """Keep is_staff/is_superuser in step with the allowlist (the live check is the gate)."""
    allowed = _verified_admin_email(user)
    if user.is_staff != allowed or user.is_superuser != allowed:
        user.is_staff = user.is_superuser = allowed
        user.save(update_fields=["is_staff", "is_superuser"])
