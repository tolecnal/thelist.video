from typing import Any

from django import template
from django.core.files.storage import default_storage

from thelist.catalog.models import Poster

register = template.Library()

MIME = {"avif": "image/avif", "webp": "image/webp"}


def _srcset(names: dict[str, str]) -> str:
    return ", ".join(
        f"{default_storage.url(n)} {w}w" for w, n in sorted(names.items(), key=lambda i: int(i[0]))
    )


@register.inclusion_tag("catalog/_poster.html")
def poster_picture(poster: Any, width: int = 342, alt: str = "") -> dict[str, Any]:
    """A <picture> with AVIF/WebP/JPEG sizes, or a same-shaped placeholder.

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
