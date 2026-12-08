"""Re-encrypt DB-stored secrets with the newest key in FIELD_ENCRYPTION_KEYS.

Rotation: prepend a new key to FIELD_ENCRYPTION_KEYS, deploy, run this command, then
remove the old key.
"""

from typing import Any

from allauth.mfa.models import Authenticator
from django.core.management.base import BaseCommand
from django.db import transaction

from thelist.accounts.models import DataExport
from thelist.core.crypto import rotate
from thelist.mail.models import QueuedEmail

# allauth encrypts one value per authenticator type through MFAAdapter.encrypt.
ENCRYPTED_FIELDS = {
    Authenticator.Type.TOTP: "secret",
    Authenticator.Type.RECOVERY_CODES: "seed",
}


class Command(BaseCommand):
    help = "Re-encrypt stored secrets (TOTP keys, recovery seeds, data exports) with newest key."

    def handle(self, *args: Any, **options: Any) -> None:
        count = 0
        with transaction.atomic():
            for auth in Authenticator.objects.select_for_update().filter(type__in=ENCRYPTED_FIELDS):
                field = ENCRYPTED_FIELDS[auth.type]
                auth.data[field] = rotate(auth.data[field])
                auth.save(update_fields=["data"])
                count += 1
            for export in DataExport.objects.select_for_update().exclude(payload__isnull=True):
                if isinstance(export.payload, dict) and isinstance(export.payload.get("enc"), str):
                    export.payload = {**export.payload, "enc": rotate(export.payload["enc"])}
                    export.save(update_fields=["payload"])
                    count += 1
            for queued in QueuedEmail.objects.select_for_update():
                queued.payload = rotate(queued.payload)
                queued.save(update_fields=["payload"])
                count += 1
        self.stdout.write(f"Re-encrypted {count} secret(s).")
