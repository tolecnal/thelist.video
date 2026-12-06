from typing import Any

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
        cache.delete(cache_key(self.key))

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        key = self.key  # Model.delete() clears the primary key
        result = super().delete(*args, **kwargs)
        cache.delete(cache_key(key))
        return result
