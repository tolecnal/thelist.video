from typing import Any

from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from thelist.mail.backends import deserialize

DELIVERY_MAILER = "delivery"


@app.task(name="mail.deliver", retry=RetryStrategy(max_attempts=8, exponential_wait=5))
def deliver_email(message: dict[str, Any]) -> None:
    deserialize(message).send(using=DELIVERY_MAILER)
