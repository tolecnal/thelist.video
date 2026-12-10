"""Parsing numbers that arrive in URLs and forms."""

import re

from django.urls import register_converter

# Up to 18 digits: always fits a 64-bit column, and never reaches Python's 4300-digit cap
# on int(), whose ValueError would otherwise be a 500.
_ID_RE = re.compile(r"[0-9]{1,18}")
MAX_INT32 = 2**31 - 1


def parse_id(value: object) -> int | None:
    """A non-negative integer written in plain ASCII digits, or None."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        return None
    return int(value)


def parse_tmdb_id(value: object) -> int | None:
    """A positive 32-bit TMDB movie id written in plain ASCII digits, or None."""
    n = parse_id(value)
    return n if n is not None and 0 < n <= MAX_INT32 else None


class DbIdConverter:
    """Bounded positive 64-bit database primary key (up to 18 digits; never overflows bigint)."""

    regex = "[1-9][0-9]{0,17}"

    def to_python(self, value: str) -> int:
        return int(value)

    def to_url(self, value: int) -> str:
        return str(value)


class TmdbIdConverter:
    """Bounded positive 32-bit TMDB movie id (1..2^31-1; never overflows int4)."""

    regex = "[1-9][0-9]{0,9}"

    def to_python(self, value: str) -> int:
        n = int(value)
        if n > MAX_INT32:
            raise ValueError("tmdb_id out of 32-bit range")
        return n

    def to_url(self, value: int) -> str:
        return str(value)


_CONVERTERS_REGISTERED = False


def register_id_converters() -> None:
    """Register bounded ``dbid`` and ``tmdbid`` URL converters once per process."""
    global _CONVERTERS_REGISTERED
    if _CONVERTERS_REGISTERED:
        return
    register_converter(DbIdConverter, "dbid")
    register_converter(TmdbIdConverter, "tmdbid")
    _CONVERTERS_REGISTERED = True


register_id_converters()
