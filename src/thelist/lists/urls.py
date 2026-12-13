from django.urls import URLPattern, path, register_converter

from thelist.core.params import register_id_converters
from thelist.lists import collection_views, diary_views, item_views, transfer, views, watch_views

register_id_converters()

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
    path(L + "card.jpg", views.card, name="card"),
    path(L + "export/", transfer.export_list, name="export"),
    path(L + "bookmark/", diary_views.toggle_bookmark, name="bookmark"),
    path(L + "clone/", diary_views.clone_list, name="clone"),
    path(L + "edit/", views.edit, name="edit"),
    path(L + "delete/", views.delete, name="delete"),
    path(L + "token/", views.regenerate_token, name="regenerate_token"),
    path(L + "report/", views.report, name="report"),
    path("u/<str:token>/", views.shared, name="shared"),
    path("u/<str:token>/card.jpg", views.shared_card, name="shared_card"),
    path("u/<str:token>/export/", transfer.export_list_shared, name="export_shared"),
    path("u/<str:token>/bookmark/", diary_views.toggle_bookmark_shared, name="bookmark_shared"),
    path("u/<str:token>/clone/", diary_views.clone_list_shared, name="clone_shared"),
    path("lists/new/", views.create, name="create"),
    path("lists/browse/", diary_views.browse, name="browse"),
    path("diary/", diary_views.diary, name="diary"),
    path("collection/", collection_views.collection, name="collection"),
    path("collection/search/", collection_views.collection_search, name="collection_search"),
    path(
        "collection/barcode/",
        collection_views.collection_barcode_lookup,
        name="collection_barcode_lookup",
    ),
    path("collection/add/", collection_views.collection_add, name="collection_add"),
    path(
        "collection/<tmdbid:tmdb_id>/toggle/",
        collection_views.toggle_copy,
        name="collection_toggle",
    ),
    path(
        "collection/<tmdbid:tmdb_id>/details/",
        collection_views.update_details,
        name="collection_details",
    ),
    path(
        "collection/copies/<dbid:copy_id>/location/",
        collection_views.update_copy_location,
        name="collection_copy_location",
    ),
    path(
        "collection/copies/<dbid:copy_id>/remove/",
        collection_views.remove_copy,
        name="collection_remove",
    ),
    path("", views.home, name="home"),
    path("p/<dbid:user_id>/", views.profile, name="profile"),
]

E = "lists/<shortid:short_id>/"

urlpatterns += [
    path(E + "search/", item_views.search, name="item_search"),
    path(E + "items/", item_views.add, name="item_add"),
    path(E + "items/restore/", item_views.restore, name="item_restore"),
    path(E + "items/quick-add/", item_views.quick_add, name="item_quick_add"),
    path(E + "import/", transfer.start_import, name="item_import"),
    path(E + "import/<dbid:job_id>/", transfer.import_status, name="item_import_status"),
    path("movies/<tmdbid:tmdb_id>/my-lists/", item_views.my_lists, name="my_lists"),
    path(E + "items/order/", item_views.order, name="item_order"),
    path(E + "items/<dbid:item_id>/move/", item_views.move, name="item_move"),
    path(E + "items/<dbid:item_id>/remove/", item_views.remove, name="item_remove"),
    path(E + "items/<dbid:item_id>/note/", item_views.note, name="item_note"),
    path(E + "items/<dbid:item_id>/posters/", item_views.posters, name="item_posters"),
    path(E + "watch/", watch_views.create_session, name="watch_create"),
    path("lists/watch/<dbid:session_id>/toggle/", watch_views.toggle_item, name="watch_toggle"),
    path("lists/watch/<dbid:session_id>/date/", watch_views.set_date, name="watch_date"),
    path("lists/watch/<dbid:session_id>/rename/", watch_views.rename_session, name="watch_rename"),
    path(
        "lists/watch/<dbid:session_id>/track-dates/",
        watch_views.toggle_track_dates,
        name="watch_track_dates",
    ),
    path("lists/watch/<dbid:session_id>/delete/", watch_views.delete_session, name="watch_delete"),
]
