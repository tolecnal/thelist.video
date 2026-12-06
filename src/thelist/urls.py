from django.contrib import admin
from django.urls import URLPattern, URLResolver, include, path

from thelist.core import views

urlpatterns: list[URLPattern | URLResolver] = [
    path("healthz", views.healthz, name="healthz"),
    path("readyz", views.readyz, name="readyz"),
    path("about/", views.about, name="about"),
    path("privacy/", views.privacy, name="privacy"),
    path("terms/", views.terms, name="terms"),
    path("admin/", admin.site.urls),
    path("movies/", include("thelist.catalog.urls")),
    path("", include("thelist.lists.urls")),
    path("accounts/", include("thelist.accounts.urls")),
    path("accounts/", include("allauth.urls")),
]
