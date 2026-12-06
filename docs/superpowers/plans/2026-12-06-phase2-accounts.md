# thelist.movie Phase 2: Accounts & Email Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** People can sign up and sign in with Google, GitHub or a passkey, link several providers to one account, and confirm age and policy acceptance; mail goes out through the worker over SMTP or a provider API; database-stored secrets are encrypted; only allowlisted admins with MFA reach `/admin/`.

**Architecture:** A new `thelist.accounts` app owns the custom user model, consent, allauth adapters/forms and the admin allowlist. `thelist.core.crypto` provides field encryption used by allauth's MFA adapter. A new `thelist.mail` app provides a queueing email backend that hands messages to a Procrastinate task, which delivers through the configured real backend (SMTP or django-anymail).

**Tech Stack:** Phase 1 stack plus django-allauth 65 (`[socialaccount,mfa]`, fido2), django-anymail 15, cryptography 51.

**Spec:** `docs/superpowers/specs/2026-12-06-thelist-movie-design.md` (§8, §8a, §12 consent parts, §13 admin access, §14)

**Builds on:** branch `phase1-foundation` (Phase 1 plan `docs/superpowers/plans/2026-12-06-phase1-foundation.md`).

## Global Constraints

- Latest stable versions of every new dependency (`uv add` without upper bounds); check `uv tree --outdated` before the last commit.
- No username/password sign-up or login. Sign-in methods: Google, GitHub, passkey (WebAuthn); email codes only for verifying an email address.
- Facebook is out of scope.
- `SOCIALACCOUNT_STORE_TOKENS = False`: provider OAuth tokens are never stored.
- Automatic account linking by email only when the provider reports the email as verified.
- A user can never remove their last sign-in method.
- Minimum age 13; sign-up requires confirming it and accepting the current privacy policy and terms. Acceptance is recorded with the policy version.
- Secrets that live in the DB are encrypted with Fernet/MultiFernet; keys come from `FIELD_ENCRYPTION_KEYS` (comma-separated, newest first, `*_FILE` supported). OAuth client secrets, SMTP/provider credentials stay in env, never in the DB.
- Mail: transactional only, sent from the worker, configurable as plain SMTP or a provider API via django-anymail. No marketing mail.
- Admin access: allowlisted email (env `ADMIN_EMAILS` ∪ DB allowlist), verified, with MFA (passkey or TOTP). Everyone else gets 404 on every `/admin/` URL.
- Every new library/service gets a `THIRD_PARTY` entry (About page).
- Docker image: keep it minimal (runtime-only contents); there is no fixed size cap.
- All UI strings translatable; templates extend `base.html`; CSP from Phase 1 stays strict (no inline scripts without nonce, no `unsafe-eval`).

## Review Focus

1. **Account takeover via social email:** a Google/GitHub login whose email matches an existing account but is *unverified* at the provider must not log into or link to that account. Test in Task 6.
2. **Removing the last sign-in method:** disconnecting the only social account of a user with no passkey must be refused with a clear message; with a passkey present it is allowed. Test in Task 6.
3. **Mail provider down:** a sign-up that sends a verification code must still complete its HTTP request; delivery failure belongs to the job (retried), not the request. Test in Task 3.
4. **Consent gate loops:** a logged-in user without current acceptance must still reach logout, the consent page, privacy/terms, static files and health checks; no redirect loops. Test in Task 5.
5. **Admin removed from allowlist:** access to `/admin/` must stop on the next request, not on next login. Test in Task 7.

---

## File Structure

```
src/thelist/accounts/
  __init__.py, apps.py
  models.py            # User, PolicyAcceptance, AdminAllowlistEntry
  managers.py          # UserManager (email as identifier)
  forms.py             # ConsentSignupForm (ACCOUNT_SIGNUP_FORM_CLASS), ConsentForm
  adapters.py          # AccountAdapter, SocialAccountAdapter, MFAAdapter
  consent.py           # has_current_acceptance(), record_acceptance()
  middleware.py        # PolicyGateMiddleware
  admin_access.py      # admin_emails(), is_admin_allowed(), ThelistAdminSite
  signals.py           # user_logged_in -> sync staff flags
  views.py             # consent view, account settings hub
  urls.py
  admin.py
  migrations/
  management/commands/rotate_encryption_keys.py
  templates/accounts/{consent,settings}.html
  templates/allauth/layouts/{base,entrance,manage}.html
  templates/allauth/elements/{button,field,form,h1,panel,provider,provider_list}.html
src/thelist/core/crypto.py   # encrypt(), decrypt(), rotate()
src/thelist/mail/
  __init__.py, apps.py
  backends.py          # QueuedEmailBackend
  tasks.py             # deliver_email task
tests/accounts/...  tests/test_crypto.py  tests/test_mail.py
```

---

### Task 1: Custom user model

**Files:**
- Create: `src/thelist/accounts/{__init__,apps,models,managers,admin}.py`, `src/thelist/accounts/migrations/0001_initial.py` (generated)
- Modify: `src/thelist/settings.py` (`INSTALLED_APPS` add `"thelist.accounts"` before `thelist.core`; `AUTH_USER_MODEL = "accounts.User"`)
- Test: `tests/accounts/__init__.py`, `tests/accounts/test_user.py`

**Interfaces:**
- Produces: `thelist.accounts.models.User(AbstractUser)` with `username = None`, `email = EmailField(unique=True)` (stored lower-cased), `display_name = CharField(max_length=60, blank=True)`, `USERNAME_FIELD = "email"`, `REQUIRED_FIELDS = []`, property `public_name -> str` (display_name, else "Movie fan #<id>"; never the email). `UserManager.create_user(email: str, **extra) -> User` (sets unusable password), `create_superuser(email, **extra)`.
- Note: switching `AUTH_USER_MODEL` needs a fresh database. Nothing is deployed; reset local/dev DBs (`DROP SCHEMA public CASCADE; CREATE SCHEMA public;`) and say so in the commit message.

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.django_db
def test_create_user_uses_email_and_no_password():
    u = User.objects.create_user(email="Ada@Example.COM")
    assert u.email == "ada@example.com"
    assert not u.has_usable_password()

@pytest.mark.django_db
def test_email_is_unique_case_insensitively():
    User.objects.create_user(email="a@example.com")
    with pytest.raises(IntegrityError):
        User.objects.create_user(email="A@example.com")

@pytest.mark.django_db
def test_public_name_never_exposes_email():
    u = User.objects.create_user(email="a@example.com")
    assert "@" not in u.public_name and str(u.pk) in u.public_name
    u.display_name = "Ada"
    assert u.public_name == "Ada"

def test_user_model_setting():
    assert get_user_model() is User
```

- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/accounts/test_user.py -q` — Expected: import error.
- [ ] **Step 3: Implement** the model, manager, `admin.py` (register `User` with a `UserAdmin` subclass using `email` for ordering/search, no username fields), settings changes; `uv run python manage.py makemigrations accounts`. Unique constraint on `Lower("email")` (`UniqueConstraint(Lower("email"), name="user_email_ci_unique")`) in addition to normalising in the manager.
- [ ] **Step 4: Reset local DB, migrate, run suite**

Run: `docker exec tl-pg psql -U thelist -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;" && DJANGO_DEBUG=1 SECRET_KEY=x DATABASE_URL=postgres://thelist:thelist@localhost:55432/thelist uv run python manage.py migrate_locked && uv run pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit** — `git commit -m "feat: email-based custom user model (requires fresh database)"`

---

### Task 2: Field encryption

**Files:**
- Create: `src/thelist/core/crypto.py`
- Modify: `src/thelist/settings.py`, `.env.example`, pyproject (`uv add cryptography`)
- Test: `tests/test_crypto.py`

**Interfaces:**
- Produces: `settings.FIELD_ENCRYPTION_KEYS: list[str]` from env `FIELD_ENCRYPTION_KEYS` (comma-separated Fernet keys, newest first; `*_FILE` honoured via `env_secret`). Required when not DEBUG (`ImproperlyConfigured` naming the variable); in DEBUG defaults to one key derived deterministically from `SECRET_KEY` (dev only).
- Produces: `thelist.core.crypto.encrypt(text: str) -> str`, `decrypt(token: str) -> str` (raises `thelist.core.crypto.DecryptionError` when no configured key can decrypt), `rotate(token: str) -> str` (re-encrypt with the newest key). MultiFernet built lazily and rebuilt when the setting changes (`setting_changed` signal), so tests can override keys.

- [ ] **Step 1: Write failing tests**

```python
def test_roundtrip_and_ciphertext_differs():
    token = encrypt("JBSWY3DPEHPK3PXP")
    assert token != "JBSWY3DPEHPK3PXP" and "JBSWY3DPEHPK3PXP" not in token
    assert decrypt(token) == "JBSWY3DPEHPK3PXP"

def test_old_key_still_decrypts_after_rotation(settings):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEYS = [old]
    token = encrypt("secret")
    settings.FIELD_ENCRYPTION_KEYS = [new, old]
    assert decrypt(token) == "secret"
    rotated = rotate(token)
    settings.FIELD_ENCRYPTION_KEYS = [new]
    assert decrypt(rotated) == "secret"

def test_unknown_key_raises_clear_error(settings):
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    token = encrypt("secret")
    settings.FIELD_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    with pytest.raises(DecryptionError):
        decrypt(token)

def test_missing_keys_in_production_fails():   # subprocess, like tests/test_settings.py
    r = load_settings({"SECRET_KEY": "k" * 50, "DATABASE_URL": PROD_DB, "ALLOWED_HOSTS": "x"})
    assert r.returncode != 0 and "FIELD_ENCRYPTION_KEYS" in r.stderr
```

Update existing production-mode subprocess tests and the `settings_prod` fixture to pass a `FIELD_ENCRYPTION_KEYS` value. Add `FIELD_ENCRYPTION_KEYS` to `.env.example` with a generation hint (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`), and to the Dockerfile `collectstatic` build env.

- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/test_crypto.py -q` — Expected: import error.
- [ ] **Step 3: Implement** per Interfaces. Dev default key: `base64.urlsafe_b64encode(hashlib.sha256(SECRET_KEY.encode()).digest())`.
- [ ] **Step 4: Run, verify pass** — `uv run pytest -q` — Expected: all pass.
- [ ] **Step 5: Commit** — `git commit -m "feat: field encryption with key rotation"`

---

### Task 3: Queued email delivery (SMTP or provider API)

**Files:**
- Create: `src/thelist/mail/{__init__,apps,backends,tasks}.py`
- Modify: `src/thelist/settings.py`, `.env.example`, pyproject (`uv add django-anymail`)
- Test: `tests/test_mail.py`

**Interfaces:**
- Produces settings: `EMAIL_BACKEND = "thelist.mail.backends.QueuedEmailBackend"`; `MAIL_DELIVERY_BACKEND` (env, default `django.core.mail.backends.smtp.EmailBackend`; e.g. `anymail.backends.postmark.EmailBackend`); SMTP config from env `EMAIL_URL` via `env.email_url()` (e.g. `smtp+tls://user:pass@smtp.example.com:587`, default `consolemail://`); `ANYMAIL` dict from env `ANYMAIL_JSON` (JSON object, default `{}`; `*_FILE` honoured); `DEFAULT_FROM_EMAIL` (env, default `thelist.movie <no-reply@thelist.movie>`); `SERVER_EMAIL` same.
- Produces: `QueuedEmailBackend.send_messages(messages) -> int` — serialises each `EmailMessage`/`EmailMultiAlternatives` (subject, body, from_email, to, cc, bcc, reply_to, headers, alternatives) to a dict and calls `deliver_email.defer(message=<dict>)`; never contacts the mail server itself; returns count queued.
- Produces: task `thelist.mail.tasks.deliver_email(message: dict) -> None` (`name="mail.deliver"`, `retry=RetryStrategy(max_attempts=8, exponential_wait=5)`) rebuilding the message and sending it with `get_connection(settings.MAIL_DELIVERY_BACKEND, fail_silently=False)`. Attachments are not supported (raise `ValueError` in the backend if present: transactional mail here has none).

- [ ] **Step 1: Write failing tests** (in-memory Procrastinate connector fixture as in `tests/test_tasks.py`; move that fixture into `tests/conftest.py` as `procrastinate_app`)

```python
def test_send_mail_only_queues(procrastinate_app, settings):
    settings.MAIL_DELIVERY_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    send_mail("Your code", "123456", None, ["a@example.com"])
    assert len(mail.outbox) == 0
    assert [j["task_name"] for j in procrastinate_app.connector.jobs.values()] == ["mail.deliver"]

def test_worker_delivers_with_html_alternative(procrastinate_app, settings):
    settings.MAIL_DELIVERY_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    msg = EmailMultiAlternatives("Hi", "plain", None, ["a@example.com"])
    msg.attach_alternative("<p>html</p>", "text/html")
    msg.send()
    procrastinate_app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)
    [sent] = mail.outbox
    assert sent.subject == "Hi" and sent.from_email == settings.DEFAULT_FROM_EMAIL
    assert sent.alternatives[0].content == "<p>html</p>"

def test_delivery_failure_does_not_break_the_request(procrastinate_app, settings):
    settings.MAIL_DELIVERY_BACKEND = "tests.test_mail.ExplodingBackend"  # send_messages raises SMTPException
    assert send_mail("s", "b", None, ["a@example.com"]) == 1       # caller unaffected
    procrastinate_app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)
    [job] = procrastinate_app.connector.jobs.values()
    assert job["status"] in {"todo", "failed"} and job["attempts"] >= 1   # retried by the queue
```

Settings test: `EMAIL_URL=smtp+tls://u:p@smtp.example.com:587` yields `EMAIL_HOST="smtp.example.com"`, `EMAIL_PORT=587`, `EMAIL_USE_TLS=True` (subprocess helper).

- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/test_mail.py -q` — Expected: import error.
- [ ] **Step 3: Implement** per Interfaces; add `"anymail"` and `"thelist.mail"` to `INSTALLED_APPS`.
- [ ] **Step 4: Run, verify pass** — `uv run pytest -q` — Expected: all pass. Check the attempts/status assertion against what the in-memory connector actually records for a retried job and tighten it to the exact value.
- [ ] **Step 5: Commit** — `git commit -m "feat: queued transactional email via worker (SMTP or anymail)"`

---

### Task 4: allauth sign-in (Google, GitHub, passkeys) and styled auth pages

**Files:**
- Modify: `src/thelist/settings.py`, `src/thelist/urls.py`, `.env.example`, pyproject (`uv add "django-allauth[socialaccount,mfa]"`)
- Create: `src/thelist/accounts/adapters.py` (`AccountAdapter`, `SocialAccountAdapter` skeletons), `src/thelist/accounts/templates/allauth/layouts/{base,entrance,manage}.html`, `src/thelist/accounts/templates/allauth/elements/*.html` (as listed in File Structure)
- Test: `tests/accounts/test_auth_config.py`

**Interfaces:**
- Produces settings (exact values):
  - `INSTALLED_APPS` += `allauth`, `allauth.account`, `allauth.socialaccount`, `allauth.socialaccount.providers.google`, `allauth.socialaccount.providers.github`, `allauth.mfa`, `django.contrib.humanize`; middleware += `allauth.account.middleware.AccountMiddleware` (after `AuthenticationMiddleware`); `AUTHENTICATION_BACKENDS = ["allauth.account.auth_backends.AuthenticationBackend"]`.
  - `ACCOUNT_LOGIN_METHODS = {"email"}`, `ACCOUNT_SIGNUP_FIELDS = ["email*"]`, `ACCOUNT_EMAIL_VERIFICATION = "mandatory"`, `ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED = True`, `ACCOUNT_LOGIN_BY_CODE_ENABLED = False`, `ACCOUNT_USER_MODEL_USERNAME_FIELD = None`, `ACCOUNT_UNIQUE_EMAIL = True`, `ACCOUNT_LOGOUT_ON_GET = False`, `ACCOUNT_ADAPTER = "thelist.accounts.adapters.AccountAdapter"`, `ACCOUNT_RATE_LIMITS` left at allauth defaults (they cover login, signup, code confirmation).
  - `SOCIALACCOUNT_ADAPTER = "thelist.accounts.adapters.SocialAccountAdapter"`, `SOCIALACCOUNT_STORE_TOKENS = False`, `SOCIALACCOUNT_AUTO_SIGNUP = False` (so social sign-ups pass the consent form, Task 5), `SOCIALACCOUNT_EMAIL_AUTHENTICATION = True`, `SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True`, `SOCIALACCOUNT_LOGIN_ON_GET = False`, `SOCIALACCOUNT_PROVIDERS = {"google": {"APP": {"client_id": env GOOGLE_CLIENT_ID, "secret": env_secret GOOGLE_CLIENT_SECRET}, "SCOPE": ["openid", "email", "profile"], "EMAIL_AUTHENTICATION": True}, "github": {"APP": {...GITHUB_CLIENT_ID/GITHUB_CLIENT_SECRET}, "SCOPE": ["read:user", "user:email"], "VERIFIED_EMAIL": False}}`. A provider whose client id is unset is omitted from the dict (so dev works without credentials).
  - `MFA_SUPPORTED_TYPES = ["webauthn", "totp", "recovery_codes"]`, `MFA_PASSKEY_LOGIN_ENABLED = True`, `MFA_PASSKEY_SIGNUP_ENABLED = True`, `MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN = DEBUG`, `MFA_ADAPTER = "thelist.accounts.adapters.MFAAdapter"` (implemented in Task 6; add a pass-through class now).
  - `LOGIN_REDIRECT_URL = "/accounts/"`, `LOGIN_URL = "/accounts/login/"`.
  - URLs: `path("accounts/", include("allauth.urls"))`; header nav in `base.html` shows "Sign in" or the user's `public_name` + "Sign out" (POST form with CSRF).
- Templates: `allauth/layouts/base.html` extends `base.html`; element templates restyle allauth's default markup with Tailwind classes matching Phase 1 (card, primary button, input). No inline scripts; allauth's WebAuthn JS is a static file, so it is CSP-compatible.

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.django_db
def test_login_page_offers_providers_and_passkey(client, settings):
    html = client.get("/accounts/login/").content.decode()
    assert "Google" in html and "GitHub" in html
    assert "passkey" in html.lower()
    assert 'type="password"' not in html

@pytest.mark.django_db
def test_signup_page_has_no_password_field(client):
    html = client.get("/accounts/signup/").content.decode()
    assert 'name="email"' in html and 'type="password"' not in html

def test_tokens_never_stored(settings):
    assert settings.SOCIALACCOUNT_STORE_TOKENS is False

def test_provider_without_credentials_is_omitted():   # subprocess: no GITHUB_CLIENT_ID
    ...  # assert "github" not in SOCIALACCOUNT_PROVIDERS, "google" present when GOOGLE_CLIENT_ID set

@pytest.mark.django_db
def test_auth_pages_keep_strict_csp(client):
    r = client.get("/accounts/login/")
    assert "unsafe-eval" not in r.headers["Content-Security-Policy"]
    assert all("nonce=" in t for t in re.findall(r"<script\b[^>]*>", r.content.decode()))
```

The pytest env gets dummy `GOOGLE_CLIENT_ID`/`GITHUB_CLIENT_ID` and secrets (`D:` defaults in `pyproject.toml`) so both providers render in tests.

- [ ] **Step 2: Run, verify fail** — `uv run pytest tests/accounts/test_auth_config.py -q` — Expected: 404s / missing settings.
- [ ] **Step 3: Implement** settings, URLs, header nav and templates. Pass the CSP nonce to allauth's script tags by overriding the template that includes them (`allauth/layouts/base.html` `extra_body` block) with `{% csp_nonce_attr %}`.
- [ ] **Step 4: Run, verify pass; migrate** — `uv run pytest -q`, `makemigrations --check`. Expected: pass, "No changes detected" after allauth's migrations are applied.
- [ ] **Step 5: Manual check** — `runserver`, open `/accounts/login/` and `/accounts/signup/`: styled, no console CSP errors, passkey button present (needs a browser; if none is available, record that in the ledger).
- [ ] **Step 6: Commit** — `git commit -m "feat: allauth sign-in with Google, GitHub and passkeys"`

---

### Task 5: Consent at sign-up and policy re-acceptance

**Files:**
- Create: `src/thelist/accounts/{forms,consent,middleware,views,urls}.py`, `src/thelist/accounts/templates/accounts/consent.html`
- Modify: `src/thelist/accounts/models.py` (+ migration), `src/thelist/settings.py`, `src/thelist/urls.py`
- Test: `tests/accounts/test_consent.py`

**Interfaces:**
- Produces: `PolicyAcceptance(user FK CASCADE, version CharField(20), accepted_at auto_now_add)`, index on `(user, version)`.
- Produces: `settings.POLICY_VERSION = "2026-12-06"` (string; bumping it forces re-acceptance).
- Produces: `consent.has_current_acceptance(user) -> bool`, `consent.record_acceptance(user) -> PolicyAcceptance` (current version). Cached per request on `request.user` attribute to avoid repeat queries.
- Produces: `forms.ConsentSignupForm(forms.Form)` with required `BooleanField`s `age_confirmed` (label "I am 13 years or older") and `accept_policy` (label linking to `/privacy/` and `/terms/`), and `signup(self, request, user) -> None` calling `record_acceptance(user)`. Wired as `ACCOUNT_SIGNUP_FORM_CLASS`; allauth's social and passkey sign-up forms inherit it.
- Produces: `PolicyGateMiddleware` (after `AccountMiddleware`): authenticated user without current acceptance → 302 to `reverse("accounts:consent")?next=<path>`. Exempt path prefixes: `/accounts/consent/`, `/accounts/logout/`, `/privacy/`, `/terms/`, `/about/`, `/static/`, `/media/`, `/healthz`, `/readyz`. `ConsentForm` (same two fields) on `/accounts/consent/`; on submit records acceptance and redirects to a safe `next` (`url_has_allowed_host_and_scheme`).

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.django_db
def test_signup_requires_age_and_policy(client):
    r = client.post("/accounts/signup/", {"email": "a@example.com"})
    assert r.status_code == 200
    assert "age_confirmed" in r.context["form"].errors and "accept_policy" in r.context["form"].errors
    assert not User.objects.exists()

@pytest.mark.django_db
def test_signup_records_acceptance(client, procrastinate_app):
    client.post("/accounts/signup/", {"email": "a@example.com", "age_confirmed": "on", "accept_policy": "on"})
    acc = PolicyAcceptance.objects.get(user__email="a@example.com")
    assert acc.version == settings.POLICY_VERSION

@pytest.mark.django_db
def test_social_signup_form_has_consent_fields(rf):
    # instantiate allauth's social SignupForm with a SocialLogin stub; assert both fields present
    ...

@pytest.mark.django_db
def test_new_policy_version_forces_reacceptance(client, user, settings):
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    r = client.get("/accounts/")
    assert r.status_code == 302 and r.url.startswith("/accounts/consent/")

@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/accounts/consent/", "/privacy/", "/terms/", "/about/", "/healthz", "/static/css/app.css"])
def test_gate_exempt_paths_do_not_redirect(client, user, settings, path):
    client.force_login(user)
    settings.POLICY_VERSION = "2099-01-01"
    assert client.get(path).status_code != 302

@pytest.mark.django_db
def test_logout_possible_without_acceptance(client, user, settings):
    client.force_login(user); settings.POLICY_VERSION = "2099-01-01"
    r = client.post("/accounts/logout/")
    assert r.status_code == 302 and "_auth_user_id" not in client.session

@pytest.mark.django_db
def test_accepting_redirects_to_safe_next_only(client, user, settings):
    client.force_login(user); settings.POLICY_VERSION = "2099-01-01"
    r = client.post("/accounts/consent/?next=https://evil.example/", {"age_confirmed": "on", "accept_policy": "on"})
    assert r.url == "/accounts/"
    assert client.get("/accounts/").status_code == 200
```

Add a `user` fixture in `tests/conftest.py`: a user with a verified `EmailAddress` and a current `PolicyAcceptance`. (`/static/...` check: skip if no compiled CSS; assert != 302 still holds for 404.)

- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** per Interfaces; `/accounts/` hub view is Task 8 — until then map it to a minimal login-required view returning the settings template stub.
- [ ] **Step 4: Run, verify pass** — `uv run pytest -q`.
- [ ] **Step 5: Commit** — `git commit -m "feat: age and policy consent at sign-up with re-acceptance gate"`

---

### Task 6: Account linking rules and encrypted MFA secrets

**Files:**
- Modify: `src/thelist/accounts/adapters.py`
- Create: `src/thelist/accounts/management/__init__.py`, `.../commands/__init__.py`, `.../commands/rotate_encryption_keys.py`
- Test: `tests/accounts/test_linking.py`, `tests/accounts/test_mfa_encryption.py`

**Interfaces:**
- Consumes: `thelist.core.crypto.encrypt/decrypt/rotate` (Task 2).
- Produces: `SocialAccountAdapter.validate_disconnect(account, accounts) -> None` — raises `ValidationError(_("Add another sign-in method (a passkey or another provider) before removing this one."))` when `account` is the user's only social account and the user has no WebAuthn `Authenticator`.
- Produces: email-based auto-connect only when the provider marks the email verified — `SocialAccountAdapter.pre_social_login(request, sociallogin)`: if an existing user has that email and the sociallogin's matching `EmailAddress` is not `verified`, do not connect; allauth then falls through to the normal sign-up path, where `ACCOUNT_UNIQUE_EMAIL` blocks reuse of the address (user sees "an account already exists" with a hint to sign in with their original method).
- Produces: `MFAAdapter(DefaultMFAAdapter)` with `encrypt(text) -> str` / `decrypt(encrypted_text) -> str` delegating to `thelist.core.crypto`.
- Produces: `manage.py rotate_encryption_keys` — re-encrypts every `allauth.mfa.models.Authenticator` of type TOTP (`data["secret"]`) with the newest key in a transaction; prints the count.

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.django_db
def test_cannot_disconnect_last_method(user_with_github):
    acc = user_with_github.socialaccount_set.get()
    with pytest.raises(ValidationError):
        SocialAccountAdapter().validate_disconnect(acc, [acc])

@pytest.mark.django_db
def test_can_disconnect_when_passkey_exists(user_with_github, passkey_for):
    passkey_for(user_with_github)
    acc = user_with_github.socialaccount_set.get()
    SocialAccountAdapter().validate_disconnect(acc, [acc])   # no error

@pytest.mark.django_db
def test_unverified_provider_email_does_not_link(client, user, mock_provider_login):
    # Simulate a GitHub OAuth callback for user.email with verified=False
    mock_provider_login("github", email=user.email, verified=False)
    assert not SocialAccount.objects.filter(user=user).exists()
    assert "_auth_user_id" not in client.session or int(client.session["_auth_user_id"]) != user.pk

@pytest.mark.django_db
def test_verified_provider_email_links(client, user, mock_provider_login):
    mock_provider_login("google", email=user.email, verified=True)
    assert SocialAccount.objects.filter(user=user, provider="google").exists()

@pytest.mark.django_db
def test_totp_secret_stored_encrypted(user):
    secret = "JBSWY3DPEHPK3PXP"
    TOTP.activate(user, secret)
    stored = Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP).data["secret"]
    assert stored != secret and decrypt(stored) == secret

@pytest.mark.django_db
def test_rotate_command_reencrypts(user, settings):
    ...  # activate TOTP under [old], set keys [new, old], run command, set keys [new], decrypt works
```

`mock_provider_login(provider, email, verified)`: test helper in `tests/accounts/helpers.py` that builds a `SocialLogin` (`SocialAccount(provider=..., uid=...)`, `EmailAddress(email, verified=...)`) and runs it through `allauth.socialaccount.helpers.complete_social_login` on a request from `RequestFactory` with session and messages middleware applied. `passkey_for(user)` creates an `Authenticator(type=WEBAUTHN, data={...minimal...})`. `user_with_github` extends `user`.

- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** adapters and command per Interfaces.
- [ ] **Step 4: Run, verify pass** — `uv run pytest -q`.
- [ ] **Step 5: Commit** — `git commit -m "feat: safe account linking rules and encrypted MFA secrets"`

---

### Task 7: Admin allowlist and MFA-gated admin site

**Files:**
- Create: `src/thelist/accounts/{admin_access,signals}.py`
- Modify: `src/thelist/accounts/models.py` (+ migration), `src/thelist/accounts/admin.py`, `src/thelist/accounts/apps.py` (connect signals in `ready()`), `src/thelist/urls.py`, `src/thelist/settings.py`, `.env.example`
- Test: `tests/accounts/test_admin_access.py`

**Interfaces:**
- Produces: `AdminAllowlistEntry(email EmailField unique, added_by FK User null, created_at)`; registered in admin.
- Produces: `settings.ADMIN_EMAILS: list[str]` (env, comma-separated, lower-cased).
- Produces: `admin_access.admin_emails() -> set[str]` (env ∪ DB, lower-cased), `admin_access.is_admin_allowed(user) -> bool` — True only if authenticated, active, has a *verified* `EmailAddress` in `admin_emails()`, and `allauth.mfa.utils.is_mfa_enabled(user)`.
- Produces: `ThelistAdminSite(AdminSite)` used for `/admin/` (`site_header = "thelist.movie admin"`): `has_permission(request) -> is_admin_allowed(request.user)` checked on every request; `admin_view` wrapper and `login` view both raise `Http404` when not permitted (no Django admin login form, no redirect to it). Default `admin.site` models re-registered on it (`User`, `AdminAllowlistEntry`, Procrastinate admin if present).
- Produces: `user_logged_in` receiver `sync_staff_flags(sender, request, user, **kwargs)` sets `is_staff = is_superuser = (verified email in admin_emails())` and saves only on change (keeps Django permission checks consistent; the live check above is the real gate).

- [ ] **Step 1: Write failing tests**

```python
ADMIN = "boss@example.com"

@pytest.mark.django_db
def test_anonymous_gets_404_not_login_form(client):
    assert client.get("/admin/").status_code == 404
    assert client.get("/admin/login/").status_code == 404

@pytest.mark.django_db
def test_allowlisted_without_mfa_gets_404(client, make_user, settings):
    settings.ADMIN_EMAILS = [ADMIN]
    client.force_login(make_user(ADMIN))
    assert client.get("/admin/").status_code == 404

@pytest.mark.django_db
def test_allowlisted_with_mfa_gets_in(client, make_user, passkey_for, settings):
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN); passkey_for(u)
    client.force_login(u)
    assert client.get("/admin/").status_code == 200

@pytest.mark.django_db
def test_db_allowlist_entry_grants_access(client, make_user, passkey_for):
    AdminAllowlistEntry.objects.create(email="db-admin@example.com")
    u = make_user("db-admin@example.com"); passkey_for(u)
    client.force_login(u)
    assert client.get("/admin/").status_code == 200

@pytest.mark.django_db
def test_unverified_email_is_not_admin(client, make_user, passkey_for, settings):
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN, verified=False); passkey_for(u)
    client.force_login(u)
    assert client.get("/admin/").status_code == 404

@pytest.mark.django_db
def test_removal_from_allowlist_takes_effect_next_request(client, make_user, passkey_for, settings):
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN); passkey_for(u); client.force_login(u)
    assert client.get("/admin/").status_code == 200
    settings.ADMIN_EMAILS = []
    assert client.get("/admin/").status_code == 404

@pytest.mark.django_db
def test_login_syncs_staff_flag(make_user, settings, rf):
    settings.ADMIN_EMAILS = [ADMIN]
    u = make_user(ADMIN)
    user_logged_in.send(sender=type(u), request=rf.get("/"), user=u)
    u.refresh_from_db(); assert u.is_staff and u.is_superuser
```

`make_user(email, verified=True)` fixture in `tests/conftest.py` (verified `EmailAddress` + current `PolicyAcceptance`); refactor the Task 5 `user` fixture to use it.

- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run, verify pass** — `uv run pytest -q`.
- [ ] **Step 5: Commit** — `git commit -m "feat: allowlisted, MFA-gated admin site"`

---

### Task 8: Account settings hub, About page entries, docs

**Files:**
- Modify: `src/thelist/accounts/{views,urls}.py`, `src/thelist/accounts/templates/accounts/settings.html`, `src/thelist/core/third_party.py`, `README.md`, `CONTRIBUTING.md`, `.env.example`, `docker/Dockerfile` (build env), `compose.yaml` (no change expected; confirm)
- Test: `tests/accounts/test_settings_page.py`, `tests/test_pages.py`

**Interfaces:**
- Produces: `GET /accounts/` (name `accounts:settings`, login required): shows `public_name` with an edit form for `display_name` (POST, max 60), email address(es) (link to allauth `account_email`), connected providers with "Connect Google/GitHub" links using `{% provider_login_url "<id>" process="connect" %}` for providers not yet linked and disconnect via allauth's `socialaccount_connections`, passkeys/MFA (link to `mfa_index`). Placeholders (disabled) for "Download my data" and "Delete account", labelled as coming in a later release (Phase 5).
- Produces: `THIRD_PARTY` additions: django-allauth (MIT), django-anymail (BSD-3-Clause), cryptography (Apache-2.0 OR BSD-3-Clause), fido2 (BSD-2-Clause), Google Sign-In (service, "Google Terms of Service"), GitHub OAuth (service, "GitHub Terms of Service"), plus a "Mail delivery provider" entry whose name comes from env `MAIL_PROVIDER_NAME` (default "SMTP server") — the About page and later the privacy policy list the actual processor.

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.django_db
def test_settings_requires_login(client):
    r = client.get("/accounts/")
    assert r.status_code == 302 and "/accounts/login/" in r.url

@pytest.mark.django_db
def test_settings_offers_connect_for_unlinked_providers(client, user):
    client.force_login(user)
    html = client.get("/accounts/").content.decode()
    assert "process=connect" in html and "Google" in html and "GitHub" in html

@pytest.mark.django_db
def test_display_name_update(client, user):
    client.force_login(user)
    client.post("/accounts/", {"display_name": "Ada"})
    user.refresh_from_db(); assert user.display_name == "Ada"

@pytest.mark.django_db
def test_display_name_max_length(client, user):
    client.force_login(user)
    r = client.post("/accounts/", {"display_name": "x" * 61})
    assert r.status_code == 200 and "display_name" in r.context["form"].errors

def test_third_party_includes_auth_and_mail_stack():
    names = {tp.name for tp in THIRD_PARTY}
    assert {"django-allauth", "django-anymail", "cryptography", "fido2", "Google Sign-In", "GitHub OAuth"} <= names
```

- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** view, template, registry entries. Update `.env.example` with every new variable (`FIELD_ENCRYPTION_KEYS`, `EMAIL_URL`, `MAIL_DELIVERY_BACKEND`, `ANYMAIL_JSON`, `DEFAULT_FROM_EMAIL`, `MAIL_PROVIDER_NAME`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `ADMIN_EMAILS`, `POLICY_VERSION` note). README: how to create the Google and GitHub OAuth apps (callback URLs `https://<host>/accounts/google/login/callback/` and `/accounts/github/login/callback/`) and how to generate a Fernet key. CONTRIBUTING: key rotation procedure (prepend new key → deploy → `manage rotate_encryption_keys` → drop old key).
- [ ] **Step 4: Full verification**

Run: `uv run pytest -q && uv run pre-commit run --all-files && docker build -f docker/Dockerfile -t thelist:dev . && docker compose up -d --wait && curl -fsSk https://localhost/accounts/login/ | grep -ci passkey && docker compose down`
Expected: tests and hooks pass; image builds with no new runtime-only bloat (no build tools or dev deps added); login page served through Caddy (count ≥ 1).

- [ ] **Step 5: Latest-versions check** — `uv lock --upgrade && uv tree --outdated --depth 1` — Expected: nothing outdated; re-run tests if the lock changed.
- [ ] **Step 6: Commit** — `git commit -m "feat: account settings hub, third-party entries and auth docs"`

---

## Done when

- Sign-up/sign-in works with Google, GitHub and passkeys (passkey sign-up verifies email by code sent through the worker).
- Every new account has a recorded age/policy acceptance; bumping `POLICY_VERSION` forces re-acceptance.
- Providers can be linked and unlinked, never removing the last method; unverified provider emails never link.
- TOTP secrets are encrypted at rest; keys rotate with a command.
- `/admin/` returns 404 for everyone except allowlisted, verified, MFA-enabled users.
- Suite, pre-commit, image size and Compose smoke test all green.
