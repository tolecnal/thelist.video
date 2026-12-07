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
    for tag in re.findall(r"<script\b[^>]*>", html):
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
