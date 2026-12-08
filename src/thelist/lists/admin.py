from typing import Any

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest

from thelist.lists.models import MovieList, Report
from thelist.lists.moderation import dismiss_reports, hide_list, unhide_list

PRIVATE_LABEL = "(private list)"


def _title(lst: MovieList) -> str:
    """Private titles never show in admin (spec §4)."""
    return PRIVATE_LABEL if lst.visibility == MovieList.Visibility.PRIVATE else lst.title


class HiddenFilter(admin.SimpleListFilter):
    title = "moderation"
    parameter_name = "hidden"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Hidden"), ("no", "Visible")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        if self.value() == "yes":
            return queryset.filter(hidden_at__isnull=False)
        if self.value() == "no":
            return queryset.filter(hidden_at__isnull=True)
        return queryset


@admin.register(MovieList)
class MovieListAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    """Read-only overview. List contents and private titles are never shown (spec §4)."""

    list_display = ("display_title", "owner", "visibility", "hidden_at", "updated_at")
    list_filter = ("visibility", HiddenFilter)
    search_fields = ("title",)
    fields = ("owner", "visibility", "short_id", "hidden_reason", "created_at", "updated_at")
    readonly_fields = fields
    actions = ("hide_lists", "unhide_lists")
    view_on_site = False  # the list URL holds a slug of its (possibly private) title

    @admin.display(description="title")
    def display_title(self, obj: MovieList) -> str:
        return _title(obj)

    def get_search_results(
        self, request: HttpRequest, queryset: QuerySet[MovieList], search_term: str
    ) -> tuple[QuerySet[MovieList], bool]:
        if search_term:
            queryset = queryset.exclude(visibility=MovieList.Visibility.PRIVATE)
        return super().get_search_results(request, queryset, search_term)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.action(description="Hide selected lists")
    def hide_lists(self, request: HttpRequest, queryset: QuerySet[MovieList]) -> None:
        for lst in queryset.select_related("owner"):
            hide_list(lst, "Hidden by moderator")
            self.log_change(request, lst, "Hidden by moderator")
        messages.success(request, "Lists hidden.")

    @admin.action(description="Unhide selected lists")
    def unhide_lists(self, request: HttpRequest, queryset: QuerySet[MovieList]) -> None:
        for lst in queryset.select_related("owner"):
            unhide_list(lst)
            self.log_change(request, lst, "Unhidden by moderator")
        messages.success(request, "Lists visible again.")


class ResolvedFilter(admin.SimpleListFilter):
    """Open reports by default; the queue is what needs work."""

    title = "status"
    parameter_name = "resolved"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("open", "Open"), ("resolved", "Resolved"), ("all", "All")]

    def choices(self, changelist: Any) -> Any:
        current = self.value() or "open"
        for value, label in self.lookup_choices:
            yield {
                "selected": current == value,
                "query_string": changelist.get_query_string({self.parameter_name: value}),
                "display": label,
            }

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        value = self.value() or "open"
        if value == "open":
            return queryset.filter(resolved_at__isnull=True)
        if value == "resolved":
            return queryset.filter(resolved_at__isnull=False)
        return queryset


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("list_title", "reason", "created_at", "resolved_at", "resolution")
    list_filter = (ResolvedFilter, "reason")
    fields = ("list_title", "reason", "details", "created_at", "resolved_at", "resolution")
    readonly_fields = fields
    actions = ("hide_reported_lists", "dismiss_reports")

    @admin.display(description="list")
    def list_title(self, obj: Report) -> str:
        return _title(obj.list)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Report]:
        return super().get_queryset(request).select_related("list")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    @admin.action(description="Hide reported lists")
    def hide_reported_lists(self, request: HttpRequest, queryset: QuerySet[Report]) -> None:
        done: set[int] = set()
        for rep in queryset.select_related("list__owner"):
            if rep.list_id in done:
                continue
            done.add(rep.list_id)
            reason = f"Reported: {rep.get_reason_display()}"
            hide_list(rep.list, reason)
            self.log_change(request, rep.list, reason)
        messages.success(request, f"{len(done)} list(s) hidden.")

    @admin.action(description="Dismiss selected reports")
    def dismiss_reports(self, request: HttpRequest, queryset: QuerySet[Report]) -> None:
        for rep in queryset.filter(resolved_at__isnull=True):
            self.log_change(request, rep, "Dismissed")
        count = dismiss_reports(queryset)
        messages.success(request, f"{count} report(s) dismissed.")
