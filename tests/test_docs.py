"""Ops docs: commands that would be dangerous if copied as written."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_regions_regeneration_never_truncates_the_live_file() -> None:
    """A failed run must not leave an empty watch_regions.json (the app reads it at import)."""
    doc = (ROOT / "docs" / "ops" / "where-to-watch.md").read_text()
    assert "> src/thelist/catalog/data/watch_regions.json" not in doc
    assert "mv " in doc


def _doc(path: str) -> str:
    return (ROOT / path).read_text()


def test_docs_make_no_claims_the_code_contradicts() -> None:
    """Deep review 2026-12-12: statements that were false when checked against the code."""
    false_claims = {
        "docs/ops/production.md": [
            "64 random hex bytes",  # openssl rand -hex 48 is 48 bytes
            "skips writing snapshots",  # backup.sh records a failed run instead
            "pre-deploy backup snapshot",  # deploys take no backup
            "ensure `production` is protected",  # GitLab CE has no protected environments
        ],
        "docker/Caddyfile": ["CADDY_GLOBAL_OPTIONS: empty in production"],
        "docs/ops/mail.md": ["sign-up and sign-in codes"],  # login by code is off
        "CONTRIBUTING.md": ["Renovate keeps them current"],  # no Renovate bot runs yet
        "docs/ops/where-to-watch.md": ["current version `"],  # rots on every policy bump
        "README.md": ["Design: `docs/superpowers/specs/2026-12-06-thelist-movie-design.md`."],
    }
    for path, claims in false_claims.items():
        text = _doc(path)
        for claim in claims:
            assert claim not in text, f"{path}: {claim}"


def test_docs_cover_what_production_needs() -> None:
    runbook = _doc("docs/ops/production.md")
    for needle in (
        "restic check",  # backups are verified, not only written
        "rua=",  # DMARC reports
        "CAA",
        "from=",  # deploy key limited to the runner's address
        "includeSubDomains",  # HSTS reaches dev.thelist.video
    ):
        assert needle in runbook, needle
    readme = _doc("README.md")
    for doc in ("production.md", "mail.md", "mdblist.md", "where-to-watch.md", "database-roles.md"):
        assert f"docs/ops/{doc}" in readme, doc
    assert "production" in _doc("AGENTS.md").lower()
    assert "DB_POOL_MAX_SIZE" in _doc(".env.example")
