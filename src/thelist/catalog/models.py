"""Locally cached TMDB data (spec §9, §10)."""

from typing import Any

from django.conf import settings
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
    # Where to watch, per country, from TMDB (JustWatch data): {"NO": {"link": url,
    # "flatrate": [provider_id, ...], "free": [...], "ads": [...], "rent": [...],
    # "buy": [...]}}. None until the first fetch that asked for it.
    watch_providers = models.JSONField(null=True, blank=True)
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
    source = models.CharField(max_length=40, blank=True, default="")
    status = models.PositiveSmallIntegerField(help_text="HTTP status; 0 = network error.")
    latency_ms = models.PositiveIntegerField()
    bytes = models.PositiveIntegerField(default=0)
    retries = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self) -> str:
        tag = f" [{self.source}]" if self.source else ""
        return f"{self.endpoint}{tag} {self.status} {self.latency_ms}ms"


class SyncCursor(models.Model):
    """Progress markers for scheduled jobs (e.g. how far the changes feed was read)."""

    name = models.CharField(primary_key=True, max_length=50)
    value = models.DateTimeField()

    def __str__(self) -> str:
        return f"{self.name}: {self.value.isoformat()}"


# Where MDBList's per-source ``url`` paths live. IMDb links use Movie.imdb_id instead.
SCORE_SITES = {
    "tomatoes": "https://www.rottentomatoes.com",
    "popcorn": "https://www.rottentomatoes.com",
    "metacritic": "https://www.metacritic.com/movie",
    "letterboxd": "https://letterboxd.com",
}


class MovieScores(models.Model):
    """Third-party scores and a parental guide from MDBList, filled by the worker only."""

    movie = models.OneToOneField(Movie, on_delete=models.CASCADE, related_name="scores")
    rt_critic = models.PositiveIntegerField(null=True, blank=True)
    rt_critic_votes = models.PositiveIntegerField(null=True, blank=True)
    rt_certified_fresh = models.BooleanField(default=False)
    rt_audience = models.PositiveIntegerField(null=True, blank=True)
    rt_audience_votes = models.PositiveIntegerField(null=True, blank=True)
    imdb_rating = models.DecimalField(max_digits=3, decimal_places=1, null=True, blank=True)
    imdb_votes = models.PositiveIntegerField(null=True, blank=True)
    metacritic = models.PositiveIntegerField(null=True, blank=True)
    metacritic_votes = models.PositiveIntegerField(null=True, blank=True)
    letterboxd_rating = models.DecimalField(max_digits=3, decimal_places=2, null=True, blank=True)
    letterboxd_votes = models.PositiveIntegerField(null=True, blank=True)
    links = models.JSONField(default=dict, blank=True, help_text="Source name to site path.")
    parental_age = models.PositiveSmallIntegerField(null=True, blank=True)
    certification = models.CharField(max_length=20, blank=True)
    parental = models.JSONField(default=list, blank=True)
    fetched_at = models.DateTimeField(null=True, blank=True, db_index=True)
    parental_fetched_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        verbose_name_plural = "movie scores"

    def __str__(self) -> str:
        return f"Scores for {self.movie_id}"

    @property
    def has_any_score(self) -> bool:
        return any(
            v is not None
            for v in (
                self.rt_critic,
                self.rt_audience,
                self.imdb_rating,
                self.metacritic,
                self.letterboxd_rating,
            )
        )

    def source_url(self, source: str) -> str:
        if source == "imdb":
            imdb_id = self.movie.imdb_id
            return f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else ""
        path = self.links.get(source, "")
        site = SCORE_SITES.get(source)
        return f"{site}{path}" if site and path else ""


class WatchProvider(models.Model):
    """A streaming/rental service from TMDB's watch providers, with a self-hosted logo."""

    class Status(models.TextChoices):
        PENDING = "pending"
        READY = "ready"
        FAILED = "failed"

    provider_id = models.PositiveIntegerField(primary_key=True)
    name = models.CharField(max_length=100)
    logo_path = models.CharField(max_length=100, blank=True, help_text="TMDB image path.")
    logo = models.CharField(max_length=200, blank=True, help_text="Media path once downloaded.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.name

    @property
    def logo_url(self) -> str:
        if self.status != self.Status.READY or not self.logo:
            return ""
        return f"{settings.MEDIA_URL}{self.logo}"


class BarcodeMapping(models.Model):
    """Shared cache mapping a retail UPC/EAN/GTIN barcode to a TMDB movie and format."""

    barcode = models.CharField(max_length=14, unique=True)
    movie = models.ForeignKey(
        Movie,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="barcode_mappings",
    )
    product_title = models.CharField(max_length=255, blank=True, default="")
    detected_format = models.CharField(max_length=16, blank=True, default="")
    is_steelbook = models.BooleanField(default=False)
    is_collectors = models.BooleanField(default=False)
    source = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.barcode} -> {self.movie_id or self.product_title}"
