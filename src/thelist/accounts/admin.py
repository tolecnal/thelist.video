from typing import TYPE_CHECKING, Any

from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db.models import QuerySet
from django.http import HttpRequest

from thelist.accounts.models import AdminAllowlistEntry, User
from thelist.lists.moderation import suspend_user, unsuspend_user

if TYPE_CHECKING:
    _UserAdminBase = BaseUserAdmin[User]
else:
    _UserAdminBase = BaseUserAdmin


class SuspendedFilter(admin.SimpleListFilter):
    title = "suspension"
    parameter_name = "suspended"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Suspended"), ("no", "Active")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        if self.value() == "yes":
            return queryset.filter(suspended_at__isnull=False)
        if self.value() == "no":
            return queryset.filter(suspended_at__isnull=True)
        return queryset


@admin.register(User)
class UserAdmin(_UserAdminBase):
    ordering = ("email",)
    search_fields = ("email", "display_name")
    list_display = ("email", "display_name", "is_staff", "suspended_at", "date_joined")
    list_filter = (SuspendedFilter, "is_staff")
    actions = ("suspend_users", "unsuspend_users")
    fieldsets = (
        (None, {"fields": ("email", "display_name")}),
        ("Status", {"fields": ("is_active", "is_staff", "is_superuser")}),
        ("Moderation", {"fields": ("suspended_at", "suspension_reason")}),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("email",)}),)
    readonly_fields = ("last_login", "date_joined", "suspended_at", "suspension_reason")

    @admin.action(description="Suspend selected users")
    def suspend_users(self, request: HttpRequest, queryset: QuerySet[User]) -> None:
        for user in queryset.filter(suspended_at__isnull=True):
            suspend_user(user, "Suspended by moderator")
            self.log_change(request, user, "Suspended by moderator")
        messages.success(request, "Users suspended.")

    @admin.action(description="Unsuspend selected users")
    def unsuspend_users(self, request: HttpRequest, queryset: QuerySet[User]) -> None:
        for user in queryset.filter(suspended_at__isnull=False):
            unsuspend_user(user)
            self.log_change(request, user, "Unsuspended by moderator")
        messages.success(request, "Users restored.")


@admin.register(AdminAllowlistEntry)
class AdminAllowlistEntryAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("email", "added_by", "created_at")
    readonly_fields = ("added_by", "created_at")

    def save_model(self, request, obj, form, change):  # type: ignore[no-untyped-def]
        if not change:
            obj.added_by = request.user
        super().save_model(request, obj, form, change)
