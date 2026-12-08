import smtplib
from typing import Any

import attr
from anymail.exceptions import AnymailInvalidAddress, AnymailRecipientsRefused
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app
from procrastinate.jobs import Job
from procrastinate.retry import RetryDecision

from thelist.mail.backends import deserialize

DELIVERY_MAILER = "delivery"


@attr.dataclass(kw_only=True)
class MailRetry(RetryStrategy):
    """Retry a provider outage for about 12 minutes, inside the 15-minute life of a
    sign-in code; a later delivery would be useless. An address the provider refuses
    is not retried at all.
    """

    PERMANENT = (AnymailRecipientsRefused, AnymailInvalidAddress)

    def get_retry_decision(self, *, exception: BaseException, job: Job) -> RetryDecision | None:
        if _permanent(exception):
            return None
        return super().get_retry_decision(exception=exception, job=job)


def _permanent(exc: BaseException) -> bool:
    """Refusals that a retry can't fix. SMTP 4xx replies (throttling, greylisting,
    "try later") are temporary: only 5xx counts as permanent there."""
    if isinstance(exc, MailRetry.PERMANENT):
        return True
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return exc.smtp_code >= 500
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [code for code, _ in exc.recipients.values()]
        return bool(codes) and all(code >= 500 for code in codes)
    return False


# Mail runs ahead of other background work (poster downloads, imports): sign-in and
# re-authentication codes expire, and a person is waiting for them.
MAIL_PRIORITY = 100


# Waits 30, 90, 150, 210 and 270 s: 750 s in all.
@app.task(
    name="mail.deliver",
    retry=MailRetry(max_attempts=5, wait=30, linear_wait=60),
    priority=MAIL_PRIORITY,
)
def deliver_email(message: dict[str, Any]) -> None:
    deserialize(message).send(using=DELIVERY_MAILER)
