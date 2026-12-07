import pytest
from django.contrib.admin.models import LogEntry
from django.test import Client

from thelist.accounts import gdpr
from thelist.core.models import SiteSetting
from thelist.lists import moderation
from thelist.lists.models import MovieList, Report

pytestmark = pytest.mark.django_db
V = MovieList.Visibility
HX = {"HX-Request": "true"}


@pytest.fixture
def owner(make_user):  # type: ignore[no-untyped-def]
    return make_user("owner@example.com")


@pytest.fixture
def reporter(make_user):  # type: ignore[no-untyped-def]
    return make_user("reporter@example.com")


@pytest.fixture
def admin_client(make_user, passkey_for, settings) -> Client:  # type: ignore[no-untyped-def]
    settings.ADMIN_EMAILS = ["boss@example.com"]
    admin = make_user("boss@example.com")
    passkey_for(admin)
    c = Client()
    c.force_login(admin)
    return c


def _as(user) -> Client:  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(user)
    return c


def _report(c: Client, lst: MovieList, **data):  # type: ignore[no-untyped-def]
    payload = {"reason": "spam", "details": "", **data}
    return c.post(lst.get_absolute_url() + "report/", payload, headers=HX)


def test_report_creates_open_report(owner, reporter, make_list) -> None:
    lst = make_list(owner)
    r = _report(_as(reporter), lst, reason="offensive", details="Slurs in notes")
    assert r.status_code == 200 and "Thanks" in r.content.decode()
    [rep] = Report.objects.all()
    assert (rep.list, rep.reporter, rep.reason, rep.details) == (
        lst,
        reporter,
        "offensive",
        "Slurs in notes",
    )
    assert rep.resolved_at is None


def test_report_duplicate_is_idempotent(owner, reporter, make_list) -> None:
    lst = make_list(owner)
    c = _as(reporter)
    _report(c, lst)
    r = _report(c, lst, reason="other")
    assert r.status_code == 200 and "Thanks" in r.content.decode()
    assert Report.objects.count() == 1


def test_report_rules(owner, reporter, make_list) -> None:
    SiteSetting.objects.update_or_create(key="ratelimit.report", defaults={"value": "100/h"})
    pub = make_list(owner)
    r = Client().post(pub.get_absolute_url() + "report/", {"reason": "spam"})
    assert r.status_code == 302 and "/accounts/login/" in r["Location"]
    assert _report(_as(owner), pub).status_code == 404
    for vis in (V.PRIVATE, V.UNLISTED):
        assert _report(_as(reporter), make_list(owner, visibility=vis)).status_code == 404
    hidden = make_list(owner)
    moderation.hide_list(hidden, "x")
    assert _report(_as(reporter), hidden).status_code == 404
    assert _report(_as(reporter), pub, reason="bogus").status_code == 400
    assert _report(_as(reporter), pub, details="x" * 501).status_code == 400
    assert not Report.objects.exists()


def test_report_rate_limited(owner, reporter, make_list) -> None:
    SiteSetting.objects.update_or_create(key="ratelimit.report", defaults={"value": "1/h"})
    c = _as(reporter)
    assert _report(c, make_list(owner, "A")).status_code == 200
    assert _report(c, make_list(owner, "B")).status_code == 429


def test_report_form_shown_to_signed_in_non_owners_only(owner, reporter, make_list) -> None:
    lst = make_list(owner)
    marker = 'action="' + lst.get_absolute_url() + 'report/"'
    assert marker in _as(reporter).get(lst.get_absolute_url()).content.decode()
    assert marker not in _as(owner).get(lst.get_absolute_url()).content.decode()
    assert marker not in Client().get(lst.get_absolute_url()).content.decode()


def test_admin_hide_from_report_resolves_all_open_reports(
    owner, reporter, make_user, make_list, admin_client
) -> None:
    lst = make_list(owner)
    _report(_as(reporter), lst, reason="spam")
    _report(_as(make_user("r2@example.com")), lst, reason="offensive")
    first = Report.objects.order_by("pk").first()
    r = admin_client.post(
        "/admin/lists/report/",
        {"action": "hide_reported_lists", "_selected_action": [first.pk]},
    )
    assert r.status_code == 302
    lst.refresh_from_db()
    assert lst.hidden_at is not None and "Spam" in lst.hidden_reason
    assert set(Report.objects.values_list("resolution", flat=True)) == {"hidden"}
    assert not Report.objects.filter(resolved_at__isnull=True).exists()
    assert LogEntry.objects.filter(object_id=str(lst.pk)).exists()


def test_admin_dismiss(owner, reporter, make_list, admin_client) -> None:
    lst = make_list(owner)
    _report(_as(reporter), lst)
    rep = Report.objects.get()
    admin_client.post(
        "/admin/lists/report/", {"action": "dismiss_reports", "_selected_action": [rep.pk]}
    )
    rep.refresh_from_db()
    assert rep.resolution == "dismissed" and rep.resolved_at is not None
    lst.refresh_from_db()
    assert lst.hidden_at is None


def test_admin_hide_and_unhide_list_actions(owner, make_list, admin_client) -> None:
    lst = make_list(owner)
    admin_client.post(
        "/admin/lists/movielist/", {"action": "hide_lists", "_selected_action": [lst.pk]}
    )
    lst.refresh_from_db()
    assert lst.hidden_at is not None
    admin_client.post(
        "/admin/lists/movielist/", {"action": "unhide_lists", "_selected_action": [lst.pk]}
    )
    lst.refresh_from_db()
    assert lst.hidden_at is None


def test_admin_suspend_action_calls_suspend_user(owner, admin_client, monkeypatch) -> None:
    from thelist.accounts import admin as accounts_admin

    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(
        accounts_admin, "suspend_user", lambda user, reason: calls.append((user.pk, reason))
    )
    admin_client.post(
        "/admin/accounts/user/",
        {"action": "suspend_users", "_selected_action": [owner.pk], "reason": "Spam lists"},
    )
    assert calls == [(owner.pk, "Spam lists")]


def test_suspend_requires_reason(owner, admin_client, mailoutbox) -> None:
    r = admin_client.post(
        "/admin/accounts/user/",
        {"action": "suspend_users", "_selected_action": [owner.pk], "reason": "  "},
        follow=True,
    )
    owner.refresh_from_db()
    assert owner.suspended_at is None
    assert "Enter a reason" in r.content.decode()


def test_suspend_reason_reaches_email(
    owner, admin_client, mailoutbox, django_capture_on_commit_callbacks
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        admin_client.post(
            "/admin/accounts/user/",
            {"action": "suspend_users", "_selected_action": [owner.pk], "reason": "Spam lists"},
        )
    [msg] = mailoutbox
    assert "Reason: Spam lists" in msg.body


def test_dismiss_logs_only_open_reports(
    owner, reporter, make_user, make_list, admin_client
) -> None:
    lst = make_list(owner)
    _report(_as(reporter), lst)
    _report(_as(make_user("r2@example.com")), lst)
    done, still_open = Report.objects.order_by("pk")
    moderation.dismiss_reports(Report.objects.filter(pk=done.pk))
    LogEntry.objects.all().delete()
    admin_client.post(
        "/admin/lists/report/?resolved=all",  # the "All" filter shows resolved ones too
        {"action": "dismiss_reports", "_selected_action": [done.pk, still_open.pk]},
    )
    assert list(LogEntry.objects.values_list("object_id", flat=True)) == [str(still_open.pk)]


def test_admin_unsuspend_action(owner, admin_client) -> None:
    moderation.suspend_user(owner, "x")
    admin_client.post(
        "/admin/accounts/user/", {"action": "unsuspend_users", "_selected_action": [owner.pk]}
    )
    owner.refresh_from_db()
    assert owner.suspended_at is None


def test_admin_changelist_masks_private_titles(owner, make_list, admin_client) -> None:
    make_list(owner, "PRIVATE-TITLE", visibility=V.PRIVATE)
    make_list(owner, "PUBLIC-TITLE")
    html = admin_client.get("/admin/lists/movielist/").content.decode()
    assert "PUBLIC-TITLE" in html and "PRIVATE-TITLE" not in html
    assert "(private list)" in html
    found = admin_client.get("/admin/lists/movielist/?q=PRIVATE").content.decode()
    assert "PRIVATE-TITLE" not in found and "(private list)" not in found


def test_export_includes_reports_made(owner, reporter, make_list) -> None:
    lst = make_list(owner, "Reported")
    _report(_as(reporter), lst, reason="illegal", details="why")
    [made] = gdpr.build_export(reporter)["reports_made"]
    assert made["reason"] == "illegal" and made["details"] == "why"
    assert made["list"] == "Reported"


def test_report_survives_reporter_deletion(owner, reporter, make_list) -> None:
    lst = make_list(owner)
    _report(_as(reporter), lst)
    gdpr.delete_account(reporter)
    rep = Report.objects.get()
    assert rep.reporter is None and rep.list == lst


def test_export_hides_titles_of_lists_no_longer_public(owner, reporter, make_list) -> None:
    lst = make_list(owner, "LATER-PRIVATE")
    _report(_as(reporter), lst)
    MovieList.objects.filter(pk=lst.pk).update(visibility=V.PRIVATE)
    hidden = make_list(owner, "LATER-HIDDEN")
    _report(_as(reporter), hidden)
    moderation.hide_list(hidden, "x")
    blob = str(gdpr.build_export(reporter)["reports_made"])
    assert "LATER-PRIVATE" not in blob and "LATER-HIDDEN" not in blob
    assert "(no longer public)" in blob
