"""The site is thelist.video. Plans and the spec under docs/superpowers/ are history."""

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD = "thelist" + ".movie"  # split so this file doesn't match itself


def test_no_old_domain_outside_history() -> None:
    files = subprocess.run(
        [shutil.which("git") or "git", "ls-files"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    offending = []
    for name in files:
        if name.startswith("docs/superpowers/"):
            continue
        try:
            text = (ROOT / name).read_text()
        except UnicodeDecodeError, FileNotFoundError:
            continue
        if OLD in text:
            offending.append(name)
    assert not offending, f"{OLD} still in: {offending}"
