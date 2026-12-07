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

    PERMANENT = (
        smtplib.SMTPRecipientsRefused,
        smtplib.SMTPSenderRefused,
        AnymailRecipientsRefused,
        AnymailInvalidAddress,
    )

    def get_retry_decision(self, *, exception: BaseException, job: Job) -> RetryDecision | None:
        if isinstance(exception, self.PERMANENT):
            return None
        return super().get_retry_decision(exception=exception, job=job)


# Waits 30, 90, 150, 210 and 270 s: 750 s in all.
@app.task(name="mail.deliver", retry=MailRetry(max_attempts=5, wait=30, linear_wait=60))
def deliver_email(message: dict[str, Any]) -> None:
    deserialize(message).send(using=DELIVERY_MAILER)
