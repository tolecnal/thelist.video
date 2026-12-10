"""Atheris fuzz harness for untrusted-input parsers in thelist.video.

Run continuously with libFuzzer / Atheris::

    uvx --with atheris python fuzz/fuzz_parsers.py -max_total_time=60

The ``fuzz_one_input`` target is also exercised deterministically in CI by
``tests/test_fuzz_parsers.py`` without requiring a C++ libFuzzer toolchain.
"""

from __future__ import annotations

import contextlib
import sys

from thelist.catalog.images import InvalidImage, render_provider_logo, render_thumb
from thelist.core.errors import _redact
from thelist.core.params import MAX_INT32, parse_id, parse_tmdb_id
from thelist.lists.transfer import MAX_IMPORT_ROWS, CsvUnreadable, parse_import_payload


def fuzz_one_input(data: bytes) -> None:
    """Exercise untrusted-input parsers and redactors on arbitrary byte payloads."""
    text = data.decode("utf-8", errors="replace")

    with contextlib.suppress(CsvUnreadable):
        entries = parse_import_payload(csv_text=text, lines_text=text)
        if len(entries) > MAX_IMPORT_ROWS:
            raise AssertionError(f"parse_import_payload exceeded cap: {len(entries)}")

    redacted = _redact(text)
    if not isinstance(redacted, str):
        raise AssertionError("_redact must return str")

    parsed_id = parse_id(text)
    if parsed_id is not None and parsed_id < 0:
        raise AssertionError(f"parse_id returned negative int: {parsed_id}")

    tmdb_id = parse_tmdb_id(text)
    if tmdb_id is not None and not (0 < tmdb_id <= MAX_INT32):
        raise AssertionError(f"parse_tmdb_id out of bounds: {tmdb_id}")

    with contextlib.suppress(InvalidImage):
        render_thumb(data)
    with contextlib.suppress(InvalidImage):
        render_provider_logo(data)


def main() -> None:
    import atheris

    atheris.Setup(sys.argv, fuzz_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
