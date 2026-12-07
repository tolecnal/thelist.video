"""Shared response helpers."""

import logging

from django.http import HttpResponse

logger = logging.getLogger("thelist.unavailable")


def unavailable(response: HttpResponse, reason: str) -> HttpResponse:
    """Mark a friendly 503 ("TMDB is busy") as expected, not as a server error.

    django.request logs every 5xx at ERROR, which would flood error alerts during a TMDB
    or Valkey outage. Log a warning instead, and keep htmx from pushing the URL of an
    error result into the browser history.
    """
    logger.warning("Service unavailable: %s", reason)
    response._has_been_logged = True  # type: ignore[attr-defined]  # read by django.utils.log
    response["HX-Push-Url"] = "false"
    return response
