from smtplib import SMTPException

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives, send_mail
from django.core.mail.backends.base import BaseEmailBackend

from tests.conftest import PROD_DB, load_settings

LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@pytest.fixture(autouse=True)
def mailers(settings) -> None:
    # Django's test setup swaps mailers for locmem; use the real (queued) default here.
    settings.MAILERS = {
        "default": {"BACKEND": "thelist.mail.backends.QueuedEmailBackend"},
        "delivery": {"BACKEND": LOCMEM},
    }


def _delivery(settings, backend: str) -> None:
    settings.MAILERS = {**settings.MAILERS, "delivery": {"BACKEND": backend}}


class ExplodingBackend(BaseEmailBackend):
    def send_messages(self, email_messages):  # type: ignore[no-untyped-def]
        raise SMTPException("provider down")


def _run(app) -> None:
    app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)


def _mail_jobs(app) -> list[dict]:
    return [j for j in app.connector.jobs.values() if j["task_name"] == "mail.deliver"]


def test_send_mail_only_queues(procrastinate_app, settings) -> None:
    assert send_mail("Your code", "123456", None, ["a@example.com"]) == 1
    assert len(mail.outbox) == 0
    assert len(_mail_jobs(procrastinate_app)) == 1


def test_worker_delivers_with_html_alternative(procrastinate_app, settings) -> None:
    msg = EmailMultiAlternatives("Hi", "plain", None, ["a@example.com"], reply_to=["r@example.com"])
    msg.attach_alternative("<p>html</p>", "text/html")
    msg.send()
    _run(procrastinate_app)
    [sent] = mail.outbox
    assert sent.sent_using == "delivery"
    assert sent.subject == "Hi"
    assert sent.body == "plain"
    assert sent.from_email == settings.DEFAULT_FROM_EMAIL
    assert sent.to == ["a@example.com"]
    assert sent.reply_to == ["r@example.com"]
    assert sent.alternatives[0].content == "<p>html</p>"


def test_delivery_failure_does_not_break_the_request(procrastinate_app, settings) -> None:
    _delivery(settings, "tests.test_mail.ExplodingBackend")
    assert send_mail("s", "b", None, ["a@example.com"]) == 1
    _run(procrastinate_app)
    [job] = _mail_jobs(procrastinate_app)
    assert job["status"] == "todo"  # scheduled for retry, not lost
    assert job["attempts"] == 1


def test_attachments_are_rejected(procrastinate_app) -> None:
    msg = EmailMultiAlternatives("s", "b", None, ["a@example.com"])
    msg.attach("x.txt", "data", "text/plain")
    try:
        msg.send()
    except ValueError:
        pass
    else:
        raise AssertionError("attachments must be rejected")


def test_email_url_configures_smtp() -> None:
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "d = s.MAILERS['delivery']; o = d['OPTIONS']; "
        "print(d['BACKEND'], o['host'], o['port'], o['use_tls'], o['username'], o['password'])"
    )
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "EMAIL_URL": "smtp+tls://u:p@smtp.example.com:587",
        },
        code=code,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [
        "django.core.mail.backends.smtp.EmailBackend",
        "smtp.example.com",
        "587",
        "True",
        "u",
        "p",
    ]


def test_anymail_delivery_backend_from_env() -> None:
    code = (
        "import django; django.setup(); from django.conf import settings as s; "
        "print(s.MAILERS['delivery']['BACKEND'], s.ANYMAIL['POSTMARK_SERVER_TOKEN'])"
    )
    r = load_settings(
        {
            "SECRET_KEY": "k" * 50,
            "DATABASE_URL": PROD_DB,
            "ALLOWED_HOSTS": "x",
            "MAIL_DELIVERY_BACKEND": "anymail.backends.postmark.EmailBackend",
            "ANYMAIL_JSON": '{"POSTMARK_SERVER_TOKEN": "tok"}',
        },
        code=code,
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["anymail.backends.postmark.EmailBackend", "tok"]
