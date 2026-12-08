"""/lists/browse/ is anonymous and runs a heavy query: it has its own rate group."""

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from thelist.core import site_settings
from thelist.core.models import SiteSetting

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("headers", [{}, {"HX-Request": "true"}])
def test_browse_rate_limited(headers) -> None:  # type: ignore[no-untyped-def]
    cache.clear()
    SiteSetting.objects.update_or_create(key="ratelimit.browse", defaults={"value": "2/m"})
    client = Client()
    codes = [client.get(reverse("lists:browse"), headers=headers).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_browse_limit_setting_exists() -> None:
    assert "ratelimit.browse" in site_settings.RATE_KEYS
    assert site_settings.DEFAULTS["ratelimit.browse"] == "60/m"
