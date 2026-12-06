"""Re-encrypt DB-stored secrets with the newest key in FIELD_ENCRYPTION_KEYS.

Rotation: prepend a new key to FIELD_ENCRYPTION_KEYS, deploy, run this command, then
remove the old key.
"""

from typing import Any

from allauth.mfa.models import Authenticator
from django.core.management.base import BaseCommand
from django.db import transaction

from thelist.core.crypto import rotate


class Command(BaseCommand):
    help = "Re-encrypt stored secrets (MFA TOTP secrets) with the newest encryption key."

    def handle(self, *args: Any, **options: Any) -> None:
        count = 0
        with transaction.atomic():
            for auth in Authenticator.objects.select_for_update().filter(
                type=Authenticator.Type.TOTP
            ):
                auth.data["secret"] = rotate(auth.data["secret"])
                auth.save(update_fields=["data"])
                count += 1
        self.stdout.write(f"Re-encrypted {count} secret(s).")
