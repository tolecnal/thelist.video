#!/usr/bin/env python3
"""Print TMDB's watch-provider countries as JSON ({code: English name}, sorted by code).

Run where Django settings and the TMDB token are available, e.g. in the app container:

    docker compose exec -T app python - < bin/update_watch_regions.py > /tmp/watch_regions.json \
        && mv /tmp/watch_regions.json src/thelist/catalog/data/watch_regions.json

Goes through TmdbClient (budget, circuit breaker). Never prints the token.
"""

import json
import logging
import os
import re
import sys

logging.disable(logging.CRITICAL)  # keep stdout pure JSON
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "thelist.settings")

import django  # noqa: E402

django.setup()

from thelist.catalog import tmdb  # noqa: E402

CODE = re.compile(r"^[A-Z]{2}$")

data = tmdb.get_client(interactive=False)._json(
    "/3/watch/providers/regions", "/3/watch/providers/regions", {}
)
regions = {
    r["iso_3166_1"]: r["english_name"].strip()
    for r in data.get("results", [])
    if isinstance(r, dict)
    and isinstance(r.get("iso_3166_1"), str)
    and CODE.match(r["iso_3166_1"])
    and isinstance(r.get("english_name"), str)
    and r["english_name"].strip()
}
if len(regions) < 50:
    sys.exit(f"Only {len(regions)} regions from TMDB; refusing to write a short list.")
json.dump(dict(sorted(regions.items())), sys.stdout, ensure_ascii=False, indent=1)
sys.stdout.write("\n")
