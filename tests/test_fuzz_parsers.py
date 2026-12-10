"""Deterministic smoke and adversarial tests for the Atheris parser fuzz harness."""

import random
import time
from pathlib import Path

from fuzz import fuzz_parsers

ROOT = Path(__file__).resolve().parents[1]

ADVERSARIAL_CORPUS: list[bytes] = [
    b"",
    b"\x00" * 64,
    b"\xff\xfe\xfd\x80\x81",
    b"title,year,tmdb_id\n=CMD|' /C calc'!A0,1999,603\n",
    b"a" + (b" " * 20_000) + b"(1999)x",
    b"/accounts/password/reset/key/1a-very-secret-token/?apikey=secret123",
    b"9" * 5000,
    b"-1",
    b"0",
    b"\x89PNG\r\n\x1a\n" + b"\x00" * 32,
    b"RIFF\x10\x00\x00\x00WEBP" + b"\xff" * 24,
    b"\xff\xd8\xff\xe0" + b"\x00" * 24,
]


def test_fuzz_harness_handles_adversarial_corpus_fast() -> None:
    t0 = time.monotonic()
    for payload in ADVERSARIAL_CORPUS:
        fuzz_parsers.fuzz_one_input(payload)
    assert time.monotonic() - t0 < 2.0


def test_fuzz_harness_handles_seeded_random_inputs() -> None:
    rng = random.Random(20261210)  # noqa: S311  # deterministic fuzz corpus, not crypto
    for _ in range(200):
        size = rng.randint(0, 512)
        fuzz_parsers.fuzz_one_input(rng.randbytes(size))


def test_fuzz_harness_declares_atheris_and_excluded_from_docker_context() -> None:
    source = (ROOT / "fuzz" / "fuzz_parsers.py").read_text(encoding="utf-8")
    assert "import atheris" in source
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "fuzz" in dockerignore
