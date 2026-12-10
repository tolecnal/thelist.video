You are performing an independent code and security review of the current pull request in `thelist.video` (Django 6.1 + Tailwind CSS v4 + HTMX + Alpine.js CSP + PostgreSQL 19 + Valkey + Caddy + Procrastinate).

Read `AGENTS.md` first to understand the project's guardrails, then inspect the git diff against `origin/main` (`git diff origin/main...HEAD`).

Focus on real, concrete issues (skip style nitpicks already handled by ruff/djlint/mypy):
1. **Security & Privacy**: auth/MFA/reauth bypasses, IDOR, unlisted `share_token` leaks, CSP or Alpine CSP violations, XSS/escaping, missing `Cache-Control: private, no-store`, GDPR export leaks, secret/token logging, SSRF or unbounded resource usage.
2. **Correctness & Edge Cases**: bugs, race conditions, N+1 queries, migration safety for non-superuser Postgres role, broken HTMX/Alpine interactions.
3. **Accessibility & UI**: missing labels/`aria-*`, invalid HTML, contrast regressions, layout/clipping issues.
4. **Tests**: missing regression tests or weak assertions.

Format your review concisely:
- Group findings by severity (**Critical**, **High**, **Medium**, **Low**), citing exact file paths and line numbers.
- If no significant issues are found, say so clearly and briefly note what was checked.
