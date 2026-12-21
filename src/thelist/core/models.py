import contextlib
from typing import Any, ClassVar

from django.core.cache import cache
from django.db import models

from thelist.core.site_settings import DEFAULTS, cache_key


class SiteSetting(models.Model):
    """An admin-tunable value; see thelist.core.site_settings.DEFAULTS for the keys."""

    key = models.CharField(primary_key=True, max_length=100, choices=[(k, k) for k in DEFAULTS])
    value = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.key} = {self.value!r}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)
        with contextlib.suppress(Exception):
            cache.delete(cache_key(self.key))

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        key = self.key  # Model.delete() clears the primary key
        result = super().delete(*args, **kwargs)
        with contextlib.suppress(Exception):
            cache.delete(cache_key(key))
        return result


class MetricRollup(models.Model):
    """Per-minute request or TMDB statistics for the admin dashboards (spec §13).

    Only a route name or TMDB endpoint and numbers: never a user, path or IP.
    """

    class Kind(models.TextChoices):
        REQUEST = "request"
        TMDB = "tmdb"

    kind = models.CharField(max_length=10, choices=Kind.choices)
    minute = models.DateTimeField()
    key = models.CharField(max_length=100)
    # HTTP method for request rollups; caller/source tag for TMDB rollups.
    method = models.CharField(max_length=40, blank=True)
    count = models.PositiveIntegerField(default=0)
    errors = models.PositiveIntegerField(default=0)
    status_4xx = models.PositiveIntegerField(default=0)
    status_429 = models.PositiveIntegerField(default=0)
    retries = models.PositiveIntegerField(default=0)
    p50_ms = models.PositiveIntegerField(default=0)
    p95_ms = models.PositiveIntegerField(default=0)
    p99_ms = models.PositiveIntegerField(default=0)

    class Meta:
        constraints: ClassVar = [
            models.UniqueConstraint(
                fields=["kind", "minute", "key", "method"], name="one_rollup_per_minute"
            )
        ]
        indexes: ClassVar = [models.Index(fields=["kind", "minute"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.key} {self.minute:%Y-%m-%d %H:%M}"


class MetricFlush(models.Model):
    """Marks a request minute as rolled up, so a crashed run never counts it twice."""

    minute = models.DateTimeField(unique=True)

    def __str__(self) -> str:
        return f"flushed {self.minute:%Y-%m-%d %H:%M}"


class BackupRun(models.Model):
    """One run of docker/backup/backup.sh, which writes this table with plain SQL (spec §14)."""

    class Status(models.TextChoices):
        RUNNING = "running"
        SUCCESS = "success"
        FAILED = "failed"

    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices)
    db_bytes = models.BigIntegerField(null=True, blank=True)
    message = models.TextField(blank=True)

    class Meta:
        db_table = "core_backuprun"  # fixed: the backup container's SQL names it

    def __str__(self) -> str:
        return f"backup {self.started_at:%Y-%m-%d %H:%M} {self.status}"

    @classmethod
    def last_success(cls) -> BackupRun | None:
        return cls.objects.filter(status=cls.Status.SUCCESS).order_by("-finished_at").first()
