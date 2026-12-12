"""Per-person profiles on disk: watchlist, settings and the last lookup results.

Layout under the data directory::

    profiles.json                 [{"id": "anna", "name": "Anna"}, ...]
    cache.json                    availability cache shared by all profiles
    profiles/<id>/watchlist.csv   Letterboxd-format watchlist
    profiles/<id>/settings.json   subscriptions, language, Letterboxd user, ...
    profiles/<id>/results.json    availability per film from the last refresh
    profiles/<id>/auth.json       salted password hash of the profile
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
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
MIN_PASSWORD = 4
# PBKDF2 rounds: about half a second per login on a Pi Zero, a few ms on a desktop.
PBKDF2_ROUNDS = 60_000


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


def hash_password(password: str, rounds: int = PBKDF2_ROUNDS) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    return f"pbkdf2_sha256${rounds}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, rounds, salt, digest = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(check.hex(), digest)


def check_new_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise ProfileError(f"The password needs at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise ProfileError("That password is too long.")
    return password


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

    @property
    def auth_path(self) -> Path:
        return self.dir / "auth.json"

    # password
    def password_hash(self) -> str:
        data = _read_json(self.auth_path, {})
        return data.get("password", "") if isinstance(data, dict) else ""

    def has_password(self) -> bool:
        return bool(self.password_hash())

    def check_password(self, password: str) -> bool:
        stored = self.password_hash()
        return bool(stored) and verify_password(password, stored)

    def set_password(self, password: str) -> None:
        value = hash_password(check_new_password(password))
        with self.lock:
            _write_json(self.auth_path, {"password": value})
            try:
                os.chmod(self.auth_path, 0o600)
            except OSError:
                pass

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
        return [
            {
                "id": p["id"],
                "name": p.get("name") or p["id"],
                "has_password": self._profile(p).has_password(),
                "admin": bool(p.get("admin")),
            }
            for p in self._index()
        ]

    def _profile(self, entry: dict) -> Profile:
        pid = entry["id"]
        lock = self._profile_locks.setdefault(pid, threading.Lock())
        return Profile(pid, entry.get("name") or pid, self.data_dir / "profiles" / pid, lock)

    def get(self, profile_id: str) -> Profile:
        for entry in self._index():
            if entry["id"] == profile_id:
                return self._profile(entry)
        raise ProfileError("Unknown profile")

    def exists(self, profile_id: str) -> bool:
        return any(e["id"] == profile_id for e in self._index())

    def all(self) -> list[Profile]:
        return [self._profile(e) for e in self._index()]

    def find(self, name_or_id: str) -> Profile:
        """A profile by id or (case-insensitive) name, for the command line."""
        for entry in self._index():
            if name_or_id in (entry["id"],) or entry.get("name", "").casefold() == name_or_id.casefold():
                return self._profile(entry)
        raise ProfileError("Unknown profile")

    # ------------------------------------------------------------- admin
    def is_admin(self, profile_id: str) -> bool:
        return any(e["id"] == profile_id and e.get("admin") for e in self._index())

    def ensure_admin(self) -> None:
        """There is always an admin: if none is left, the oldest profile becomes one."""
        with self._lock:
            index = self._index()
            if index and not any(e.get("admin") for e in index):
                index[0]["admin"] = True
                _write_json(self.index_path, index)

    def set_admin(self, profile_id: str, admin: bool) -> None:
        with self._lock:
            index = self._index()
            entry = next((e for e in index if e["id"] == profile_id), None)
            if entry is None:
                raise ProfileError("Unknown profile")
            if not admin and entry.get("admin") and sum(1 for e in index if e.get("admin")) == 1:
                raise ProfileError("There must be at least one admin.")
            if admin:
                entry["admin"] = True
            else:
                entry.pop("admin", None)
            _write_json(self.index_path, index)

    def rename(self, profile_id: str, name: str) -> None:
        name = " ".join(str(name).split())[:40]
        if not name:
            raise ProfileError("Name required")
        with self._lock:
            index = self._index()
            entry = next((e for e in index if e["id"] == profile_id), None)
            if entry is None:
                raise ProfileError("Unknown profile")
            if any(e["id"] != profile_id and e.get("name", "").casefold() == name.casefold() for e in index):
                raise ProfileError("A profile with this name already exists")
            entry["name"] = name
            _write_json(self.index_path, index)

    def delete(self, profile_id: str) -> None:
        """Remove a profile and everything stored for it (watchlist, settings, results, password)."""
        with self._lock:
            index = self._index()
            entry = next((p for p in index if p["id"] == profile_id), None)
            if entry is None:
                raise ProfileError("Unknown profile")
            profile = self._profile(entry)
            _write_json(self.index_path, [p for p in index if p["id"] != profile_id])  # gone from the list first
            with profile.lock:
                shutil.rmtree(profile.dir, ignore_errors=True)
            self._profile_locks.pop(profile_id, None)
        self.ensure_admin()

    def create(self, name: str, password: str) -> Profile:
        name = " ".join(name.split())[:40]
        if not name:
            raise ProfileError("Name required")
        check_new_password(password)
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
            if not index:
                entry["admin"] = True  # the first profile manages the others
            profile = self._profile(entry)
            if profile.dir.exists():  # left over from a deleted profile with the same id
                shutil.rmtree(profile.dir)
            profile.dir.mkdir(parents=True, exist_ok=True)
            profile.set_password(password)  # before the profile becomes visible
            index.append(entry)
            _write_json(self.index_path, index)
        return profile
