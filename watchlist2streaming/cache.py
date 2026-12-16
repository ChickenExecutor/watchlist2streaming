"""A small JSON file cache so lookups are not repeated on every start."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .models import Availability

DEFAULT_TTL = 24 * 3600  # streaming catalogues change; refetch daily


class AvailabilityCache:
    def __init__(self, path: str | Path, ttl: float = DEFAULT_TTL) -> None:
        self.path = Path(path)
        self.ttl = ttl
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._data: dict[str, dict] = {}
        if self.path.exists():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._data = {}

    def get(self, key: str) -> Availability | None:
        with self._lock:
            item = self._data.get(key)
        return self._fresh(item)[0] if item else None

    def _fresh(self, item: dict) -> tuple[Availability | None, float]:
        stamp = item.get("t", 0)
        if time.time() - stamp > self.ttl:
            return None, stamp
        try:
            return Availability.from_dict(item["data"]), stamp
        except (KeyError, TypeError):
            return None, stamp

    def fresh_items(self, prefix: str = ""):
        """Yield (key, availability, time stored) for entries that have not expired."""
        with self._lock:
            items = [(k, v) for k, v in self._data.items() if k.startswith(prefix)]
        for key, item in items:
            value, stamp = self._fresh(item)
            if value is not None:
                yield key, value, stamp

    def set(self, key: str, value: Availability, stamp: float | None = None) -> None:
        """Store a result. `stamp` backdates it, e.g. for offers copied from an older lookup."""
        with self._lock:
            self._data[key] = {"t": time.time() if stamp is None else stamp, "data": value.to_compact_dict()}

    def save(self) -> None:
        with self._save_lock:  # two refreshes may save at once: one temp file at a time
            with self._lock:
                payload = json.dumps(self._data, ensure_ascii=False)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(self.path)
