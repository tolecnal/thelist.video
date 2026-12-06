import pytest
from allauth.socialaccount.models import SocialAccount


@pytest.mark.django_db
def test_settings_requires_login(client) -> None:
    r = client.get("/accounts/")
    assert r.status_code == 302
    assert "/accounts/login/" in r.url


@pytest.mark.django_db
def test_settings_offers_connect_for_unlinked_providers(client, user) -> None:
    client.force_login(user)
    html = client.get("/accounts/").content.decode()
    assert "process=connect" in html
    assert "Google" in html and "GitHub" in html


@pytest.mark.django_db
def test_settings_hides_connect_for_linked_provider(client, user) -> None:
    SocialAccount.objects.create(user=user, provider="github", uid="1")
    client.force_login(user)
    html = client.get("/accounts/").content.decode()
    assert "/accounts/github/login/?process=connect" not in html
    assert "/accounts/google/login/?process=connect" in html


@pytest.mark.django_db
def test_settings_links_to_passkeys_email_and_connections(client, user) -> None:
    client.force_login(user)
    html = client.get("/accounts/").content.decode()
    for href in ('href="/accounts/2fa/"', 'href="/accounts/email/"', 'href="/accounts/3rdparty/"'):
        assert href in html


@pytest.mark.django_db
def test_settings_shows_upcoming_export_and_delete(client, user) -> None:
    client.force_login(user)
    html = client.get("/accounts/").content.decode()
    assert "Download my data" in html
    assert "Delete account" in html


@pytest.mark.django_db
def test_display_name_update(client, user) -> None:
    client.force_login(user)
    r = client.post("/accounts/", {"display_name": "Ada"})
    assert r.status_code == 302
    user.refresh_from_db()
    assert user.display_name == "Ada"


@pytest.mark.django_db
def test_display_name_max_length(client, user) -> None:
    client.force_login(user)
    r = client.post("/accounts/", {"display_name": "x" * 61})
    assert r.status_code == 200
    assert "display_name" in r.context["form"].errors
