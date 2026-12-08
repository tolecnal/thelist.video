"""Presenting MovieScores (MDBList) on pages. Pages only read; the worker fetches."""

from dataclasses import dataclass
from typing import Any

from django.utils.translation import gettext as _

from thelist.catalog import mdblist
from thelist.catalog.models import Movie, MovieScores


@dataclass(frozen=True)
class ScoreItem:
    label: str
    value: str
    url: str
    votes: int | None
    note: str = ""


def scores_for(movie: Movie) -> MovieScores | None:
    """The movie's scores if MDBList is configured and has told us anything."""
    if not mdblist.enabled():
        return None
    try:
        scores: MovieScores = movie.scores
    except MovieScores.DoesNotExist:
        return None
    return scores if scores.has_any_score or scores.parental else None


def score_items(s: MovieScores) -> list[ScoreItem]:
    items: list[ScoreItem] = []
    if s.rt_critic is not None:
        note = _("Certified Fresh") if s.rt_certified_fresh else ""
        url = s.source_url("tomatoes")
        items.append(
            ScoreItem(_("Rotten Tomatoes"), f"{s.rt_critic}%", url, s.rt_critic_votes, note)
        )
    if s.rt_audience is not None:
        url = s.source_url("popcorn")
        items.append(ScoreItem(_("RT audience"), f"{s.rt_audience}%", url, s.rt_audience_votes))
    if s.imdb_rating is not None:
        url = s.source_url("imdb")
        items.append(ScoreItem(_("IMDb"), f"{s.imdb_rating:.1f}/10", url, s.imdb_votes))
    if s.metacritic is not None:
        url = s.source_url("metacritic")
        items.append(ScoreItem(_("Metacritic"), str(s.metacritic), url, s.metacritic_votes))
    if s.letterboxd_rating is not None:
        url = s.source_url("letterboxd")
        value = f"{s.letterboxd_rating:.1f}/5"
        items.append(ScoreItem(_("Letterboxd"), value, url, s.letterboxd_votes))
    return items


def scores_context(movie: Movie) -> dict[str, Any]:
    s = scores_for(movie)
    if s is None:
        return {"scores": None, "score_items": [], "parental": []}
    return {"scores": s, "score_items": score_items(s), "parental": s.parental}
