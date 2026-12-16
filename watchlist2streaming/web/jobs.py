"""Background refreshes: one at a time, so a Pi Zero never does two lookups at once.

A refresh optionally syncs the watchlist from Letterboxd, then looks every film
up and stores the result for the profile. All profiles are refreshed once a
night; people can also start a refresh from the web page.
"""

from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
from datetime import datetime
from typing import Callable

from .. import letterboxd
from ..backends import backend_language
from ..backends.base import Backend
from ..cache import AvailabilityCache
from ..countries import COUNTRIES, DEFAULT_COUNTRY, country_language
from ..ratings import RatingCache, fetch_ratings, film_url
from ..grouping import subscribed
from ..models import Availability, canonical_provider
from ..service import lookup_all
from .store import Profile, ProfileError, ProfileStore

log = logging.getLogger(__name__)

BackendFactory = Callable[..., Backend]


WORKERS = 2  # refreshes that run at the same time (each looks up its films on a few threads)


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
        youtube=None,
    ) -> None:
        self.store = store
        self.cache = cache
        self.make_backend = make_backend
        self._links: dict = {}
        self.on_results_saved: Callable[[str], None] | None = None  # e.g. to prepare the profile's page
        self._links_lock = threading.Lock()
        self.tmdb_key = tmdb_key
        self.country = country
        self.max_workers = max_workers
        self.refresh_hour = refresh_hour
        self.ratings = ratings  # None: no Letterboxd ratings
        self.youtube = youtube  # YouTubeSource, or None: no free films from YouTube
        self._queue: queue.PriorityQueue = queue.PriorityQueue()  # (priority, order, profile, sync, force)
        self._order = itertools.count()
        self._queued_priority: dict[str, int] = {}
        self._status: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._last_nightly: str | None = None
        self._again: dict[str, tuple[bool, bool]] = {}  # asked for while running: run once more
        self._youtube_version = 0  # the YouTube finds the profiles were last refreshed for

    # ------------------------------------------------------------- status
    def status(self, profile_id: str) -> dict:
        with self._lock:
            status = dict(self._status.get(profile_id) or {"state": "idle"})
            if status.get("state") == "queued":  # who it is waiting for
                for other, st in self._status.items():
                    if other != profile_id and st.get("state") == "running":
                        status["behind"] = {"profile": other, "done": st.get("done", 0), "total": st.get("total", 0)}
                        break
            return status

    def _set(self, profile_id: str, **values: object) -> None:
        with self._lock:
            current = self._status.setdefault(profile_id, {"state": "idle"})
            current.update(values)

    def _finish(self, profile_id: str, **values: object) -> None:
        """A refresh ended. If another was asked for meanwhile, go straight to "queued": never a gap showing "idle"."""
        with self._lock:
            current = self._status.setdefault(profile_id, {"state": "idle"})
            current.update(values)
            again = self._again.pop(profile_id, None)
            if again:
                current.update(state="queued", done=0, total=0)
                self._queued_priority[profile_id] = 0
                self._queue.put((0, next(self._order), profile_id, again[0], again[1]))
            else:
                current["state"] = "idle"

    def forget(self, profile_id: str) -> None:
        with self._lock:
            self._status.pop(profile_id, None)

    # ------------------------------------------------------------- queueing
    def enqueue(self, profile_id: str, *, sync: bool = False, force: bool = False, background: bool = False) -> dict:
        """Queue a refresh. A person's request (not `background`) goes before the automatic ones."""
        priority = 1 if background else 0
        with self._lock:
            state = (self._status.get(profile_id) or {}).get("state")
            promote = state == "queued" and priority < self._queued_priority.get(profile_id, 1)
            if promote:
                self._queued_priority[profile_id] = priority  # waiting behind others: move up
                self._queue.put((priority, next(self._order), profile_id, sync, force))
        if promote:
            return self.status(profile_id)
        if state == "running":  # e.g. a list added during a refresh: it needs another one
            with self._lock:
                old_sync, old_force = self._again.get(profile_id, (False, False))
                self._again[profile_id] = (old_sync or sync, old_force or force)
        elif state != "queued":
            self._set(profile_id, state="queued", done=0, total=0, error=None, warning=None, ratings_error=None)
            with self._lock:
                self._queued_priority[profile_id] = priority
            self._queue.put((priority, next(self._order), profile_id, sync, force))
        return self.status(profile_id)

    def start(self) -> None:
        for i in range(WORKERS):  # a small profile need not wait for a big one's refresh
            threading.Thread(target=self._worker, name=f"w2s-worker-{i}", daemon=True).start()
        if self.refresh_hour is not None:
            threading.Thread(target=self._scheduler, name="w2s-scheduler", daemon=True).start()
        if self.youtube is not None and self.youtube.enabled:
            threading.Thread(target=self._youtube_loop, name="w2s-youtube", daemon=True).start()

    def _youtube_loop(self) -> None:
        """Weekly scan of the channels; searches for missing films while no refresh is running."""
        time.sleep(30)  # let the refreshes after the start begin first
        while True:
            try:
                self.refresh_if_youtube_changed()
                if self.youtube.due():
                    self.scan_youtube()
                if self.idle() and self.youtube.searches_left() > 0:
                    self.search_youtube()
            except Exception:  # keep the loop alive
                log.exception("YouTube update failed")
            time.sleep(60)

    def refresh_if_youtube_changed(self) -> bool:
        """Refresh every profile when the films found on YouTube changed (also once after a start)."""
        youtube = self.youtube
        if youtube is None or youtube.version == self._youtube_version:
            return False
        self._youtube_version = youtube.version
        for profile in self.store.all():
            self.enqueue(profile.id, background=True)  # cached lookups: quick
        return True

    def idle(self) -> bool:
        with self._lock:
            busy = any(s.get("state") in ("queued", "running") for s in self._status.values())
        return not busy and self._queue.empty()

    def search_youtube(self) -> int:
        """Search YouTube for films no profile can watch with its subscriptions or for free.

        Each film in the country of the profiles that have it. Returns how many were found;
        their profiles get the YouTube offer right away.
        """
        youtube = self.youtube
        if youtube is None or not youtube.enabled or youtube.searches_left() <= 0:
            return 0
        candidates, owners = self._youtube_candidates()
        waiting = sum(1 for (country, key) in candidates if youtube.wants_search(key, country))
        if not waiting:
            return 0
        log.info("YouTube search: %d film(s) nobody can watch, %d to search, %d searches left today",
                 len(candidates), waiting, youtube.searches_left())
        found = youtube.search(candidates.values())
        for profile_id in {pid for (country, key), pids in owners.items() if key in found for pid in pids}:
            self.enqueue(profile_id, background=True)  # cached lookups: quick
        return len(found)

    def _youtube_candidates(self, only: tuple[str, str] | None = None):
        """Films to search on YouTube, by (country, key):

        ({(country, key): (key, name, year, titles, runtime, country)}, {(country, key): owner profile ids}).
        """
        youtube = self.youtube
        candidates: dict[tuple[str, str], tuple] = {}
        owners: dict[tuple[str, str], set[str]] = {}
        for profile, settings, stored, missing in self._films_nobody_can_watch():
            country = profile_country(settings)
            missing = [e for e in missing if only is None or (country, e.key) == only]
            if not missing:
                continue
            for entry in missing:
                owners.setdefault((country, entry.key), set()).add(profile.id)
            local = self._country_titles(effective_backend(settings, bool(self.tmdb_key)), settings.language,
                                         [e for e in missing if youtube.wants_search(e.key, country)], country)
            for entry in missing:
                titles = [entry.name, stored[entry.key].get("title"), local.get(entry.key)]
                if (country, entry.key) in candidates:
                    titles = candidates[(country, entry.key)][3] + titles
                candidates[(country, entry.key)] = (
                    entry.key, entry.name, entry.year, titles, stored[entry.key].get("runtime"), country)
        return candidates, owners

    def search_youtube_film(self, key: str, country: str | None = None) -> bool:
        """Search one waiting film right away (an admin asked); True if it was found. Raises ValueError.

        Also beyond the daily budget: then only YouTube's own quota stops it.
        """
        youtube = self.youtube
        if youtube is None or not youtube.enabled:
            raise ValueError("YouTube is off.")
        if youtube.quota_exhausted():
            raise ValueError("YouTube's quota for today is used up.")
        country = country or youtube.country
        candidates, owners = self._youtube_candidates(only=(country, key))
        if (country, key) not in candidates or not youtube.wants_search(key, country):
            raise ValueError("This film isn't waiting to be searched.")
        found = youtube.search(candidates.values(), beyond_budget=True)
        if not found and youtube.quota_exhausted():
            raise ValueError("YouTube's quota for today is used up.")
        if not found and youtube.wants_search(key, country):  # the search itself failed (see the log)
            raise ValueError("The YouTube search failed, try again later.")
        for profile_id in owners.get((country, key), ()) if found else ():
            self.enqueue(profile_id, background=True)  # cached lookups: quick
        return bool(found)

    def _films_nobody_can_watch(self):
        """Per profile: (profile, settings, stored results, entries it can't watch with its subscriptions or for free)."""
        out = []
        for profile in self.store.all():
            settings = profile.settings()
            stored = profile.results().get("films") or {}
            subscriptions = set(settings.subscriptions)
            missing = []
            for entry in profile.entries():
                availability = stored.get(entry.key)
                if not availability or not availability.get("found"):
                    continue
                offers = availability.get("offers") or []
                if any(o.get("type") in ("free", "ads") for o in offers):
                    continue  # free already (also on YouTube)
                if any(o.get("type") == "flatrate" and subscribed(o.get("provider", ""), subscriptions)
                       for o in offers):
                    continue
                missing.append(entry)
            out.append((profile, settings, stored, missing))
        return out

    def youtube_waiting(self) -> list[dict]:
        """Films the YouTube search still has to look for, in the order it will (no API calls)."""
        youtube = self.youtube
        if youtube is None:
            return []
        films: dict[tuple[str, str], dict] = {}
        for profile, settings, stored, missing in self._films_nobody_can_watch():
            country = profile_country(settings)
            for entry in missing:
                if not youtube.wants_search(entry.key, country):
                    continue
                film = films.setdefault((country, entry.key), {
                    "key": entry.key, "country": country,
                    "title": stored[entry.key].get("title") or entry.name, "year": entry.year,
                    "searched": youtube.last_searched(entry.key, country), "profiles": []})
                film["profiles"].append(profile.name)
        return sorted(films.values(), key=lambda f: (f["searched"] or "", f["title"].lower()))

    def scan_youtube(self, *, refresh: bool = True) -> None:
        """Read the YouTube channels again (weekly), then add the films to every profile."""
        try:
            count = self.youtube.scan()
            log.info("YouTube: %d free films found", count)
        except Exception as exc:  # keep going without YouTube
            log.warning("YouTube scan failed: %s", exc)
            return
        if refresh:
            for profile in self.store.all():
                self.enqueue(profile.id, background=True)  # cached lookups: quick

    def _worker(self) -> None:
        while True:
            _, _, profile_id, sync, force = self._queue.get()
            with self._lock:
                self._queued_priority.pop(profile_id, None)
                if (self._status.get(profile_id) or {}).get("state") != "queued":
                    continue  # already done by an earlier (higher priority) entry
                self._status[profile_id]["state"] = "running"  # claimed: no second worker takes it
            try:
                self.run(profile_id, sync=sync, force=force)
            except Exception as exc:  # keep the worker alive whatever happens
                log.exception("Refresh of %s failed", profile_id)
                self._finish(profile_id, error=str(exc))

    def _scheduler(self) -> None:
        while True:
            now = datetime.now()
            today = now.date().isoformat()
            if now.hour == self.refresh_hour and self._last_nightly != today:
                self._last_nightly = today
                for profile in self.store.all():
                    self.enqueue(profile.id, sync=True, background=True)
            time.sleep(60)

    # ------------------------------------------------------------- the job
    def run(self, profile_id: str, *, sync: bool = False, force: bool = False) -> None:
        try:
            profile = self.store.get(profile_id)
        except ProfileError:
            self._finish(profile_id, error="Unknown profile")
            return
        self._set(profile_id, state="running", done=0, total=0, error=None, warning=None, ratings_error=None)
        started = time.time()
        log.info("Refresh of %s started", profile_id)
        try:
            self._run(profile, profile_id, sync, force)
        finally:
            log.info("Refresh of %s finished after %.0f s", profile_id, time.time() - started)

    def _run(self, profile: Profile, profile_id: str, sync: bool, force: bool) -> None:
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
        if sync and settings.letterboxd_tos_ack:
            self._sync_lists(profile)

        entries = profile.entries()
        if not entries:
            self._finish(profile_id, phase=None)
            return

        try:
            used = effective_backend(settings, bool(self.tmdb_key))
            country = profile_country(settings)
            backend = self.make_backend(used, tmdb_key=self.tmdb_key, country=country, language=settings.language)
        except ValueError as exc:
            self._finish(profile_id, phase=None, error=str(exc))
            return

        self._set(profile_id, phase="lookup", total=len(entries))

        def progress(done: int, total: int, _entry) -> None:
            self._set(profile_id, done=done, total=total)

        marks = [("start", time.time())]
        results = lookup_all(
            entries, backend, self.cache, refresh=force, max_workers=self.max_workers, progress=progress
        )
        marks.append(("lookups", time.time()))
        if not self.store.exists(profile_id):  # deleted while it was being looked up
            self.forget(profile_id)
            return
        if self.youtube is not None:
            results = self.youtube.apply(
                entries, results, self._country_titles(used, settings.language, entries, country), country)
        marks.append(("youtube", time.time()))
        profile.save_results(used, getattr(backend, "language", ""), results, country)
        marks.append(("saving", time.time()))
        if self.on_results_saved is not None:
            self.on_results_saved(profile_id)
        marks.append(("page", time.time()))
        log.info("Refresh of %s, %d films: %s", profile_id, len(entries), ", ".join(
            f"{name} {end - begin:.1f} s" for (_, begin), (name, end) in zip(marks, marks[1:])))

        if self.ratings is not None and wants_ratings(settings):
            self._set(profile_id, phase="ratings", done=0, total=0)

            def rating_progress(done: int, total: int) -> None:
                self._set(profile_id, done=done, total=total)

            # one film at a time, slowly: this reads Letterboxd's website
            _, error = fetch_ratings(entries, self.ratings, workers=1, delay=0.5, progress=rating_progress)
            if error:
                self._set(profile_id, ratings_error=error)
        self._finish(
            profile_id,
            phase=None,
            done=len(entries),
            finished_at=datetime.now().isoformat(timespec="seconds"),
        )


    def check_title(self, profile: Profile, query: str, country: str | None = None) -> list[Availability]:
        """Where a film or series streams, for a quick look: nothing is stored or cached.

        Asks the profile's data source, then the other one if that fails or finds nothing.
        """
        settings = profile.settings()
        country = country if country in COUNTRIES else profile_country(settings)
        order = ["tmdb", "justwatch"] if settings.backend == "tmdb" else ["justwatch", "tmdb"]
        error: Exception | None = None
        for backend_id in order:
            if backend_id == "tmdb" and not self.tmdb_key:
                continue
            try:
                backend = self.make_backend(backend_id, tmdb_key=self.tmdb_key, country=country,
                                            language=settings.language, crosscheck=False)
                found = backend.search_titles(query)
            except Exception as exc:  # e.g. one source is down: try the other
                log.warning("Title check with %s failed: %s", backend_id, exc)
                error = exc
                continue
            if found:
                return found
        if error is not None:
            raise ProfileError("The data sources are not answering right now.") from error
        return []

    def direct_link(self, title: str, year: int | None, provider: str, offer_type: str, country: str) -> str | None:
        """The service's own page for a film (JustWatch knows it; TMDB does not), or JustWatch's page as fallback."""
        if country not in COUNTRIES:
            country = DEFAULT_COUNTRY
        cache_key = (title.lower(), year, country)
        with self._links_lock:
            found = self._links.get(cache_key)
        if found is None:
            try:
                backend = self.make_backend("justwatch", tmdb_key=self.tmdb_key, country=country, language="en")
                found = backend.lookup(title, year)
            except Exception as exc:
                log.warning("Direct link for %s failed: %s", title, exc)
                return None
            with self._links_lock:
                if len(self._links) > 500:
                    self._links.clear()
                self._links[cache_key] = found
        norm = lambda n: "".join(c for c in canonical_provider(n or "").lower() if c.isalnum())  # noqa: E731
        want = norm(provider)
        matches = [o for o in found.offers if o.url and norm(o.provider) == want]
        matches.sort(key=lambda o: o.type != offer_type)
        return matches[0].url if matches else found.link

    def offers_in(self, profile: Profile, country: str, entries: list) -> dict[str, dict]:
        """What a profile's films offer in another country (a movie night elsewhere): {key: availability}.

        Uses the shared cache; films not looked up there yet are looked up now.
        """
        if not entries:
            return {}
        settings = profile.settings()
        used = effective_backend(settings, bool(self.tmdb_key))
        try:
            backend = self.make_backend(used, tmdb_key=self.tmdb_key, country=country, language=settings.language)
            results = lookup_all(entries, backend, self.cache, max_workers=self.max_workers)
        except Exception as exc:  # the movie night then goes without these films
            log.warning("Films of %s in %s not available: %s", profile.id, country, exc)
            return {}
        if self.youtube is not None:
            results = self.youtube.apply(
                entries, results, self._country_titles(used, settings.language, entries, country), country)
        return {key: a.to_dict() for key, a in results.items()}

    def _country_titles(
        self, used: str, profile_language: str, entries, country: str | None = None
    ) -> dict[str, str | None]:
        """Film titles in the language of YouTube's video titles, when the profile uses another.

        Mostly cached or a title-only lookup (the films were just looked up in the
        profile's language), see ``lookup_all``.
        """
        country = country or self.youtube.country
        language = self.youtube.language_for(country)
        if (profile_language or "")[:2].lower() == language or not entries:
            return {}
        try:
            local = self.make_backend(used, tmdb_key=self.tmdb_key, country=country, language=language)
            found = lookup_all(entries, local, self.cache, max_workers=self.max_workers)
        except Exception as exc:  # YouTube matching then uses the other titles only
            log.warning("Titles in %s for YouTube not available: %s", language, exc)
            return {}
        return {key: a.title for key, a in found.items() if a.found}

    def _sync_lists(self, profile: Profile, only: str | None = None) -> None:
        """Read the profile's Letterboxd lists (or just one) from letterboxd.com."""
        lists = [m for m in profile.lists() if m["kind"] == "letterboxd" and (only is None or m["id"] == only)]
        for meta in lists:
            self._set(profile.id, phase="sync")
            try:
                title, entries = letterboxd.sync_list(meta["url"], profile.list_path(meta["id"]))
            except letterboxd.LetterboxdError as exc:
                profile.update_list_meta(meta["id"], error=str(exc))
                self._set(profile.id, warning=f"{meta.get('name') or meta['url']}: {exc}")
                continue
            except ProfileError:  # deleted while it was being read
                continue
            if not profile.has_list(meta["id"]):  # deleted while it was being read
                profile.list_path(meta["id"]).unlink(missing_ok=True)
                continue
            room = profile.room_for(meta["id"])
            if len(entries) > room:
                profile.save_list("letterboxd", entries[:room], list_id=meta["id"])
                self._set(profile.id, warning=f"{title or meta['url']}: only the first {room} films fit.")
            profile.update_list_meta(
                meta["id"], name=title or meta.get("name"), error=None,
                last_sync=datetime.now().isoformat(timespec="minutes"),
            )


def wants_ratings(settings) -> bool:
    return bool(settings.show_ratings and settings.letterboxd_tos_ack)


def effective_backend(settings, tmdb_available: bool) -> str:
    """The data source a profile really uses: TMDB falls back to JustWatch while the server has no key."""
    if settings.backend == "tmdb" and not tmdb_available:
        return "justwatch"
    return settings.backend


def profile_country(settings) -> str:
    return settings.country if settings.country in COUNTRIES else DEFAULT_COUNTRY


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
    if results.get("language") != backend_language(backend, settings.language):
        return True  # titles are fetched in the profile's language
    if results.get("country", DEFAULT_COUNTRY) != profile_country(settings):
        return True  # offers are for the profile's country
    films = results.get("films") or {}
    return any(e.key not in films for e in profile.entries())
