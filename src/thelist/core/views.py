import logging

from django.conf import settings
from django.core.cache import cache
from django.db import connection, transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.utils.cache import patch_cache_control
from django.utils.translation import gettext as _

from thelist.catalog import mdblist
from thelist.core.third_party import third_party_entries

logger = logging.getLogger(__name__)


def _check_db() -> bool:
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '1500ms'")
            cursor.execute("SELECT 1")
            return bool(cursor.fetchone() == (1,))
    except Exception:
        logger.exception("readiness: database check failed")
        return False


def _check_cache() -> bool:
    try:
        cache.set("readyz", 1, 5)
        return bool(cache.get("readyz") == 1)
    except Exception:
        logger.exception("readiness: cache check failed")
        return False


def healthz(request: HttpRequest) -> JsonResponse:
    response = JsonResponse({"status": "ok"})
    patch_cache_control(response, no_store=True)
    return response


def readyz(request: HttpRequest) -> JsonResponse:
    db_ok = _check_db()
    cache_ok = _check_cache()
    ok = db_ok and cache_ok
    response = JsonResponse(
        {
            "status": "ok" if ok else "error",
            "db": "ok" if db_ok else "error",
            "cache": "ok" if cache_ok else "error",
        },
        status=200 if ok else 503,
    )
    patch_cache_control(response, no_store=True)
    return response


def about(request: HttpRequest) -> HttpResponse:
    context = {
        "third_party": third_party_entries(),
        "mdblist_enabled": mdblist.enabled(),
    }
    response = render(request, "core/about.html", context)
    if request.user.is_authenticated:
        patch_cache_control(response, private=True)
    return response


def _legal(request: HttpRequest, template: str, heading: str) -> HttpResponse:
    context = {
        "heading": heading,
        "version": settings.POLICY_VERSION,
        "contact_email": settings.LEGAL_CONTACT_EMAIL,
    }
    response = render(request, template, context)
    if request.user.is_authenticated:
        patch_cache_control(response, private=True)
    return response


def privacy(request: HttpRequest) -> HttpResponse:
    return _legal(request, "legal/privacy.html", _("Privacy policy"))


def terms(request: HttpRequest) -> HttpResponse:
    return _legal(request, "legal/terms.html", _("Terms of use"))


def favicon(request: HttpRequest) -> HttpResponse:
    """Browsers ask for /favicon.ico before reading any page. Resolved per request (the
    static manifest may not exist when the URLconf loads) and temporary (the target's
    content-hashed name changes whenever the icon is redrawn)."""
    return HttpResponseRedirect(static("img/favicon.ico"))
