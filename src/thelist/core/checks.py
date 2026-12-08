"""System checks: fail at startup (migrate runs them) instead of on first use."""

from typing import Any

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.checks import Error, register


@register(deploy=True)
def check_debug_off(app_configs: Any, **kwargs: Any) -> list[Error]:
    """DEBUG shows settings and stack traces to anyone. The image's entrypoint runs
    ``check --deploy`` before granian and the worker, so it can't run with it on."""
    if settings.DEBUG:
        return [
            Error(
                "DEBUG is on.",
                hint="Set DJANGO_DEBUG=0. Use compose.dev.yaml (runserver) for development.",
                id="thelist.E002",
            )
        ]
    return []


@register()
def check_encryption_keys(app_configs: Any, **kwargs: Any) -> list[Error]:
    keys = list(getattr(settings, "FIELD_ENCRYPTION_KEYS", []))
    hint = (
        "Generate one with: python -c 'from cryptography.fernet import Fernet; "
        "print(Fernet.generate_key().decode())'"
    )
    if not keys:
        return [Error("FIELD_ENCRYPTION_KEYS is empty.", hint=hint, id="thelist.E001")]
    for i, key in enumerate(keys):
        try:
            Fernet(key.encode())
        except ValueError, TypeError:
            return [
                Error(
                    f"FIELD_ENCRYPTION_KEYS entry {i + 1} is not a valid Fernet key.",
                    hint=hint,
                    id="thelist.E001",
                )
            ]
    return []
