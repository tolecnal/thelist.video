from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.templatetags.static import static
from django.urls import URLPattern, URLResolver, include, path
from django.views.generic import RedirectView

from thelist.core import views
from thelist.lists.sitemaps import SITEMAPS
from thelist.lists.views import robots_txt

urlpatterns: list[URLPattern | URLResolver] = [
    path("healthz", views.healthz, name="healthz"),
    path("readyz", views.readyz, name="readyz"),
    path("about/", views.about, name="about"),
    path("robots.txt", robots_txt, name="robots"),
    # Browsers ask for /favicon.ico before reading any page.
    path(
        "favicon.ico",
        RedirectView.as_view(url=static("img/favicon.ico"), permanent=True),
        name="favicon",
    ),
    path(
        "sitemap.xml",
        sitemap,
        {"sitemaps": SITEMAPS},
        name="django.contrib.sitemaps.views.sitemap",
    ),
    path("privacy/", views.privacy, name="privacy"),
    path("terms/", views.terms, name="terms"),
    path("admin/", admin.site.urls),
    path("movies/", include("thelist.catalog.urls")),
    path("", include("thelist.lists.urls")),
    path("accounts/", include("thelist.accounts.urls")),
    path("accounts/", include("allauth.urls")),
]
