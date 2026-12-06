from typing import ClassVar

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _

from thelist.accounts.managers import UserManager


class User(AbstractUser):
    username = None  # type: ignore[assignment]
    first_name = None  # type: ignore[assignment]
    last_name = None  # type: ignore[assignment]
    email = models.EmailField(_("email address"), unique=True)
    display_name = models.CharField(_("display name"), max_length=60, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects: ClassVar[UserManager] = UserManager()

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(Lower("email"), name="user_email_ci_unique"),
        ]

    def __str__(self) -> str:
        return self.public_name

    @property
    def public_name(self) -> str:
        """Name shown to other people. Never the email address."""
        return self.display_name or _("Movie fan #%(id)s") % {"id": self.pk}


class PolicyAcceptance(models.Model):
    """A user's acceptance of a version of the privacy policy and terms (spec §12)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="policy_acceptances")
    version = models.CharField(max_length=20)
    accepted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes: ClassVar = [models.Index(fields=["user", "version"])]

    def __str__(self) -> str:
        return f"{self.user_id} accepted {self.version}"


class AdminAllowlistEntry(models.Model):
    """An email address allowed into /admin/ (in addition to settings.ADMIN_EMAILS)."""

    email = models.EmailField(unique=True)
    added_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "admin allowlist entry"
        verbose_name_plural = "admin allowlist"

    def __str__(self) -> str:
        return self.email

    def save(self, *args: object, **kwargs: object) -> None:
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)  # type: ignore[arg-type]
