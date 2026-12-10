from django.urls import path

from thelist.catalog import views
from thelist.core.params import register_id_converters

register_id_converters()

app_name = "catalog"

urlpatterns = [
    path("search/", views.search, name="search"),
    path("import/", views.import_view, name="import"),
    path("posters/<dbid:poster_id>/", views.poster_fragment, name="poster"),
    path("thumbs/<tmdbid:tmdb_id>/", views.thumb_fragment, name="thumb"),
    path("<tmdbid:tmdb_id>-<slug:slug>/", views.movie_detail, name="movie"),
]
