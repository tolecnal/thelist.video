"""The compose network must sit inside the proxies we trust for X-Forwarded-For."""

import ipaddress
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRUSTED = "127.0.0.1/32,172.16.0.0/12"  # settings.TRUSTED_PROXY_CIDRS default


def test_compose_network_subnet_is_pinned_inside_trusted_default() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    configs = compose["networks"]["default"]["ipam"]["config"]
    subnet = ipaddress.ip_network(configs[0]["subnet"])
    trusted = [ipaddress.ip_network(c) for c in DEFAULT_TRUSTED.split(",")]
    assert any(subnet.subnet_of(t) for t in trusted)  # type: ignore[arg-type]
