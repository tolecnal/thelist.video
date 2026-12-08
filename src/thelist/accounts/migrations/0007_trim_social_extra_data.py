"""Trim profile data already stored for linked Google and GitHub accounts."""

from django.db import migrations

# A copy of accounts.models.SOCIAL_EXTRA_DATA_KEEP as it was when this migration was written.
KEEP = frozenset({"sub", "id", "email", "email_verified", "verified_email", "login"})


def trim(apps, schema_editor):  # type: ignore[no-untyped-def]
    SocialAccount = apps.get_model("socialaccount", "SocialAccount")
    for account in SocialAccount.objects.iterator():
        data = account.extra_data if isinstance(account.extra_data, dict) else {}
        trimmed = {k: v for k, v in data.items() if k in KEEP}
        if trimmed != account.extra_data:
            account.extra_data = trimmed
            account.save(update_fields=["extra_data"])


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0006_watch_region"),
        ("socialaccount", "0006_alter_socialaccount_extra_data"),
    ]

    operations = [migrations.RunPython(trim, migrations.RunPython.noop)]
