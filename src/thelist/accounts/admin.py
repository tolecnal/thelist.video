from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.helpers import ActionForm
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.urls import path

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


class ModerationActionForm(ActionForm):
    reason = forms.CharField(
        required=False,
        max_length=500,
        label="Reason (sent to the user)",
        widget=forms.TextInput(attrs={"size": 40}),
    )


@admin.register(User)
class UserAdmin(_UserAdminBase):
    action_form = ModerationActionForm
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
    readonly_fields = (
        "is_staff",
        "is_superuser",
        "last_login",
        "date_joined",
        "suspended_at",
        "suspension_reason",
    )

    def get_urls(self) -> list[Any]:
        # Nobody has a password here (sign-in is Google, GitHub or passkeys): drop the
        # admin's "set password" page, which would give a user a usable password.
        # A 404 route, not just a missing one: the admin's catch-all would redirect it.
        def no_passwords(request: HttpRequest, id: str) -> HttpResponse:
            raise Http404

        urls = [u for u in super().get_urls() if "password" not in str(u.pattern)]
        return [path("<id>/password/", no_passwords), *urls]

    @admin.action(description="Suspend selected users (enter a reason)")
    def suspend_users(self, request: HttpRequest, queryset: QuerySet[User]) -> None:
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "Enter a reason: it is sent to the user.")
            return
        for user in queryset.filter(suspended_at__isnull=True):
            suspend_user(user, reason)
            self.log_change(request, user, f"Suspended: {reason}")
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
