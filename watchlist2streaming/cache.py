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
        self._data: dict[str, dict] = {}
        if self.path.exists():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._data = {}

    def get(self, key: str) -> Availability | None:
        with self._lock:
            item = self._data.get(key)
        if not item or time.time() - item.get("t", 0) > self.ttl:
            return None
        try:
            return Availability.from_dict(item["data"])
        except (KeyError, TypeError):
            return None

    def set(self, key: str, value: Availability) -> None:
        with self._lock:
            self._data[key] = {"t": time.time(), "data": value.to_dict()}

    def save(self) -> None:
        with self._lock:
            payload = json.dumps(self._data, ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(self.path)
