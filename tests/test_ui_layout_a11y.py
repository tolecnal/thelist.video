"""UI spacing, alignment, responsiveness, dark-mode and WCAG 2.1 AA regression tests (MR 2)."""

import re
from pathlib import Path

import pytest
from django.core.cache import cache
from django.template.loader import render_to_string

from tests.accounts.test_consent import CONSENT

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


def test_email_signup_verification_buttons_have_spacing_and_distinct_hierarchy(client) -> None:
    """U1 & U2: button_group adds vertical gap and outline/cancel buttons use secondary style."""
    client.post(
        "/accounts/signup/",
        {
            "email": "ui-spacing@example.com",
            "password1": "correct-horse-battery-99!",
            "password2": "correct-horse-battery-99!",
            **CONSENT,
        },
    )
    html = client.get("/accounts/confirm-email/").content.decode()
    assert 'class="flex flex-col gap-2.5"' in html
    # Primary Confirm button uses btn-glow, while Request new code & Cancel use secondary border.
    assert html.count("btn-glow bg-brand-600") == 1
    assert "border-zinc-300 bg-white" in html


def test_signup_and_login_have_styled_links_and_no_duplicate_dividers(client) -> None:
    """U3 & U7: auth paragraphs style inline links and avoid duplicate third-party headers."""
    signup_html = client.get("/accounts/signup/").content.decode()
    login_html = client.get("/accounts/login/").content.decode()
    assert "[&_a]:underline" in signup_html or "hover:underline" in signup_html
    assert "Or use a third-party" not in login_html
    assert "Or use a third-party" not in signup_html
    # Passkey signup link on /accounts/signup/ must be a secondary outline button, not primary.
    assert signup_html.count("btn-glow bg-brand-600") == 1
    assert "style=" not in signup_html


def test_totp_qr_image_has_white_quiet_zone_for_dark_mode(fresh_login, user) -> None:
    """U4: TOTP QR SVG has black paths on transparent bg, so it needs a white wrapper."""
    c = fresh_login(user)
    html = c.get("/accounts/2fa/totp/activate/").content.decode()
    assert "bg-white p-4" in html
    assert "data:image/svg+xml" in html


def test_share_modal_js_has_no_undefined_btn_or_li_in_reset_or_drop() -> None:
    """U5: resetOrder() and onDrop() must not reference undefined btn/li."""
    js = (ROOT / "src/thelist/static/js/lists.js").read_text()
    reset_body = re.search(r"resetOrder\(\)\s*\{(.*?)\n    \},", js, re.DOTALL)
    drop_body = re.search(r"onDrop\(event\)\s*\{(.*?)\n    \},", js, re.DOTALL)
    assert reset_body and drop_body
    assert "if (btn)" not in reset_body.group(1)
    assert "indexOf(li)" not in reset_body.group(1)
    assert "if (btn)" not in drop_body.group(1)
    assert "indexOf(li)" not in drop_body.group(1)


def test_list_detail_header_does_not_clip_export_dropdown(client, make_user, make_list) -> None:
    """U6: <header> must not have overflow-hidden so the Export menu is never clipped."""
    lst = make_list(make_user("u6@example.com"), title="Short")
    html = client.get(lst.get_absolute_url()).content.decode()
    header_tag = re.search(r"<header\b[^>]*cinema-hero[^>]*>", html)
    assert header_tag, html
    assert "overflow-hidden" not in header_tag.group(0)


def test_allauth_elements_form_badge_details_table_are_styled() -> None:
    """U8 & U9: form preserves id, td omits HTML4 align=, badge & details are styled."""
    form_html = render_to_string(
        "allauth/elements/form.html",
        {"attrs": {"method": "post", "id": "webauthn_form"}, "slots": {"body": ["x"]}},
    )
    assert 'id="webauthn_form"' in form_html
    assert "space-y-2.5 pt-1" not in form_html  # no empty actions wrapper

    badge_html = render_to_string(
        "allauth/elements/badge.html",
        {"attrs": {"tags": ["success"]}, "slots": {"default": ["OK"]}},
    )
    assert "rounded-full" in badge_html

    td_html = render_to_string(
        "allauth/elements/td.html", {"attrs": {"align": "right"}, "slots": {"default": ["x"]}}
    )
    assert 'align="right"' not in td_html
    assert "text-right" in td_html


def test_poster_and_home_heading_hierarchy_and_css_fixes(
    client, make_user, make_list, make_movie
) -> None:
    """U10/U11/U13/U14: poster w-full, single hero h1, Safari marker, responsive grid."""
    lst = make_list(make_user("u10@example.com"), movies=[make_movie(603, poster_ready=True)])
    detail_html = client.get(lst.get_absolute_url()).content.decode()
    assert (
        'class="block w-full h-auto rounded' in detail_html
        or "w-full" in re.findall(r"<img[^>]+loading=\"lazy\"[^>]*>", detail_html)[0]
    )

    home_html = client.get("/").content.decode()
    h1s = re.findall(r"<h1\b[^>]*>(.*?)</h1>", home_html, re.DOTALL)
    assert len(h1s) == 1
    assert "Curate the films worth remembering." in h1s[0]
    assert re.search(r"<h2\b[^>]*>Recently updated lists</h2>", home_html)

    css = (ROOT / "assets/css/input.css").read_text()
    assert "summary.list-none::-webkit-details-marker" in css

    dash_css = (ROOT / "src/thelist/core/static/core/dashboard.css").read_text()
    assert "minmax(min(26rem, 100%), 1fr)" in dash_css


def test_consent_and_list_form_a11y_and_accents(client, make_user) -> None:
    """U15/U17: consent uses brand accents/links; list errors set aria-invalid/describedby."""
    u = make_user("u15@example.com", consent=False)
    client.force_login(u)
    consent_html = client.get("/accounts/consent/").content.decode()
    assert "accent-brand-600" in consent_html
    assert "[&_a]:text-brand-600" in consent_html

    u_ok = make_user("u17@example.com")
    client.force_login(u_ok)
    r = client.post("/lists/new/", {"title": "", "visibility": "public", "accent": "rose"})
    assert r.status_code == 200
    html = r.content.decode()
    assert 'aria-invalid="true"' in html
    assert 'aria-describedby="id_title-error"' in html


def test_self_hosted_inter_variable_font(client) -> None:
    """Inter Variable is self-hosted under a distinct family name so broken local 'Inter'
    installs cannot hijack font-medium (weight 500) with symbol/Wingdings glyphs."""
    fonts_dir = ROOT / "src/thelist/static/fonts"
    assert (fonts_dir / "InterVariable.woff2").is_file()
    assert (fonts_dir / "InterVariable-Italic.woff2").is_file()
    assert (fonts_dir / "LICENSE-Inter-OFL.txt").is_file()

    for rel in ("assets/css/input.css", "src/thelist/core/static/core/admin.css"):
        css = (ROOT / rel).read_text()
        assert 'font-family: "Inter Variable"' in css, rel
        assert "InterVariable.woff2" in css, rel
        assert '"Inter",' not in css, f"{rel} must not reference unhosted local Inter"
        assert "local(" not in css, f"{rel} must not fall back to local() font lookup"

    built_css = ROOT / "build/static/css/app.css"
    if built_css.is_file():
        assert "InterVariable.woff2" in built_css.read_text()

    home_html = client.get("/").content.decode()
    assert 'rel="preload"' in home_html
    assert "InterVariable.woff2" in home_html
    assert 'as="font"' in home_html
