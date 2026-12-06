from django.contrib import admin

from thelist.catalog.models import Movie, Poster


class PosterInline(admin.TabularInline):  # type: ignore[type-arg]
    model = Poster
    extra = 0
    fields = ("file_path", "language", "width", "status", "tmdb_removed", "attempts")
    readonly_fields = fields
    can_delete = False


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("title", "tmdb_id", "release_date", "last_synced_at", "tmdb_missing")
    list_filter = ("tmdb_missing", "is_adult")
    search_fields = ("title", "=tmdb_id")
    readonly_fields = ("raw", "last_synced_at", "tmdb_changed_at")
    inlines = (PosterInline,)
