"""Django settings for thelist.video.

Every value comes from the environment. For any variable ``X`` a file path in
``X_FILE`` takes precedence (Docker secrets convention).
"""

import base64
import hashlib
import ipaddress
import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import environ
from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

from thelist.core.errors import RedactFilter, _redact

BASE_DIR = Path(__file__).resolve().parent.parent.parent
PACKAGE_DIR = Path(__file__).resolve().parent

env = environ.Env()


def env_secret(name: str, default: str | None = None) -> str | None:
    """Return ``$name``, or the stripped contents of the file at ``$name_FILE``."""
    file_path = os.environ.get(f"{name}_FILE")
    if file_path:
        return Path(file_path).read_text(encoding="utf-8").strip()
    return os.environ.get(name, default)


def _required(name: str) -> str:
    value = env_secret(name)
    if not value:
        raise ImproperlyConfigured(f"Set the {name} environment variable (or {name}_FILE).")
    return value


DEBUG = env.bool("DJANGO_DEBUG", default=False)

SECRET_KEY = _required("SECRET_KEY")
CSRF_TRUSTED_ORIGINS: list[str] = env.list("CSRF_TRUSTED_ORIGINS", default=[])

# Fernet keys for secrets stored in the DB (spec §14), newest first, comma-separated.
_field_keys = env_secret("FIELD_ENCRYPTION_KEYS") or ""
FIELD_ENCRYPTION_KEYS: list[str] = [k.strip() for k in _field_keys.split(",") if k.strip()]
if not FIELD_ENCRYPTION_KEYS:
    if not DEBUG:
        raise ImproperlyConfigured(
            "Set the FIELD_ENCRYPTION_KEYS environment variable (or FIELD_ENCRYPTION_KEYS_FILE)."
        )
    # Development only: a stable key derived from SECRET_KEY.
    FIELD_ENCRYPTION_KEYS = [
        base64.urlsafe_b64encode(hashlib.sha256(SECRET_KEY.encode()).digest()).decode()
    ]

# TMDB API read access token (spec §10).
TMDB_READ_TOKEN = env_secret("TMDB_READ_TOKEN") or ""
# Scheduled TMDB background sync (refresh_stale / check_changes). Set 0 on dev stacks sharing a
# TMDB token with production so idle dev workers don't consume API quota.
CATALOG_BACKGROUND_SYNC = env.bool("CATALOG_BACKGROUND_SYNC", default=True)
# Optional: Rotten Tomatoes / IMDb / Metacritic / Letterboxd scores and parental guides.
MDBLIST_API_KEY = env_secret("MDBLIST_API_KEY") or ""
# Optional: Disq Product API (https://docs.disqapis.com/) for DVD/Blu-ray/4K barcode lookup.
DISQ_API_KEY = env_secret("DISQ_API_KEY") or ""
DISQ_API_URL = env.str("DISQ_API_URL", default="https://disq-product-api.p.rapidapi.com/graphql")
DISQ_API_HOST = env.str("DISQ_API_HOST", default="disq-product-api.p.rapidapi.com")
# Keyless UPCitemdb fallback (100 req/day trial) when Disq is unconfigured or has no match.
UPCITEMDB_ENABLED = env.bool("UPCITEMDB_ENABLED", default=True)
if not TMDB_READ_TOKEN and not DEBUG:
    raise ImproperlyConfigured(
        "Set the TMDB_READ_TOKEN environment variable (or TMDB_READ_TOKEN_FILE)."
    )

# Proxies whose X-Forwarded-For we believe (Caddy on the compose network): REMOTE_ADDR only.
TRUSTED_PROXIES = [
    ipaddress.ip_network(c.strip())
    for c in env.str("TRUSTED_PROXY_CIDRS", default="127.0.0.1/32,172.31.250.0/24").split(",")
    if c.strip()
]
# A proxy in front of Caddy (such as Nginx Proxy Manager). Its address is the only one skipped
# inside X-Forwarded-For. Space-separated (Caddy reads the same variable and only accepts spaces).
FRONT_PROXIES = [
    ipaddress.ip_network(c)
    for c in re.split(r"[\s,]+", env.str("FRONT_PROXY_CIDRS", default=""))
    if c
]

INSTALLED_APPS = [
    "thelist.accounts.apps.ThelistAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",
    "django.contrib.humanize",
    "procrastinate.contrib.django",
    "anymail",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "allauth.socialaccount.providers.github",
    "allauth.mfa",
    "thelist.accounts",
    "thelist.core",
    "thelist.catalog",
    "thelist.lists",
    "thelist.mail",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "thelist.core.metrics.RequestMetricsMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "thelist.accounts.middleware.PersonalPagesMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "thelist.accounts.middleware.SessionRenewalMiddleware",
    "thelist.accounts.middleware.PolicyGateMiddleware",
    "thelist.accounts.middleware.SuspendedUserMiddleware",
    "thelist.accounts.middleware.LoginHintMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
]

ROOT_URLCONF = "thelist.urls"
ASGI_APPLICATION = "thelist.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [PACKAGE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.csp",
            ],
        },
    },
]

DATABASES = {"default": env.db_url_config(_required("DATABASE_URL"))}

ALLOWED_HOSTS: list[str] = env.list("ALLOWED_HOSTS", default=[])
if not ALLOWED_HOSTS and not DEBUG:
    raise ImproperlyConfigured("Set the ALLOWED_HOSTS environment variable (e.g. thelist.video).")
# The container healthcheck calls http://127.0.0.1:8000/healthz from inside the container.
ALLOWED_HOSTS += [h for h in ("localhost", "127.0.0.1") if h not in ALLOWED_HOSTS]

# Under ASGI, Django's persistent connections must be off; psycopg's pool replaces them.
# Timeouts keep requests (and /readyz) from hanging when Postgres is unreachable.
DATABASES["default"]["CONN_MAX_AGE"] = 0
DATABASES["default"]["OPTIONS"] = {
    "connect_timeout": 2,
    "pool": {"min_size": 1, "max_size": env.int("DB_POOL_MAX_SIZE", default=10), "timeout": 1.5},
}

_cache_url = env_secret("CACHE_URL", "redis://valkey:6379/0") or "redis://valkey:6379/0"
_cache_options: dict[str, Any] = {
    "serializer": "thelist.core.cache.JsonRedisSerializer",
    "socket_connect_timeout": 0.5,
    "socket_timeout": 0.5,
}
_valkey_password = env_secret("VALKEY_PASSWORD")
if _valkey_password and urlsplit(_cache_url).password is None:
    _cache_options["password"] = _valkey_password

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": _cache_url,
        "OPTIONS": _cache_options,
    }
}

# Email (spec §8a). The "default" mailer only queues messages; the worker delivers them
# with the "delivery" mailer: Django's SMTP backend configured by EMAIL_URL, or an anymail
# provider backend (MAIL_DELIVERY_BACKEND) configured by ANYMAIL_JSON.
MAIL_DELIVERY_BACKEND = env.str(
    "MAIL_DELIVERY_BACKEND", default="django.core.mail.backends.smtp.EmailBackend"
)


def _smtp_options(url: str) -> dict[str, Any]:
    cfg = env.email_url_config(url)
    options: dict[str, Any] = {
        "host": cfg.get("EMAIL_HOST") or "localhost",
        "use_tls": bool(cfg.get("EMAIL_USE_TLS")),
        "use_ssl": bool(cfg.get("EMAIL_USE_SSL")),
        "timeout": 20,
    }
    if cfg.get("EMAIL_PORT"):
        options["port"] = int(cfg["EMAIL_PORT"])
    if cfg.get("EMAIL_HOST_USER"):
        options["username"] = cfg["EMAIL_HOST_USER"]
        options["password"] = cfg.get("EMAIL_HOST_PASSWORD", "")
    return options


_email_url = env_secret("EMAIL_URL") or ""
if MAIL_DELIVERY_BACKEND.endswith("smtp.EmailBackend") and not _email_url:
    # Nothing configured: print mail to the worker's log (development).
    MAIL_DELIVERY_BACKEND = "django.core.mail.backends.console.EmailBackend"
MAILERS: dict[str, dict[str, Any]] = {
    "default": {"BACKEND": "thelist.mail.backends.QueuedEmailBackend"},
    "delivery": {
        "BACKEND": MAIL_DELIVERY_BACKEND,
        "OPTIONS": _smtp_options(_email_url)
        if MAIL_DELIVERY_BACKEND.endswith("smtp.EmailBackend")
        else {},
    },
}
ANYMAIL: dict[str, Any] = json.loads(env_secret("ANYMAIL_JSON") or "{}")
DEFAULT_FROM_EMAIL = env.str("DEFAULT_FROM_EMAIL", default="thelist.video <no-reply@thelist.video>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# Shown on the About page (and later the privacy policy) as the mail data processor.
MAIL_PROVIDER_NAME = env.str("MAIL_PROVIDER_NAME", default="SMTP server")
# Its privacy policy, linked from the About page (https only; blank shows the name alone).
MAIL_PROVIDER_URL = env.str("MAIL_PROVIDER_URL", default="")

LANGUAGE_CODE = "en"
# English only for now. The Docker image strips other Django translations; add them back
# there before adding a language here.
LANGUAGES = [("en", "English")]
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = Path(env.str("STATIC_ROOT", default=str(BASE_DIR / "staticfiles")))
# build/static holds compiled Tailwind CSS; it only exists after the CSS build step.
STATICFILES_DIRS = [
    d for d in (PACKAGE_DIR / "static", BASE_DIR / "build" / "static") if d.exists()
]
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env.str("MEDIA_ROOT", default="/data/media"))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}

WHITENOISE_AUTOREFRESH = DEBUG

AUTH_USER_MODEL = "accounts.User"

# Admin access (spec §13): these addresses plus the DB allowlist, verified, with MFA.
ADMIN_EMAILS: list[str] = [
    e.strip().lower() for e in env.list("ADMIN_EMAILS", default=[]) if e.strip()
]

# Authentication: email + password, passkeys, Google, and GitHub.
# Argon2id hashes new passwords; PBKDF2 stays as a fallback verifier.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS: list[dict[str, Any]] = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
AUTHENTICATION_BACKENDS = ["allauth.account.auth_backends.AuthenticationBackend"]
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"  # or ?next=, the page the user came from
ACCOUNT_ADAPTER = "thelist.accounts.adapters.AccountAdapter"
ACCOUNT_SIGNUP_FORM_CLASS = "thelist.accounts.forms.ConsentSignupForm"
# Version of the privacy policy and terms; bumping it makes everyone accept again.
POLICY_VERSION = "2026-12-12.1"
SITE_URL = env.str("SITE_URL", default="https://thelist.video")
LEGAL_CONTACT_EMAIL = env.str("LEGAL_CONTACT_EMAIL", default="privacy@thelist.video")
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED = True
ACCOUNT_EMAIL_UNKNOWN_ACCOUNTS = False
ACCOUNT_DEFAULT_HTTP_PROTOCOL = "http" if DEBUG else "https"
ACCOUNT_LOGIN_BY_CODE_ENABLED = False
ACCOUNT_SESSION_REMEMBER = True
ACCOUNT_LOGOUT_ON_GET = False
PASSWORD_RESET_TIMEOUT = 3600  # 1 hour
# Merged into allauth's defaults. At most 3 reset mails per address per hour, whatever
# the number of IPs (allauth's default allows 5 a minute).
ACCOUNT_RATE_LIMITS = {"reset_password": "20/m/ip,3/h/key"}
# Changing how you sign in (password, email addresses, linked accounts, passkeys) needs a
# fresh re-authentication, and the account's address is told about every such change.
ACCOUNT_REAUTHENTICATION_REQUIRED = True
ACCOUNT_REAUTHENTICATION_METHODS = ("password", "mfa", "code")
ACCOUNT_EMAIL_NOTIFICATIONS = True

SOCIALACCOUNT_ADAPTER = "thelist.accounts.adapters.SocialAccountAdapter"
SOCIALACCOUNT_STORE_TOKENS = False
SOCIALACCOUNT_FORMS = {"disconnect": "thelist.accounts.social_forms.DisconnectForm"}
SOCIALACCOUNT_AUTO_SIGNUP = False  # social sign-ups go through the consent form
# Only Google opts into email-based linking (in SOCIALACCOUNT_PROVIDERS below); GitHub allows
# arbitrary secondary verified emails, so GitHub accounts are linked explicitly while signed in.
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_LOGIN_ON_GET = False


def _provider(prefix: str, extra: dict[str, Any]) -> dict[str, Any] | None:
    client_id = env_secret(f"{prefix}_CLIENT_ID")
    if not client_id:
        return None
    return {
        "APP": {"client_id": client_id, "secret": env_secret(f"{prefix}_CLIENT_SECRET")},
        **extra,
    }


SOCIALACCOUNT_PROVIDERS: dict[str, dict[str, Any]] = {
    name: cfg
    for name, cfg in {
        "google": _provider("GOOGLE", {"SCOPE": ["openid", "email"], "EMAIL_AUTHENTICATION": True}),
        "github": _provider("GITHUB", {"SCOPE": ["read:user", "user:email"]}),
    }.items()
    if cfg is not None
}

MFA_ADAPTER = "thelist.accounts.adapters.MFAAdapter"
MFA_FORMS = {"add_webauthn": "thelist.accounts.forms.AddPasskeyForm"}
MFA_SUPPORTED_TYPES = ["webauthn", "totp", "recovery_codes"]
MFA_PASSKEY_LOGIN_ENABLED = True
MFA_PASSKEY_SIGNUP_ENABLED = True
MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN = DEBUG

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Security. Caddy terminates TLS and sets X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
# Opt-in: the browsers' preload list is slow to leave and covers every subdomain.
SECURE_HSTS_PRELOAD = not DEBUG and env.bool("HSTS_PRELOAD", default=False)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SESSION_COOKIE_HTTPONLY = True
# Stay signed in for 30 days after the last visit (capped at 90 days absolute), while admin
# sessions require MFA authentication within the last 24 hours.
SESSION_COOKIE_AGE = 30 * 24 * 3600
SESSION_ABSOLUTE_MAX_AGE = 90 * 24 * 3600
ADMIN_SESSION_MAX_AGE = 24 * 3600
X_FRAME_OPTIONS = "DENY"
# Starting a social sign-in POSTs to us and is answered with a redirect to the provider;
# browsers apply form-action to that redirect too, so each configured provider is allowed.
PROVIDER_AUTH_ORIGINS = {"google": "https://accounts.google.com", "github": "https://github.com"}

SECURE_CSP = {
    "default-src": [CSP.SELF],
    "img-src": [CSP.SELF, "data:"],
    "script-src": [CSP.SELF, CSP.NONCE],
    "style-src": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
    "form-action": [CSP.SELF] + [PROVIDER_AUTH_ORIGINS[name] for name in SOCIALACCOUNT_PROVIDERS],
    "base-uri": [CSP.SELF],
}
# Container health checks hit these over plain HTTP.
SECURE_REDIRECT_EXEMPT = [r"^healthz$", r"^readyz$"]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": _redact(record.getMessage()),
        }
        if record.exc_info:
            payload["exc"] = _redact(self.formatException(record.exc_info))
        return json.dumps(payload)


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": JsonFormatter}},
    "filters": {"redact": {"()": RedactFilter}},  # share tokens, API keys
    "handlers": {
        "stdout": {"class": "logging.StreamHandler", "formatter": "json", "filters": ["redact"]}
    },
    "root": {"handlers": ["stdout"], "level": env.str("LOG_LEVEL", default="INFO")},
    # httpx logs every request URL at INFO; MDBList URLs carry the API key.
    "loggers": {
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
        # Procrastinate logs each periodic task twice at start-up (blueprint, then app):
        # noise that looks like double registration. Job and worker logs are unchanged.
        "procrastinate.periodic": {"level": "WARNING"},
        "procrastinate.blueprints": {"level": "WARNING"},
    },
}

# Optional error tracking (thelist.core.errors): off unless SENTRY_DSN is set.
SENTRY_DSN = env.str("SENTRY_DSN", default="")
if SENTRY_DSN:
    from thelist.core.errors import init_sentry

    init_sentry(
        SENTRY_DSN,
        env.str("SENTRY_ENVIRONMENT", default="production"),
        env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.0),
    )
