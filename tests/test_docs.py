"""Ops docs: commands that would be dangerous if copied as written."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_regions_regeneration_never_truncates_the_live_file() -> None:
    """A failed run must not leave an empty watch_regions.json (the app reads it at import)."""
    doc = (ROOT / "docs" / "ops" / "where-to-watch.md").read_text()
    assert "> src/thelist/catalog/data/watch_regions.json" not in doc
    assert "mv " in doc
