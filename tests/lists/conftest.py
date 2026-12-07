"""Shared setup for the lists tests (list and movie factories live in tests/conftest.py)."""

import pytest

from tests.catalog.conftest import TmdbMock, tmdb_mock


@pytest.fixture(autouse=True)
def _fresh_cache(db) -> None:  # type: ignore[no-untyped-def]
    """Rate-limit counters and settings live in Valkey; start each test clean."""
    from django.core.cache import cache

    cache.clear()


__all__ = ["TmdbMock", "tmdb_mock"]
