"""GitHub Actions workflows, Dependabot, and Copilot/Codex configuration guardrails."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
EXPECTED_WORKFLOWS = {"ci.yml", "security.yml", "scorecard.yml", "ai-review.yml"}
SHA_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _load_workflows() -> dict[str, dict]:
    assert WORKFLOWS_DIR.is_dir(), "missing .github/workflows/"
    found = {p.name: yaml.safe_load(p.read_text()) for p in sorted(WORKFLOWS_DIR.glob("*.yml"))}
    assert set(found) >= EXPECTED_WORKFLOWS, set(found)
    return found


def test_all_expected_github_files_exist() -> None:
    _load_workflows()
    assert (ROOT / ".github" / "dependabot.yml").is_file()
    assert (ROOT / ".github" / "copilot-instructions.md").is_file()
    assert (ROOT / ".github" / "codex-review-prompt.md").is_file()


def test_workflows_enforce_least_privilege_pinning_and_safe_triggers() -> None:
    for name, wf in _load_workflows().items():
        # Minimal top-level permissions (PyYAML parses 'on' as True in YAML 1.1).
        assert wf.get("permissions") == {}, f"{name} must set top-level permissions: {{}}"
        triggers = wf.get(True) or wf.get("on") or {}
        assert "pull_request_target" not in triggers, f"{name} must not use pull_request_target"
        assert "concurrency" in wf, f"{name} must define concurrency"

        # Every action pinned to a 40-char commit SHA; every checkout disables persist-credentials.
        for job_id, job in wf["jobs"].items():
            assert "permissions" in job, f"{name}:{job_id} must declare explicit job permissions"
            assert "timeout-minutes" in job, f"{name}:{job_id} must set timeout-minutes"
            for step in job.get("steps", []):
                uses = step.get("uses")
                if uses:
                    assert SHA_RE.match(uses), f"{name}:{job_id} unpinned action: {uses}"
                    if uses.startswith("actions/checkout@"):
                        assert step.get("with", {}).get("persist-credentials") is False, (
                            f"{name}:{job_id} checkout must set persist-credentials: false"
                        )


def test_ci_workflow_mirrors_gitlab_tooling_and_versions() -> None:
    ci = _load_workflows()["ci.yml"]
    gitlab = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())
    dockerfile_backup = (ROOT / "docker/backup/Dockerfile").read_text()
    restic_match = re.search(r"^ARG RESTIC_VERSION=(\S+)$", dockerfile_backup, re.M)
    assert restic_match

    # Django CI-only vars are not placed at workflow root.
    root_env = ci.get("env") or {}
    for secret_name in ("DJANGO_DEBUG", "SECRET_KEY", "DATABASE_URL", "CACHE_URL"):
        assert secret_name not in root_env

    # uv and restic versions stay aligned with GitLab CI and backup Dockerfile.
    raw = (WORKFLOWS_DIR / "ci.yml").read_text()
    assert gitlab["variables"]["UV_VERSION"] in raw
    assert restic_match.group(1) in raw
    assert {"lint", "hadolint", "typecheck", "test", "backup-selftest", "docker-build"} <= set(
        ci["jobs"]
    )


def test_security_and_scorecard_workflows_cover_scanners() -> None:
    sec = _load_workflows()["security.yml"]
    assert {
        "codeql",
        "dependency-review",
        "pip-audit",
        "bandit",
        "gitleaks",
        "trivy",
        "zizmor",
    } <= set(sec["jobs"])
    scorecard = _load_workflows()["scorecard.yml"]
    assert "analysis" in scorecard["jobs"]


def test_ai_review_workflow_blocks_fork_prs_and_runs_read_only() -> None:
    ai = _load_workflows()["ai-review.yml"]
    raw = (WORKFLOWS_DIR / "ai-review.yml").read_text()
    assert "head.repo.full_name == github.repository" in raw
    assert 'permission-profile: ":read-only"' in raw
    assert "drop-sudo" in raw
    assert "codex-review" in ai["jobs"]


def test_ai_review_checks_out_the_reviewed_pr_head_and_refuses_forks() -> None:
    """A manual run must review the PR it comments on, not the default branch."""
    steps = _load_workflows()["ai-review.yml"]["jobs"]["codex-review"]["steps"]
    names = [s.get("name", "") for s in steps]
    resolve = next(s for s in steps if s.get("id") == "pr")
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert names.index(resolve["name"]) < names.index(checkout["name"])

    script = resolve["run"]
    assert "*[!0-9]*" in script  # the PR number is digits only
    assert "head.repo.full_name" in script and '!= "$GITHUB_REPOSITORY"' in script
    assert "exit 1" in script
    assert "${{" not in script  # inputs reach the shell through env, never inline
    assert resolve["env"]["PR_NUMBER"] == (
        "${{ github.event.pull_request.number || inputs.pr_number }}"
    )
    assert checkout["with"]["ref"] == "${{ steps.pr.outputs.sha }}"


def test_dependabot_covers_actions_uv_and_docker() -> None:
    dep = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    assert dep["version"] == 2
    ecosystems = {u["package-ecosystem"] for u in dep["updates"]}
    assert {"github-actions", "uv", "docker"} <= ecosystems


def test_security_policy_trivy_and_dockerfile_pinning() -> None:
    assert (ROOT / "SECURITY.md").is_file()
    trivy_ignore = yaml.safe_load((ROOT / ".trivyignore.yaml").read_text())
    ids = {entry["id"] for entry in trivy_ignore.get("misconfigurations", [])}
    assert ids == {"DS-0002"}
    for entry in trivy_ignore["misconfigurations"]:
        assert entry["paths"] == ["docker/backup/Dockerfile"]
    for entry in trivy_ignore.get("vulnerabilities", []):
        assert entry.get("paths") == ["usr/local/bin/restic"]
        assert entry.get("expired_at"), f"vulnerability ignore {entry.get('id')} must expire"
        assert entry.get("statement"), f"vulnerability ignore {entry.get('id')} needs a statement"

    for rel in ("docker/Dockerfile", "docker/backup/Dockerfile"):
        text = (ROOT / rel).read_text()
        from_lines = [line.strip() for line in text.splitlines() if line.startswith("FROM ")]
        assert from_lines
        for line in from_lines:
            assert re.search(r"@sha256:[0-9a-f]{64}\b", line), f"{rel}: unpinned {line}"
    assert "HEALTHCHECK" in (ROOT / "docker/backup/Dockerfile").read_text()

    sec_raw = (WORKFLOWS_DIR / "security.yml").read_text()
    assert "hashFiles('trivy-app.sarif') != ''" in sec_raw
    assert "hashFiles('trivy-backup.sarif') != ''" in sec_raw
    assert sec_raw.count("limit-severities-for-sarif: true") == 3


def test_codeql_fixes_no_redos_and_clean_reset_key_regex() -> None:
    import time

    from thelist.core import errors
    from thelist.lists.transfer import parse_import_payload

    # ReDoS regression: 100 KB of spaces + non-matching suffix must finish instantaneously.
    t0 = time.monotonic()
    adversarial = "a" + (" " * 100_000) + "(1999)x"
    entries = parse_import_payload(lines_text=adversarial)
    assert time.monotonic() - t0 < 0.2
    assert len(entries) == 1
    assert parse_import_payload(lines_text="The Matrix (1999)\nDie Hard   (1988)  \n") == [
        {"title": "The Matrix", "year": 1999},
        {"title": "Die Hard", "year": 1988},
    ]

    # Reset-key regex must not use '$' inside a lookahead and still preserve static endpoints.
    assert "$" not in errors.PASSWORD_RESET_KEY.pattern
    assert (
        errors._redact("/accounts/password/reset/key/done") == "/accounts/password/reset/key/done"
    )
    assert (
        errors._redact("/accounts/password/reset/key/set-password/")
        == "/accounts/password/reset/key/set-password/"
    )
    assert (
        errors._redact("/accounts/password/reset/key/1a-secret-token/")
        == "/accounts/password/reset/key/[Filtered]/"
    )


def test_codeql_config_and_python_alert_guardrails() -> None:
    config_path = ROOT / ".github" / "codeql" / "codeql-config.yml"
    assert config_path.is_file()
    cfg = yaml.safe_load(config_path.read_text())
    queries = {q["uses"] for q in cfg.get("queries", []) if isinstance(q, dict) and "uses" in q}
    assert {"security-extended", "security-and-quality"} <= queries

    excluded_ids: set[str] = set()
    for item in cfg.get("query-filters", []):
        ids = item.get("exclude", {}).get("id", [])
        if isinstance(ids, str):
            excluded_ids.add(ids)
        else:
            excluded_ids.update(ids)
    # Only the three documented Django/Python quality-noise rules are excluded.
    assert excluded_ids == {
        "py/cyclic-import",
        "py/unused-global-variable",
        "py/ineffectual-statement",
    }

    sec = _load_workflows()["security.yml"]
    init_step = next(
        s
        for s in sec["jobs"]["codeql"]["steps"]
        if str(s.get("uses", "")).startswith("github/codeql-action/init@")
    )
    assert init_step["with"].get("config-file") == "./.github/codeql/codeql-config.yml"
    assert "queries" not in init_step["with"]

    # UserManager must not import User (avoids py/unsafe-cyclic-import).
    managers_src = (ROOT / "src/thelist/accounts/managers.py").read_text()
    assert "thelist.accounts.models" not in managers_src

    # ID converter registration avoids a mutable module global.
    params_src = (ROOT / "src/thelist/core/params.py").read_text()
    assert "_CONVERTERS_REGISTERED" not in params_src

    # Repository ships an Apache-2.0 LICENSE matching pyproject.toml metadata and Dockerfile build.
    license_text = (ROOT / "LICENSE").read_text()
    assert "Apache License" in license_text
    assert "Version 2.0, January 2004" in license_text
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'license = "Apache-2.0"' in pyproject
    dockerfile = (ROOT / "docker/Dockerfile").read_text()
    assert "COPY pyproject.toml uv.lock README.md LICENSE ./" in dockerfile
