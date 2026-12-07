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
