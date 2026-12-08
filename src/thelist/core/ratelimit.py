"""Rate limiting for our own endpoints (spec §11), with fixed-window counters in Valkey.

Each request counts against its IP and, when signed in, its user. Either over budget
returns 429 with Retry-After. If Valkey is down, requests are let through (fail open):
our own limits protect us, and an outage shouldn't take the site down with it.
"""

import ipaddress
import logging
import time
from collections.abc import Callable
from functools import wraps
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from thelist.core.ips import truncate_ip
from thelist.core.site_settings import get_setting, parse_rate

logger = logging.getLogger(__name__)


def _valkey() -> Any:
    return cache._cache.get_client(write=True)  # type: ignore[attr-defined]


def _parse_ip(addr: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def _trusted(addr: str) -> bool:
    ip = _parse_ip(addr)
    return ip is not None and any(ip in net for net in settings.TRUSTED_PROXIES)


# Private addresses that sent X-Forwarded-For without being trusted (logged once each).
_warned_untrusted: set[str] = set()


def _warn_untrusted(remote: str) -> None:
    """A private address forwarding for others is almost surely our proxy, misconfigured.

    Every user would then share the proxy's rate-limit counters, so say so (once).
    """
    try:
        private = ipaddress.ip_address(remote).is_private
    except ValueError:
        return
    if private and remote not in _warned_untrusted and len(_warned_untrusted) < 100:
        _warned_untrusted.add(remote)
        logger.warning(
            "X-Forwarded-For from %s ignored: not in TRUSTED_PROXY_CIDRS. If this is the "
            "reverse proxy, add its network, or all users share one rate limit.",
            truncate_ip(remote),
        )


def client_ip(request: HttpRequest) -> str:
    """The client's IP. X-Forwarded-For is believed only from our own proxy (Caddy).

    Each proxy appends the address it got the request from, so the list is read from the
    right. Only front proxies (FRONT_PROXY_CIDRS, e.g. NPM) are skipped; the first other
    address is the client. Entries left of it were written by the client and are ignored.
    """
    remote = str(request.META.get("REMOTE_ADDR", ""))
    if not _trusted(remote):
        if request.META.get("HTTP_X_FORWARDED_FOR"):
            _warn_untrusted(remote)
        return remote
    hops = [h.strip() for h in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")]
    hops = [h for h in hops if h]
    if not hops:
        return remote
    client = ""
    for hop in reversed(hops):
        ip = _parse_ip(hop)
        if ip is None:
            return remote
        client = str(ip)
        if not any(ip in net for net in settings.FRONT_PROXIES):
            break
    _warn_private(client)
    return client


# Private client addresses seen in X-Forwarded-For (logged once each).
_warned_private: set[str] = set()


def _warn_private(addr: str) -> None:
    """A private "client" may be a front proxy that isn't in FRONT_PROXY_CIDRS (or that Caddy
    doesn't trust): then every user shares its rate-limit counters. Say so, once per address.
    LAN visitors are private too, so this is a hint, not an error."""
    try:
        private = ipaddress.ip_address(addr).is_private
    except ValueError:
        return
    if private and addr not in _warned_private and len(_warned_private) < 100:
        _warned_private.add(addr)
        logger.warning(
            "Client address %s from X-Forwarded-For is private. If it is a proxy in front of "
            "Caddy, add it to FRONT_PROXY_CIDRS, or all its users share one rate limit.",
            truncate_ip(addr),
        )


def rate_key_ip(addr: str) -> str:
    """The address a client is counted under. An IPv6 subscriber usually gets a whole /64
    and can pick any address in it, so the /64 counts as one client."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


def _counts(keys: list[str], window: int) -> list[int]:
    client = _valkey()
    pipe = client.pipeline()
    for key in keys:
        pipe.incr(key)
        pipe.expire(key, window + 1)
    results = pipe.execute()
    return [int(n) for n in results[::2]]


def too_many(request: HttpRequest, retry_after: int) -> HttpResponse:
    template = (
        "partials/rate_limited.html" if request.headers.get("HX-Request") else "rate_limited.html"
    )
    response = render(request, template, {"retry_after": retry_after}, status=429)
    response["Retry-After"] = str(retry_after)
    response["Cache-Control"] = "no-store"  # a cache must not serve "slow down" to others
    if request.headers.get("HX-Request"):
        # Show the message in the page's status area; replacing the request's own target
        # (say, a whole list) would leave later requests with nothing to aim at.
        response["HX-Retarget"] = "#flash"
        response["HX-Reswap"] = "innerHTML"
        response["HX-Push-Url"] = "false"  # never put a "slow down" result in history
    return response


def ratelimit(
    group: str,
    rate_setting: str,
    *,
    methods: tuple[str, ...] | None = None,
    quiet: bool = False,
) -> Callable[[Callable[..., HttpResponse]], Callable[..., HttpResponse]]:
    """Limit a view. With ``methods``, only requests using those methods count.

    ``quiet``: answer an over-limit request with an empty 204 (htmx swaps nothing, and a
    polling chain simply stops) instead of the "too many requests" message. For requests
    the page makes by itself, such as polls, where a banner would only confuse.
    """

    def decorator(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @wraps(view)
        def wrapper(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            if methods is not None and request.method not in methods:
                return view(request, *args, **kwargs)
            limit, window = parse_rate(get_setting(rate_setting))
            now = int(time.time())
            slot = now // window
            keys = [f"rl:{group}:ip:{rate_key_ip(client_ip(request))}:{slot}"]
            user = getattr(request, "user", None)
            if user is not None and user.is_authenticated:
                keys.append(f"rl:{group}:user:{user.pk}:{slot}")
            try:
                counts = _counts(keys, window)
            except Exception:
                logger.warning("rate limiter unavailable; allowing request", exc_info=True)
                return view(request, *args, **kwargs)
            if max(counts) > limit:
                if quiet:
                    quiet_response = HttpResponse(status=204)
                    quiet_response["Cache-Control"] = "no-store"
                    return quiet_response
                return too_many(request, window - now % window)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
