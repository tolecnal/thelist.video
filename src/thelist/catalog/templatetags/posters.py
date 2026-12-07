from typing import Any
from urllib.parse import urlencode

from django import template
from django.core.files.storage import default_storage
from django.urls import reverse

from thelist.catalog.images import thumb_name
from thelist.catalog.models import Poster
from thelist.catalog.thumbs import thumb_failed

register = template.Library()

MIME = {"avif": "image/avif", "webp": "image/webp"}


def _srcset(names: dict[str, str]) -> str:
    return ", ".join(
        f"{default_storage.url(n)} {w}w" for w, n in sorted(names.items(), key=lambda i: int(i[0]))
    )


MAX_POLLS = 20


def poster_context(poster: Any, width: int, alt: str, polls: int = 0) -> dict[str, Any]:
    """Context for catalog/_poster.html: a <picture> with AVIF/WebP/JPEG sizes, or a
    same-shaped placeholder. A pending poster's placeholder asks again (``poll_url``)
    until it is ready, has failed, or MAX_POLLS is reached.

    Anything that isn't a Poster (None, or "" from a missing template variable) gets
    the placeholder.
    """
    if not isinstance(poster, Poster):
        poster = None
    ratio = 1.5
    if poster is not None and poster.width and poster.height:
        ratio = poster.height / poster.width
    context: dict[str, Any] = {"width": width, "height": round(width * ratio), "alt": alt}
    if poster is None or poster.status != Poster.Status.READY or not poster.files.get("jpg"):
        if poster is not None and poster.status == Poster.Status.PENDING and polls < MAX_POLLS:
            query = urlencode({"w": width, "alt": alt, "n": polls + 1})
            context["poll_url"] = f"{reverse('catalog:poster', args=[poster.pk])}?{query}"
        return context
    jpg = poster.files["jpg"]
    best = min((w for w in jpg if int(w) >= width), key=int, default=max(jpg, key=int))
    context.update(
        ready=True,
        sizes=f"{width}px",
        sources=[
            {"type": MIME[f], "srcset": _srcset(poster.files[f])}
            for f in MIME
            if poster.files.get(f)
        ],
        src=default_storage.url(jpg[best]),
        srcset=_srcset(jpg),
    )
    return context


@register.inclusion_tag("catalog/_poster.html")
def poster_picture(poster: Any, width: int = 342, alt: str = "") -> dict[str, Any]:
    return poster_context(poster, width, alt)


MAX_THUMB_POLLS = 10


def thumb_context(tmdb_id: int, width: int, polls: int, pending: bool) -> dict[str, Any]:
    """A search thumbnail once the worker has stored it; until then a placeholder that asks
    again (at most MAX_THUMB_POLLS times) while ``pending``."""
    context: dict[str, Any] = {"width": width, "height": round(width * 1.5), "alt": ""}
    name = thumb_name(tmdb_id)
    if default_storage.exists(name):
        context["thumb"] = default_storage.url(name)
    elif pending and polls < MAX_THUMB_POLLS:
        query = urlencode({"w": width, "n": polls + 1})
        context["poll_url"] = f"{reverse('catalog:thumb', args=[tmdb_id])}?{query}"
        context["poll_delay"] = "2s"
    return context


@register.inclusion_tag("catalog/_poster.html")
def result_poster(result: Any, width: int = 64) -> dict[str, Any]:
    """The picture for a search hit. Decorative (alt=""): the title is right next to it.

    Our own poster when we have the movie (polling while it downloads), else TMDB's
    thumbnail cached by the worker (catalog.fetch_thumb), else a placeholder.
    """
    poster = own_poster(result)
    if poster is not None:
        return poster_context(poster, width, "")
    pending = bool(result.poster_path) and not thumb_failed(result.tmdb_id)
    return thumb_context(result.tmdb_id, width, 0, pending)


def own_poster(result: Any) -> Poster | None:
    """Our poster for a search hit, if it is ready or still downloading."""
    movie = result.movie
    poster: Poster | None = movie.default_poster if movie is not None else None
    if poster is not None and poster.status in (Poster.Status.READY, Poster.Status.PENDING):
        return poster
    return None
