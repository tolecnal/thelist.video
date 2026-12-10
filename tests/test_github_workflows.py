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


def test_dependabot_covers_actions_uv_and_docker() -> None:
    dep = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    assert dep["version"] == 2
    ecosystems = {u["package-ecosystem"] for u in dep["updates"]}
    assert {"github-actions", "uv", "docker"} <= ecosystems
