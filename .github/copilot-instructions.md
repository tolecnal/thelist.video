# Copilot Review Instructions for thelist.video

Read `AGENTS.md` for full project conventions. When reviewing pull requests on this repository, pay special attention to:

1. **Strict CSP & Frontend**:
   - Zero inline `style="..."` attributes, zero inline `on*=` handlers, and zero external CDN scripts/styles/images.
   - Alpine.js runs the CSP build (`alpine-csp.min.js`): no inline JS expressions in `x-*` attributes; watch for `this.$el` scoping inside `x-on:*` handlers.
   - `localStorage` calls must be wrapped in `try { ... } catch (e) {}`.
2. **Authentication, Authorization & Privacy**:
   - All list visibility checks must go through `thelist.lists.access` (404 for private, moderated, or unauthorized lists).
   - Unlisted `share_token`, `share_url()`, and `canonical_url()` are secrets: never expose them to non-owners outside a request that presented that token.
   - MFA-enabled accounts (TOTP/WebAuthn) must only reauthenticate with MFA; `/admin/` requires `ADMIN_EMAILS` + verified email + active TOTP/WebAuthn + fresh MFA session (`ADMIN_SESSION_MAX_AGE`).
   - Personal/private pages must set `Cache-Control: private, no-store` and `X-Robots-Tag: noindex, nofollow`.
   - GDPR exports (`src/thelist/accounts/gdpr.py`) must mask non-public lists from other users and never contain `"session"` or `"password"` keys/values.
3. **Integrations, Cache & Resource Bounds**:
   - Valkey uses `JsonRedisSerializer` (JSON-serializable values only) with `volatile-lru` (every cache key except persistent counters must set a TTL).
   - TMDB and MDBList calls must go only through `TmdbClient` / `MdblistClient` (MDBList worker-only; never log `apikey=`).
   - Database role is non-superuser (`thelist_app`); migrations must not require superuser privileges.
4. **Testing & Accessibility**:
   - Changes should include regression tests (TDD) and preserve WCAG 2.1 AA landmarks, labels, contrast, and `aria-*` semantics.
