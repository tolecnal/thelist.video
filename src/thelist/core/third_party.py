"""Third-party software and services used by thelist.video, shown on the About page.

Adding a dependency or service? Add an entry here.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ThirdParty:
    name: str
    url: str
    licence: str
    purpose: str


THIRD_PARTY: list[ThirdParty] = [
    ThirdParty(
        "TMDB", "https://www.themoviedb.org/", "TMDB API Terms of Use", "Movie data and posters"
    ),
    ThirdParty("Python", "https://www.python.org/", "PSF-2.0", "Programming language"),
    ThirdParty("Django", "https://www.djangoproject.com/", "BSD-3-Clause", "Web framework"),
    ThirdParty("PostgreSQL", "https://www.postgresql.org/", "PostgreSQL License", "Database"),
    ThirdParty("psycopg", "https://www.psycopg.org/", "LGPL-3.0", "PostgreSQL driver"),
    ThirdParty("Valkey", "https://valkey.io/", "BSD-3-Clause", "Cache and rate limiting"),
    ThirdParty("redis-py", "https://github.com/redis/redis-py", "MIT", "Valkey client"),
    ThirdParty("Procrastinate", "https://procrastinate.readthedocs.io/", "MIT", "Background jobs"),
    ThirdParty(
        "Granian",
        "https://github.com/emmett-framework/granian",
        "BSD-3-Clause",
        "Application server",
    ),
    ThirdParty("WhiteNoise", "https://whitenoise.readthedocs.io/", "MIT", "Static file serving"),
    ThirdParty(
        "django-environ", "https://github.com/joke2k/django-environ", "MIT", "Configuration"
    ),
    ThirdParty("Caddy", "https://caddyserver.com/", "Apache-2.0", "Web server and TLS"),
    ThirdParty("HTMX", "https://htmx.org/", "0BSD", "Page interactivity (v2.0.11)"),
    ThirdParty("Alpine.js", "https://alpinejs.dev/", "MIT", "Small UI widgets (CSP build v3.17.6)"),
    ThirdParty(
        "SortableJS",
        "https://sortablejs.github.io/Sortable/",
        "MIT",
        "Drag-to-reorder in the list editor (v1.15.7)",
    ),
    ThirdParty(
        "Noto Sans",
        "https://notofonts.github.io/",
        "OFL-1.1",
        "Text in link-preview images (v2.015)",
    ),
    ThirdParty("Tailwind CSS", "https://tailwindcss.com/", "MIT", "Styling (v4.3.5)"),
    ThirdParty("django-allauth", "https://allauth.org/", "MIT", "Sign-in, passkeys, linking"),
    ThirdParty("fido2", "https://github.com/Yubico/python-fido2", "BSD-2-Clause", "Passkeys"),
    ThirdParty(
        "cryptography",
        "https://cryptography.io/",
        "Apache-2.0 OR BSD-3-Clause",
        "Encrypting stored secrets",
    ),
    ThirdParty("httpx", "https://www.python-httpx.org/", "BSD-3-Clause", "Talking to the TMDB API"),
    ThirdParty(
        "Pillow", "https://python-pillow.github.io/", "MIT-CMU", "Poster images (AVIF, WebP)"
    ),
    ThirdParty("django-anymail", "https://anymail.dev/", "BSD-3-Clause", "Email delivery"),
    ThirdParty(
        "Google Sign-In",
        "https://developers.google.com/identity",
        "Google Terms of Service",
        "Sign in with Google",
    ),
    ThirdParty(
        "GitHub OAuth",
        "https://docs.github.com/en/apps/oauth-apps",
        "GitHub Terms of Service",
        "Sign in with GitHub",
    ),
    ThirdParty("restic", "https://restic.net/", "BSD-2-Clause", "Encrypted backups"),
    ThirdParty(
        "Sentry SDK",
        "https://github.com/getsentry/sentry-python",
        "MIT",
        "Optional error tracking (off unless configured)",
    ),
]


def third_party_entries() -> list[ThirdParty]:
    """THIRD_PARTY plus services chosen by configuration (the mail provider)."""
    from django.conf import settings

    url = settings.MAIL_PROVIDER_URL
    mail = ThirdParty(
        settings.MAIL_PROVIDER_NAME,
        url if url.startswith("https://") else "",
        "Provider terms",
        "Delivering account emails",
    )
    return [*THIRD_PARTY, mail]
