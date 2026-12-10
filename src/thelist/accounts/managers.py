from typing import Any, TypeVar

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager

_U = TypeVar("_U", bound=AbstractBaseUser)


class UserManager(BaseUserManager[_U]):
    """Users are identified by email. Password is optional (passkey/OAuth accounts stay
    passwordless unless the user sets one)."""

    use_in_migrations = True

    def create_user(self, email: str, password: str | None = None, **extra: Any) -> _U:
        if not email:
            raise ValueError("An email address is required.")
        user = self.model(email=email.strip().lower(), **extra)
        if password is not None:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, email: str, password: str | None = None, **extra: Any) -> _U:
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        return self.create_user(email, password=password, **extra)
