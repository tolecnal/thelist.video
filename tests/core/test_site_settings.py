import pytest
from django.core.cache import cache

from thelist.core.admin import SiteSettingForm
from thelist.core.models import SiteSetting
from thelist.core.site_settings import DEFAULTS, get_setting, parse_rate


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


@pytest.mark.django_db
def test_get_setting_default() -> None:
    assert get_setting("tmdb.requests_per_second") == 20
    assert DEFAULTS["catalog.refresh_interval_days"] == 7
    assert DEFAULTS["ratelimit.search"] == "30/m"


@pytest.mark.django_db
def test_get_setting_db_overrides_default() -> None:
    SiteSetting.objects.create(key="tmdb.requests_per_second", value=5)
    assert get_setting("tmdb.requests_per_second") == 5


@pytest.mark.django_db
def test_get_setting_unknown_key_raises() -> None:
    with pytest.raises(KeyError):
        get_setting("nope")


@pytest.mark.django_db
def test_save_invalidates_cache() -> None:
    assert get_setting("catalog.refresh_interval_days") == 7
    s = SiteSetting.objects.create(key="catalog.refresh_interval_days", value=3)
    assert get_setting("catalog.refresh_interval_days") == 3
    s.value = 2
    s.save()
    assert get_setting("catalog.refresh_interval_days") == 2
    s.delete()
    assert get_setting("catalog.refresh_interval_days") == 7


def test_parse_rate() -> None:
    assert parse_rate("30/m") == (30, 60)
    assert parse_rate("5/s") == (5, 1)
    assert parse_rate("100/h") == (100, 3600)
    for bad in ("x", "5/d", "0/m", "-1/s", "a/m"):
        with pytest.raises(ValueError):
            parse_rate(bad)


@pytest.mark.django_db
def test_admin_rejects_wrong_type() -> None:
    form = SiteSettingForm(data={"key": "tmdb.requests_per_second", "value": '"fast"'})
    assert not form.is_valid()


@pytest.mark.django_db
def test_admin_rejects_bad_rate() -> None:
    form = SiteSettingForm(data={"key": "ratelimit.search", "value": '"lots"'})
    assert not form.is_valid()


@pytest.mark.django_db
def test_admin_accepts_valid_value() -> None:
    form = SiteSettingForm(data={"key": "tmdb.requests_per_second", "value": "10"})
    assert form.is_valid(), form.errors
