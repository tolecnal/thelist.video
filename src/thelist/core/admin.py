from typing import Any

from django import forms
from django.contrib import admin

from thelist.core.models import SiteSetting
from thelist.core.site_settings import DEFAULTS, validate


class SiteSettingForm(forms.ModelForm):  # type: ignore[type-arg]
    value = forms.JSONField(help_text='JSON: a number like 20, or text in quotes like "30/m".')

    class Meta:
        model = SiteSetting
        fields = ("key", "value")

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        key, value = data.get("key"), data.get("value")
        if key is not None and "value" in data:
            try:
                data["value"] = validate(key, value)
            except ValueError as e:
                self.add_error("value", str(e))
        return data


@admin.register(SiteSetting)
class SiteSettingAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    form = SiteSettingForm
    list_display = ("key", "value", "default", "updated_at")

    @admin.display(description="Default")
    def default(self, obj: SiteSetting) -> object:
        return DEFAULTS.get(obj.key)
