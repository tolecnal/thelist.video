from django.urls import path

from thelist.catalog import views

app_name = "catalog"

urlpatterns = [
    path("search/", views.search, name="search"),
    path("import/", views.import_view, name="import"),
    path("posters/<int:poster_id>/", views.poster_fragment, name="poster"),
    path("thumbs/<int:tmdb_id>/", views.thumb_fragment, name="thumb"),
    path("<int:tmdb_id>-<slug:slug>/", views.movie_detail, name="movie"),
]
