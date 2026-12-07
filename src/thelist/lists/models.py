"""Movie lists (spec §9). Who may see a list is decided only in thelist.lists.access."""

import secrets
from typing import Any, ClassVar

from django.conf import settings
from django.db import models
from django.urls import reverse
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from thelist.catalog.models import Movie, Poster

_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"


def new_short_id() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(8))


def new_share_token() -> str:
    return secrets.token_urlsafe(16)


class MovieList(models.Model):
    class Visibility(models.TextChoices):
        PUBLIC = "public", _("Public")
        UNLISTED = "unlisted", _("Unlisted (anyone with the link)")
        PRIVATE = "private", _("Private (only you)")

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lists"
    )
    title = models.CharField(max_length=120)
    slug = models.SlugField(max_length=80, blank=True)
    short_id = models.CharField(max_length=8, unique=True, default=new_short_id, editable=False)
    description = models.TextField(max_length=2000, blank=True)
    visibility = models.CharField(
        max_length=10, choices=Visibility.choices, default=Visibility.PRIVATE
    )
    share_token = models.CharField(
        max_length=40, unique=True, default=new_share_token, editable=False
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True, db_index=True)
    og_image = models.CharField(max_length=200, blank=True)
    og_hash = models.CharField(max_length=64, blank=True)
    hidden_at = models.DateTimeField(null=True, blank=True)
    hidden_reason = models.CharField(max_length=500, blank=True)

    def __str__(self) -> str:
        # Admin pages, log entries and action labels use this; private titles stay private.
        return "(private list)" if self.visibility == self.Visibility.PRIVATE else self.title

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.slug = slugify(self.title)[:80].strip("-") or "list"
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("lists:detail", kwargs={"slug": self.slug, "short_id": self.short_id})

    def share_url(self) -> str:
        return reverse("lists:shared", kwargs={"token": self.share_token})

    def canonical_url(self) -> str:
        if self.visibility == self.Visibility.UNLISTED:
            return self.share_url()
        return self.get_absolute_url()

    def regenerate_token(self) -> None:
        self.share_token = new_share_token()
        self.save(update_fields=["share_token", "updated_at"])


class ListItem(models.Model):
    list = models.ForeignKey(MovieList, on_delete=models.CASCADE, related_name="items")
    movie = models.ForeignKey(Movie, on_delete=models.PROTECT, related_name="list_items")
    position = models.PositiveIntegerField(default=0)
    note = models.CharField(max_length=500, blank=True)
    poster = models.ForeignKey(
        Poster, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("position", "pk")
        constraints = (
            models.UniqueConstraint(fields=("list", "movie"), name="listitem_unique_movie"),
        )

    def __str__(self) -> str:
        return f"{self.list_id}#{self.position}: {self.movie_id}"

    @property
    def display_poster(self) -> Poster | None:
        return self.poster or self.movie.default_poster


class Report(models.Model):
    """A signed-in user's report of a public list, for the moderation queue (spec §11)."""

    class Reason(models.TextChoices):
        SPAM = "spam", _("Spam")
        OFFENSIVE = "offensive", _("Offensive")
        ILLEGAL = "illegal", _("Illegal")
        OTHER = "other", _("Other")

    class Resolution(models.TextChoices):
        OPEN = "", _("Open")
        HIDDEN = "hidden", _("List hidden")
        DISMISSED = "dismissed", _("Dismissed")

    list = models.ForeignKey(MovieList, on_delete=models.CASCADE, related_name="reports")
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="reports_made"
    )
    reason = models.CharField(max_length=10, choices=Reason.choices)
    details = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution = models.CharField(
        max_length=10, choices=Resolution.choices, blank=True, default=Resolution.OPEN
    )

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["list", "reporter"],
                condition=models.Q(resolved_at__isnull=True),
                name="one_open_report_per_reporter",
            )
        ]

    def __str__(self) -> str:
        return f"report {self.pk} ({self.reason})"
