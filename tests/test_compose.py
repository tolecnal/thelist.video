"""The compose network must sit inside the proxies we trust for X-Forwarded-For."""

import ipaddress
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRUSTED = "127.0.0.1/32,172.31.250.0/24"  # settings.TRUSTED_PROXY_CIDRS default


def test_compose_network_subnet_is_pinned_inside_trusted_default() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    configs = compose["networks"]["default"]["ipam"]["config"]
    subnet = ipaddress.ip_network(configs[0]["subnet"])
    trusted = [ipaddress.ip_network(c) for c in DEFAULT_TRUSTED.split(",")]
    assert any(subnet.subnet_of(t) for t in trusted)  # type: ignore[arg-type]


def test_compose_isolates_backup_and_app_secrets_and_networks() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    services = compose["services"]
    # Backup must not mount the shared .env containing app/OAuth/encryption secrets.
    assert "env_file" not in services["backup"]
    assert set(services["backup"]["environment"]) >= {
        "DATABASE_URL",
        "RESTIC_REPOSITORY",
        "RESTIC_PASSWORD",
    }
    # App and worker must explicitly blank out backup credentials.
    for svc in ("app", "worker"):
        for var in (
            "RESTIC_REPOSITORY",
            "RESTIC_PASSWORD",
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
        ):
            assert services[svc]["environment"][var] == ""
    # Caddy cannot reach valkey or postgres; backup cannot reach valkey.
    assert services["caddy"]["networks"] == ["default"]
    assert services["valkey"]["networks"] == ["cache"]
    assert services["postgres"]["networks"] == ["db"]
    assert "cache" not in services["backup"]["networks"]
    assert compose["networks"]["db"]["internal"] is True
    assert compose["networks"]["cache"]["internal"] is True


def test_compose_runtime_hardening_and_single_app_build() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    services = compose["services"]

    # Every service drops all capabilities by default and disallows privilege escalation.
    for name, svc in services.items():
        assert "ALL" in svc.get("cap_drop", []), name
        assert "no-new-privileges:true" in svc.get("security_opt", []), name
        assert svc.get("pids_limit", 0) > 0, name

    # Internet-facing / stateless runtime containers mount their root filesystem read-only.
    for name in ("app", "worker", "valkey", "caddy"):
        assert services[name].get("read_only") is True, name

    # App and worker share one build (app builds; worker reuses the image) and use tini (init).
    assert "build" in services["app"]
    assert "build" not in services["worker"]
    assert services["app"]["init"] is True
    assert services["worker"]["init"] is True
    assert services["worker"].get("healthcheck", {}).get("disable") is not True
    assert "test" in services["worker"].get("healthcheck", {})


def _services() -> dict:  # type: ignore[type-arg]
    return yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]  # type: ignore[no-any-return]


def test_valkey_is_a_bounded_cache_that_never_snapshots() -> None:
    # A snapshot into the small read-only tmpfs would fail once the data outgrew it, and
    # stop-writes-on-bgsave-error would then refuse every write.
    command = " ".join(_services()["valkey"]["command"])
    for flag in ('--save ""', "--appendonly no", "--maxmemory ", "--maxmemory-policy volatile-lru"):
        assert flag in command, flag


def test_worker_healthcheck_proves_the_worker_is_alive() -> None:
    # Reaching the database proves nothing about the worker; its heartbeat does.
    test = " ".join(_services()["worker"]["healthcheck"]["test"])
    assert "procrastinate_workers" in test
    assert "last_heartbeat" in test


BACKEND_VARS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_DEFAULT_REGION",
    "B2_ACCOUNT_ID",
    "B2_ACCOUNT_KEY",
    "AZURE_ACCOUNT_NAME",
    "AZURE_ACCOUNT_KEY",
    "AZURE_ACCOUNT_SAS",
)


def test_every_restic_backend_variable_reaches_backup_only() -> None:
    services = _services()
    for var in BACKEND_VARS:
        assert var in services["backup"]["environment"], var
        for svc in ("app", "worker"):
            assert services[svc]["environment"].get(var) == "", (svc, var)
    # write_env passes on only what compose can deliver (GOOGLE_* would also catch the
    # app's OAuth client settings, and restic's GCS backend needs a mounted key file).
    entrypoint = (ROOT / "docker" / "backup" / "entrypoint.sh").read_text()
    assert "GOOGLE_" not in entrypoint


def test_backup_can_restore_non_root_media_and_restore_is_transactional() -> None:
    services = _services()
    assert "FOWNER" in services["backup"]["cap_add"]
    restore = (ROOT / "docker" / "backup" / "restore.sh").read_text()
    assert "--single-transaction" in restore
    assert "--no-privileges" in restore


def test_valkey_healthcheck_verifies_pong() -> None:
    test = " ".join(_services()["valkey"]["healthcheck"]["test"])
    assert "PONG" in test


def test_caddy_has_healthcheck_and_worker_supports_database_url_file() -> None:
    services = _services()
    assert "healthcheck" in services["caddy"]
    worker_hc = " ".join(services["worker"]["healthcheck"]["test"])
    assert "DATABASE_URL_FILE" in worker_hc


def test_every_service_rotates_its_logs() -> None:
    """Docker's default json-file log grows without limit and fills the host's disk."""
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    for name, service in compose["services"].items():
        logging = service.get("logging") or {}
        assert logging.get("driver") == "local", name
        assert logging.get("options", {}).get("max-size"), name
        assert logging.get("options", {}).get("max-file"), name


def test_caddy_published_ports_can_be_narrowed() -> None:
    """Published ports bypass ufw: production narrows them to the front proxy's interface."""
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    assert compose["services"]["caddy"]["ports"] == [
        "${CADDY_HTTP_PUBLISH:-80:80}",
        "${CADDY_HTTPS_PUBLISH:-443:443}",
    ]
    example = (ROOT / ".env.example").read_text()
    runbook = (ROOT / "docs" / "ops" / "production.md").read_text()
    for name in ("CADDY_HTTP_PUBLISH", "CADDY_HTTPS_PUBLISH"):
        assert name in example and name in runbook
    assert "DOCKER-USER" in runbook  # ufw alone does not filter published ports
