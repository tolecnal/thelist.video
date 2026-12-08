"""Email backend that queues messages for the worker instead of sending them inline.

Requests that trigger mail (sign-up codes, notices) never wait on or fail because of the
mail server; the ``mail.deliver`` task sends through ``settings.MAIL_DELIVERY_BACKEND``.
"""

import json
from collections.abc import Sequence
from typing import Any

from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.core.mail.backends.base import BaseEmailBackend

from thelist.core.crypto import encrypt


def serialize(message: EmailMessage) -> dict[str, Any]:
    if message.attachments:
        raise ValueError("QueuedEmailBackend does not support attachments.")
    alternatives = getattr(message, "alternatives", [])
    return {
        "subject": str(message.subject),
        "body": str(message.body),
        "from_email": message.from_email,
        "to": list(message.to),
        "cc": list(message.cc),
        "bcc": list(message.bcc),
        "reply_to": list(message.reply_to),
        "headers": dict(message.extra_headers),
        "alternatives": [[str(content), mimetype] for content, mimetype in alternatives],
    }


def deserialize(data: dict[str, Any]) -> EmailMultiAlternatives:
    msg = EmailMultiAlternatives(
        subject=data["subject"],
        body=data["body"],
        from_email=data["from_email"],
        to=data["to"],
        cc=data["cc"],
        bcc=data["bcc"],
        reply_to=data["reply_to"],
        headers=data["headers"],
    )
    for content, mimetype in data["alternatives"]:
        msg.attach_alternative(content, mimetype)
    return msg


class QueuedEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        from thelist.mail.models import QueuedEmail, recipient_hashes_for
        from thelist.mail.tasks import deliver_email

        payloads = [serialize(m) for m in email_messages]  # validate all before queueing any
        for payload in payloads:
            queued = QueuedEmail.objects.create(
                payload=encrypt(json.dumps(payload)),
                recipient_hashes=recipient_hashes_for(payload),
            )
            deliver_email.defer(mail_id=queued.pk)
        return len(payloads)
