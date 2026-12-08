"""Security review fixes: privacy and retention (job queue, Sentry, logs, social data, policy)."""

import logging
from datetime import timedelta

import pytest
from allauth.socialaccount.models import SocialAccount
from django.db import connection
from django.utils import timezone

from thelist.core import errors
from thelist.lists.models import ListImport

pytestmark = pytest.mark.django_db


# ---- Sentry gets no IP addresses, referrers or share tokens, and adds no trace headers


def _event() -> dict:  # type: ignore[type-arg]
    return {
        "request": {
            "url": "https://thelist.video/u/s3cret-token/",
            "headers": {
                "X-Forwarded-For": "198.51.100.7",
                "X-Real-IP": "198.51.100.7",
                "Forwarded": "for=198.51.100.7",
                "Referer": "https://thelist.video/u/s3cret-token/",
                "User-Agent": "test",
            },
            "env": {"REMOTE_ADDR": "198.51.100.7"},
        },
        "exception": {
            "values": [{"type": "Http404", "value": "No list at /u/s3cret-token/export/"}]
        },
        "logentry": {"message": "Not Found: /u/s3cret-token/card.jpg"},
    }


def test_sentry_drops_addresses_and_referrer() -> None:
    event = errors.scrub(_event(), {})
    assert event is not None
    assert set(event["request"]["headers"]) == {"User-Agent"}
    assert "env" not in event["request"]
    assert "198.51.100.7" not in str(event)


def test_sentry_redacts_share_tokens_everywhere() -> None:
    event = errors.scrub(_event(), {})
    assert "s3cret-token" not in str(event)
    assert "/u/[Filtered]" in event["exception"]["values"][0]["value"]


def test_sentry_does_not_propagate_traces(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import sentry_sdk
    from sentry_sdk.integrations.redis import RedisIntegration

    seen: dict = {}  # type: ignore[type-arg]
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: seen.update(kw))
    errors.init_sentry("https://key@example.invalid/1", "test", 0.0)
    assert seen["trace_propagation_targets"] == []
    assert seen["data_collection"]["http_headers"] == {"request": {"mode": "off"}}
    assert any(isinstance(i, RedisIntegration) for i in seen["disabled_integrations"])


def test_sentry_span_drops_request_headers_and_redacts_encoded_tokens() -> None:
    span = {
        "description": "GET /accounts/login/?next=%2Fu%2Fs3cret-token%2F&a=1",
        "attributes": {
            "http.request.header.x-forwarded-for": ["198.51.100.7"],
            "http.request.header.referer": ["https://thelist.video/u/s3cret-token/"],
            "db.redis.key": ":1:allauth:rl:login:ip:198.51.100.7",
            "http.response.status_code": 200,
        },
    }
    cleaned = errors.scrub_span(span)
    assert "198.51.100.7" not in str(cleaned)
    assert "s3cret-token" not in str(cleaned)
    assert "&a=1" in cleaned["description"]
    assert "http.request.header.x-forwarded-for" not in cleaned["attributes"]
    assert "http.request.header.referer" not in cleaned["attributes"]
    assert cleaned["attributes"]["http.response.status_code"] == 200


def test_log_formatter_redacts_encoded_tokens_and_exception_tracebacks() -> None:
    import json

    from thelist.settings import JsonFormatter

    try:
        raise RuntimeError("boom at ?next=%2Fu%2Fs3cret-token%2F&apikey=secretkey")
    except RuntimeError:
        import sys

        exc_info = sys.exc_info()
    record = logging.LogRecord(
        "thelist",
        logging.ERROR,
        __file__,
        1,
        "redirect ?next=%2Fu%2Fs3cret-token%2F&other=1",
        (),
        exc_info,
    )
    errors.RedactFilter().filter(record)
    out = json.loads(JsonFormatter().format(record))
    assert "s3cret-token" not in out["message"]
    assert "&other=1" in out["message"]
    assert "s3cret-token" not in out["exc"]
    assert "secretkey" not in out["exc"]


def test_sentry_scrub_drops_extra_job() -> None:
    event = {**_event(), "extra": {"job": {"args": {"message": "secret"}}, "other": "ok"}}
    cleaned = errors.scrub(event, {})
    assert cleaned is not None
    assert "job" not in cleaned["extra"]
    assert cleaned["extra"]["other"] == "ok"


# ---- Logs never hold share tokens


def test_log_filter_redacts_share_tokens() -> None:
    record = logging.LogRecord(
        "django.request", logging.WARNING, __file__, 1, "Not Found: %s", ("/u/s3cret/",), None
    )
    assert errors.RedactFilter().filter(record) is True
    assert record.getMessage() == "Not Found: /u/[Filtered]/"


def test_stdout_handler_uses_the_filter(settings) -> None:  # type: ignore[no-untyped-def]
    handler = settings.LOGGING["handlers"]["stdout"]
    assert handler["filters"] == ["redact"]
    assert settings.LOGGING["filters"]["redact"]["()"] is errors.RedactFilter


# ---- Sent mail leaves the job queue within the hour; other jobs are pruned too


def _job_ids(task: str) -> list[int]:
    with connection.cursor() as cur:
        cur.execute("SELECT id FROM procrastinate_jobs WHERE task_name = %s ORDER BY id", [task])
        return [row[0] for row in cur.fetchall()]


def _finish(job_id: int, status: str, hours_ago: float) -> None:
    with connection.cursor() as cur:
        cur.execute("UPDATE procrastinate_jobs SET status = %s WHERE id = %s", [status, job_id])
        cur.execute(
            "UPDATE procrastinate_events SET at = %s WHERE job_id = %s",
            [timezone.now() - timedelta(hours=hours_ago), job_id],
        )


def _mail(to: str) -> None:
    from django.core.mail import EmailMessage

    from thelist.mail.backends import QueuedEmailBackend

    QueuedEmailBackend().send_messages([EmailMessage("Your code", "123456", None, [to])])


def test_mail_has_its_own_queue() -> None:
    from thelist.mail.tasks import deliver_email

    assert deliver_email.queue == "mail"


def test_remove_old_jobs(django_capture_on_commit_callbacks) -> None:  # type: ignore[no-untyped-def]
    from thelist.catalog.tasks import queue_download
    from thelist.core.tasks import remove_old_jobs

    _mail("a@example.com")
    _mail("b@example.com")
    [sent_old, sent_new] = _job_ids("mail.deliver")
    _finish(sent_old, "succeeded", 2)
    _finish(sent_new, "succeeded", 0.1)
    with django_capture_on_commit_callbacks(execute=True):
        for pk in (1, 2, 3):
            queue_download(pk)
    downloads = _job_ids("catalog.download_poster")
    assert len(downloads) == 3
    _finish(downloads[0], "succeeded", 2)  # recent enough to keep
    _finish(downloads[1], "succeeded", 48)  # old success: gone
    _finish(downloads[2], "failed", 48)  # failures stay for a while (dashboard, admin)
    remove_old_jobs(timestamp=0)
    assert _job_ids("mail.deliver") == [sent_new]
    assert _job_ids("catalog.download_poster") == [downloads[0], downloads[2]]


def test_failed_mail_is_removed_too() -> None:
    from thelist.core.tasks import remove_old_jobs
    from thelist.mail.models import QueuedEmail

    _mail("a@example.com")
    [failed] = _job_ids("mail.deliver")
    _finish(failed, "failed", 2)
    QueuedEmail.objects.update(created_at=timezone.now() - timedelta(hours=2))
    remove_old_jobs(timestamp=0)
    assert _job_ids("mail.deliver") == []
    assert not QueuedEmail.objects.exists()


def test_deleting_an_account_purges_its_mail(make_user) -> None:  # type: ignore[no-untyped-def]
    from thelist.accounts.gdpr import delete_account
    from thelist.mail.models import QueuedEmail, recipient_hash

    user = make_user("leaving@example.com")
    _mail("Leaving@Example.com")
    _mail("staying@example.com")
    for job_id in _job_ids("mail.deliver"):
        _finish(job_id, "succeeded", 0.1)
    delete_account(user)
    left_rows = list(QueuedEmail.objects.all())
    assert len(left_rows) == 1
    assert recipient_hash("staying@example.com") in left_rows[0].recipient_hashes
    assert recipient_hash("leaving@example.com") not in left_rows[0].recipient_hashes
    assert len(_job_ids("mail.deliver")) == 1


# ---- Only the sign-in identifiers of a linked account are kept


def test_social_profile_data_is_minimised(make_user) -> None:  # type: ignore[no-untyped-def]
    user = make_user()
    account = SocialAccount.objects.create(
        user=user,
        provider="google",
        uid="123",
        extra_data={
            "sub": "123",
            "email": "user@example.com",
            "email_verified": True,
            "name": "Real Name",
            "given_name": "Real",
            "picture": "https://example.com/me.jpg",
            "locale": "nb",
        },
    )
    account.refresh_from_db()
    assert account.extra_data == {"sub": "123", "email": "user@example.com", "email_verified": True}


def test_existing_social_profiles_are_trimmed() -> None:
    from importlib import import_module

    migration = import_module("thelist.accounts.migrations.0007_trim_social_extra_data")
    assert {"sub", "id", "email", "login"} <= migration.KEEP
    assert "name" not in migration.KEEP and "picture" not in migration.KEEP


# ---- The export holds moderation status and import history; old imports are pruned


def test_export_has_suspension_and_imports(make_user, make_list) -> None:  # type: ignore[no-untyped-def]
    from thelist.accounts.gdpr import build_export

    user = make_user()
    user.suspended_at = timezone.now()
    user.suspension_reason = "spam"
    user.save()
    lst = make_list(user)
    ListImport.objects.create(
        list=lst, user=user, status=ListImport.Status.DONE, total_rows=3, added_count=2
    )
    data = build_export(user)
    assert data["moderation"]["suspension_reason"] == "spam"
    assert data["moderation"]["suspended_at"]
    [imp] = data["imports"]
    assert imp["list"] == lst.title and imp["status"] == "done" and imp["added"] == 2


def test_prune_finished_imports(make_user, make_list) -> None:  # type: ignore[no-untyped-def]
    from thelist.lists.tasks import prune_imports

    user = make_user()
    lst = make_list(user)
    old = ListImport.objects.create(list=lst, user=user, status=ListImport.Status.DONE)
    fresh = ListImport.objects.create(list=lst, user=user, status=ListImport.Status.FAILED)
    running = ListImport.objects.create(list=lst, user=user, status=ListImport.Status.RUNNING)
    ListImport.objects.filter(pk__in=[old.pk, running.pk]).update(
        created_at=timezone.now() - timedelta(days=8)
    )
    prune_imports(timestamp=0)
    assert set(ListImport.objects.values_list("pk", flat=True)) == {fresh.pk, running.pk}
