"""sitemap.xml: public lists and the movies in them (spec §15). Never unlisted or private."""

from datetime import datetime

from django.contrib.sitemaps import Sitemap
from django.db.models import QuerySet

from thelist.catalog.models import Movie
from thelist.lists import access
from thelist.lists.models import MovieList


class PublicListSitemap(Sitemap):  # type: ignore[type-arg]
    def items(self) -> QuerySet[MovieList]:
        return access.public_lists()

    def lastmod(self, obj: MovieList) -> datetime:
        return obj.updated_at


class MovieSitemap(Sitemap):  # type: ignore[type-arg]
    def items(self) -> QuerySet[Movie]:
        return (
            Movie.objects.visible()
            # One filter() call: all three conditions apply to the same list.
            .filter(
                list_items__list__visibility=MovieList.Visibility.PUBLIC,
                list_items__list__hidden_at__isnull=True,
                list_items__list__owner__suspended_at__isnull=True,
            )
            .only("pk", "tmdb_id", "slug")
            .distinct()
            .order_by("pk")
        )


SITEMAPS = {"lists": PublicListSitemap, "movies": MovieSitemap}
