"""Optional error tracking with Sentry (spec §13). Off unless SENTRY_DSN is set.

No personal data leaves the server: no cookies, no auth headers, and of the user only
the numeric id.
"""

from typing import Any

SECRET_HEADERS = {"cookie", "authorization"}


def scrub(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any] | None:
    request = event.get("request") or {}
    request.pop("cookies", None)
    headers = request.get("headers")
    if isinstance(headers, dict):
        request["headers"] = {k: v for k, v in headers.items() if k.lower() not in SECRET_HEADERS}
    user = event.get("user")
    if isinstance(user, dict):
        event["user"] = {"id": user["id"]} if "id" in user else {}
    return event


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
        },
        before_send=scrub,  # type: ignore[arg-type]
        integrations=[DjangoIntegration()],
    )
