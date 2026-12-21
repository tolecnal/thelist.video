from django.contrib import admin
from django.utils import timezone

from thelist.catalog.models import Movie, MovieScores, Poster, TmdbCall, WatchProvider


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


@admin.register(WatchProvider)
class WatchProviderAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "provider_id", "status", "updated_at")
    list_filter = ("status",)
    search_fields = ("name", "=provider_id")
    readonly_fields = ("provider_id", "name", "logo_path", "logo", "status", "updated_at")
    actions = ("retry_logo",)

    @admin.action(description="Retry logo download")
    def retry_logo(self, request, queryset):  # type: ignore[no-untyped-def]
        from thelist.catalog.tasks import queue_provider_logo

        ids = list(queryset.exclude(logo_path="").values_list("pk", flat=True))
        if ids:
            WatchProvider.objects.filter(pk__in=ids).update(
                status=WatchProvider.Status.PENDING, updated_at=timezone.now()
            )
            for pk in ids:
                queue_provider_logo(pk)
        self.message_user(request, f"Queued {len(ids)} logo(s).")

    def has_add_permission(self, request) -> bool:  # type: ignore[no-untyped-def]
        return False


@admin.register(TmdbCall)
class TmdbCallAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("created_at", "endpoint", "source", "status", "latency_ms", "bytes", "retries")
    list_filter = ("source", "endpoint", "status")
    ordering = ("-created_at",)
    readonly_fields = (
        "endpoint",
        "source",
        "status",
        "latency_ms",
        "bytes",
        "retries",
        "created_at",
    )

    def has_add_permission(self, request) -> bool:  # type: ignore[no-untyped-def]
        return False

    def has_change_permission(self, request, obj=None) -> bool:  # type: ignore[no-untyped-def]
        return False
