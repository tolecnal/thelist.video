"""Apply migrations while holding a Postgres advisory lock.

Several containers may start at once; only one migrates at a time, the others
wait for the lock and then find nothing left to apply.
"""

import time
from argparse import ArgumentParser
from typing import Any

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

MIGRATE_LOCK_ID = 7_301_042


class Command(BaseCommand):
    help = "Run migrate under a Postgres advisory lock."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--timeout", type=float, default=300.0)

    def handle(self, *args: Any, timeout: float, **options: Any) -> None:
        deadline = time.monotonic() + timeout
        with connection.cursor() as cursor:
            while True:
                cursor.execute("SELECT pg_try_advisory_lock(%s)", [MIGRATE_LOCK_ID])
                row = cursor.fetchone()
                if row and row[0]:
                    break
                if time.monotonic() >= deadline:
                    raise CommandError("could not acquire migration lock")
                self.stdout.write("Waiting for migration lock...")
                time.sleep(1)
            try:
                call_command("migrate", interactive=False)
            finally:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [MIGRATE_LOCK_ID])
