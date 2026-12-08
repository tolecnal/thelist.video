"""Parsing numbers that arrive in URLs and forms."""

import re

# Up to 18 digits: always fits a 64-bit column, and never reaches Python's 4300-digit cap
# on int(), whose ValueError would otherwise be a 500.
_ID_RE = re.compile(r"[0-9]{1,18}")


def parse_id(value: object) -> int | None:
    """A non-negative integer written in plain ASCII digits, or None."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        return None
    return int(value)
