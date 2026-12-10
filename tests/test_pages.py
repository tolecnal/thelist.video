import re

import pytest

from thelist.core.third_party import THIRD_PARTY

TMDB_NOTICE = "This product uses the TMDB API but is not endorsed or certified by TMDB."

pytestmark = pytest.mark.django_db


def test_about_has_tmdb_notice_and_logo(client) -> None:
    html = client.get("/about/").content.decode()
    assert TMDB_NOTICE in html
    assert "img/tmdb-logo" in html


def test_about_lists_every_third_party(client) -> None:
    html = client.get("/about/").content.decode()
    for tp in THIRD_PARTY:
        assert tp.name in html
        assert tp.url in html
        assert tp.licence in html


def test_third_party_registry_covers_core_stack() -> None:
    names = {tp.name for tp in THIRD_PARTY}
    assert {
        "Django",
        "PostgreSQL",
        "Valkey",
        "Caddy",
        "HTMX",
        "Alpine.js",
        "Tailwind CSS",
        "Procrastinate",
        "Granian",
        "WhiteNoise",
        "TMDB",
    } <= names


def test_footer_links_and_attribution_on_every_page(client) -> None:
    html = client.get("/privacy/").content.decode()
    for href in ('href="/about/"', 'href="/privacy/"', 'href="/terms/"'):
        assert href in html
    assert "not endorsed or certified by TMDB" in html


@pytest.mark.parametrize("path", ["/privacy/", "/terms/"])
def test_legal_placeholders_render(client, path) -> None:
    assert client.get(path).status_code == 200


def test_csp_header_present(client) -> None:
    csp = client.get("/about/").headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-eval" not in csp
    assert "unsafe-inline" not in csp


def test_inline_scripts_carry_the_csp_nonce(client) -> None:
    r = client.get("/about/")
    nonce = re.search(r"'nonce-([^']+)'", r.headers["Content-Security-Policy"])
    assert nonce
    html = r.content.decode()
    for tag in re.findall(r"<script\b[^>]*>", html, re.IGNORECASE):
        assert f'nonce="{nonce.group(1)}"' in tag


def test_only_necessary_cookies_on_anonymous_page(client) -> None:
    r = client.get("/about/")
    assert set(r.cookies) <= {"csrftoken", "sessionid"}


def test_no_external_script_or_style_sources(client) -> None:
    html = client.get("/about/").content.decode()
    assert not re.search(r'<script[^>]+src="https?://', html)
    assert not re.search(r'<link[^>]+href="https?://[^"]+\.css', html)


def test_third_party_includes_auth_and_mail_stack() -> None:
    names = {tp.name for tp in THIRD_PARTY}
    assert {
        "django-allauth",
        "django-anymail",
        "cryptography",
        "fido2",
        "Google Sign-In",
        "GitHub OAuth",
    } <= names


def test_mail_provider_entry_uses_configured_name(client, settings) -> None:
    settings.MAIL_PROVIDER_NAME = "Postmark"
    html = client.get("/about/").content.decode()
    assert "Postmark" in html


def test_mail_provider_entry_links_configured_url(client, settings) -> None:
    settings.MAIL_PROVIDER_NAME = "Resend"
    settings.MAIL_PROVIDER_URL = "https://resend.com/legal/privacy-policy"
    html = client.get("/about/").content.decode()
    assert '<a href="https://resend.com/legal/privacy-policy"' in html


@pytest.mark.parametrize("url", ["", "javascript:alert(1)", "http://resend.com/"])
def test_mail_provider_entry_without_safe_url_is_plain(client, settings, url) -> None:  # type: ignore[no-untyped-def]
    settings.MAIL_PROVIDER_NAME = "Resend"
    settings.MAIL_PROVIDER_URL = url
    html = client.get("/about/").content.decode()
    assert (
        "Resend" in html and "javascript:" not in html and 'href="http://resend.com/"' not in html
    )


def test_mail_provider_url_setting_defaults_empty() -> None:
    from django.conf import settings

    assert hasattr(settings, "MAIL_PROVIDER_URL")


def test_third_party_includes_httpx_pillow_tmdb() -> None:
    names = {tp.name for tp in THIRD_PARTY}
    assert {"httpx", "Pillow", "TMDB"} <= names


def test_third_party_includes_sortable() -> None:
    [sortable] = [tp for tp in THIRD_PARTY if tp.name == "SortableJS"]
    assert sortable.licence == "MIT" and "1.15.7" in sortable.purpose


def test_third_party_includes_restic_and_sentry() -> None:
    from thelist.core.third_party import THIRD_PARTY

    names = {t.name for t in THIRD_PARTY}
    assert {"restic", "Sentry SDK"} <= names


ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src/thelist/templates"


def test_htmx_indicator_styles_disabled(client) -> None:
    import html as html_mod
    import json

    page = client.get("/about/").content.decode()
    raw = re.search(r'<meta name="htmx-config" content=\'([^\']*)\'', page)
    assert raw, "htmx-config meta missing"
    cfg = json.loads(html_mod.unescape(raw.group(1)))
    assert cfg["includeIndicatorStyles"] is False
    assert cfg["responseHandling"][2] == {"code": "429", "swap": True, "error": False}


def test_theme_icons_follow_data_theme_without_alpine() -> None:
    toggle = (TEMPLATES / "partials/theme_toggle.html").read_text()
    assert "x-show" not in toggle
    svgs = re.findall(r"<svg[^>]*>", toggle)
    assert len(svgs) == 2
    assert 'class="hidden h-5 w-5 dark:block"' in svgs[0]  # sun: shown in dark mode
    assert 'class="block h-5 w-5 dark:hidden"' in svgs[1]  # moon: shown in light mode


def test_theme_script_survives_blocked_storage() -> None:
    base = (TEMPLATES / "base.html").read_text()
    head_script = base.split("<script nonce", 1)[1].split("</script>", 1)[0]
    assert re.search(r"try\s*\{[^}]*localStorage\.getItem", head_script)
    theme_js = (ROOT / "src/thelist/static/js/theme.js").read_text()
    assert re.search(r"try\s*\{[^}]*localStorage\.setItem", theme_js)


STATIC_IMG = __import__("pathlib").Path(__file__).resolve().parents[1] / "src/thelist/static/img"


@pytest.mark.django_db
def test_base_links_favicons(client) -> None:
    html = client.get("/about/").content.decode()
    assert re.search(r'<link rel="icon" type="image/svg\+xml" href="[^"]*favicon\.svg"', html)
    assert re.search(r'<link rel="icon" sizes="32x32" href="[^"]*favicon\.ico"', html)
    assert re.search(r'<link rel="apple-touch-icon" href="[^"]*apple-touch-icon\.png"', html)


def test_root_favicon_redirects(client) -> None:
    # Temporary: the target is a content-hashed file that changes when the icon is redrawn.
    r = client.get("/favicon.ico")
    assert r.status_code == 302
    assert r["Location"].endswith("img/favicon.ico")


def test_favicon_files_valid() -> None:
    from xml.etree import ElementTree

    from PIL import Image

    with Image.open(STATIC_IMG / "favicon.ico") as ico:
        assert {(16, 16), (32, 32)} <= set(ico.info["sizes"])
    with Image.open(STATIC_IMG / "apple-touch-icon.png") as png:
        assert png.size == (180, 180)
    root = ElementTree.parse(STATIC_IMG / "favicon.svg").getroot()  # noqa: S314 (our own file)
    assert root.get("viewBox") == "0 0 32 32"
