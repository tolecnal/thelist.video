"""Encrypted outbox for queued emails.

Procrastinate logs task arguments and keeps finished jobs in ``procrastinate_jobs``.
Storing the serialized email encrypted here means the job queue and worker logs only ever
see an opaque integer ``mail_id``, never addresses, sign-in codes or client metadata.
"""

from email.utils import parseaddr
from typing import Any, ClassVar

from django.db import models
from django.utils.crypto import salted_hmac


def recipient_hash(address: str) -> str:
    return salted_hmac(
        "thelist.mail.recipient", address.strip().lower(), algorithm="sha256"
    ).hexdigest()


def recipient_hashes_for(payload: dict[str, Any]) -> list[str]:
    found: set[str] = set()
    for field in ("to", "cc", "bcc"):
        for raw in payload.get(field) or []:
            addr = parseaddr(str(raw))[1].strip().lower()
            if addr:
                found.add(recipient_hash(addr))
    return sorted(found)


class QueuedEmail(models.Model):
    payload = models.TextField()
    recipient_hashes = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes: ClassVar = [models.Index(fields=["created_at"])]

    def __str__(self) -> str:
        return f"queued email #{self.pk}"
