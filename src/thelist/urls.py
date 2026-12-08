from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.http import HttpRequest, HttpResponse
from django.urls import URLPattern, URLResolver, include, path

from thelist.core import views
from thelist.core.ratelimit import ratelimit, too_many
from thelist.lists.sitemaps import SITEMAPS
from thelist.lists.views import robots_txt


def handler429(request: HttpRequest, exception: Exception | None = None) -> HttpResponse:
    return too_many(request, retry_after=60)


urlpatterns: list[URLPattern | URLResolver] = [
    path("healthz", views.healthz, name="healthz"),
    path("readyz", views.readyz, name="readyz"),
    path("about/", views.about, name="about"),
    path("robots.txt", robots_txt, name="robots"),
    # Browsers ask for /favicon.ico before reading any page.
    path("favicon.ico", views.favicon, name="favicon"),
    path(
        "sitemap.xml",
        # Anonymous and uncached, over every public list: the browse budget.
        ratelimit("browse", "ratelimit.browse")(sitemap),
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
