#!/usr/bin/env python3
"""Update the pinned release checksums in a Dockerfile to match its version ARG.

Usage: ``python3 bin/update_checksums.py tailwind|restic``

Renovate bumps the version ARG and runs this (postUpgradeTasks). If your Renovate does not
allow the command, the image build fails on the old checksum: run the script yourself and
commit the result.
"""

import re
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Target:
    dockerfile: Path
    version_arg: str
    sha_prefix: str
    sums_url: str  # {version} is filled in
    assets: dict[str, str]  # ARG suffix -> asset name in the sums file; may hold {version}


TARGETS = {
    "tailwind": Target(
        dockerfile=ROOT / "docker" / "Dockerfile",
        version_arg="TAILWIND_VERSION",
        sha_prefix="TAILWIND_SHA256_",
        sums_url="https://github.com/tailwindlabs/tailwindcss/releases/download/v{version}/sha256sums.txt",
        assets={"X64": "tailwindcss-linux-x64", "ARM64": "tailwindcss-linux-arm64"},
    ),
    "restic": Target(
        dockerfile=ROOT / "docker" / "backup" / "Dockerfile",
        version_arg="RESTIC_VERSION",
        sha_prefix="RESTIC_SHA256_",
        sums_url="https://github.com/restic/restic/releases/download/v{version}/SHA256SUMS",
        assets={
            "AMD64": "restic_{version}_linux_amd64.bz2",
            "ARM64": "restic_{version}_linux_arm64.bz2",
        },
    ),
}


def version(dockerfile: str, arg: str) -> str:
    match = re.search(rf"^ARG {arg}=(\S+)$", dockerfile, re.MULTILINE)
    if not match:
        sys.exit(f"{arg} not found in the Dockerfile")
    return match.group(1)


def update(dockerfile: str, sums_text: str, target: Target, version: str) -> str:
    """Return ``dockerfile`` with every checksum ARG of ``target`` set from ``sums_text``."""
    sums: dict[str, str] = {}
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            sums[parts[1].removeprefix("./").removeprefix("*")] = parts[0]
    for suffix, template in target.assets.items():
        asset = template.format(version=version)
        if asset not in sums:
            sys.exit(f"{asset} missing from the release's checksums")
        arg = f"{target.sha_prefix}{suffix}"
        dockerfile, n = re.subn(
            rf"^ARG {arg}=\S*$", f"ARG {arg}={sums[asset]}", dockerfile, flags=re.MULTILINE
        )
        if n != 1:
            sys.exit(f"{arg} not found in the Dockerfile")
    return dockerfile


def main(argv: list[str]) -> None:
    if len(argv) != 1 or argv[0] not in TARGETS:
        sys.exit(f"usage: update_checksums.py {'|'.join(TARGETS)}")
    target = TARGETS[argv[0]]
    text = target.dockerfile.read_text()
    current = version(text, target.version_arg)
    url = target.sums_url.format(version=current)
    with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 (fixed https URL)
        sums = response.read().decode()
    target.dockerfile.write_text(update(text, sums, target, current))
    print(f"Updated {argv[0]} checksums from {url}")


if __name__ == "__main__":
    main(sys.argv[1:])
