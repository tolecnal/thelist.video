from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from thelist.lists.models import MovieList


@admin.register(MovieList)
class MovieListAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Read-only overview. List contents are never shown here (spec §4)."""

    list_display = ("title", "owner", "visibility", "updated_at")
    list_filter = ("visibility",)
    search_fields = ("title",)
    fields = ("title", "owner", "visibility", "short_id", "created_at", "updated_at")
    readonly_fields = fields

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
