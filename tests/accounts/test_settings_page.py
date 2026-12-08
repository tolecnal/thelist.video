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


def _profile_form(html: str) -> str:
    start = html.rindex(
        "<form", 0, html.index('name="display_name"')
    )  # not the header sign-out form
    return html[start : html.index("</form>", start)]


@pytest.mark.django_db
def test_profile_fields_align_in_grid(client, user) -> None:
    """Both fields carry help text in a grid; Save sits on its own row below them."""
    client.force_login(user)
    form = _profile_form(client.get("/accounts/").content.decode())
    assert "sm:grid-cols-2" in form and "sm:items-end" not in form
    assert 'aria-describedby="display-name-help"' in form and 'id="display-name-help"' in form
    assert 'aria-describedby="watch-region-help"' in form and 'id="watch-region-help"' in form
    assert form.index('id="watch-region-help"') < form.index('type="submit"')


@pytest.mark.django_db
def test_profile_fields_autocomplete(client, user) -> None:
    client.force_login(user)
    form = _profile_form(client.get("/accounts/").content.decode())
    assert 'autocomplete="nickname"' in form and 'autocomplete="country"' in form


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "field", "other"),
    [
        ({"display_name": "x" * 61, "watch_region": ""}, "display-name", "watch-region"),
        ({"display_name": "Ada", "watch_region": "XX"}, "watch-region", "display-name"),
    ],
)
def test_profile_errors_linked_to_field(client, user, data, field, other) -> None:  # type: ignore[no-untyped-def]
    client.force_login(user)
    form = _profile_form(client.post("/accounts/", data).content.decode())
    assert f'aria-describedby="{field}-help {field}-error"' in form
    assert f'id="{field}-error"' in form
    assert form.count('aria-invalid="true"') == 1
    assert f'aria-describedby="{other}-help"' in form


@pytest.mark.django_db
def test_profile_intro_mentions_streaming_country(client, user) -> None:
    client.force_login(user)
    html = client.get("/accounts/").content.decode()
    assert "Your streaming country is only used to show you where to watch" in html
