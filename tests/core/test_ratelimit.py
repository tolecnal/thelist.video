import pytest
import redis
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.http import HttpResponse
from django.test import RequestFactory
from redis.backoff import NoBackoff
from redis.retry import Retry

from thelist.core import ratelimit as rl
from thelist.core.models import SiteSetting


@pytest.fixture(autouse=True)
def _setup(db) -> None:  # type: ignore[no-untyped-def]
    cache.clear()
    SiteSetting.objects.update_or_create(key="ratelimit.search", defaults={"value": "2/m"})


@rl.ratelimit("test", "ratelimit.search")
def view(request):  # type: ignore[no-untyped-def]
    return HttpResponse("ok")


def _req(ip: str = "203.0.113.5", user=None, **headers):  # type: ignore[no-untyped-def]
    r = RequestFactory().get("/x", REMOTE_ADDR=ip, headers=headers)
    r.user = user or AnonymousUser()
    return r


def test_client_ip_ignores_xff_from_untrusted(settings) -> None:
    r = _req("203.0.113.5", **{"X-Forwarded-For": "1.2.3.4"})
    assert rl.client_ip(r) == "203.0.113.5"


def test_client_ip_uses_rightmost_from_trusted_proxy(settings) -> None:
    r = _req("172.31.250.3", **{"X-Forwarded-For": "6.6.6.6, 198.51.100.7"})
    assert rl.client_ip(r) == "198.51.100.7"
    # Outside the pinned compose subnet (172.31.250.0/24) is NOT trusted by default.
    r_other = _req("172.18.0.3", **{"X-Forwarded-For": "198.51.100.7"})
    assert rl.client_ip(r_other) == "172.18.0.3"


def test_client_ip_bad_xff_falls_back(settings) -> None:
    r = _req("172.31.250.3", **{"X-Forwarded-For": "not-an-ip"})
    assert rl.client_ip(r) == "172.31.250.3"


def test_ratelimit_returns_429_with_retry_after() -> None:
    assert view(_req()).status_code == 200
    assert view(_req()).status_code == 200
    r = view(_req())
    assert r.status_code == 429
    assert 0 < int(r.headers["Retry-After"]) <= 60


def test_ratelimit_htmx_gets_partial() -> None:
    for _ in range(2):
        view(_req())
    r = view(_req(**{"HX-Request": "true"}))
    assert r.status_code == 429
    assert b"<html" not in r.content
    assert b"Too many requests" in r.content


def test_ratelimit_per_user_and_per_ip(make_user) -> None:
    a, b = make_user("a@example.com"), make_user("b@example.com")
    # Same IP, two users: the IP budget is shared.
    view(_req("203.0.113.1", a))
    view(_req("203.0.113.1", b))
    assert view(_req("203.0.113.1", b)).status_code == 429
    # Same user, new IPs: the user budget is shared.
    cache.clear()
    view(_req("203.0.113.2", a))
    view(_req("203.0.113.3", a))
    assert view(_req("203.0.113.4", a)).status_code == 429


def test_ratelimit_fails_open_when_valkey_down(monkeypatch) -> None:
    dead = redis.Redis(
        host="127.0.0.1", port=1, socket_connect_timeout=0.2, retry=Retry(NoBackoff(), 0)
    )
    monkeypatch.setattr(rl, "_valkey", lambda: dead)
    for _ in range(5):
        assert view(_req()).status_code == 200


def test_forwarded_header_from_untrusted_proxy_is_logged(caplog) -> None:
    rl._warned_untrusted.clear()
    r = _req("192.168.5.9", **{"X-Forwarded-For": "198.51.100.7"})
    with caplog.at_level("WARNING", logger="thelist.core.ratelimit"):
        assert rl.client_ip(r) == "192.168.5.9"
        rl.client_ip(r)
    msgs = [m for m in caplog.messages if "TRUSTED_PROXY_CIDRS" in m]
    assert len(msgs) == 1  # once per address, not per request


@rl.ratelimit("test-post", "ratelimit.search", methods=("POST",))
def post_only_view(request):  # type: ignore[no-untyped-def]
    return HttpResponse("ok")


def test_ratelimit_methods_filter() -> None:
    for _ in range(5):
        assert post_only_view(_req()).status_code == 200  # GETs are not counted

    def post():  # type: ignore[no-untyped-def]
        r = RequestFactory().post("/x", REMOTE_ADDR="203.0.113.5")
        r.user = AnonymousUser()
        return post_only_view(r)

    assert post().status_code == 200
    assert post().status_code == 200
    assert post().status_code == 429


NPM = "192.168.126.10"


@pytest.fixture
def behind_npm(settings):  # type: ignore[no-untyped-def]
    import ipaddress

    settings.TRUSTED_PROXIES = [ipaddress.ip_network("172.16.0.0/12")]
    settings.FRONT_PROXIES = [ipaddress.ip_network(f"{NPM}/32")]


def test_npm_hop_skipped(behind_npm) -> None:  # type: ignore[no-untyped-def]
    r = _req("172.18.0.5", **{"X-Forwarded-For": f"203.0.113.9, {NPM}"})
    assert rl.client_ip(r) == "203.0.113.9"


def test_spoofed_left_entries_ignored(behind_npm) -> None:  # type: ignore[no-untyped-def]
    r = _req("172.18.0.5", **{"X-Forwarded-For": f"1.2.3.4, 203.0.113.9, {NPM}"})
    assert rl.client_ip(r) == "203.0.113.9"


def test_all_trusted_falls_back_to_leftmost(behind_npm) -> None:  # type: ignore[no-untyped-def]
    r = _req("172.18.0.5", **{"X-Forwarded-For": NPM})
    assert rl.client_ip(r) == NPM


def test_client_forged_hop_in_compose_range_not_skipped(behind_npm) -> None:  # type: ignore[no-untyped-def]
    # NPM appended 172.18.0.1 (say, a Docker gateway); left of it is the client's own text.
    r = _req("172.18.0.5", **{"X-Forwarded-For": f"1.2.3.4, 172.18.0.1, {NPM}"})
    assert rl.client_ip(r) == "172.18.0.1"


def test_forged_hop_without_front_proxy_not_skipped(settings) -> None:  # type: ignore[no-untyped-def]
    settings.FRONT_PROXIES = []
    r = _req("172.31.250.5", **{"X-Forwarded-For": "1.2.3.4, 172.31.1.1"})
    assert rl.client_ip(r) == "172.31.1.1"


def test_private_client_from_forwarded_header_is_logged(behind_npm, caplog) -> None:  # type: ignore[no-untyped-def]
    rl._warned_private.clear()
    r = _req("172.18.0.5", **{"X-Forwarded-For": "192.168.126.99"})
    with caplog.at_level("WARNING"):
        assert rl.client_ip(r) == "192.168.126.99"
        rl.client_ip(r)
    msgs = [m for m in caplog.messages if "FRONT_PROXY_CIDRS" in m]
    assert len(msgs) == 1


def test_allauth_uses_same_client_ip(behind_npm) -> None:  # type: ignore[no-untyped-def]
    from allauth.account.adapter import get_adapter

    r = _req("172.18.0.5", **{"X-Forwarded-For": f"203.0.113.9, {NPM}"})
    assert get_adapter(r).get_client_ip(r) == "203.0.113.9"


def test_client_ip_unwraps_ipv4_mapped_ipv6_proxies(rf, settings) -> None:
    import ipaddress

    from thelist.core.ratelimit import client_ip

    settings.TRUSTED_PROXIES = [ipaddress.ip_network("172.31.250.0/24")]
    settings.FRONT_PROXIES = [ipaddress.ip_network("192.168.1.47/32")]
    r = rf.get(
        "/",
        REMOTE_ADDR="::ffff:172.31.250.2",
        HTTP_X_FORWARDED_FOR="203.0.113.9, ::ffff:192.168.1.47",
    )
    assert client_ip(r) == "203.0.113.9"
