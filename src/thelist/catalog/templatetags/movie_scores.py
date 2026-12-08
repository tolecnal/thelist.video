"""MDBList scores in templates: ``{% scores_enabled as show_scores %}``, ``movie|movie_scores``."""

from django import template

from thelist.catalog import mdblist
from thelist.catalog.models import Movie, MovieScores
from thelist.catalog.scores import scores_for

register = template.Library()


@register.simple_tag
def scores_enabled() -> bool:
    return mdblist.enabled()


@register.filter
def movie_scores(movie: Movie) -> MovieScores | None:
    return scores_for(movie)
