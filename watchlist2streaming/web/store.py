"""Per-person profiles on disk: watchlist, settings and the last lookup results.

Layout under the data directory::

    profiles.json                 [{"id": "anna", "name": "Anna"}, ...]
    cache.json                    availability cache shared by all profiles
    profiles/<id>/watchlist.csv   Letterboxd-format watchlist
    profiles/<id>/settings.json   subscriptions, language, Letterboxd user, ...
    profiles/<id>/results.json    availability per film from the last refresh
    profiles/<id>/auth.json       salted password hash of the profile
    profiles/<id>/lists.json      the profile's other lists (Letterboxd lists, saved swipes, ...)
    profiles/<id>/lists/<id>.csv  their films, in the same CSV format as the watchlist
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

from ..letterboxd import to_csv
from ..models import Availability, WatchlistEntry
from ..settings import Settings
from ..watchlist import WatchlistError, parse_watchlist

PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_PROFILES = 20
MIN_PASSWORD = 4
# PBKDF2 rounds: about half a second per login on a Pi Zero, a few ms on a desktop.
PBKDF2_ROUNDS = 60_000

WATCHLIST_ID = "watchlist"
LIST_KINDS = ("letterboxd", "import", "swipe", "night")  # Letterboxd/imported lists, saved results
SAVED_KINDS = ("swipe", "night")
LIST_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,39}$")
MAX_LISTS = 20  # Letterboxd lists and imports
MAX_SAVED = 50  # saved swipe results and movie night matches
MAX_FILMS = 2000  # all lists of a profile together (a Pi Zero has to look them up)


class ProfileError(ValueError):
    pass


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:40] or "profile"


def _write_json(path: Path, data: object, compact: bool = False) -> None:
    """Write JSON. `compact` for big files: with an indent Python's slow encoder is used (10x slower)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")) if compact else json.dumps(
        data, ensure_ascii=False, indent=1)
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default: object) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


_PARSED: dict[str, tuple[tuple[int, int], object]] = {}  # path -> (mtime, size), parsed content
_PARSED_LOCK = threading.Lock()
_PARSED_MAX = 64


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _read_json_cached(path: Path, default: object) -> object:
    """`_read_json`, but a big file that did not change is not parsed again (callers must not modify it)."""
    stamp = _stamp(path)
    key = "json:" + str(path)
    with _PARSED_LOCK:
        hit = _PARSED.get(key)
    if stamp is not None and hit is not None and hit[0] == stamp:
        return hit[1]
    data = _read_json(path, default)
    if stamp is not None:
        with _PARSED_LOCK:
            if len(_PARSED) >= _PARSED_MAX:
                _PARSED.clear()
            _PARSED[key] = (stamp, data)
    return data


def _parse_watchlist_cached(path: Path) -> list:
    """A list's CSV parsed once per change of the file: the page reads it several times per request."""
    stamp = _stamp(path)
    key = "csv:" + str(path)
    with _PARSED_LOCK:
        hit = _PARSED.get(key)
    if stamp is not None and hit is not None and hit[0] == stamp:
        return list(hit[1])
    entries = parse_watchlist(path)
    if stamp is not None:
        with _PARSED_LOCK:
            if len(_PARSED) >= _PARSED_MAX:
                _PARSED.clear()
            _PARSED[key] = (stamp, tuple(entries))
    return entries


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

    # films
    def entries(self) -> list[WatchlistEntry]:
        """Every film on any of the profile's lists, once (the watchlist's comes first)."""
        seen: dict[str, WatchlistEntry] = {}
        for entries in self.entries_by_list().values():
            for entry in entries:
                seen.setdefault(entry.key, entry)
        return list(seen.values())

    def save_watchlist(self, raw: bytes) -> list[WatchlistEntry]:
        entries = parse_watchlist(raw)  # raises WatchlistError for other CSVs
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.watchlist_path.write_bytes(raw)
        return entries

    # lists: the watchlist plus Letterboxd lists, imported lists and saved results
    @property
    def lists_path(self) -> Path:
        return self.dir / "lists.json"

    def list_path(self, list_id: str) -> Path:
        if not LIST_ID_RE.match(list_id) or list_id == WATCHLIST_ID:
            raise ProfileError("Unknown list")
        return self.dir / "lists" / f"{list_id}.csv"

    _list_path = list_path

    def has_list(self, list_id: str) -> bool:
        return any(m["id"] == list_id for m in self.lists())

    def room_for(self, list_id: str) -> int:
        """How many films this list may hold, given the profile's other lists."""
        keys: set[str] = set()
        for other, others in self.entries_by_list().items():
            if other != list_id:
                keys.update(e.key for e in others)
        return max(0, MAX_FILMS - len(keys))

    def update_list_meta(self, list_id: str, **meta: object) -> None:
        with self.lock:
            stored = [m for m in _read_json(self.lists_path, []) if isinstance(m, dict)]
            for m in stored:
                if m.get("id") == list_id:
                    m.update({k: v for k, v in meta.items() if k not in ("id", "kind", "created", "count")})
            _write_json(self.lists_path, stored)

    def lists(self) -> list[dict]:
        """Every list's details, the watchlist first; each with the number of films."""
        stored = _read_json(self.lists_path, [])
        stored = [m for m in stored if isinstance(m, dict) and LIST_ID_RE.match(str(m.get("id", "")))]
        watchlist = {"id": WATCHLIST_ID, "kind": "watchlist", "count": len(self.watchlist_entries())}
        for meta in stored:
            meta["count"] = len(self.list_entries(meta["id"]))
        return [watchlist, *stored]

    def get_list(self, list_id: str) -> dict:
        for meta in self.lists():
            if meta["id"] == list_id:
                return meta
        raise ProfileError("Unknown list")

    def watchlist_entries(self) -> list[WatchlistEntry]:
        if not self.watchlist_path.exists():
            return []
        try:
            return _parse_watchlist_cached(self.watchlist_path)
        except WatchlistError:
            return []

    def list_entries(self, list_id: str) -> list[WatchlistEntry]:
        if list_id == WATCHLIST_ID:
            return self.watchlist_entries()
        if not LIST_ID_RE.match(list_id):
            return []
        path = self.list_path(list_id)
        if not path.exists():
            return []
        try:
            return _parse_watchlist_cached(path)
        except WatchlistError:
            return []

    def entries_by_list(self) -> dict[str, list[WatchlistEntry]]:
        return {meta["id"]: self.list_entries(meta["id"]) for meta in self.lists()}

    def _check_room(self, list_id: str, entries: list[WatchlistEntry]) -> None:
        keys = {e.key for e in entries}
        for other, others in self.entries_by_list().items():
            if other != list_id:
                keys.update(e.key for e in others)
        if len(keys) > MAX_FILMS:
            raise ProfileError(f"Too many films: a profile can hold {MAX_FILMS} films in all its lists.")

    def save_list(self, kind: str, entries: list[WatchlistEntry], list_id: str | None = None, **meta: object) -> dict:
        """Create a list (no id) or replace one's films and details. Returns its details."""
        if kind not in LIST_KINDS:
            raise ProfileError("Unknown list type")
        self._check_room(list_id or "", entries)
        now = datetime.now().isoformat(timespec="seconds")
        with self.lock:
            stored = [m for m in _read_json(self.lists_path, []) if isinstance(m, dict)]
            existing = next((m for m in stored if m.get("id") == list_id), None) if list_id else None
            if existing is None:
                limit, kinds = (MAX_SAVED, SAVED_KINDS) if kind in SAVED_KINDS else (MAX_LISTS, ("letterboxd", "import"))
                if sum(m.get("kind") in kinds for m in stored) >= limit:
                    raise ProfileError(f"A profile can keep at most {limit} lists of this kind.")
                if list_id is None or not LIST_ID_RE.match(list_id) or list_id == WATCHLIST_ID:
                    list_id = f"{kind[0]}-{secrets.token_hex(4)}"
                existing = {"id": list_id, "kind": kind, "created": now}
                stored.append(existing)
            elif existing.get("kind") != kind:
                raise ProfileError("Unknown list")
            existing.update({k: v for k, v in meta.items() if k not in ("id", "kind", "created", "count")})
            existing["updated"] = now
            path = self._list_path(existing["id"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(to_csv(entries), encoding="utf-8")
            _write_json(self.lists_path, stored)
        return {**existing, "count": len(entries)}

    def delete_lists(self, list_ids: set[str]) -> list[dict]:
        """Delete lists (not the watchlist); returns the details of the deleted ones."""
        with self.lock:
            stored = [m for m in _read_json(self.lists_path, []) if isinstance(m, dict)]
            gone = [m for m in stored if m.get("id") in list_ids]
            _write_json(self.lists_path, [m for m in stored if m not in gone])
            for meta in gone:
                self._list_path(str(meta["id"])).unlink(missing_ok=True)
        return gone

    # results
    def results(self) -> dict:
        data = _read_json_cached(self.results_path, {})
        return data if isinstance(data, dict) else {}

    def save_results(
        self, backend: str, language: str, results: dict[str, Availability], country: str = "DE"
    ) -> None:
        payload = {
            "backend": backend,
            "language": language,
            "country": country,
            "refreshed_at": datetime.now().isoformat(timespec="seconds"),
            "films": {key: a.to_compact_dict() for key, a in results.items()},
        }
        with self.lock:
            _write_json(self.results_path, payload, compact=True)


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
