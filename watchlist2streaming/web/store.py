"""Per-person profiles on disk: watchlist, settings and the last lookup results.

Layout under the data directory::

    profiles.json                 [{"id": "anna", "name": "Anna"}, ...]
    cache.json                    availability cache shared by all profiles
    profiles/<id>/watchlist.csv   Letterboxd-format watchlist
    profiles/<id>/settings.json   subscriptions, language, Letterboxd user, ...
    profiles/<id>/results.json    availability per film from the last refresh
"""

from __future__ import annotations

import json
import re
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..models import Availability, WatchlistEntry
from ..settings import Settings
from ..watchlist import WatchlistError, parse_watchlist

PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_PROFILES = 20


class ProfileError(ValueError):
    pass


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:40] or "profile"


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default: object) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


@dataclass
class Profile:
    id: str
    name: str
    dir: Path
    lock: threading.Lock

    @property
    def watchlist_path(self) -> Path:
        return self.dir / "watchlist.csv"

    @property
    def settings_path(self) -> Path:
        return self.dir / "settings.json"

    @property
    def results_path(self) -> Path:
        return self.dir / "results.json"

    # settings
    def settings(self) -> Settings:
        return Settings.load(self.settings_path)

    def save_settings(self, settings: Settings) -> None:
        with self.lock:
            settings.save(self.settings_path)

    # watchlist
    def entries(self) -> list[WatchlistEntry]:
        if not self.watchlist_path.exists():
            return []
        try:
            return parse_watchlist(self.watchlist_path)
        except WatchlistError:
            return []

    def save_watchlist(self, raw: bytes) -> list[WatchlistEntry]:
        entries = parse_watchlist(raw)  # raises WatchlistError for other CSVs
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.watchlist_path.write_bytes(raw)
        return entries

    # results
    def results(self) -> dict:
        data = _read_json(self.results_path, {})
        return data if isinstance(data, dict) else {}

    def save_results(self, backend: str, language: str, results: dict[str, Availability]) -> None:
        payload = {
            "backend": backend,
            "language": language,
            "refreshed_at": datetime.now().isoformat(timespec="seconds"),
            "films": {key: a.to_dict() for key, a in results.items()},
        }
        with self.lock:
            _write_json(self.results_path, payload)


class ProfileStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.index_path = self.data_dir / "profiles.json"
        self._lock = threading.Lock()
        self._profile_locks: dict[str, threading.Lock] = {}

    def _index(self) -> list[dict]:
        data = _read_json(self.index_path, [])
        return [p for p in data if isinstance(p, dict) and PROFILE_ID_RE.match(str(p.get("id", "")))]

    def list(self) -> list[dict]:
        return [{"id": p["id"], "name": p.get("name") or p["id"]} for p in self._index()]

    def _profile(self, entry: dict) -> Profile:
        pid = entry["id"]
        lock = self._profile_locks.setdefault(pid, threading.Lock())
        return Profile(pid, entry.get("name") or pid, self.data_dir / "profiles" / pid, lock)

    def get(self, profile_id: str) -> Profile:
        for entry in self._index():
            if entry["id"] == profile_id:
                return self._profile(entry)
        raise ProfileError("Unknown profile")

    def all(self) -> list[Profile]:
        return [self._profile(e) for e in self._index()]

    def create(self, name: str) -> Profile:
        name = " ".join(name.split())[:40]
        if not name:
            raise ProfileError("Name required")
        with self._lock:
            index = self._index()
            if len(index) >= MAX_PROFILES:
                raise ProfileError("Too many profiles")
            if any(p.get("name", "").casefold() == name.casefold() for p in index):
                raise ProfileError("A profile with this name already exists")
            base = slugify(name)
            pid, n = base, 2
            ids = {p["id"] for p in index}
            while pid in ids:
                pid, n = f"{base[:36]}-{n}", n + 1
            entry = {"id": pid, "name": name}
            index.append(entry)
            _write_json(self.index_path, index)
        profile = self._profile(entry)
        profile.dir.mkdir(parents=True, exist_ok=True)
        return profile
