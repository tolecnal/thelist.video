"""Safe JSON serializer for Django's RedisCache (replaces pickle-based RedisSerializer).

All cache entries in thelist.video are JSON-compatible values (dicts, lists, strings,
numbers, booleans, None) or raw ints used with atomic incr/decr. Avoiding pickle removes
the deserialization RCE surface if Valkey is ever compromised or shared.
"""

import json
from typing import Any


class JsonRedisSerializer:
    def dumps(self, obj: Any) -> int | bytes:
        # Preserve Django RedisSerializer's integer fast-path so incr()/decr() stay atomic.
        if type(obj) is int:
            return obj
        return json.dumps(obj, separators=(",", ":")).encode("utf-8")

    def loads(self, data: bytes | str | int) -> Any:
        try:
            return int(data)
        except ValueError:
            pass
        raw = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)
        return json.loads(raw)
