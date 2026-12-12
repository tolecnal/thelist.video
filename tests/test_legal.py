from html import unescape

import pytest
from django.test import Client

from thelist.accounts.models import PolicyAcceptance

pytestmark = pytest.mark.django_db


def _text(url: str) -> str:
    r = Client().get(url)
    assert r.status_code == 200
    return unescape(r.content.decode())


def test_privacy_names_controller_authority_and_processors(settings) -> None:
    settings.LEGAL_CONTACT_EMAIL = "privacy@example.org"
    html = _text("/privacy/")
    for needle in (
        "Datatilsynet",
        "Norway",
        "13",
        "not legal advice",
        "Google",
        "GitHub",
        "TMDB",
        "backup",
        "privacy@example.org",
        "access",
        "rectification",
        "erasure",
        "portability",
        "object",
        "complain",
        "90 days",
        "30 days",
        "no analytics, advertising or tracking cookies",
    ):
        assert needle in html, needle


def test_terms_mention_age_and_moderation() -> None:
    html = _text("/terms/")
    for needle in ("13", "hide", "suspend", "not legal advice"):
        assert needle in html, needle


def test_pages_show_policy_version(settings) -> None:
    for url in ("/privacy/", "/terms/"):
        assert f"Version {settings.POLICY_VERSION}" in _text(url)
    assert settings.POLICY_VERSION == "2026-12-12.1"


def test_new_policy_version_prompts_reacceptance(make_user) -> None:
    user = make_user(consent=False)
    PolicyAcceptance.objects.create(user=user, version="2026-12-06")
    c = Client()
    c.force_login(user)
    r = c.get("/")
    assert r.status_code == 302 and r["Location"].startswith("/accounts/consent/")


def test_privacy_mentions_streaming_country() -> None:
    assert "streaming country" in _text("/privacy/")


def test_privacy_covers_review_gaps() -> None:
    """Security review L12: everything we keep is described."""
    html = _text("/privacy/")
    for needle in (
        "list layout",  # tl_list_view cookie
        "watch checklists",
        "diary",
        "saved",  # bookmarks
        "Imports",
        "7 days",
        "suspend",
        "no longer link to you",  # reports after account deletion
        "within an hour",  # mail in the job queue
        "re-authentication codes",
        "not your name or picture",  # minimised social profile
        "one-way hash",  # password hash if set
        "password reset links",  # transactional mail
        "share links",  # removed from logs and error reports
    ):
        assert needle in html, needle


def test_privacy_covers_collection_and_accurate_retention() -> None:
    """Deep review 2026-12-12: the collection feature, Sentry's user id, counter lifetimes."""
    html = _text("/privacy/")
    for needle in (
        "movie collection",  # OwnedCopy: formats, editions, notes
        "format badges",  # opt-in public badges on public lists
        "numeric account id",  # Sentry events carry it (core.errors)
        "expire within an hour",  # reset-mail counter is 3 per hour
    ):
        assert needle in html, needle
    assert "expire within minutes" not in html
    assert "without personal data" not in html
