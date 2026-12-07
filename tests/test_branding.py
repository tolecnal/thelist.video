"""The site is thelist.video. Plans and the spec under docs/superpowers/ are history."""

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLD = "thelist" + ".movie"  # split so this file doesn't match itself
HISTORY = "docs/superpowers/"
SKIP_DIRS = {"__pycache__", "node_modules", "staticfiles", "media"}


def _project_files() -> list[str]:
    """Tracked files via git; without git (the CI image has none), the checked-out tree."""
    git = shutil.which("git")
    if git and (ROOT / ".git").exists():
        out = subprocess.run(
            [git, "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
        names = out.splitlines()
    else:
        names = []
        for directory, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
            rel = Path(directory).relative_to(ROOT)
            names += [(rel / f).as_posix() for f in files if f != ".env"]
    return [n for n in names if not n.startswith(HISTORY)]


def test_no_old_domain_outside_history() -> None:
    offending = []
    for name in _project_files():
        try:
            text = (ROOT / name).read_text()
        except UnicodeDecodeError, FileNotFoundError, IsADirectoryError:
            continue
        if OLD in text:
            offending.append(name)
    assert not offending, f"{OLD} still in: {offending}"


def test_guard_works_without_git(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The CI image has no git: the guard must still see the project's files."""
    monkeypatch.setenv("PATH", "")
    names = _project_files()
    assert "src/thelist/settings.py" in names
    assert ".gitlab-ci.yml" in names
    assert not any(n.startswith((".venv/", ".git/", HISTORY)) for n in names)
