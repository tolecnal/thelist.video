import pytest
from allauth.mfa.adapter import get_adapter as get_mfa_adapter
from allauth.socialaccount.models import SocialAccount
from django.core.exceptions import ValidationError

from tests.accounts.helpers import provider_login
from thelist.accounts.adapters import SocialAccountAdapter


@pytest.fixture
def user_with_github(user):  # type: ignore[no-untyped-def]
    SocialAccount.objects.create(user=user, provider="github", uid="gh-1")
    return user


@pytest.mark.django_db
def test_cannot_disconnect_last_method(user_with_github) -> None:
    acc = user_with_github.socialaccount_set.get()
    with pytest.raises(ValidationError):
        SocialAccountAdapter().validate_disconnect(acc, [acc])


@pytest.mark.django_db
def test_can_disconnect_when_passkey_exists(user_with_github, passkey_for) -> None:
    passkey_for(user_with_github)
    acc = user_with_github.socialaccount_set.get()
    SocialAccountAdapter().validate_disconnect(acc, [acc])


@pytest.mark.django_db
def test_can_disconnect_when_another_provider_exists(user_with_github) -> None:
    other = SocialAccount.objects.create(user=user_with_github, provider="google", uid="g-1")
    acc = user_with_github.socialaccount_set.get(provider="github")
    SocialAccountAdapter().validate_disconnect(acc, [acc, other])


@pytest.mark.django_db
def test_disconnect_view_allows_removal_with_passkey(
    client, user_with_github, passkey_for, fresh_login
) -> None:  # type: ignore[no-untyped-def]
    passkey_for(user_with_github)
    fresh_login(user_with_github)  # unlinking needs a recent re-authentication
    acc = user_with_github.socialaccount_set.get()
    r = client.post("/accounts/3rdparty/", {"account": acc.pk})
    assert r.status_code == 302
    assert not SocialAccount.objects.filter(pk=acc.pk).exists()


@pytest.mark.django_db
def test_disconnect_view_blocks_last_method(client, user_with_github) -> None:
    client.force_login(user_with_github)
    acc = user_with_github.socialaccount_set.get()
    r = client.post("/accounts/3rdparty/", {"account": acc.pk})
    assert r.status_code == 200
    assert SocialAccount.objects.filter(pk=acc.pk).exists()
    assert "another sign-in method" in r.content.decode()


@pytest.mark.django_db
def test_cannot_delete_last_passkey_without_provider(user, passkey_for) -> None:
    key = passkey_for(user)
    assert get_mfa_adapter().can_delete_authenticator(key) is False


@pytest.mark.django_db
def test_can_delete_passkey_when_provider_linked(user_with_github, passkey_for) -> None:
    key = passkey_for(user_with_github)
    assert get_mfa_adapter().can_delete_authenticator(key) is True


@pytest.mark.django_db
def test_unverified_provider_email_does_not_link(user) -> None:
    provider_login("github", email=user.email, verified=False)
    assert not SocialAccount.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_verified_provider_email_links(user) -> None:
    provider_login("google", email=user.email, verified=True)
    assert SocialAccount.objects.filter(user=user, provider="google").exists()


@pytest.mark.django_db
def test_verified_provider_email_does_not_link_unverified_local_account(make_user) -> None:
    squatter = make_user("victim@example.com", verified=False)
    provider_login("google", email="victim@example.com", verified=True)
    assert not SocialAccount.objects.filter(user=squatter).exists()


@pytest.mark.django_db
def test_verified_provider_login_releases_abandoned_unverified_account(make_user) -> None:
    from thelist.accounts.models import User

    squatter = make_user("owner@example.com", verified=False)
    provider_login("google", email="owner@example.com", verified=True)
    assert not User.objects.filter(pk=squatter.pk).exists()


@pytest.mark.django_db
def test_unverified_account_in_use_is_kept(make_user, passkey_for) -> None:
    from thelist.accounts.models import User

    holder = make_user("owner@example.com", verified=False)
    passkey_for(holder)
    provider_login("google", email="owner@example.com", verified=True)
    assert User.objects.filter(pk=holder.pk).exists()
    assert not SocialAccount.objects.filter(user=holder).exists()


@pytest.mark.django_db
def test_unverified_provider_login_does_not_release_account(make_user) -> None:
    from thelist.accounts.models import User

    squatter = make_user("owner@example.com", verified=False)
    provider_login("google", email="owner@example.com", verified=False)
    assert User.objects.filter(pk=squatter.pk).exists()


# allauth's own disconnect rules, as reviewed for DisconnectForm.clean (allauth 65.23.1).
VALIDATE_DISCONNECT_SHA256 = "f1a0f950f9d96e73bb9719779085666e5efce9c0b69c207a05e479ddf4da02eb"


def test_allauth_disconnect_rules_unchanged() -> None:
    import hashlib
    import inspect

    from allauth.socialaccount.internal.flows import connect

    source = inspect.getsource(connect.validate_disconnect)
    digest = hashlib.sha256(source.encode()).hexdigest()
    assert digest == VALIDATE_DISCONNECT_SHA256, (
        "allauth changed validate_disconnect: review DisconnectForm.clean, then update this hash"
    )


@pytest.mark.django_db
def test_disconnect_uses_allauth_checks(rf, user_with_github, passkey_for, monkeypatch) -> None:
    from allauth.socialaccount.internal.flows import connect

    from thelist.accounts.social_forms import DisconnectForm

    def refuse(request, account):  # type: ignore[no-untyped-def]
        raise ValidationError("allauth says no", code="custom")

    monkeypatch.setattr(connect, "validate_disconnect", refuse)
    passkey_for(user_with_github)
    request = rf.post("/accounts/3rdparty/")
    request.user = user_with_github
    acc = user_with_github.socialaccount_set.get()
    form = DisconnectForm(data={"account": acc.pk}, request=request)
    assert not form.is_valid()
    assert "allauth says no" in str(form.errors)
