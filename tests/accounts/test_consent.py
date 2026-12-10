import pytest
from allauth.socialaccount.forms import SignupForm as SocialSignupForm
from allauth.socialaccount.models import SocialAccount, SocialLogin
from django.conf import settings

from thelist.accounts.models import PolicyAcceptance, User

CONSENT = {"age_confirmed": "on", "accept_policy": "on"}


@pytest.mark.django_db
def test_signup_requires_age_and_policy(client) -> None:
    r = client.post("/accounts/signup/passkey/", {"email": "a@example.com"})
    assert r.status_code == 200
    errors = r.context["form"].errors
    assert "age_confirmed" in errors
    assert "accept_policy" in errors
    assert not User.objects.exists()


@pytest.mark.django_db
def test_signup_page_shows_consent_fields(client) -> None:
    html = client.get("/accounts/signup/passkey/").content.decode()
    assert 'name="age_confirmed"' in html
    assert 'name="accept_policy"' in html
    assert "13" in html


@pytest.mark.django_db
def test_passkey_signup_requires_consent(client) -> None:
    html = client.get("/accounts/signup/passkey/").content.decode()
    assert 'name="age_confirmed"' in html and 'name="accept_policy"' in html
    r = client.post("/accounts/signup/passkey/", {"email": "p@example.com"})
    assert r.status_code == 200
    assert not User.objects.exists()


@pytest.mark.django_db
def test_signup_records_acceptance(client) -> None:
    client.post("/accounts/signup/passkey/", {"email": "a@example.com", **CONSENT})
    acc = PolicyAcceptance.objects.get(user__email="a@example.com")
    assert acc.version == settings.POLICY_VERSION


@pytest.mark.django_db
def test_social_signup_form_has_consent_fields() -> None:
    sociallogin = SocialLogin(
        user=User(email="s@example.com"), account=SocialAccount(provider="github", uid="1")
    )
    form = SocialSignupForm(sociallogin=sociallogin)
    assert "age_confirmed" in form.fields
    assert "accept_policy" in form.fields


@pytest.mark.django_db
def test_new_policy_version_forces_reacceptance(client, user, settings) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.get("/accounts/")
    assert r.status_code == 302
    assert r.url.startswith("/accounts/consent/")


@pytest.mark.django_db
def test_current_acceptance_passes_gate(client, user) -> None:
    client.force_login(user)
    assert client.get("/accounts/").status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path", ["/accounts/consent/", "/privacy/", "/terms/", "/about/", "/healthz", "/static/x.css"]
)
def test_gate_exempt_paths_do_not_redirect(client, user, settings, path) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    assert client.get(path).status_code != 302


@pytest.mark.django_db
def test_logout_possible_without_acceptance(client, user, settings) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.post("/accounts/logout/")
    assert r.status_code == 302
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_next",
    [
        "https://evil.example/",
        "//evil.example/about/",
        r"/\evil.example/",
        "http://testserver/about/",
    ],
)
def test_accepting_redirects_to_safe_next_only(client, user, settings, bad_next: str) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.post(f"/accounts/consent/?next={bad_next}", CONSENT)
    assert r.status_code == 302
    assert r.url == "/accounts/"
    assert client.get("/accounts/").status_code == 200
    assert PolicyAcceptance.objects.filter(user=user, version="2099-01-01").exists()


@pytest.mark.django_db
def test_accepting_redirects_to_local_next(client, user, settings) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.post("/accounts/consent/?next=/about/", CONSENT)
    assert r.url == "/about/"


@pytest.mark.django_db
def test_consent_form_requires_both_boxes_for_first_acceptance(client, make_user) -> None:
    u = make_user("first@example.com", consent=False)
    client.force_login(u)
    r = client.post("/accounts/consent/", {"accept_policy": "on"})
    assert r.status_code == 200
    assert not PolicyAcceptance.objects.filter(user=u, version=settings.POLICY_VERSION).exists()
    html = r.content.decode()
    assert 'id="id_age_confirmed-error"' in html
    assert 'aria-describedby="id_age_confirmed-error"' in html


@pytest.mark.django_db
def test_reacceptance_omits_age_checkbox(client, user, settings) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    html = client.get("/accounts/consent/").content.decode()
    assert 'name="accept_policy"' in html
    assert 'name="age_confirmed"' not in html
    r = client.post("/accounts/consent/", {"accept_policy": "on"})
    assert r.status_code == 302
    assert PolicyAcceptance.objects.filter(user=user, version="2099-01-01").exists()


@pytest.mark.django_db
def test_reaccept_does_not_duplicate(client, make_user) -> None:
    u = make_user("again@example.com", consent=False)
    client.force_login(u)
    client.post("/accounts/consent/", {**CONSENT, "next": "/"})
    client.post("/accounts/consent/", {**CONSENT, "next": "/"})
    assert PolicyAcceptance.objects.filter(user=u, version=settings.POLICY_VERSION).count() == 1


@pytest.mark.django_db
def test_consent_page_offers_export_and_delete(client, user, settings) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    html = client.get("/accounts/consent/").content.decode()
    assert "/accounts/export/" in html
    assert "/accounts/delete/" in html


@pytest.mark.django_db
def test_policy_gate_htmx_uses_hx_redirect_and_no_store(client, user, settings) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.get("/accounts/", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert r["HX-Redirect"].startswith("/accounts/consent/")
    assert "no-store" in r.get("Cache-Control", "")
    r2 = client.get("/accounts/")
    assert r2.status_code == 302
    assert "no-store" in r2.get("Cache-Control", "")


@pytest.mark.django_db
def test_declining_user_export_reauth_returns_to_consent(client, user, settings) -> None:
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.post("/accounts/export/", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "next=%2Faccounts%2Fconsent%2F" in r["HX-Redirect"]
