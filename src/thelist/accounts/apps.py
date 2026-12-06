from django.apps import AppConfig
from django.contrib.admin import apps as admin_apps


class AccountsConfig(AppConfig):
    default = True
    name = "thelist.accounts"
    label = "accounts"

    def ready(self) -> None:
        from thelist.accounts import signals  # noqa: F401


class ThelistAdminConfig(admin_apps.AdminConfig):
    """Replaces django.contrib.admin so admin.site is the allowlist-gated site."""

    default = False
    default_site = "thelist.accounts.admin_access.ThelistAdminSite"
