from typing import TYPE_CHECKING

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from thelist.accounts.models import AdminAllowlistEntry, User

if TYPE_CHECKING:
    _UserAdminBase = BaseUserAdmin[User]
else:
    _UserAdminBase = BaseUserAdmin


@admin.register(User)
class UserAdmin(_UserAdminBase):
    ordering = ("email",)
    search_fields = ("email", "display_name")
    list_display = ("email", "display_name", "is_staff", "is_active", "date_joined")
    fieldsets = (
        (None, {"fields": ("email", "display_name")}),
        ("Status", {"fields": ("is_active", "is_staff", "is_superuser")}),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("email",)}),)
    readonly_fields = ("last_login", "date_joined")


@admin.register(AdminAllowlistEntry)
class AdminAllowlistEntryAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("email", "added_by", "created_at")
    readonly_fields = ("added_by", "created_at")

    def save_model(self, request, obj, form, change):  # type: ignore[no-untyped-def]
        if not change:
            obj.added_by = request.user
        super().save_model(request, obj, form, change)
