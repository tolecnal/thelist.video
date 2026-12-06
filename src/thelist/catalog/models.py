"""Locally cached TMDB data (spec §9, §10)."""

from typing import Any

from django.db import models
from django.urls import reverse
from django.utils.text import slugify


class MovieQuerySet(models.QuerySet["Movie"]):
    def visible(self) -> MovieQuerySet:
        """Movies that may be shown anywhere: adult titles are always hidden."""
        return self.filter(is_adult=False)


class Movie(models.Model):
    tmdb_id = models.PositiveIntegerField(unique=True)
    title = models.CharField(max_length=500)
    slug = models.SlugField(max_length=80, blank=True)
    original_title = models.CharField(max_length=500, blank=True)
    release_date = models.DateField(null=True, blank=True)
    overview = models.TextField(blank=True)
    runtime = models.PositiveIntegerField(null=True, blank=True)
    genres = models.JSONField(default=list, blank=True)
    tagline = models.CharField(max_length=1000, blank=True)
    imdb_id = models.CharField(max_length=20, blank=True)
    raw = models.JSONField(default=dict, blank=True)
    is_adult = models.BooleanField(default=False)
    tmdb_missing = models.BooleanField(
        default=False, help_text="TMDB returned 404 on the last refresh."
    )
    last_synced_at = models.DateTimeField(null=True, blank=True, db_index=True)
    tmdb_changed_at = models.DateTimeField(null=True, blank=True)
    default_poster = models.ForeignKey(
        "Poster", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    objects = MovieQuerySet.as_manager()

    def __str__(self) -> str:
        return f"{self.title} ({self.release_date.year if self.release_date else '?'})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.slug = slugify(self.title)[:80].strip("-") or "movie"
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("catalog:movie", kwargs={"tmdb_id": self.tmdb_id, "slug": self.slug})


class Poster(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        READY = "ready"
        FAILED = "failed"

    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name="posters")
    file_path = models.CharField(max_length=200)
    language = models.CharField(max_length=10, blank=True)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    vote_average = models.FloatField(default=0)
    tmdb_removed = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    files = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = (
            models.UniqueConstraint(fields=("movie", "file_path"), name="poster_unique_path"),
        )

    def __str__(self) -> str:
        return f"{self.movie_id}:{self.file_path}"


class TmdbCall(models.Model):
    """One logical TMDB request, for the admin performance dashboards (spec §13)."""

    endpoint = models.CharField(max_length=100)
    status = models.PositiveSmallIntegerField(help_text="HTTP status; 0 = network error.")
    latency_ms = models.PositiveIntegerField()
    bytes = models.PositiveIntegerField(default=0)
    retries = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self) -> str:
        return f"{self.endpoint} {self.status} {self.latency_ms}ms"


class SyncCursor(models.Model):
    """Progress markers for scheduled jobs (e.g. how far the changes feed was read)."""

    name = models.CharField(primary_key=True, max_length=50)
    value = models.DateTimeField()

    def __str__(self) -> str:
        return f"{self.name}: {self.value.isoformat()}"
