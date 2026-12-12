"""Background refreshes: one at a time, so a Pi Zero never does two lookups at once.

A refresh optionally syncs the watchlist from Letterboxd, then looks every film
up and stores the result for the profile. All profiles are refreshed once a
night; people can also start a refresh from the web page.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime
from typing import Callable

from .. import letterboxd
from ..backends import TMDB_LANGUAGES
from ..backends.base import Backend
from ..cache import AvailabilityCache
from ..ratings import RatingCache, fetch_ratings, film_url
from ..service import lookup_all
from .store import Profile, ProfileError, ProfileStore

log = logging.getLogger(__name__)

BackendFactory = Callable[..., Backend]


class JobRunner:
    def __init__(
        self,
        store: ProfileStore,
        cache: AvailabilityCache,
        make_backend: BackendFactory,
        *,
        tmdb_key: str = "",
        country: str = "DE",
        max_workers: int = 3,
        refresh_hour: int | None = 4,
        ratings: RatingCache | None = None,
    ) -> None:
        self.store = store
        self.cache = cache
        self.make_backend = make_backend
        self.tmdb_key = tmdb_key
        self.country = country
        self.max_workers = max_workers
        self.refresh_hour = refresh_hour
        self.ratings = ratings  # None: no Letterboxd ratings
        self._queue: queue.Queue[tuple[str, bool, bool]] = queue.Queue()
        self._status: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._last_nightly: str | None = None

    # ------------------------------------------------------------- status
    def status(self, profile_id: str) -> dict:
        with self._lock:
            return dict(self._status.get(profile_id) or {"state": "idle"})

    def _set(self, profile_id: str, **values: object) -> None:
        with self._lock:
            current = self._status.setdefault(profile_id, {"state": "idle"})
            current.update(values)

    def forget(self, profile_id: str) -> None:
        with self._lock:
            self._status.pop(profile_id, None)

    # ------------------------------------------------------------- queueing
    def enqueue(self, profile_id: str, *, sync: bool = False, force: bool = False) -> dict:
        with self._lock:
            state = (self._status.get(profile_id) or {}).get("state")
        if state not in ("queued", "running"):
            self._set(profile_id, state="queued", done=0, total=0, error=None, warning=None, ratings_error=None)
            self._queue.put((profile_id, sync, force))
        return self.status(profile_id)

    def start(self) -> None:
        threading.Thread(target=self._worker, name="w2s-worker", daemon=True).start()
        if self.refresh_hour is not None:
            threading.Thread(target=self._scheduler, name="w2s-scheduler", daemon=True).start()

    def _worker(self) -> None:
        while True:
            profile_id, sync, force = self._queue.get()
            try:
                self.run(profile_id, sync=sync, force=force)
            except Exception as exc:  # keep the worker alive whatever happens
                log.exception("Refresh of %s failed", profile_id)
                self._set(profile_id, state="idle", error=str(exc))

    def _scheduler(self) -> None:
        while True:
            now = datetime.now()
            today = now.date().isoformat()
            if now.hour == self.refresh_hour and self._last_nightly != today:
                self._last_nightly = today
                for profile in self.store.all():
                    self.enqueue(profile.id, sync=True)
            time.sleep(60)

    # ------------------------------------------------------------- the job
    def run(self, profile_id: str, *, sync: bool = False, force: bool = False) -> None:
        try:
            profile = self.store.get(profile_id)
        except ProfileError:
            self._set(profile_id, state="idle", error="Unknown profile")
            return
        self._set(profile_id, state="running", done=0, total=0, error=None, warning=None, ratings_error=None)
        settings = profile.settings()

        if sync and settings.letterboxd_user and settings.letterboxd_tos_ack:
            self._set(profile_id, phase="sync")
            try:
                letterboxd.sync_watchlist(settings.letterboxd_user, profile.watchlist_path)
                settings = profile.settings()
                settings.last_sync = datetime.now().isoformat(timespec="minutes")
                profile.save_settings(settings)
            except letterboxd.LetterboxdError as exc:
                self._set(profile_id, warning=str(exc))

        entries = profile.entries()
        if not entries:
            self._set(profile_id, state="idle", phase=None)
            return

        try:
            used = effective_backend(settings, bool(self.tmdb_key))
            backend = self.make_backend(
                used, tmdb_key=self.tmdb_key, country=self.country, language=settings.language
            )
        except ValueError as exc:
            self._set(profile_id, state="idle", phase=None, error=str(exc))
            return

        self._set(profile_id, phase="lookup", total=len(entries))

        def progress(done: int, total: int, _entry) -> None:
            self._set(profile_id, done=done, total=total)

        results = lookup_all(
            entries, backend, self.cache, refresh=force, max_workers=self.max_workers, progress=progress
        )
        if not self.store.exists(profile_id):  # deleted while it was being looked up
            self.forget(profile_id)
            return
        profile.save_results(used, getattr(backend, "language", ""), results)

        if self.ratings is not None and wants_ratings(settings):
            self._set(profile_id, phase="ratings", done=0, total=0)

            def rating_progress(done: int, total: int) -> None:
                self._set(profile_id, done=done, total=total)

            # one film at a time, slowly: this reads Letterboxd's website
            _, error = fetch_ratings(entries, self.ratings, workers=1, delay=0.5, progress=rating_progress)
            if error:
                self._set(profile_id, ratings_error=error)
        self._set(
            profile_id,
            state="idle",
            phase=None,
            done=len(entries),
            finished_at=datetime.now().isoformat(timespec="seconds"),
        )


def wants_ratings(settings) -> bool:
    return bool(settings.show_ratings and settings.letterboxd_tos_ack)


def effective_backend(settings, tmdb_available: bool) -> str:
    """The data source a profile really uses: TMDB falls back to JustWatch while the server has no key."""
    if settings.backend == "tmdb" and not tmdb_available:
        return "justwatch"
    return settings.backend


def needs_refresh(profile: Profile, ratings: RatingCache | None = None, tmdb_available: bool = True) -> bool:
    """True when the stored results don't cover the current watchlist or settings."""
    if ratings is not None and wants_ratings(profile.settings()):
        for entry in profile.entries():
            url = film_url(entry.uri)
            if url and not ratings.peek(url)[0]:
                return True
    results = profile.results()
    if not results:
        return bool(profile.entries())
    settings = profile.settings()
    backend = effective_backend(settings, tmdb_available)
    if results.get("backend") != backend:
        return True
    if backend == "tmdb" and results.get("language") != TMDB_LANGUAGES.get(settings.language):
        return True  # TMDB titles are fetched in the profile's language
    films = results.get("films") or {}
    return any(e.key not in films for e in profile.entries())
