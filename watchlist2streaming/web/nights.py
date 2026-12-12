"""Movie night: several profiles swipe the same films, a film everyone likes is a match.

Someone starts a movie night and gets a short code; others join with it from
their own profile. The deck is every participant's watchlist combined, keeping
films with at least one way to watch them without paying extra (subscription,
free or free with ads). When someone joins later, their films are added to
everyone's deck. A film is a match when every participant said yes.

Movie nights live in ``nights.json`` and are deleted 24 hours after they start.
Every participant keeps the matches as a saved list in their profile (until they
delete it), also after the movie night has ended.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from datetime import date
from pathlib import Path
from typing import Callable

from ..grouping import group_provider
from ..models import WatchlistEntry
from ..ratings import RatingCache, film_url
from .store import ProfileError, ProfileStore

NIGHT_TTL = 24 * 3600
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
CODE_LENGTH = 4
MAX_PARTICIPANTS = 12
STREAM_TYPES = {"flatrate", "free", "ads"}


class NightError(ProfileError):
    pass


def _order(code: str, key: str) -> str:
    """Same shuffled order for everyone in a movie night."""
    return hashlib.sha1(f"{code}|{key}".encode()).hexdigest()


class NightStore:
    def __init__(
        self,
        path: str | Path,
        store: ProfileStore,
        ratings: RatingCache | None = None,
        wants_ratings: Callable[[object], bool] = lambda settings: False,
        clock: Callable[[], float] = time.time,
        on_lists_changed: Callable[[str], None] = lambda profile_id: None,
    ) -> None:
        self.path = Path(path)
        self.store = store
        self.ratings = ratings
        self.wants_ratings = wants_ratings
        self.clock = clock
        self.on_lists_changed = on_lists_changed
        self._lock = threading.Lock()
        self._deck_cache: dict[str, tuple[tuple, list[str], dict[str, dict]]] = {}
        try:
            self._nights: dict[str, dict] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._nights = {}

    # ------------------------------------------------------------- storage
    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._nights), encoding="utf-8")
        tmp.replace(self.path)

    def _purge(self) -> None:
        now = self.clock()
        expired = [c for c, n in self._nights.items() if now - n["created"] > NIGHT_TTL]
        for code in expired:
            del self._nights[code]
            self._deck_cache.pop(code, None)
        if expired:
            self._save()

    def _get(self, code: str, profile_id: str | None = None) -> dict:
        self._purge()
        night = self._nights.get(str(code).strip().upper())
        if night is None:
            raise NightError("Movie night not found. Check the code; it may have ended.")
        gone = [p for p in night["participants"] if not self.store.exists(p)]
        for pid in gone:  # deleted profiles don't hold up matches
            night["participants"].remove(pid)
            night["answers"].pop(pid, None)
        if gone:
            if not night["participants"]:
                del self._nights[night["code"]]
                raise NightError("Movie night not found. Check the code; it may have ended.")
            if night["host"] in gone:
                night["host"] = night["participants"][0]
            self._save()
        if profile_id is not None and profile_id not in night["participants"]:
            raise NightError("You are not part of this movie night.")
        return night

    # ------------------------------------------------------------- actions
    def create(self, profile_id: str) -> dict:
        self.store.get(profile_id)
        with self._lock:
            self._purge()
            for _ in range(100):
                code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
                if code not in self._nights:
                    break
            else:  # pragma: no cover - 1M codes
                raise NightError("Too many movie nights right now.")
            self._nights[code] = {
                "code": code,
                "created": self.clock(),
                "host": profile_id,
                "participants": [profile_id],
                "answers": {profile_id: []},
            }
            self._save()
        return self.view(code, profile_id)

    def join(self, code: str, profile_id: str) -> dict:
        self.store.get(profile_id)
        with self._lock:
            night = self._get(code)
            if profile_id not in night["participants"]:
                if len(night["participants"]) >= MAX_PARTICIPANTS:
                    raise NightError("This movie night is full.")
                night["participants"].append(profile_id)
                night["answers"][profile_id] = []
                self._save()
        return self.view(night["code"], profile_id)

    def leave(self, code: str, profile_id: str) -> None:
        with self._lock:
            night = self._get(code, profile_id)
            night["participants"].remove(profile_id)
            night["answers"].pop(profile_id, None)
            if not night["participants"]:
                del self._nights[night["code"]]
                self._deck_cache.pop(night["code"], None)
            elif night["host"] == profile_id:
                night["host"] = night["participants"][0]
            self._save()

    def remove_profile(self, profile_id: str) -> None:
        """Take a deleted profile out of every movie night."""
        for code in self.nights_of(profile_id):
            try:
                self.leave(code, profile_id)
            except NightError:
                pass

    def answer(self, code: str, profile_id: str, key: str, yes: bool) -> dict:
        with self._lock:
            night = self._get(code, profile_id)
            deck, _ = self._deck(night)
            mine = night["answers"][profile_id]
            if key not in deck:
                raise NightError("That film is not in this movie night.")
            if any(k == key for k, _ in mine):
                raise NightError("You already answered this film.")
            mine.append([key, bool(yes)])
            self._save()
            matches = self._matches(night, deck)
            match = bool(yes) and key in matches
            changed = self._keep_matches(night, deck, matches)
        for pid in changed:
            self.on_lists_changed(pid)
        view = self.view(night["code"], profile_id, with_films=False)
        view["new_match"] = key if match else None
        return view

    def undo(self, code: str, profile_id: str) -> dict:
        with self._lock:
            night = self._get(code, profile_id)
            if night["answers"][profile_id]:
                night["answers"][profile_id].pop()
                self._save()
                deck, _ = self._deck(night)
                self._keep_matches(night, deck, self._matches(night, deck))
        return self.view(night["code"], profile_id, with_films=False)

    def dismiss(self, code: str, profile_id: str) -> None:
        """A participant deleted their saved matches: don't save them for them again."""
        with self._lock:
            night = self._nights.get(str(code).upper())
            if night is not None and profile_id not in night.setdefault("dismissed", []):
                night["dismissed"].append(profile_id)
                self._save()

    @staticmethod
    def saved_list_id(night: dict) -> str:
        return f"n-{night['code'].lower()}-{int(night['created'])}"

    def _keep_matches(self, night: dict, deck: list[str], matches: list[str]) -> list[str]:
        """Save the matches in every participant's lists; returns who got new films."""
        if night.get("saved_matches") == matches:
            return []
        night["saved_matches"] = matches
        self._save()
        _, films = self._deck(night)
        today = date.today()
        entries = [
            WatchlistEntry(added=today, name=films[k]["name"], year=films[k]["year"], uri=films[k]["uri"] or "")
            for k in matches
            if k in films
        ]
        names = []
        for pid in night["participants"]:
            try:
                names.append(self.store.get(pid).name)
            except ProfileError:
                pass
        list_id = self.saved_list_id(night)
        changed = []
        for pid in night["participants"]:
            if pid in night.get("dismissed", []):
                continue
            try:
                profile = self.store.get(pid)
                if entries:
                    profile.save_list("night", entries, list_id=list_id, code=night["code"], people=names)
                    changed.append(pid)
                else:
                    profile.delete_lists({list_id})
            except ProfileError:  # deleted, or no room left: skip this profile
                continue
        return changed

    def nights_of(self, profile_id: str) -> list[str]:
        with self._lock:
            self._purge()
            return [c for c, n in self._nights.items() if profile_id in n["participants"]]

    # ------------------------------------------------------------- deck
    def _deck(self, night: dict) -> tuple[list[str], dict[str, dict]]:
        """Film keys in swipe order, and the film details, for the current participants."""
        profiles = []
        for pid in night["participants"]:
            try:
                profiles.append(self.store.get(pid))
            except ProfileError:
                continue
        stamp = tuple(
            (p.id, _mtime(p.results_path), _mtime(p.watchlist_path), _mtime(p.settings_path)) for p in profiles
        )
        if self.ratings is not None:
            stamp += (_mtime(self.ratings.path),)
        cached = self._deck_cache.get(night["code"])
        if cached and cached[0] == stamp:
            return cached[1], cached[2]

        films: dict[str, dict] = {}
        for profile in profiles:
            results = profile.results()
            stored = results.get("films") or {}
            titles_language = (results.get("language") or "")[:2].lower()
            settings = profile.settings()
            show_rating = self.ratings is not None and self.wants_ratings(settings)
            for entry in profile.watchlist_entries():
                availability = stored.get(entry.key)
                if not availability or not any(
                    o.get("type") in STREAM_TYPES for o in availability.get("offers") or []
                ):
                    continue
                film = films.get(entry.key)
                if film is None:
                    film = films[entry.key] = {
                        "key": entry.key,
                        "name": entry.name,
                        "year": entry.year,
                        "uri": entry.uri,
                        "availability": availability,
                        "titles_language": titles_language,  # of availability.title
                        "rating": None,
                        "on_lists_of": [],
                    }
                film["on_lists_of"].append(profile.name)
                if film["rating"] is None and show_rating:
                    url = film_url(entry.uri)
                    rating = self.ratings.peek(url)[1] if url else None
                    film["rating"] = rating.value if rating else None
        deck = sorted(films, key=lambda k: _order(night["code"], k))
        self._deck_cache[night["code"]] = (stamp, deck, films)
        return deck, films

    def _votes(self, night: dict) -> dict[str, list[str]]:
        """Film key -> participants (ids) who said yes."""
        votes: dict[str, list[str]] = {}
        for pid in night["participants"]:
            for key, yes in night["answers"].get(pid, []):
                if yes:
                    votes.setdefault(key, []).append(pid)
        return votes

    def _matches(self, night: dict, deck: list[str]) -> list[str]:
        everyone = len(night["participants"])
        votes = self._votes(night)
        return [k for k in deck if len(votes.get(k, [])) == everyone]

    # ------------------------------------------------------------- what a participant sees
    def view(self, code: str, profile_id: str, *, with_films: bool = True) -> dict:
        with self._lock:
            night = self._get(code, profile_id)
            deck, films = self._deck(night)
            in_deck = set(deck)
            names = {}
            for pid in night["participants"]:
                try:
                    names[pid] = self.store.get(pid).name
                except ProfileError:
                    names[pid] = pid
            answered = {
                pid: {k for k, _ in night["answers"].get(pid, []) if k in in_deck}
                for pid in night["participants"]
            }
            votes = self._votes(night)
            matches = self._matches(night, deck)
            ranking = sorted(
                (k for k in deck if votes.get(k)),
                key=lambda k: (-len(votes[k]), deck.index(k)),
            )
            mine = night["answers"][profile_id]
            result = {
                "code": night["code"],
                "host": names.get(night["host"], ""),
                "is_host": night["host"] == profile_id,
                "expires_at": night["created"] + NIGHT_TTL,
                "deck_version": hashlib.sha1("|".join(deck).encode()).hexdigest()[:12],
                "total": len(deck),
                "participants": [
                    {"name": names[pid], "done": len(answered[pid]), "me": pid == profile_id}
                    for pid in night["participants"]
                ],
                # films I haven't answered, in swipe order
                "queue": [k for k in deck if k not in answered[profile_id]],
                "can_undo": bool(mine),
                "matches": matches,
                "votes": [
                    {"key": k, "yes": [names[p] for p in votes[k]], "count": len(votes[k])} for k in ranking
                ],
            }
            if with_films:
                result["films"] = films
                result["provider_groups"] = {
                    o["provider"]: group_provider(o["provider"])
                    for f in films.values()
                    for o in f["availability"].get("offers") or []
                }
            return result


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0
