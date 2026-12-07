#!/usr/bin/env python3
"""Update the Tailwind CLI checksums in docker/Dockerfile to match TAILWIND_VERSION.

Renovate bumps TAILWIND_VERSION and runs this (postUpgradeTasks). If your Renovate
does not allow the command, the image build fails on the old checksum: run
``python3 bin/update_tailwind_checksums.py`` and commit the result.
"""

import re
import sys
import urllib.request
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "docker" / "Dockerfile"
SUMS_URL = "https://github.com/tailwindlabs/tailwindcss/releases/download/v{version}/sha256sums.txt"
ARCHES = {"X64": "tailwindcss-linux-x64", "ARM64": "tailwindcss-linux-arm64"}


def version(dockerfile: str) -> str:
    match = re.search(r"^ARG TAILWIND_VERSION=(\S+)$", dockerfile, re.MULTILINE)
    if not match:
        sys.exit("TAILWIND_VERSION not found in the Dockerfile")
    return match.group(1)


def update(dockerfile: str, sums_text: str) -> str:
    """Return ``dockerfile`` with both TAILWIND_SHA256_* ARGs set from ``sums_text``."""
    sums: dict[str, str] = {}
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            sums[parts[1].removeprefix("./")] = parts[0]
    for arch, asset in ARCHES.items():
        if asset not in sums:
            sys.exit(f"{asset} missing from sha256sums.txt")
        dockerfile, n = re.subn(
            rf"^ARG TAILWIND_SHA256_{arch}=\S*$",
            f"ARG TAILWIND_SHA256_{arch}={sums[asset]}",
            dockerfile,
            flags=re.MULTILINE,
        )
        if n != 1:
            sys.exit(f"TAILWIND_SHA256_{arch} not found in the Dockerfile")
    return dockerfile


def main() -> None:
    text = DOCKERFILE.read_text()
    url = SUMS_URL.format(version=version(text))
    with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 (fixed https URL)
        sums = response.read().decode()
    DOCKERFILE.write_text(update(text, sums))
    print(f"Updated Tailwind checksums from {url}")


if __name__ == "__main__":
    main()
