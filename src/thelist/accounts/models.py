import json
from datetime import timedelta
from typing import Any, ClassVar, Self

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from thelist.accounts.managers import UserManager


class User(AbstractUser):
    username = None  # type: ignore[assignment]
    first_name = None  # type: ignore[assignment]
    last_name = None  # type: ignore[assignment]
    email = models.EmailField(_("email address"), unique=True)
    display_name = models.CharField(_("display name"), max_length=60, blank=True)
    # ISO 3166-1 country for "where to watch"; blank means the site default.
    watch_region = models.CharField(_("streaming country"), max_length=2, blank=True)
    # Opt-in: show the user's owned movie format badges on their public lists (off by default).
    show_owned_badges = models.BooleanField(
        _("show owned format badges on public lists"), default=False
    )
    suspended_at = models.DateTimeField(null=True, blank=True)
    suspension_reason = models.CharField(max_length=500, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects: ClassVar[UserManager[Self]] = UserManager()

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(Lower("email"), name="user_email_ci_unique"),
        ]

    def __str__(self) -> str:
        return self.public_name

    @property
    def is_suspended(self) -> bool:
        return self.suspended_at is not None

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
        # One row per user and version: a double submit can't create two, which would
        # make get_or_create raise MultipleObjectsReturned later. The constraint's index
        # also serves the has_current_acceptance lookup.
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["user", "version"], name="policyacceptance_unique_user_version"
            )
        ]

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


EXPORT_TTL = timedelta(days=7)
# An export still being prepared after this long was lost by a dead or restarted worker.
EXPORT_STALE_AFTER = timedelta(hours=1)


class DataExport(models.Model):
    """A "download my data" file, built by a job and kept for 7 days (spec §12)."""

    class Status(models.TextChoices):
        PENDING = "pending", _("Being prepared")
        READY = "ready", _("Ready")
        FAILED = "failed", _("Failed")

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="exports")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    payload = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    ready_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(db_index=True, blank=True)

    def __str__(self) -> str:
        return f"export {self.pk} ({self.status})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.expires_at is None:
            self.expires_at = self.created_at + EXPORT_TTL
        super().save(*args, **kwargs)

    @staticmethod
    def encrypt_payload(data: dict[str, Any]) -> dict[str, Any]:
        """Encrypt the export bundle with FIELD_ENCRYPTION_KEYS (no plaintext PII at rest)."""
        from thelist.core import crypto

        return {"v": 1, "enc": crypto.encrypt(json.dumps(data, ensure_ascii=False))}

    def decrypt_payload(self) -> dict[str, Any]:
        """Return the export bundle, decrypting v1 envelopes (or legacy plaintext rows)."""
        from thelist.core import crypto

        raw = self.payload
        if not isinstance(raw, dict):
            return {}
        if raw.get("v") == 1 and isinstance(raw.get("enc"), str):
            decrypted: dict[str, Any] = json.loads(crypto.decrypt(raw["enc"]))
            return decrypted
        return raw


def abandoned_users() -> models.QuerySet[User]:
    """Accounts nobody can sign in to: no verified address, no linked account, no passkey
    or authenticator. Someone started a sign-up (perhaps with another person's address)
    and never finished it.
    """
    from django.db.models import Q

    return User.objects.exclude(
        Q(emailaddress__verified=True)
        | Q(socialaccount__isnull=False)
        | Q(authenticator__isnull=False)
    )


# What we keep of a linked Google or GitHub profile: the identifiers sign-in needs and what
# the "linked accounts" page shows. Names, pictures, locales and the rest are dropped.
SOCIAL_EXTRA_DATA_KEEP = frozenset(
    {"sub", "id", "email", "email_verified", "verified_email", "login"}
)


def minimise_extra_data(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in SOCIAL_EXTRA_DATA_KEEP}
