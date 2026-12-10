"""The login page's text names exactly the sign-in providers that are configured."""

import re

import pytest

GOOGLE = {"APP": {"client_id": "g", "secret": "s"}}
GITHUB = {"APP": {"client_id": "h", "secret": "s"}}


def _note(client) -> str:  # type: ignore[no-untyped-def]
    html = client.get("/accounts/login/").content.decode()
    match = re.search(r"New here\?.*?</p>", html, re.DOTALL)
    assert match, html
    return re.sub(r"<[^>]+>", "", match.group(0))


@pytest.mark.django_db
def test_login_text_without_providers(client, settings) -> None:  # type: ignore[no-untyped-def]
    settings.SOCIALACCOUNT_PROVIDERS = {}
    note = _note(client)
    assert "Create an account or sign up with a passkey." in note
    assert "Google" not in note
    assert "GitHub" not in note


@pytest.mark.django_db
def test_login_text_google_only(client, settings) -> None:  # type: ignore[no-untyped-def]
    settings.SOCIALACCOUNT_PROVIDERS = {"google": GOOGLE}
    note = _note(client)
    assert "or continue with Google." in note
    assert "GitHub" not in note


@pytest.mark.django_db
def test_login_text_both(client, settings) -> None:  # type: ignore[no-untyped-def]
    settings.SOCIALACCOUNT_PROVIDERS = {"google": GOOGLE, "github": GITHUB}
    # Same order as the buttons above the text.
    note = _note(client)
    assert re.search(r"or continue with (Google or GitHub|GitHub or Google)\.", note), note
