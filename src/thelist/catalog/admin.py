from django.contrib import admin

from thelist.catalog.models import Movie, MovieScores, Poster


class PosterInline(admin.TabularInline):  # type: ignore[type-arg]
    model = Poster
    extra = 0
    fields = ("file_path", "language", "width", "status", "tmdb_removed", "attempts")
    readonly_fields = fields
    can_delete = False


class MovieScoresInline(admin.StackedInline):  # type: ignore[type-arg]
    model = MovieScores
    extra = 0
    can_delete = False
    readonly_fields = tuple(
        f.name for f in MovieScores._meta.get_fields() if f.name not in ("id", "movie")
    )


@admin.register(Movie)
class MovieAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("title", "tmdb_id", "release_date", "last_synced_at", "tmdb_missing")
    list_filter = ("tmdb_missing", "is_adult")
    search_fields = ("title", "=tmdb_id")
    readonly_fields = ("raw", "last_synced_at", "tmdb_changed_at")
    inlines = (MovieScoresInline, PosterInline)
