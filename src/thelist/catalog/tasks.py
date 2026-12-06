"""Catalog background jobs (discovered by procrastinate's Django integration)."""

from procrastinate import RetryStrategy
from procrastinate.contrib.django import app


@app.task(name="catalog.download_poster", retry=RetryStrategy(max_attempts=3, exponential_wait=10))
def download_poster(poster_id: int) -> None:
    """Download and render one poster (filled in by the image pipeline)."""
