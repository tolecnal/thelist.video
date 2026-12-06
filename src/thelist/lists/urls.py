from django.urls import URLPattern, path, register_converter

from thelist.lists import views

app_name = "lists"


class ShortIdConverter:
    regex = "[a-z2-7]{8}"

    def to_python(self, value: str) -> str:
        return value

    def to_url(self, value: str) -> str:
        return value


register_converter(ShortIdConverter, "shortid")

L = "l/<slug:slug>-<shortid:short_id>/"

urlpatterns: list[URLPattern] = [
    path(L, views.detail, name="detail"),
    path(L + "edit/", views.edit, name="edit"),
    path(L + "delete/", views.delete, name="delete"),
    path(L + "token/", views.regenerate_token, name="regenerate_token"),
    path("u/<str:token>/", views.shared, name="shared"),
    path("lists/new/", views.create, name="create"),
]
