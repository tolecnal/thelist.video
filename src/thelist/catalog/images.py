"""Local poster renditions (spec §10 image pipeline).

The original is downloaded once; we keep only resized copies in AVIF, WebP and JPEG,
named by a hash of the original so they can be cached forever.
"""

import contextlib
import hashlib
import io
import os
import tempfile
import warnings

from django.conf import settings
from django.core.files.storage import default_storage
from PIL import Image, ImageOps, UnidentifiedImageError

from thelist.catalog.models import Poster

POSTER_WIDTHS = (185, 342, 500, 780)
FORMATS = ("avif", "webp", "jpg")
MAX_PIXELS = 16_000_000  # TMDB originals are about 6 Mpx; this bounds worker memory
_SAVE = {
    "avif": ("AVIF", {"quality": 50}),
    "webp": ("WEBP", {"quality": 75, "method": 6}),
    "jpg": ("JPEG", {"quality": 80, "progressive": True, "optimize": True}),
}


class InvalidImage(ValueError):
    """The downloaded bytes are not a usable image (corrupt, truncated, too large)."""


PROVIDER_LOGO_SIZE = 92
# What TMDB serves for posters and logos. Pillow can decode dozens of formats; anything
# else in a download is refused rather than handed to a rarely used decoder.
ALLOWED_FORMATS = ("JPEG", "PNG", "WEBP")


def _load(original: bytes) -> Image.Image:
    """Decode ``original`` with the size and decompression-bomb guards."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            img = Image.open(io.BytesIO(original), formats=ALLOWED_FORMATS)
            if img.width * img.height > MAX_PIXELS:
                raise InvalidImage(f"Image too large ({img.width}x{img.height}).")
            img.load()
        except InvalidImage:
            raise
        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            OSError,
            SyntaxError,
            ValueError,
        ) as e:
            raise InvalidImage(str(e) or type(e).__name__) from e
    return img


def _open(original: bytes) -> Image.Image:
    try:
        return ImageOps.exif_transpose(_load(original)).convert("RGB")
    except InvalidImage:
        raise
    except (OSError, ValueError, KeyError) as e:
        raise InvalidImage(str(e) or type(e).__name__) from e


def render_provider_logo(original: bytes) -> bytes:
    """A provider logo as PNG, longest side at most 92px, transparency kept."""
    img = _open_rgba(original)
    img.thumbnail((PROVIDER_LOGO_SIZE, PROVIDER_LOGO_SIZE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def _open_rgba(original: bytes) -> Image.Image:
    try:
        return _load(original).convert("RGBA")
    except InvalidImage:
        raise
    except (OSError, ValueError, KeyError) as e:
        raise InvalidImage(str(e) or type(e).__name__) from e


def render_poster(poster: Poster, original: bytes) -> dict[str, dict[str, str]]:
    """Write all renditions of ``original`` to storage; return ``{fmt: {width: name}}``.

    Widths are never upscaled; an original narrower than the smallest size is kept at
    its own width. Width keys are strings (the dict is stored as JSON).
    """
    img = _open(original)
    digest = hashlib.sha256(original).hexdigest()[:16]
    widths = [w for w in POSTER_WIDTHS if w <= img.width] or [img.width]
    files: dict[str, dict[str, str]] = {fmt: {} for fmt in FORMATS}
    for width in widths:
        height = max(1, round(img.height * width / img.width))
        resized = (
            img if width == img.width else img.resize((width, height), Image.Resampling.LANCZOS)
        )
        for fmt in FORMATS:
            name = f"posters/{poster.movie.tmdb_id}/{digest}-{width}.{fmt}"
            buf = io.BytesIO()
            pil_format, options = _SAVE[fmt]
            resized.save(buf, pil_format, **options)
            _write_atomic(name, buf.getvalue())
            files[fmt][str(width)] = name
    return files


def write_image(name: str, data: bytes) -> None:
    """Write a rendered image into storage atomically (see ``_write_atomic``)."""
    _write_atomic(name, data)


def _write_atomic(name: str, data: bytes) -> None:
    """Write ``name`` so a crash can never leave a partial file under that name.

    A complete file is kept as it is (same name means same content). Anything else at
    that name, such as a file cut short by a killed worker, is replaced.
    """
    path = default_storage.path(name)
    if os.path.exists(path) and os.path.getsize(path) == len(data):
        return
    directory = os.path.dirname(path)
    _makedirs(directory)
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".tmp-", delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            os.unlink(tmp.name)
            raise
    try:
        # Honor Django's FILE_UPLOAD_PERMISSIONS (default 0o644) just as _makedirs
        # honors FILE_UPLOAD_DIRECTORY_PERMISSIONS, so Caddy can serve /media/ read-only.
        mode = settings.FILE_UPLOAD_PERMISSIONS
        if mode is not None:
            os.chmod(tmp.name, mode)
        os.replace(tmp.name, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp.name)
        raise


def _makedirs(directory: str) -> None:
    """Create ``directory`` and its missing parents with FILE_UPLOAD_DIRECTORY_PERMISSIONS
    when that is set (as Django's FileSystemStorage does); otherwise the umask decides."""
    missing = []
    current = directory
    while not os.path.isdir(current):
        missing.append(current)
        current = os.path.dirname(current)
    os.makedirs(directory, exist_ok=True)
    mode = settings.FILE_UPLOAD_DIRECTORY_PERMISSIONS
    if mode is not None:
        for d in missing:
            os.chmod(d, mode)


THUMB_WIDTH = 154  # TMDB's w154: sharp at the 46-64 px search rows on 2x screens


def thumb_name(tmdb_id: int) -> str:
    return f"thumbs/{int(tmdb_id)}.webp"


def render_thumb(original: bytes) -> bytes:
    """A search thumbnail: WebP, THUMB_WIDTH wide at most, metadata stripped."""
    img = _open(original)
    if img.width > THUMB_WIDTH:
        height = max(1, round(img.height * THUMB_WIDTH / img.width))
        img = img.resize((THUMB_WIDTH, height), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=80, method=6)
    return buf.getvalue()


def write_thumb(tmdb_id: int, data: bytes) -> None:
    _write_atomic(thumb_name(tmdb_id), data)
