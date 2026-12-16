"""A small JSON + static-file web server for the lightweight (Raspberry Pi) version.

Only the Python standard library and `requests` are needed. The browser does
the searching, filtering and paging, so the server mostly serves stored data
and runs refreshes in the background.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from urllib.parse import parse_qs, urlparse
from dataclasses import asdict
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import backends, letterboxd
from ..cache import AvailabilityCache
from ..countries import COUNTRIES
from ..i18n import LANGUAGES, RTL_LANGUAGES, STRINGS
from ..watchlist import WatchlistError
from ..ratings import RatingCache, film_url
from ..youtube import YouTubeError, YouTubeSource, channels_from_env
from .jobs import JobRunner, needs_refresh, wants_ratings
from .nights import NightError, NightStore
from ..grouping import group_provider
from ..models import canonical_provider
from .store import SAVED_KINDS, Profile, ProfileError, ProfileStore

log = logging.getLogger("watchlist2streaming.web")

STATIC_DIR = Path(__file__).parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
MAX_SAVED_FILMS = 2000
MAX_BODY = 2 * 1024 * 1024
MAX_EXPORT_ZIP = 40 * 1024 * 1024  # Letterboxd's data export (diary, reviews, lists, ...)  # watchlist CSVs are a few KB
COOKIE = "w2s_auth"
PROFILE_COOKIE_DAYS = 90
SETTABLE = {
    "subscriptions", "subscriptions_asked", "backend", "language", "letterboxd_user", "letterboxd_tos_ack", "page_size",
    "simplify_services", "show_ratings", "show_youtube", "country", "shown_languages",
}


SLOW_REQUEST = 1.0  # seconds: slower requests are logged
MIN_COMPRESS = 1024  # smaller bodies aren't worth it
_assets: dict[str, tuple[int, str, bytes, bytes]] = {}  # name -> (mtime, etag, raw, gzipped)
_assets_lock = threading.Lock()


def _asset(name: str, load) -> tuple[str, bytes, bytes]:
    """(etag, raw, gzipped) of a file that rarely changes, made once: the browser then gets 304s."""
    key = name
    mtime = (STATIC_DIR / name).stat().st_mtime_ns if name else 0
    with _assets_lock:
        cached = _assets.get(key)
        if cached and cached[0] == mtime:
            return cached[1:]
    raw = load()
    made = (mtime, '"' + hashlib.sha1(raw).hexdigest()[:24] + '"', raw, gzip.compress(raw, 9))
    with _assets_lock:
        _assets[key] = made
    return made[1:]


class Throttle:
    """Slows down password guessing: after MAX_FAILURES wrong passwords within
    WINDOW seconds, further attempts for that key are refused for a while."""

    MAX_FAILURES = 10
    WINDOW = 15 * 60

    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> int:
        """Seconds until the next attempt is allowed (0 = now)."""
        now = time.time()
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if now - t < self.WINDOW]
            self._failures[key] = recent
            if len(recent) < self.MAX_FAILURES:
                return 0
            return int(self.WINDOW - (now - recent[0])) + 1

    def fail(self, key: str) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(time.time())
        time.sleep(1)  # also slows down guessing in between

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def load_secret(path: Path) -> bytes:
    """A random key, created once per installation, that signs login cookies."""
    try:
        return bytes.fromhex(path.read_text().strip())
    except (OSError, ValueError):
        path.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_bytes(32)
        path.write_text(key.hex())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return key


class App:
    """Everything the request handler needs, so tests can build one without a socket."""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        password: str = "",
        tmdb_key: str = "",
        jobs: JobRunner | None = None,
        make_backend=None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.store = ProfileStore(self.data_dir)
        self.secret = load_secret(self.data_dir / "secret.key")
        self.throttle = Throttle()
        self.password = password
        self.tmdb_key = tmdb_key
        self._view_cache: dict[str, dict] = {}
        self._view_locks: dict[str, threading.Lock] = {}
        self._view_lock = threading.Lock()
        self.jobs = jobs or JobRunner(
            self.store,
            AvailabilityCache(self.data_dir / "cache.json"),
            make_backend or backends.make_backend,
            tmdb_key=tmdb_key,
            ratings=RatingCache(self.data_dir / "ratings.json"),
        )
        self.jobs.on_results_saved = self.warm_profile
        self.store.ensure_admin()  # installs from before admins existed
        self.nights = NightStore(
            self.data_dir / "nights.json", self.store, ratings=self.jobs.ratings, wants_ratings=wants_ratings,
            on_lists_changed=self.refresh_if_needed,
            youtube_on=lambda: self.jobs.youtube is not None and self.jobs.youtube.enabled,
            offers_in=self.jobs.offers_in,
        )

    def refresh_if_needed(self, profile_id: str) -> None:
        """Look up films that came into the profile's lists (e.g. movie night matches)."""
        try:
            profile = self.store.get(profile_id)
        except ProfileError:
            return
        if needs_refresh(profile, self.jobs.ratings, bool(self.tmdb_key)):
            self.jobs.enqueue(profile_id)

    # ------------------------------------------------------------- auth
    def _sign(self, message: str) -> str:
        return hmac.new(self.secret, message.encode(), hashlib.sha256).hexdigest()

    def token(self) -> str:
        return self._sign("site:" + self.password)

    @staticmethod
    def _cookie_value(cookie_header: str | None, name: str) -> str:
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_header or "")
        except Exception:
            return ""
        return cookie[name].value if name in cookie else ""

    def is_authenticated(self, cookie_header: str | None) -> bool:
        if not self.password:
            return True
        return hmac.compare_digest(self._cookie_value(cookie_header, COOKIE), self.token())

    # Profile cookies are signed with the profile's password hash, so changing
    # the password logs out every other device.
    @staticmethod
    def profile_cookie_name(profile_id: str) -> str:
        return "w2s_p_" + profile_id

    def profile_token(self, profile: Profile) -> str:
        return self._sign(f"profile:{profile.id}:{profile.password_hash()}")

    def profile_unlocked(self, profile: Profile, cookie_header: str | None) -> bool:
        if not profile.has_password():
            return True  # created before passwords existed: the page asks to set one
        value = self._cookie_value(cookie_header, self.profile_cookie_name(profile.id))
        return hmac.compare_digest(value, self.profile_token(profile))

    def opened_by_admin(self, profile: Profile, cookie_header: str | None) -> bool:
        """True if an admin is logged in on this browser: admins may open every profile.

        Only an admin who has a password counts, and only with a valid cookie of their own.
        """
        for other in self.store.all():
            if other.id != profile.id and other.has_password() and self.store.is_admin(other.id):
                value = self._cookie_value(cookie_header, self.profile_cookie_name(other.id))
                if hmac.compare_digest(value, self.profile_token(other)):
                    return True
        return False

    def check_password(self, password: str) -> bool:
        return bool(self.password) and hmac.compare_digest(password.encode(), self.password.encode())

    # ------------------------------------------------------------- views
    def config(self, authenticated: bool) -> dict:
        available = [b for b in backends.BACKEND_IDS if b != "tmdb" or self.tmdb_key]
        return {
            "auth_required": bool(self.password),
            "authenticated": authenticated,
            "languages": LANGUAGES,
            "countries": list(COUNTRIES),
            "rtl_languages": sorted(RTL_LANGUAGES),
            "backends": available,
            "all_backends": list(backends.BACKEND_IDS),
        }

    # ---- the profile page: what only changes when a file does is worked out once ----
    @staticmethod
    def _files_signature(profile: Profile, ratings_version: int) -> tuple:
        """Changes whenever a file of the profile does (lists, results, settings) or ratings arrive."""
        stamps = []
        for root, _dirs, files in os.walk(profile.dir):
            for name in sorted(files):
                try:
                    st = os.stat(os.path.join(root, name))
                except OSError:
                    continue
                stamps.append((os.path.join(root, name), st.st_mtime_ns, st.st_size))
        return (tuple(sorted(stamps)), ratings_version)

    def _gather(self, profile: Profile) -> dict:
        """The films, groups and lists of a profile: the slow part of its page (seconds on a Pi)."""
        marks = [("start", time.time())]
        settings = profile.settings()
        results = profile.results()
        stored = results.get("films") or {}
        marks.append(("results", time.time()))
        groups: dict[str, str] = {}
        for name in {o["provider"] for a in stored.values() for o in (a or {}).get("offers") or []}:
            groups[name] = group_provider(name)
        for name in settings.subscriptions:
            groups[name] = group_provider(name)
        ratings = self.jobs.ratings if wants_ratings(settings) else None
        marks.append(("groups", time.time()))
        by_list = profile.entries_by_list()
        on_lists: dict[str, list[str]] = {}
        for list_id, list_entries in by_list.items():
            for e in list_entries:
                on_lists.setdefault(e.key, []).append(list_id)
        marks.append(("lists", time.time()))
        films = []
        for e in profile.entries():
            availability = stored.get(e.key)
            url = film_url(e.uri) if ratings is not None else None
            rating = ratings.peek(url)[1] if url else None
            films.append(
                {
                    "key": e.key,
                    "name": e.name,
                    "year": e.year,
                    "added": e.added.isoformat() if e.added else None,
                    "uri": e.uri,
                    "availability": availability,  # None = not looked up yet
                    "rating": rating.value if rating else None,
                    "lists": on_lists.get(e.key, []),
                }
            )
        marks.append(("films", time.time()))
        films_json = json.dumps(films, ensure_ascii=False).encode()
        marks.append(("json", time.time()))
        if marks[-1][1] - marks[0][1] > SLOW_REQUEST / 2:
            log.info("Profile %s: %d films gathered: %s", profile.id, len(films), ", ".join(
                f"{name} {end - begin:.1f} s" for (_, begin), (name, end) in zip(marks, marks[1:])))
        return {
            "films": films, "films_json": films_json, "provider_groups": groups, "lists": profile.lists(),
            "refreshed_at": results.get("refreshed_at"),
            # language of the data source's titles ("de" for JustWatch, the profile's for TMDB)
            "titles_language": (results.get("language") or "")[:2].lower(),
            "settings": asdict(settings),
        }

    def _gathered(self, profile: Profile) -> dict:
        ratings = self.jobs.ratings
        key = self._files_signature(profile, ratings.version if ratings is not None else 0)
        with self._view_lock:
            lock = self._view_locks.setdefault(profile.id, threading.Lock())
        with lock:  # one at a time per profile: a second visitor waits for the first one's result
            cached = self._view_cache.get(profile.id)
            if cached is not None and cached["key"] == key:
                return cached
            data = self._gather(profile)
            data["key"] = key
            data["last"] = None  # (bytes of the rest of the page, gzip of the whole answer)
            self._view_cache[profile.id] = data
            return data

    def warm_profile(self, profile_id: str) -> None:
        """Work out a profile's page ahead of time (after a refresh), so opening it is quick."""
        try:
            self._gathered(self.store.get(profile_id))
        except Exception:  # only a head start
            log.debug("Could not prepare the page of %s", profile_id, exc_info=True)

    def _dynamic(self, profile: Profile, data: dict) -> dict:
        return {
            "id": profile.id,
            "name": profile.name,
            "has_password": profile.has_password(),
            "is_admin": self.store.is_admin(profile.id),
            "settings": data["settings"],
            "provider_groups": data["provider_groups"],
            "lists": data["lists"],
            "refreshed_at": data["refreshed_at"],
            "titles_language": data["titles_language"],
            "status": self.jobs.status(profile.id),
            "nights": self.nights.nights_of(profile.id),
        }

    def profile_view(self, profile_id: str) -> dict:
        profile = self.store.get(profile_id)
        data = self._gathered(profile)
        return {**self._dynamic(profile, data), "films": data["films"]}

    def profile_response(self, profile_id: str, by_admin: bool = False) -> tuple[bytes, bytes, str]:
        """(JSON, its gzip, etag) of a profile's page. The 800 KB of films come ready-made from a cache."""
        profile = self.store.get(profile_id)
        data = self._gathered(profile)
        rest = self._dynamic(profile, data)
        if by_admin:
            rest["by_admin"] = True
        head = json.dumps(rest, ensure_ascii=False).encode()
        last = data["last"]
        if last is not None and last[0] == head:
            return last[1], last[2], last[3]
        raw = head[:-1] + b',"films":' + data["films_json"] + b"}"
        packed = gzip.compress(raw, 1)
        etag = '"' + hashlib.sha1(raw).hexdigest()[:24] + '"'
        data["last"] = (head, raw, packed, etag)
        return raw, packed, etag

    def save_swipe(self, profile_id: str, body: dict) -> dict:
        """Save (or update) the films said yes to in a swipe session."""
        profile = self.store.get(profile_id)
        keys = [str(k) for k in body.get("keys") or []][:MAX_SAVED_FILMS]
        by_key = {e.key: e for e in profile.entries()}
        entries = [by_key[k] for k in dict.fromkeys(keys) if k in by_key]
        list_id = body.get("id")
        if not entries:
            if list_id:
                self.delete_lists(profile_id, {str(list_id)})
            return {"id": None}
        filters = body.get("filters") if isinstance(body.get("filters"), dict) else {}
        if len(json.dumps(filters)) > 4000:
            filters = {}
        swiped = int(body.get("swiped") or 0)
        try:
            if list_id:
                profile.get_list(str(list_id))
        except ProfileError:
            list_id = None  # deleted meanwhile: save a new one
        return profile.save_list("swipe", entries, list_id=str(list_id) if list_id else None, filters=filters,
                                 swiped=max(0, min(swiped, 100000)))

    def rename_list(self, profile_id: str, list_id: str, name: object) -> dict:
        """Give a saved swipe/night list a name of the user's own; empty restores the default."""
        profile = self.store.get(profile_id)
        meta = profile.get_list(list_id)
        if meta.get("kind") not in SAVED_KINDS:
            raise ProfileError("Only saved results can be renamed.")
        name = " ".join(str(name or "").split())[:60]
        profile.update_list_meta(list_id, name=name)
        return {"id": list_id, "name": name}

    def add_letterboxd_list(self, profile_id: str, url: str) -> dict:
        profile = self.store.get(profile_id)
        if not profile.settings().letterboxd_tos_ack:
            raise ProfileError("Confirm the Letterboxd Terms of Use notice first.")
        try:
            user, slug = letterboxd.parse_list_url(url)
        except letterboxd.LetterboxdError as exc:
            raise ProfileError(str(exc)) from exc
        url = letterboxd.list_url(user, slug)
        if any(m.get("url") == url for m in profile.lists()):
            raise ProfileError("This list is already added.")
        meta = profile.save_list("letterboxd", [], url=url, owner=user, name=slug.replace("-", " ").capitalize())
        self.jobs.enqueue(profile_id, sync=True)
        return meta

    @staticmethod
    def preview_export(raw: bytes) -> dict:
        try:
            found = letterboxd.parse_export_zip(raw)
        except letterboxd.LetterboxdError as exc:
            raise ProfileError(str(exc)) from exc
        return {"lists": [{"index": i, "name": name, "count": len(entries)} for i, (name, entries) in enumerate(found)]}

    def import_export(self, profile_id: str, raw: bytes, picked: set[int]) -> dict:
        """Import the chosen lists of a Letterboxd export; a list imported before is replaced."""
        profile = self.store.get(profile_id)
        try:
            found = letterboxd.parse_export_zip(raw)
        except letterboxd.LetterboxdError as exc:
            raise ProfileError(str(exc)) from exc
        existing = {m.get("name"): m["id"] for m in profile.lists() if m["kind"] == "import"}
        saved = []
        for i, (name, entries) in enumerate(found):
            if i in picked:
                saved.append(profile.save_list("import", entries, list_id=existing.get(name), name=name))
        if saved:
            self.refresh_if_needed(profile_id)
        return {"lists": saved}

    def delete_lists(self, profile_id: str, list_ids: set[str]) -> int:
        profile = self.store.get(profile_id)
        gone = profile.delete_lists(list_ids)
        for meta in gone:
            if meta.get("kind") == "night" and meta.get("code"):
                self.nights.dismiss(str(meta["code"]), profile_id)  # don't bring it back on the next match
        return len(gone)

    def delete_profile(self, profile_id: str) -> None:
        self.store.delete(profile_id)
        self.nights.remove_profile(profile_id)
        self.jobs.forget(profile_id)
        log.info("Deleted profile %s", profile_id)

    def update_settings(self, profile_id: str, values: dict) -> dict:
        profile = self.store.get(profile_id)
        settings = profile.settings()
        for key, value in values.items():
            if key not in SETTABLE:
                continue
            if key == "subscriptions":
                value = sorted({canonical_provider(str(v)[:80]) for v in value if str(v).strip()},
                               key=lambda v: (v.casefold(), v))[:100]
            elif key == "backend" and value not in backends.BACKEND_IDS:
                raise ProfileError("Unknown data source")
            elif key == "language" and value not in LANGUAGES:
                raise ProfileError("Unknown language")
            elif key == "shown_languages":
                value = sorted({str(v).strip()[:12] for v in value if str(v).strip()})[:60]
            elif key == "country" and value not in COUNTRIES:
                raise ProfileError("Unknown country")
            elif key == "letterboxd_user":
                value = str(value).strip().lstrip("@")
                if value and not re.match(r"^[A-Za-z0-9_]{1,40}$", value):
                    raise ProfileError("That doesn't look like a Letterboxd username.")
            elif key in ("letterboxd_tos_ack", "simplify_services", "show_ratings", "show_youtube",
                         "subscriptions_asked"):
                value = bool(value)
            elif key == "page_size":
                value = int(value) if int(value) in (12, 24, 48, 96, 0) else 24
            setattr(settings, key, value)
        profile.save_settings(settings)
        if needs_refresh(profile, self.jobs.ratings, bool(self.tmdb_key)):
            self.jobs.enqueue(profile.id)
        return asdict(settings)


class Handler(BaseHTTPRequestHandler):
    server_version = "watchlist2streaming"
    app: App  # set by make_server

    # ------------------------------------------------------------- plumbing
    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _send(
        self, status: int, body: bytes, content_type: str, headers: dict | None = None, *,
        etag: str | None = None, gzipped: bytes | None = None,
    ) -> None:
        """Send a response, gzipped when the browser accepts it (``gzipped``: already made).

        With an ``etag`` the browser may ask again cheaply: unchanged files answer 304.
        """
        encoding = None
        if etag and self.headers.get("If-None-Match") == etag:
            status, body = 304, b""
        elif len(body) >= MIN_COMPRESS and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzipped if gzipped is not None else gzip.compress(body, 1)  # fast: the Pi has little CPU
            encoding = "gzip"
        self._sent = len(body)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if encoding:
            self.send_header("Content-Encoding", encoding)
        if len(body) >= MIN_COMPRESS or status == 304:
            self.send_header("Vary", "Accept-Encoding")
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data: object, status: int = 200, headers: dict | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self._send(status, body, "application/json; charset=utf-8", headers)

    def _error(self, status: int, message: str, **extra: object) -> None:
        self._json({"error": message, **extra}, status)

    def _cookie(self, name: str, value: str, max_age: int) -> str:
        cookie = f"{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax"
        # Behind Tailscale Funnel (or another HTTPS proxy) the browser talks HTTPS.
        if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            cookie += "; Secure"
        return cookie

    def _too_many(self, key: str) -> bool:
        wait = self.app.throttle.retry_after(key)
        if wait:
            minutes = max(1, round(wait / 60))
            self._error(429, f"Too many wrong passwords. Try again in {minutes} min.", retry_after=wait)
            return True
        return False

    def _body(self, limit: int = MAX_BODY) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ValueError("Request too large")
        return self.rfile.read(length) if length else b""

    def _check(self, profile: Profile, query: str) -> None:
        """Where a film or series streams. A one-off look: nothing is saved or cached."""
        q = {k: v[0] for k, v in parse_qs(query).items()}
        text = " ".join(q.get("q", "").split())[:120]
        if len(text) < 2:
            return self._error(400, "Type at least two letters")
        try:
            found = self.app.jobs.check_title(profile, text, q.get("country", "").upper() or None)
        except ProfileError as exc:
            return self._error(502, str(exc))
        results = [{"name": a.title or text, "year": a.year, "kind": a.kind, "availability": a.to_dict()} for a in found]
        self._json({"results": results}, headers={"Cache-Control": "no-store"})

    def _go(self, query: str) -> None:
        """Send the browser to a streaming service's page for a film."""
        q = {k: v[0] for k, v in parse_qs(query).items()}
        title = q.get("title", "").strip()[:200]
        if not title:
            return self._error(400, "Missing title")
        year = int(q["year"]) if q.get("year", "").isdigit() else None
        url = self.app.jobs.direct_link(
            title, year, q.get("provider", "")[:80], q.get("type", ""), q.get("country", "").upper())
        if not url or urlparse(url).scheme not in ("http", "https"):
            return self._error(404, "No link found")
        self._send(302, b"", "text/plain", {"Location": url})

    def _json_body(self) -> dict:
        try:
            data = json.loads(self._body() or b"{}")
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("Invalid JSON")
        return data

    # ------------------------------------------------------------- routing
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        started = time.time()
        try:
            self._dispatch_request(method)
        finally:  # a slow page is easier to fix when the log says which request and how big
            took = time.time() - started
            if took > SLOW_REQUEST:
                log.info("Slow request: %s %s took %.1f s (answer %d KB)", method, self.path.split("?", 1)[0],
                         took, getattr(self, "_sent", 0) // 1024)

    def _dispatch_request(self, method: str) -> None:
        path = self.path.split("?", 1)[0]
        try:
            if method == "GET" and path in STATIC_FILES:
                name, content_type = STATIC_FILES[path]
                etag, raw, packed = _asset(name, lambda: (STATIC_DIR / name).read_bytes())
                return self._send(200, raw, content_type, etag=etag, gzipped=packed)
            if not path.startswith("/api/"):
                return self._error(404, "Not found")
            return self._api(method, path[4:])
        except ProfileError as exc:
            self._error(404 if str(exc) == "Unknown profile" else 400, str(exc))
        except (ValueError, WatchlistError) as exc:
            self._error(400, str(exc))
        except Exception:  # pragma: no cover - last resort
            log.exception("Request failed: %s %s", method, path)
            self._error(500, "Internal error")

    def _api(self, method: str, path: str) -> None:
        app = self.app
        authenticated = app.is_authenticated(self.headers.get("Cookie"))

        if method == "GET" and path == "/config":
            return self._json(app.config(authenticated))
        if method == "GET" and path == "/i18n":  # 200 KB of texts that only change with an update
            etag, raw, packed = _asset("", lambda: json.dumps(STRINGS, ensure_ascii=False).encode())
            return self._send(200, raw, "application/json; charset=utf-8", etag=etag, gzipped=packed)
        if method == "POST" and path == "/login":
            if self._too_many("site"):
                return None
            password = str(self._json_body().get("password", ""))
            if not app.check_password(password):
                app.throttle.fail("site")
                return self._error(403, "Wrong password")
            app.throttle.reset("site")
            return self._json({"ok": True}, headers={"Set-Cookie": self._cookie(COOKIE, app.token(), 31536000)})

        if not authenticated:
            return self._error(401, "Login required")

        if path == "/profiles":
            if method == "GET":
                return self._json(app.store.list())
            if method == "POST":
                body = self._json_body()
                profile = app.store.create(str(body.get("name", "")), body.get("password", ""))
                if body.get("language") in LANGUAGES:  # start in the language the page is shown in
                    app.update_settings(profile.id, {"language": body["language"]})
                cookie = self._cookie(
                    app.profile_cookie_name(profile.id), app.profile_token(profile), PROFILE_COOKIE_DAYS * 86400
                )
                return self._json({"id": profile.id, "name": profile.name}, 201, headers={"Set-Cookie": cookie})

        m = re.fullmatch(r"/profiles/([a-z0-9-]{1,40})(/[a-z]+)?(?:/([A-Za-z0-9-]{1,40})(/[a-z]+)?)?", path)
        if not m:
            return self._error(404, "Not found")
        pid, action = m.group(1), m.group(2) or ""
        sub, sub_action = m.group(3), m.group(4) or ""  # movie night code, or the profile an admin manages
        if sub and action not in ("/night", "/admin", "/lists"):
            return self._error(404, "Not found")
        profile = app.store.get(pid)
        cookie_name = app.profile_cookie_name(pid)

        if method == "POST" and action == "/unlock":
            key = "profile:" + pid
            if self._too_many(key):
                return None
            if not profile.check_password(str(self._json_body().get("password", ""))):
                app.throttle.fail(key)
                return self._error(403, "Wrong password")
            app.throttle.reset(key)
            cookie = self._cookie(cookie_name, app.profile_token(profile), PROFILE_COOKIE_DAYS * 86400)
            return self._json({"ok": True}, headers={"Set-Cookie": cookie})

        cookie_header = self.headers.get("Cookie")
        by_admin = False
        if not app.profile_unlocked(profile, cookie_header):
            by_admin = app.opened_by_admin(profile, cookie_header)
            if not by_admin:
                return self._error(403, "Profile locked", locked=True)

        if method == "POST" and action == "/delete":
            if profile.has_password():
                key = "profile:" + pid
                if self._too_many(key):
                    return None
                if not profile.check_password(str(self._json_body().get("password", ""))):
                    app.throttle.fail(key)
                    return self._error(403, "Wrong password")
            app.delete_profile(pid)
            return self._json({"ok": True}, headers={"Set-Cookie": self._cookie(cookie_name, "", 0)})
        if method == "POST" and action == "/lock":
            return self._json({"ok": True}, headers={"Set-Cookie": self._cookie(cookie_name, "", 0)})
        if method == "PUT" and action == "/password":
            body = self._json_body()
            if profile.has_password():
                key = "profile:" + pid
                if self._too_many(key):
                    return None
                if not profile.check_password(str(body.get("current", ""))):
                    app.throttle.fail(key)
                    return self._error(403, "Wrong password")
            profile.set_password(body.get("new", ""))
            cookie = self._cookie(cookie_name, app.profile_token(profile), PROFILE_COOKIE_DAYS * 86400)
            return self._json({"ok": True}, headers={"Set-Cookie": cookie})

        if action == "/night":
            return self._night(method, pid, sub, sub_action)
        if action == "/admin":
            return self._admin(method, pid, sub, sub_action)

        if method == "GET" and action == "":
            raw, packed, etag = app.profile_response(pid, by_admin)
            return self._send(200, raw, "application/json; charset=utf-8", etag=etag, gzipped=packed)
        if method == "GET" and action == "/check":
            return self._check(profile, self.path.split("?", 1)[1] if "?" in self.path else "")
        if method == "GET" and action == "/go":
            return self._go(self.path.split("?", 1)[1] if "?" in self.path else "")
        if method == "POST" and action == "/fake":
            return self._report_fake(profile)
        if method == "POST" and action == "/saved":
            return self._json(app.save_swipe(pid, self._json_body()))
        if method == "PUT" and action == "/lists" and sub:
            return self._json(app.rename_list(pid, sub, self._json_body().get("name")))
        if method == "POST" and action == "/lists" and sub is None:
            return self._json(app.add_letterboxd_list(pid, str(self._json_body().get("url", ""))), 201)
        if method == "POST" and action == "/lists" and sub == "import":
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            raw = self._body(MAX_EXPORT_ZIP)
            if "preview=1" in query:
                return self._json(app.preview_export(raw))
            m_pick = re.search(r"(?:^|&)pick=([0-9,]*)", query)
            picked = {int(x) for x in (m_pick.group(1) if m_pick else "").split(",") if x}
            return self._json(app.import_export(pid, raw, picked), 201)
        if method == "DELETE" and action == "/lists":
            if sub:
                ids = {sub}
            elif "kind=saved" in self.path:
                ids = {m["id"] for m in app.store.get(pid).lists() if m["kind"] in SAVED_KINDS}
            else:
                return self._error(404, "Not found")
            return self._json({"deleted": app.delete_lists(pid, ids)})
        if method == "GET" and action == "/status":
            app.store.get(pid)
            return self._json(app.jobs.status(pid))
        if method == "PUT" and action == "/settings":
            return self._json(app.update_settings(pid, self._json_body()))
        if method == "POST" and action == "/watchlist":
            entries = app.store.get(pid).save_watchlist(self._body())
            app.jobs.enqueue(pid)
            return self._json({"count": len(entries)})
        if method == "POST" and action == "/sync":
            profile = app.store.get(pid)
            settings = profile.settings()
            if not settings.letterboxd_tos_ack:
                return self._error(400, "Confirm the Letterboxd Terms of Use notice first.")
            if not settings.letterboxd_user:
                return self._error(400, "Enter your Letterboxd username first.")
            return self._json(app.jobs.enqueue(pid, sync=True))
        if method == "POST" and action == "/refresh":
            app.store.get(pid)
            return self._json(app.jobs.enqueue(pid, force=bool(self._json_body().get("force"))))
        return self._error(404, "Not found")


    def _admin(self, method: str, pid: str, target: str | None, action: str) -> None:
        """Admins manage other profiles: rename, new password, admin rights, delete. They can't open them."""
        app = self.app
        if not app.store.is_admin(pid):
            return self._error(403, "Only admins can do this.")
        if target is None:
            if method == "GET":
                return self._json(app.store.list())
            return self._error(404, "Not found")
        if target == "YouTube":  # profile ids are lower case: no clash
            return self._youtube(method, action)
        profile = app.store.get(target)
        if method != "POST":
            return self._error(404, "Not found")
        body = self._json_body()
        if action == "/rename":
            app.store.rename(target, body.get("name", ""))
        elif action == "/password":
            profile.set_password(body.get("new", ""))  # also logs the profile out everywhere
            log.info("Admin %s set a new password for %s", pid, target)
        elif action == "/admin":
            app.store.set_admin(target, bool(body.get("admin")))
        elif action == "/delete":
            if target == pid:
                return self._error(400, "Delete your own profile in its settings.")
            app.delete_profile(target)
            log.info("Admin %s deleted %s", pid, target)
        else:
            return self._error(404, "Not found")
        return self._json(app.store.list())

    def _youtube(self, method: str, action: str) -> None:
        """Admins see what the YouTube search found and can block channels with fake uploads."""
        jobs = self.app.jobs
        youtube = jobs.youtube
        if youtube is None:
            return self._json({"enabled": False}) if method == "GET" else self._error(400, "YouTube is off.")

        def status() -> dict:  # with the films still to search (the daily limit)
            return {**youtube.status(), "waiting": jobs.youtube_waiting()}

        if method == "GET" and action == "":
            return self._json(status())
        if method == "POST" and action == "/search":
            if youtube.searches_left() <= 0:
                return self._error(400, "No searches left today.")
            threading.Thread(target=jobs.search_youtube, name="w2s-youtube-search", daemon=True).start()
            return self._json({**status(), "searching": True})
        if method == "POST" and action == "/searchfilm":  # one waiting film, right away
            body = self._json_body()
            key = str(body.get("key", ""))[:300]
            country = body.get("country") if body.get("country") in COUNTRIES else None
            try:
                found = jobs.search_youtube_film(key, country)
            except (ValueError, YouTubeError) as exc:
                return self._error(400, str(exc))
            log.info("YouTube search for %s: %s", key, "found" if found else "not found")
            return self._json({**status(), "found": found})
        if method != "POST" or action not in ("/block", "/unblock", "/untrust", "/unhide"):
            return self._error(404, "Not found")
        body = self._json_body()
        channel_id = str(body.get("video_id" if action == "/unhide" else "channel_id", ""))[:64]
        try:
            getattr(youtube, action[1:])(channel_id)
        except YouTubeError as exc:
            return self._error(400, str(exc))
        if action == "/untrust":  # its films go with the next scan
            threading.Thread(target=jobs.scan_youtube, name="w2s-youtube-scan", daemon=True).start()
        else:
            for profile in self.app.store.all():
                jobs.enqueue(profile.id)  # cached lookups: quick
        log.info("YouTube channel %s: %s", channel_id, action[1:])
        return self._json(status())

    def _report_fake(self, profile) -> None:
        """Anyone can mark a YouTube film as fake: its uploader is blocked (admins can undo that)."""
        jobs = self.app.jobs
        if jobs.youtube is None:
            return self._error(400, "YouTube is off.")
        video_id = str(self._json_body().get("video_id", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", video_id):
            return self._error(400, "Unknown video.")
        try:
            done = jobs.youtube.report_fake(video_id, by=profile.name)
        except YouTubeError as exc:
            return self._error(400, str(exc))
        log.info("YouTube video %s marked as fake by %s: %s", video_id, profile.id, done)
        for other in self.app.store.all():
            jobs.enqueue(other.id)  # cached lookups: quick
        return self._json({**done, "status": jobs.status(profile.id)})

    def _night(self, method: str, pid: str, code: str | None, action: str) -> None:
        nights = self.app.nights
        if code is None and method == "POST":
            body = self._json_body()
            if not body.get("code"):
                return self._json(nights.create(pid), 201)
            key = "join:" + pid  # codes are short: don't let anyone guess them
            if self._too_many(key):
                return None
            try:
                view = nights.join(str(body["code"])[:8], pid)
            except NightError:
                self.app.throttle.fail(key)
                raise
            self.app.throttle.reset(key)
            return self._json(view)
        if code is None:
            return self._error(404, "Not found")
        if method == "GET" and action == "":
            return self._json(nights.view(code, pid, with_films="films=0" not in self.path))
        if method == "POST" and action == "/answer":
            body = self._json_body()
            return self._json(nights.answer(code, pid, str(body.get("key", "")), bool(body.get("yes"))))
        if method == "POST" and action == "/undo":
            return self._json(nights.undo(code, pid))
        if method == "POST" and action == "/options":
            return self._json(nights.set_options(code, pid, self._json_body()))
        if method == "POST" and action == "/start":
            return self._json(nights.start(code, pid))
        if method == "POST" and action == "/leave":
            nights.leave(code, pid)
            return self._json({"ok": True})
        return self._error(404, "Not found")


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


PROJECT_DIR = Path(__file__).resolve().parents[2]


def load_env_file(path: Path) -> list[str]:
    """Read KEY=VALUE lines into os.environ without overriding variables that are already set."""
    loaded = []
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return loaded
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def lan_address() -> str | None:
    """This computer's address in the local network (no data is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))  # reserved test address; only picks the outgoing interface
            return s.getsockname()[0]
    except OSError:
        return None


def reset_password(data_dir: Path, name: str) -> None:
    import getpass
    import sys

    try:
        profile = ProfileStore(data_dir).find(name)
    except ProfileError:
        sys.exit(f"No profile called {name!r} in {data_dir}")
    first = getpass.getpass(f"New password for {profile.name}: ")
    if first != getpass.getpass("Repeat it: "):
        sys.exit("The passwords don't match. Nothing changed.")
    try:
        profile.set_password(first)
    except ProfileError as exc:
        sys.exit(str(exc))
    print(f"Password for {profile.name} changed. Devices that were logged in need the new password.")


def delete_profile_command(data_dir: Path, name: str) -> None:
    import sys

    store = ProfileStore(data_dir)
    try:
        profile = store.find(name)
    except ProfileError:
        sys.exit(f"No profile called {name!r} in {data_dir}")
    answer = input(f"Delete {profile.name} with its watchlist and settings? Type the name to confirm: ")
    if answer.strip().casefold() != profile.name.casefold():
        sys.exit("Nothing deleted.")
    store.delete(profile.id)
    print(f"Deleted {profile.name}.")


def main(argv: list[str] | None = None) -> None:
    env_file = PROJECT_DIR / "w2s.env"
    loaded_env = load_env_file(env_file)
    parser = argparse.ArgumentParser(description="Lightweight watchlist2streaming web server")
    parser.add_argument("--host", default=os.environ.get("W2S_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("W2S_PORT", "8080")))
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("W2S_DATA_DIR", str(PROJECT_DIR / "data-lite")),
        help="Where profiles and the cache are stored (default: data-lite/ in the project folder)",
    )
    parser.add_argument(
        "--refresh-hour",
        type=int,
        default=int(os.environ.get("W2S_REFRESH_HOUR", "4")),
        help="Hour of the nightly refresh (0-23), or -1 to turn it off",
    )
    parser.add_argument("--workers", type=int, default=int(os.environ.get("W2S_WORKERS", "3")))
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--reset-password",
        metavar="PROFILE",
        help="Set a new password for a profile (by name or id) and exit, e.g. when it was forgotten",
    )
    parser.add_argument(
        "--delete-profile",
        metavar="PROFILE",
        help="Delete a profile (by name or id) with all its data and exit",
    )
    args = parser.parse_args(argv)

    if args.delete_profile:
        delete_profile_command(Path(args.data_dir), args.delete_profile)
        return
    if args.reset_password:
        reset_password(Path(args.data_dir), args.reset_password)
        return

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if loaded_env:
        log.info("Settings read from %s: %s", env_file, ", ".join(loaded_env))
    password = os.environ.get("W2S_PASSWORD", "")
    tmdb_key = os.environ.get("TMDB_API_KEY", "").strip()
    log.info("TMDB data source: %s", "on" if tmdb_key else "off (set TMDB_API_KEY in w2s.env to turn it on)")
    youtube_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    channels = os.environ.get("W2S_YOUTUBE_CHANNELS", "").strip()
    youtube = YouTubeSource(
        Path(args.data_dir) / "youtube.json", youtube_key, channels_from_env(channels) if channels else None
    ) if youtube_key else None
    log.info("Free films on YouTube: %s", "on" if youtube else "off (set YOUTUBE_API_KEY to turn it on)")
    data_dir = Path(args.data_dir)
    store = ProfileStore(data_dir)
    jobs = JobRunner(
        store,
        AvailabilityCache(data_dir / "cache.json"),
        backends.make_backend,
        tmdb_key=tmdb_key,
        max_workers=max(1, args.workers),
        refresh_hour=None if args.refresh_hour < 0 else args.refresh_hour,
        ratings=RatingCache(data_dir / "ratings.json"),
        youtube=youtube,
    )
    app = App(data_dir, password=password, tmdb_key=tmdb_key, jobs=jobs)
    jobs.start()
    threading.Thread(target=lambda: [app.warm_profile(p.id) for p in store.all()], name="w2s-warm", daemon=True).start()
    for profile in store.all():  # pick up films added while the server was off
        if needs_refresh(profile, jobs.ratings, bool(tmdb_key)):
            jobs.enqueue(profile.id, background=True)

    server = make_server(app, args.host, args.port)
    log.info("Data: %s, password %s", data_dir.resolve(), "on" if password else "off")
    log.info("Open http://localhost:%s on this computer", args.port)
    ip = lan_address()
    if ip and args.host in ("0.0.0.0", ""):
        log.info("Open http://%s:%s on phones in the same network", ip, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
