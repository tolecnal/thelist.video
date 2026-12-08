"""Optional error tracking with Sentry (spec §13). Off unless SENTRY_DSN is set.

No personal data leaves the server: no cookies, no auth headers, no client addresses or
referrers, and of the user only the numeric id. The same redaction keeps share tokens out
of our own logs (RedactFilter).
"""

import logging
import re
from typing import Any

SECRET_HEADERS = {
    "cookie",
    "authorization",
    # The client's IP address, set by Caddy or a proxy in front of it.
    "x-forwarded-for",
    "x-real-ip",
    "forwarded",
    "cf-connecting-ip",
    "true-client-ip",
    # The page the visitor came from: often an unlisted list's /u/<token>/ link.
    "referer",
}
# /u/<token>/ links grant access to unlisted lists: never send the token.
SHARE_TOKEN = re.compile(r"/u/[^/?#\s]+")
# API keys passed as query parameters (MDBList's ``apikey``).
API_KEY_PARAM = re.compile(r"(apikey=)[^&\s\"'#]+", re.IGNORECASE)


def _redact(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return API_KEY_PARAM.sub(r"\1[Filtered]", SHARE_TOKEN.sub("/u/[Filtered]", value))


def _redact_keys(value: Any) -> Any:
    """Redact share tokens and API keys in every string of the event, however deeply
    nested (exception messages, log entries, span data)."""
    if isinstance(value, str):
        return _redact(value)
    if isinstance(value, dict):
        return {k: _redact_keys(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_keys(v) for v in value]
    return value


def scrub(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    request = event.get("request") or {}
    request.pop("cookies", None)
    request.pop("env", None)  # REMOTE_ADDR
    headers = request.get("headers")
    if isinstance(headers, dict):
        request["headers"] = {k: v for k, v in headers.items() if k.lower() not in SECRET_HEADERS}
    if "url" in request:
        request["url"] = _redact(request["url"])
    if "transaction" in event:
        event["transaction"] = _redact(event["transaction"])
    crumbs = event.get("breadcrumbs")
    values = crumbs.get("values", []) if isinstance(crumbs, dict) else crumbs or []
    for crumb in values:
        if isinstance(crumb, dict) and "message" in crumb:
            crumb["message"] = _redact(crumb["message"])
    user = event.get("user")
    if isinstance(user, dict):
        event["user"] = {"id": user["id"]} if "id" in user else {}
    redacted: dict[str, Any] = _redact_keys(event)
    return redacted


def scrub_span(span: dict[str, Any], hint: Any = None) -> dict[str, Any]:
    """Redact API keys in a span (spans can't be dropped, only edited in place)."""
    span.update(_redact_keys(span))
    return span


def init_sentry(dsn: str, environment: str, traces_sample_rate: float) -> None:
    if not dsn:
        return
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        traces_sample_rate=traces_sample_rate,
        # sentry-sdk 3 replaced send_default_pii with data_collection; collect no PII.
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_bodies": [],
            "stack_frame_variables": False,  # locals hold emails and export payloads
            "database_query_data": False,  # query parameters hold emails
        },
        before_send=scrub,  # type: ignore[arg-type]
        before_send_span=scrub_span,  # type: ignore[arg-type]  # span names hold URLs
        # Never add sentry-trace / baggage headers to our calls to TMDB or MDBList.
        trace_propagation_targets=[],
        integrations=[DjangoIntegration()],
    )


class RedactFilter(logging.Filter):
    """Take share tokens and API keys out of every log line (django.request logs the
    path of each 404, 403 and 500, and an unlisted list's path is its secret)."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = _redact(message)
        if redacted != message:
            record.msg, record.args = redacted, None
        return True
