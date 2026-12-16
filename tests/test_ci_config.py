"""Ops and CI configuration: media headers, CI variable scope, Tailwind checksum updates."""

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _ci() -> dict:
    return yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text())


def _checksum_module():  # type: ignore[no-untyped-def]
    path = ROOT / "bin/update_checksums.py"
    spec = importlib.util.spec_from_file_location("update_checksums", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_media_served_with_nosniff_and_csp() -> None:
    caddy = (ROOT / "docker/Caddyfile").read_text()
    media = caddy.split("handle_path /media/*", 1)[1].split("}", 1)[0]
    assert "X-Content-Type-Options nosniff" in media
    assert "Content-Security-Policy \"default-src 'none'; img-src 'self'; sandbox\"" in media


def test_no_dead_dependency_scanning_include() -> None:
    includes = _ci()["include"]
    assert not any("Dependency-Scanning" in str(entry) for entry in includes)


def test_django_vars_scoped_to_uv_jobs() -> None:
    ci = _ci()
    django_vars = {"DJANGO_DEBUG", "SECRET_KEY", "DATABASE_URL", "CACHE_URL"}
    assert not django_vars & set(ci["variables"])
    assert django_vars <= set(ci[".uv"]["variables"])


DOCKERFILE = """FROM alpine AS css
ARG TAILWIND_VERSION=4.3.5
# From the release's sha256sums.txt; update together with TAILWIND_VERSION.
ARG TAILWIND_SHA256_X64=aaaa
ARG TAILWIND_SHA256_ARM64=bbbb
RUN echo hi
"""
SUMS = "".join(
    f"{digit * 64}  ./tailwindcss-linux-{arch}\n"
    for digit, arch in (("1", "x64"), ("2", "arm64"), ("3", "x64-musl"))
)


def test_tailwind_checksum_update() -> None:
    mod = _checksum_module()
    out = mod.update(DOCKERFILE, SUMS, mod.TARGETS["tailwind"], "4.3.5")
    assert "ARG TAILWIND_SHA256_X64=" + "1" * 64 in out
    assert "ARG TAILWIND_SHA256_ARM64=" + "2" * 64 in out
    rest = [line for line in out.splitlines() if "SHA256" not in line]
    assert rest == [line for line in DOCKERFILE.splitlines() if "SHA256" not in line]
    with pytest.raises(SystemExit):
        mod.update(DOCKERFILE, SUMS.splitlines()[0] + "\n", mod.TARGETS["tailwind"], "4.3.5")


def test_tailwind_version_read_from_dockerfile() -> None:
    assert _checksum_module().version(DOCKERFILE, "TAILWIND_VERSION") == "4.3.5"


def test_renovate_runs_checksum_update() -> None:
    config = json.loads((ROOT / "renovate.json").read_text())
    rules = [
        r
        for r in config["packageRules"]
        if "tailwindlabs/tailwindcss" in r.get("matchDepNames", [])
    ]
    assert rules, "no Renovate rule for the Tailwind CLI"
    tasks = rules[0]["postUpgradeTasks"]
    assert any(
        re.search(r"python3 bin/update_checksums\.py tailwind$", c) for c in tasks["commands"]
    )
    assert tasks["fileFilters"] == ["docker/Dockerfile"]


RESTIC_DOCKERFILE = """FROM postgres:19-alpine
ARG RESTIC_VERSION=0.21.0
ARG RESTIC_SHA256_AMD64=aaaa
ARG RESTIC_SHA256_ARM64=bbbb
"""


def test_restic_checksums_updated() -> None:
    mod = _checksum_module()
    sums = "".join(
        f"{d * 64}  restic_0.21.0_linux_{arch}.bz2\n"
        for d, arch in (("4", "amd64"), ("5", "arm64"), ("6", "386"))
    )
    target = mod.TARGETS["restic"]
    assert mod.version(RESTIC_DOCKERFILE, target.version_arg) == "0.21.0"
    out = mod.update(RESTIC_DOCKERFILE, sums, target, "0.21.0")
    assert "ARG RESTIC_SHA256_AMD64=" + "4" * 64 in out
    assert "ARG RESTIC_SHA256_ARM64=" + "5" * 64 in out


def test_renovate_runs_checksum_script_for_restic() -> None:
    config = json.loads((ROOT / "renovate.json").read_text())
    rules = [r for r in config["packageRules"] if "restic/restic" in r.get("matchDepNames", [])]
    assert rules, "no Renovate rule for restic"
    tasks = rules[0]["postUpgradeTasks"]
    assert tasks["commands"] == ["python3 bin/update_checksums.py restic"]
    assert tasks["fileFilters"] == ["docker/backup/Dockerfile"]


def test_backup_image_built_and_scanned() -> None:
    ci = _ci()
    build = ci["build-backup-image"]
    script = "\n".join(build["script"])
    assert "-f docker/backup/Dockerfile" in script and script.rstrip().endswith("docker/backup")
    assert "$CI_REGISTRY_IMAGE/backup:$CI_COMMIT_SHA" in script
    scan = ci["trivy-backup"]
    assert scan["needs"] == ["build-backup-image"]
    assert scan["script"] == [
        line.replace("$CI_REGISTRY_IMAGE:", "$CI_REGISTRY_IMAGE/backup:")
        for line in ci["trivy"]["script"]
    ]


def test_non_uv_jobs_using_selftest_have_database_url() -> None:
    ci = _ci()
    for name, job in ci.items():
        if not isinstance(job, dict) or "script" not in job or job.get("extends") == ".uv":
            continue
        if any("selftest.sh" in line for line in job["script"]):
            assert "DATABASE_URL" in job.get("variables", {}), name


def test_backup_image_takes_restic_from_release_and_upgrades_packages() -> None:
    """Alpine's restic is built with an old Go; the release binary is current (Trivy)."""
    text = (ROOT / "docker/backup/Dockerfile").read_text()
    assert "apk add --no-cache restic" not in text
    assert "ARG RESTIC_VERSION=" in text
    assert "sha256sum -c" in text
    assert "apk upgrade --no-cache" in text
    # gosu ships with the postgres image (built with an old Go); our entrypoint never uses it.
    assert "rm /usr/local/bin/gosu" in text
    renovate = json.loads((ROOT / "renovate.json").read_text())
    managers = renovate["customManagers"]
    assert any(m.get("depNameTemplate") == "restic/restic" for m in managers)


def test_caddy_trusts_configured_proxies() -> None:
    caddyfile = (ROOT / "docker/Caddyfile").read_text()
    assert "trusted_proxies static {$FRONT_PROXY_CIDRS:127.0.0.1/32}" in caddyfile
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    assert "FRONT_PROXY_CIDRS" in compose["services"]["caddy"]["environment"]


CHECK_STAGES = {"lint", "typecheck", "test", "security"}
TEMPLATE_JOBS = {"semgrep-sast": "test", "secret_detection": "test"}


def _skips_main(job: dict) -> bool:
    for rule in job.get("rules", []):
        if rule.get("if", "").replace(" ", "") == "$CI_COMMIT_BRANCH==$CI_DEFAULT_BRANCH":
            return rule.get("when") == "never"
    return False


def test_lint_and_test_skipped_on_main() -> None:
    """Fast-forward merges: main gets exactly the commit its MR pipeline already checked."""
    ci = _ci()
    checks = [
        (name, job)
        for name, job in ci.items()
        if isinstance(job, dict) and job.get("stage") in CHECK_STAGES and not name.startswith(".")
    ]
    assert {n for n, _ in checks} >= {"ruff", "mypy", "pytest", "pip-audit", "gitleaks"}
    for name, job in checks:
        assert _skips_main(job), name
    for name in TEMPLATE_JOBS:
        assert _skips_main(ci[name]), name


def _script(job: str) -> str:
    return "\n".join(_ci()[job]["script"])


def test_main_reuses_mr_image() -> None:
    script = _script("build-image")
    assert 'docker buildx imagetools inspect "$CI_REGISTRY_IMAGE:$CI_COMMIT_SHA"' in script
    retag = script.split("docker buildx imagetools create")[1].split("exit 0")[0]
    assert '-t "$CI_REGISTRY_IMAGE:latest"' in retag
    assert retag.rstrip().endswith('"$CI_REGISTRY_IMAGE:$CI_COMMIT_SHA"')
    assert 'imagetools inspect "$CI_REGISTRY_IMAGE/backup:$CI_COMMIT_SHA"' in _script(
        "build-backup-image"
    )


def test_main_build_falls_back_to_full_build() -> None:
    for job in ("build-image", "build-backup-image"):
        script = _script(job)
        assert "docker buildx build" in script
        assert script.index("imagetools inspect") < script.index("docker buildx build"), job


def test_backup_skips_thumbnail_cache() -> None:
    assert '--exclude "$MEDIA_DIR/thumbs"' in (ROOT / "docker/backup/backup.sh").read_text()


def test_main_retag_refreshes_ref_tag_and_says_so() -> None:
    script = _script("build-image")
    assert '-t "$CI_REGISTRY_IMAGE:$CI_COMMIT_REF_SLUG"' in script.split("imagetools create")[1]
    assert 'echo "Reusing' in _script("build-backup-image")


def test_template_overrides_keep_disable_switches() -> None:
    ci = _ci()
    sast = str(ci["semgrep-sast"]["rules"])
    assert "$SAST_DISABLED" in sast
    assert "exists" in sast
    assert "$SECRET_DETECTION_DISABLED" in str(ci["secret_detection"]["rules"])


def test_pytest_job_has_bash_for_backup_script_tests() -> None:
    # tests/test_backup_dburl.py runs docker/backup/dburl.sh with bash; Alpine lacks it.
    ci = _ci()
    steps = ci["pytest"].get("before_script", ci[".uv"]["before_script"])
    assert "apk add --no-cache bash" in steps


def test_backup_selftest_uses_the_backup_image_restic_version() -> None:
    # An exact apk pin (restic=X-rN) breaks whenever Alpine rebuilds the package.
    dockerfile = (ROOT / "docker/backup/Dockerfile").read_text()
    match = re.search(r"^ARG RESTIC_VERSION=(\S+)$", dockerfile, re.M)
    assert match
    job = _ci()["backup-selftest"]
    assert job["variables"]["RESTIC_VERSION"] == match.group(1)
    assert 'apk add --no-cache "restic~${RESTIC_VERSION}"' in job["before_script"]
    config = json.loads((ROOT / "renovate.json").read_text())
    managers = [m for m in config["customManagers"] if m["depNameTemplate"] == "restic/restic"]
    patterns = [p for m in managers for p in m["managerFilePatterns"]]
    assert "/^\\.gitlab-ci\\.yml$/" in patterns


def test_production_deploy_job_script_and_runbook() -> None:
    import shutil
    import subprocess

    ci = _ci()
    job = ci["deploy-production"]
    assert set(job.get("needs", [])) >= {
        "build-image",
        "trivy",
        "build-backup-image",
        "trivy-backup",
    }
    assert job.get("resource_group") == "production"
    assert job.get("environment", {}).get("name") == "production"
    assert job.get("environment", {}).get("url") == "https://thelist.video"
    assert any("deploy/production.sh" in line for line in job["script"])

    script_path = ROOT / "deploy" / "production.sh"
    assert script_path.is_file()
    sh = shutil.which("sh") or "/bin/sh"
    syntax = subprocess.run([sh, "-n", str(script_path)], capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr

    src = script_path.read_text(encoding="utf-8")
    assert "StrictHostKeyChecking=yes" in src
    assert "StrictHostKeyChecking=no" not in src
    assert "--password-stdin" in src
    assert "docker logout" in src
    assert "--no-build" in src
    # Every service's image is refreshed, not only ours: postgres, valkey and caddy use
    # floating tags that upstream rebuilds with security fixes.
    assert "docker compose pull --quiet\n" in src
    assert "pull --quiet app backup" not in src
    assert "--wait" in src
    assert "compose.override.yaml" in src
    assert "/readyz" in src
    # GitLab UI file variables strip the trailing newline; OpenSSH requires LF + trailing newline.
    assert "tr -d '\\r'" in src
    assert "printf '\\n' >> \"$KEY_FILE\"" in src
    # Single-file bind mount (./docker/Caddyfile:/etc/caddy/Caddyfile:ro): tar -xf replaces the
    # host inode, so a running caddy container must be recreated when its mounted copy differs.
    assert "--force-recreate --no-deps --wait caddy" in src

    doc = (ROOT / "docs" / "ops" / "production.md").read_text(encoding="utf-8")
    for required in (
        "FRONT_PROXY_CIDRS",
        "DEPLOY_SSH_KEY",
        "DEPLOY_SSH_KNOWN_HOSTS",
        "compose.override.yaml.prev",
    ):
        assert required in doc
