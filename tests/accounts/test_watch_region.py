"""Streaming country: per-user setting with a validated site default."""

import json
import re

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import Client
from django.urls import reverse

from thelist.accounts.gdpr import build_export
from thelist.catalog import regions
from thelist.core import site_settings
from thelist.core.models import SiteSetting

pytestmark = pytest.mark.django_db


@pytest.fixture
def me(make_user):  # type: ignore[no-untyped-def]
    return make_user("viewer@example.com")


@pytest.fixture
def client_for(me):  # type: ignore[no-untyped-def]
    c = Client()
    c.force_login(me)
    return c


def test_regions_file_has_norway() -> None:
    assert regions.REGIONS["NO"] == "Norway"
    assert all(re.fullmatch(r"[A-Z]{2}", code) for code in regions.REGIONS)
    assert regions.region_name("SE") == "Sweden"


def test_settings_saves_region(client_for, me) -> None:  # type: ignore[no-untyped-def]
    page = client_for.get(reverse("accounts:settings")).content.decode()
    assert '<select name="watch_region"' in page
    assert re.search(r'<option value=""[^>]*>\s*Use site default \(Norway\)', page)
    r = client_for.post(
        reverse("accounts:settings"), {"display_name": "Viewer", "watch_region": "SE"}
    )
    assert r.status_code == 302
    me.refresh_from_db()
    assert (me.display_name, me.watch_region) == ("Viewer", "SE")


def test_invalid_region_rejected(client_for, me) -> None:  # type: ignore[no-untyped-def]
    r = client_for.post(reverse("accounts:settings"), {"display_name": "V", "watch_region": "XX"})
    assert r.status_code == 200
    me.refresh_from_db()
    assert me.watch_region == ""


def test_site_default_validated() -> None:
    assert site_settings.DEFAULTS["streaming.default_region"] == "NO"
    with pytest.raises(ValueError):
        site_settings.validate("streaming.default_region", "xx")
    assert site_settings.validate("streaming.default_region", "se") == "SE"


def test_region_for(me) -> None:  # type: ignore[no-untyped-def]
    assert regions.region_for(AnonymousUser()) == "NO"
    me.watch_region = "SE"
    assert regions.region_for(me) == "SE"
    me.watch_region = "QQ"  # no longer offered by TMDB
    assert regions.region_for(me) == "NO"
    SiteSetting.objects.update_or_create(key="streaming.default_region", defaults={"value": "DK"})
    assert regions.region_for(AnonymousUser()) == "DK"


def test_export_includes_watch_region(me) -> None:  # type: ignore[no-untyped-def]
    me.watch_region = "SE"
    me.save()
    data = build_export(me)
    assert data["profile"]["watch_region"] == "SE"
    assert "session" not in json.dumps(data).lower()
