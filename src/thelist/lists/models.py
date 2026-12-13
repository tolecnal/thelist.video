"""Movie lists (spec §9). Who may see a list is decided only in thelist.lists.access."""

import builtins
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

    class Accent(models.TextChoices):
        ROSE = "rose", _("Crimson")
        AMBER = "amber", _("Amber Gold")
        EMERALD = "emerald", _("Emerald")
        SKY = "sky", _("Ocean")
        VIOLET = "violet", _("Violet")
        SLATE = "slate", _("Noir")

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
    accent = models.CharField(max_length=12, choices=Accent.choices, default=Accent.ROSE)
    cover_poster = models.ForeignKey(
        Poster, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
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


class WatchSession(models.Model):
    """A user's private watch checklist for a movie list (supports repeated/annual runs)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="watch_sessions"
    )
    list = models.ForeignKey(MovieList, on_delete=models.CASCADE, related_name="watch_sessions")
    name = models.CharField(max_length=80)
    track_dates = models.BooleanField(default=False)
    # The share token the user presented when saving an unlisted list (see access.can_view).
    via_token = models.CharField(max_length=40, blank=True, default="", editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        indexes: ClassVar = [models.Index(fields=["user", "list"])]

    def __str__(self) -> str:
        return f"{self.name} (#{self.pk})"


class WatchedItem(models.Model):
    """One movie checked off inside a WatchSession, with an optional watch date."""

    session = models.ForeignKey(WatchSession, on_delete=models.CASCADE, related_name="entries")
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="+")
    watched_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=("session", "movie"), name="watcheditem_unique_session_movie"
            )
        ]

    def __str__(self) -> str:
        return f"session {self.session_id}: movie {self.movie_id}"


class ListBookmark(models.Model):
    """A signed-in user's private bookmark of a list they want to keep handy."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="list_bookmarks"
    )
    list = models.ForeignKey(MovieList, on_delete=models.CASCADE, related_name="bookmarks")
    # The share token the user presented when saving an unlisted list (see access.can_view).
    via_token = models.CharField(max_length=40, blank=True, default="", editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints: ClassVar = [
            models.UniqueConstraint(fields=("user", "list"), name="listbookmark_unique_user_list")
        ]

    def __str__(self) -> str:
        return f"bookmark {self.user_id}:{self.list_id}"


class ListImport(models.Model):
    """Tracks a background CSV / Letterboxd / IMDb bulk import into a list."""

    class Status(models.TextChoices):
        QUEUED = "queued", _("Queued")
        RUNNING = "running", _("Importing")
        DONE = "done", _("Finished")
        FAILED = "failed", _("Failed")

    list = models.ForeignKey(MovieList, on_delete=models.CASCADE, related_name="imports")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="list_imports"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    total_rows = models.PositiveSmallIntegerField(default=0)
    added_count = models.PositiveSmallIntegerField(default=0)
    skipped_count = models.PositiveSmallIntegerField(default=0)
    failed_count = models.PositiveSmallIntegerField(default=0)
    entries = models.JSONField(default=builtins.list, blank=True)
    errors = models.JSONField(default=builtins.list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-pk")

    def __str__(self) -> str:
        return f"import {self.pk} ({self.status})"


class OwnedCopy(models.Model):
    """A physical or digital copy of a movie owned by a user (supports multiple formats)."""

    class Format(models.TextChoices):
        UHD_4K = "4k_uhd", _("4K UHD")
        BLURAY = "bluray", _("Blu-ray")
        DVD = "dvd", _("DVD")
        VHS = "vhs", _("VHS")
        LASERDISC = "laserdisc", _("LaserDisc")
        DIGITAL = "digital", _("Digital")
        OTHER = "other", _("Other")

    FORMAT_ORDER: ClassVar[tuple[str, ...]] = (
        Format.UHD_4K,
        Format.BLURAY,
        Format.DVD,
        Format.VHS,
        Format.LASERDISC,
        Format.DIGITAL,
        Format.OTHER,
    )
    PHYSICAL_FORMATS: ClassVar[frozenset[str]] = frozenset(
        {
            Format.UHD_4K,
            Format.BLURAY,
            Format.DVD,
            Format.VHS,
            Format.LASERDISC,
            Format.OTHER,
        }
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owned_copies"
    )
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="owned_copies")
    format = models.CharField(max_length=16, choices=Format.choices)
    is_steelbook = models.BooleanField(default=False)
    is_collectors = models.BooleanField(default=False)
    location = models.CharField(max_length=60, blank=True, default="")
    note = models.CharField(max_length=160, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=("user", "movie", "format"),
                name="ownedcopy_unique_user_movie_format",
            )
        ]
        indexes: ClassVar = [
            models.Index(fields=["user", "format"]),
            models.Index(fields=["user", "location"]),
        ]

    def __str__(self) -> str:
        return f"owned {self.user_id}:{self.movie_id} ({self.format})"

    @property
    def is_physical(self) -> bool:
        return self.format in self.PHYSICAL_FORMATS

    @property
    def summary_label(self) -> str:
        """Compact readable label combining format and edition tags."""
        parts = [str(self.get_format_display())]
        if self.is_steelbook:
            parts.append(str(_("Steelbook")))
        if self.is_collectors:
            parts.append(str(_("Collector's Edition")))
        return " · ".join(parts)

    @property
    def tooltip_text(self) -> str:
        if self.note:
            return f"{self.summary_label} — {self.note}"
        return self.summary_label
