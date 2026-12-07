from django.urls import URLPattern, path, register_converter

from thelist.lists import item_views, views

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
    path(L + "report/", views.report, name="report"),
    path("u/<str:token>/", views.shared, name="shared"),
    path("lists/new/", views.create, name="create"),
    path("", views.home, name="home"),
    path("p/<int:user_id>/", views.profile, name="profile"),
]

E = "lists/<shortid:short_id>/"

urlpatterns += [
    path(E + "search/", item_views.search, name="item_search"),
    path(E + "items/", item_views.add, name="item_add"),
    path(E + "items/quick-add/", item_views.quick_add, name="item_quick_add"),
    path("movies/<int:tmdb_id>/my-lists/", item_views.my_lists, name="my_lists"),
    path(E + "items/order/", item_views.order, name="item_order"),
    path(E + "items/<int:item_id>/move/", item_views.move, name="item_move"),
    path(E + "items/<int:item_id>/remove/", item_views.remove, name="item_remove"),
    path(E + "items/<int:item_id>/note/", item_views.note, name="item_note"),
    path(E + "items/<int:item_id>/posters/", item_views.posters, name="item_posters"),
]
