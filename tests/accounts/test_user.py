import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError

from thelist.accounts.models import User


@pytest.mark.django_db
def test_create_user_uses_email_and_no_password() -> None:
    u = User.objects.create_user(email="Ada@Example.COM")
    assert u.email == "ada@example.com"
    assert not u.has_usable_password()


@pytest.mark.django_db
def test_email_is_unique_case_insensitively() -> None:
    User.objects.create_user(email="a@example.com")
    with pytest.raises(IntegrityError):
        User.objects.create(email="A@example.com")


@pytest.mark.django_db
def test_public_name_never_exposes_email() -> None:
    u = User.objects.create_user(email="a@example.com")
    assert "@" not in u.public_name
    assert str(u.pk) in u.public_name
    u.display_name = "Ada"
    assert u.public_name == "Ada"


@pytest.mark.django_db
def test_create_superuser() -> None:
    u = User.objects.create_superuser(email="root@example.com")
    assert u.is_staff and u.is_superuser


def test_user_model_setting() -> None:
    assert get_user_model() is User
