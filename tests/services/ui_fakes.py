"""In-memory Redis stand-in for UI backend tests (sync surface used by UI)."""
from __future__ import annotations

import fnmatch


class FakeRedis:
    def __init__(self):
        self.hashes: dict[str, dict[str, str]] = {}
        self.kv: dict[str, str] = {}
        self.streams: list[tuple[str, dict]] = []
        self.xranges: dict[str, list] = {}
        self._client = self

    def hgetall(self, name: str) -> dict:
        return dict(self.hashes.get(name, {}))

    def hget(self, name: str, key: str):
        return self.hashes.get(name, {}).get(key)

    def hset(self, name: str, mapping: dict | None = None, key=None, value=None) -> int:
        target = self.hashes.setdefault(name, {})
        if mapping is not None:
            for k, v in mapping.items():
                target[str(k)] = v if isinstance(v, str) else str(v)
            return len(mapping)
        target[str(key)] = str(value)
        return 1

    def hlen(self, name: str) -> int:
        return len(self.hashes.get(name, {}))

    def get(self, name: str):
        return self.kv.get(name)

    def set(self, name: str, value: str) -> bool:
        self.kv[name] = value
        return True

    def publish(self, channel: str, message: str) -> int:
        self.streams.append((f"pubsub:{channel}", {"message": message}))
        return 1

    def xadd(self, stream: str, fields: dict, maxlen: int | None = None) -> str:
        self.streams.append((stream, dict(fields)))
        return "1-0"

    def xrevrange(self, name: str, max: str = "+", min: str = "-", count: int = 10):
        return list(self.xranges.get(name, []))[:count]

    def delete(self, *names: str) -> int:
        n = 0
        for name in names:
            if name in self.hashes:
                del self.hashes[name]
                n += 1
            if name in self.kv:
                del self.kv[name]
                n += 1
        return n

    def hdel(self, name: str, *fields: str) -> int:
        h = self.hashes.get(name, {})
        removed = 0
        for field in fields:
            if field in h:
                del h[field]
                removed += 1
        return removed

    def scan_iter(self, pattern: str = "*"):
        keys = list(self.hashes) + list(self.kv)
        return (k for k in keys if fnmatch.fnmatch(k, pattern))
