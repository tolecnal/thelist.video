#!/usr/bin/env python
import os
import sys
from pathlib import Path


def main() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "thelist.settings")
    # Local development convenience: load ./.env if present (never overrides real env vars).
    env_file = Path(__file__).resolve().parent / ".env"
    if env_file.exists():
        import environ

        environ.Env.read_env(env_file)
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
