"""The header links to /admin/ only for users who may use it (is_staff mirrors that)."""

import re

import pytest

pytestmark = pytest.mark.django_db


def test_admin_link_shown_to_admins(client, user, settings, passkey_for) -> None:  # type: ignore[no-untyped-def]
    settings.ADMIN_EMAILS = [user.email]
    passkey_for(user)
    client.force_login(user)
    assert 'href="/admin/"' in client.get("/").content.decode()


def test_admin_link_hidden_from_others(client, user, settings) -> None:  # type: ignore[no-untyped-def]
    settings.ADMIN_EMAILS = [user.email]  # allowlisted, but no passkey or authenticator app
    client.force_login(user)
    assert 'href="/admin/"' not in client.get("/").content.decode()
    client.logout()
    assert 'href="/admin/"' not in client.get("/").content.decode()


def test_header_brand_says_video(client) -> None:  # type: ignore[no-untyped-def]
    text = re.sub(r"<[^>]+>", "", client.get("/").content.decode())
    assert "thelist.video" in text
    assert "thelist." + "movie" not in text  # split: the branding test scans the repo
