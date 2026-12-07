from pathlib import Path

ENTRYPOINT = Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh"


def test_worker_migrates_before_starting() -> None:
    """Periodic jobs must not run against an old schema after a deploy."""
    text = ENTRYPOINT.read_text()
    worker = text[text.index("  worker)") : text.index(";;", text.index("  worker)"))]
    assert worker.index("migrate_locked") < worker.index("procrastinate worker")
