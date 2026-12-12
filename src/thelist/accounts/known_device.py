"""Known-device cookie: a browser that signed in before keeps its own failed-login budget.

allauth counts failed password logins per address across all IPs (``login_failed``), which
stops distributed guessing but lets anyone lock the owner out by failing on purpose. After
any successful sign-in the browser gets a signed cookie for that account; password attempts
for the same account from that browser are then counted in a bucket of their own. Every
other browser still shares the account-wide bucket (OWASP "device cookies").
"""

import secrets
from typing import Any

from allauth.account.models import EmailAddress
from django.conf import settings
from django.core import signing
from django.http import HttpRequest
from django.http.response import HttpResponseBase

COOKIE = "tl_device"
MAX_AGE = 180 * 24 * 3600
PATH = "/accounts/"
SALT = "thelist.accounts.known_device"


def issue(response: HttpResponseBase, user_id: int) -> None:
    """Mark this browser as one that signed in to ``user_id`` (a fresh id each sign-in)."""
    value = signing.dumps({"u": user_id, "n": secrets.token_urlsafe(16)}, salt=SALT)
    response.set_cookie(
        COOKIE,
        value,
        max_age=MAX_AGE,
        path=PATH,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )


def device_for(request: HttpRequest, login: str) -> str | None:
    """This browser's device id if it signed in before to the account that owns ``login``."""
    raw = request.COOKIES.get(COOKIE)
    if not raw or not login:
        return None
    try:
        data: Any = signing.loads(raw, salt=SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        return None
    if not isinstance(data, dict):
        return None
    user_id, device = data.get("u"), data.get("n")
    if not isinstance(user_id, int) or not isinstance(device, str):
        return None
    if not EmailAddress.objects.filter(user_id=user_id, email__iexact=login).exists():
        return None
    return device
