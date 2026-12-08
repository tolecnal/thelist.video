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


@pytest.mark.django_db
def test_send_mail_only_queues(procrastinate_app, settings) -> None:
    from thelist.mail.models import QueuedEmail

    assert send_mail("Your code", "123456", None, ["a@example.com"]) == 1
    assert len(mail.outbox) == 0
    assert len(_mail_jobs(procrastinate_app)) == 1
    queued = QueuedEmail.objects.get()
    assert "123456" not in queued.payload and "a@example.com" not in queued.payload


@pytest.mark.django_db(transaction=True)
def test_worker_delivers_with_html_alternative(procrastinate_app, settings) -> None:
    from thelist.mail.models import QueuedEmail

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
    assert not QueuedEmail.objects.exists()  # deleted immediately on delivery


@pytest.mark.django_db(transaction=True)
def test_delivery_failure_does_not_break_the_request(procrastinate_app, settings) -> None:
    _delivery(settings, "tests.test_mail.ExplodingBackend")
    assert send_mail("s", "b", None, ["a@example.com"]) == 1
    _run(procrastinate_app)
    [job] = _mail_jobs(procrastinate_app)
    assert job["status"] == "todo"  # scheduled for retry, not lost
    assert job["attempts"] == 1


@pytest.mark.django_db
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


class RefusingBackend(BaseEmailBackend):
    def send_messages(self, email_messages):  # type: ignore[no-untyped-def]
        from smtplib import SMTPRecipientsRefused

        raise SMTPRecipientsRefused({"a@example.com": (550, b"no such user")})


def test_transient_failure_retries_within_code_lifetime() -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from thelist.mail.tasks import deliver_email

    strategy = deliver_email.retry_strategy
    waits = []
    for attempts in range(10):
        job = SimpleNamespace(attempts=attempts)
        decision = strategy.get_retry_decision(exception=SMTPException("down"), job=job)
        if decision is None:
            break
        assert decision.retry_at is not None
        waits.append((decision.retry_at - datetime.now(UTC)).total_seconds())
    assert len(waits) >= 4
    assert sum(waits) <= 900  # sign-in codes expire after 15 minutes


@pytest.mark.django_db(transaction=True)
def test_permanent_failure_is_not_retried(procrastinate_app, settings) -> None:
    _delivery(settings, "tests.test_mail.RefusingBackend")
    send_mail("s", "b", None, ["a@example.com"])
    _run(procrastinate_app)
    [job] = _mail_jobs(procrastinate_app)
    assert job["status"] == "failed"
    assert job["attempts"] == 1


@pytest.mark.django_db(transaction=True)
def test_signup_survives_mail_provider_down(procrastinate_app, settings, client) -> None:
    from tests.accounts.test_consent import CONSENT
    from thelist.accounts.models import User

    _delivery(settings, "tests.test_mail.ExplodingBackend")
    r = client.post("/accounts/signup/passkey/", {"email": "new@example.com", **CONSENT})
    assert r.status_code < 400
    assert User.objects.filter(email="new@example.com").exists()
    assert len(_mail_jobs(procrastinate_app)) == 1
    _run(procrastinate_app)
    [job] = _mail_jobs(procrastinate_app)
    assert job["status"] == "todo" and job["attempts"] == 1


@pytest.mark.parametrize(
    "exc",
    [
        __import__("smtplib").SMTPSenderRefused(451, b"try later", "from@example.com"),
        __import__("smtplib").SMTPRecipientsRefused({"a@example.com": (421, b"throttled")}),
        __import__("smtplib").SMTPRecipientsRefused(
            {"a@example.com": (550, b"no such user"), "b@example.com": (450, b"greylisted")}
        ),
    ],
)
def test_temporary_smtp_refusal_is_retried(exc) -> None:  # type: ignore[no-untyped-def]
    from types import SimpleNamespace

    from thelist.mail.tasks import deliver_email

    job = SimpleNamespace(attempts=0)
    assert deliver_email.retry_strategy.get_retry_decision(exception=exc, job=job) is not None


def test_permanent_smtp_sender_refusal_not_retried() -> None:
    from smtplib import SMTPSenderRefused
    from types import SimpleNamespace

    from thelist.mail.tasks import deliver_email

    exc = SMTPSenderRefused(553, b"sender rejected", "from@example.com")
    job = SimpleNamespace(attempts=0)
    assert deliver_email.retry_strategy.get_retry_decision(exception=exc, job=job) is None


def test_permanent_anymail_4xx_and_config_errors_not_retried() -> None:
    from types import SimpleNamespace

    from anymail.exceptions import AnymailAPIError, AnymailConfigurationError

    from thelist.mail.tasks import deliver_email

    job = SimpleNamespace(attempts=0)
    for exc in (
        AnymailConfigurationError("bad key"),
        AnymailAPIError("bad request", status_code=400),
        AnymailAPIError("unauthorized", status_code=401),
        AnymailAPIError("forbidden", status_code=403),
        AnymailAPIError("unprocessable", status_code=422),
    ):
        assert deliver_email.retry_strategy.get_retry_decision(exception=exc, job=job) is None
    # 429 and 500 from Resend ARE still retried.
    for transient in (
        AnymailAPIError("rate limited", status_code=429),
        AnymailAPIError("server error", status_code=500),
    ):
        assert (
            deliver_email.retry_strategy.get_retry_decision(exception=transient, job=job)
            is not None
        )


@pytest.mark.django_db(transaction=True)
def test_queued_mail_keeps_secrets_out_of_procrastinate_args_and_logs(
    procrastinate_app, caplog
) -> None:  # type: ignore[no-untyped-def]
    import logging

    with caplog.at_level(logging.INFO, logger="procrastinate"):
        send_mail("Your code", "SECRET-CODE-999", None, ["secret@example.com"])
        [job] = _mail_jobs(procrastinate_app)
        assert "secret@example.com" not in str(job["args"])
        assert "SECRET-CODE-999" not in str(job["args"])
        assert "mail_id" in job["args"]
        _run(procrastinate_app)
    assert "secret@example.com" not in caplog.text
    assert "SECRET-CODE-999" not in caplog.text
    assert [m.to for m in mail.outbox] == [["secret@example.com"]]
