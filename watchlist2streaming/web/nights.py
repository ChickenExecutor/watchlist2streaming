"""Movie night: several profiles swipe the same films, a film everyone likes is a match.

Someone (the host) starts a movie night and gets a short code; others join with
it from their own profile. Until the host presses Start the night is a lobby:
the host chooses, for every participant, which of their lists and which of their
streaming services count, and whether free films (free or with ads), films on
YouTube and films to rent or buy are included, and whether only films that are on
everyone's lists (the cross-section) count. By default it is everyone's watchlist and other
Letterboxd lists, their subscriptions, and free films. Start fixes the deck (it
is written to ``nights/<code>.json``); nobody can join after that. A film is a
match when every participant said yes.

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

from ..countries import COUNTRIES, DEFAULT_COUNTRY
from ..grouping import group_provider, subscribed
from ..models import GENRES, WatchlistEntry
from ..ratings import RatingCache, film_url
from .store import ProfileError, ProfileStore

NIGHT_TTL = 24 * 3600
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
CODE_LENGTH = 4
MAX_PARTICIPANTS = 12
FREE_TYPES = {"free", "ads"}
PAID_TYPES = {"rent", "buy"}
YOUTUBE = "YouTube"  # free films found on YouTube (see youtube.py)
SOURCE_KINDS = ("watchlist", "letterboxd", "import")  # lists used unless the host changes it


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
        youtube_on: Callable[[], bool] = lambda: False,
        offers_in: Callable[[object, str, list], dict] | None = None,
    ) -> None:
        self.path = Path(path)
        self.store = store
        self.ratings = ratings
        self.wants_ratings = wants_ratings
        self.clock = clock
        self.on_lists_changed = on_lists_changed
        self.youtube_on = youtube_on  # whether the YouTube switch is offered
        # (profile, country, entries) -> {key: availability dict}: a guest's films in the host's country
        self.offers_in = offers_in
        self._lock = threading.Lock()
        self._deck_cache: dict[str, tuple[tuple, list[str], dict[str, dict]]] = {}  # lobby previews
        self._results_country: dict[str, tuple[float, str]] = {}  # profile id -> (results mtime, its country)
        self._frozen: dict[str, tuple[list[str], dict[str, dict]]] = {}  # started nights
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
            self._forget(code)
        if expired:
            self._save()

    def _frozen_path(self, code: str) -> Path:
        return self.path.parent / "nights" / f"{code}.json"

    def _forget(self, code: str) -> None:
        self._nights.pop(code, None)
        self._deck_cache.pop(code, None)
        self._frozen.pop(code, None)
        try:
            self._frozen_path(code).unlink()
        except OSError:
            pass

    def _get(self, code: str, profile_id: str | None = None) -> dict:
        self._purge()
        night = self._nights.get(str(code).strip().upper())
        if night is None:
            raise NightError("Movie night not found. Check the code; it may have ended.")
        gone = [p for p in night["participants"] if not self.store.exists(p)]
        for pid in gone:  # deleted profiles don't hold up matches
            self._drop(night, pid)
        if gone:
            if not night["participants"]:
                self._forget(night["code"])
                raise NightError("Movie night not found. Check the code; it may have ended.")
            if night["host"] in gone:
                night["host"] = night["participants"][0]
            self._save()
        if profile_id is not None and profile_id not in night["participants"]:
            raise NightError("You are not part of this movie night.")
        if "started" not in night:  # from before the lobby existed: it was running already
            night["started"] = night["created"]
        return night

    @staticmethod
    def _drop(night: dict, profile_id: str) -> None:
        night["participants"].remove(profile_id)
        night["answers"].pop(profile_id, None)
        night.get("options", {}).get("people", {}).pop(profile_id, None)

    @staticmethod
    def _options(night: dict) -> dict:
        options = night.setdefault("options", {})
        options.setdefault("free", True)
        options.setdefault("rent_buy", False)
        options.setdefault("youtube", True)
        options.setdefault("shared", False)
        options.setdefault("genres", [])  # only films of any of these genres; none = every genre
        options.setdefault("people", {})
        return options

    def _host_lobby(self, code: str, profile_id: str) -> dict:
        night = self._get(code, profile_id)
        if night["host"] != profile_id:
            raise NightError("Only the host can change this.")
        if night["started"]:
            raise NightError("This movie night has already started.")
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
                "started": None,
                "options": {"free": True, "rent_buy": False, "youtube": True, "shared": False, "genres": [], "people": {}},
            }
            self._save()
        return self.view(code, profile_id)

    def join(self, code: str, profile_id: str) -> dict:
        self.store.get(profile_id)
        with self._lock:
            night = self._get(code)
            if profile_id not in night["participants"]:
                if night["started"]:
                    raise NightError("This movie night has already started.")
                if len(night["participants"]) >= MAX_PARTICIPANTS:
                    raise NightError("This movie night is full.")
                night["participants"].append(profile_id)
                night["answers"][profile_id] = []
                self._save()
        return self.view(night["code"], profile_id)

    def leave(self, code: str, profile_id: str) -> None:
        with self._lock:
            night = self._get(code, profile_id)
            self._drop(night, profile_id)
            if not night["participants"]:
                self._forget(night["code"])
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

    def set_options(self, code: str, profile_id: str, changes: dict) -> dict:
        """The host changes what goes into the deck (only in the lobby).

        ``changes`` may hold ``free``, ``youtube``, ``rent_buy`` and ``shared`` (bool), ``genres`` (keys), and ``person``
        (a participant's profile id) with ``lists`` (list ids) and/or
        ``services`` (names from that participant's subscriptions).
        """
        with self._lock:
            night = self._host_lobby(code, profile_id)
            options = self._options(night)
            for flag in ("free", "youtube", "rent_buy", "shared"):
                if flag in changes:
                    options[flag] = bool(changes[flag])
            if "genres" in changes:
                options["genres"] = [g for g in GENRES if g in set(map(str, changes["genres"] or []))]
            person = changes.get("person")
            if person is not None:
                if person not in night["participants"]:
                    raise NightError("That person is not part of this movie night.")
                profile = self.store.get(person)
                chosen = options["people"].setdefault(person, {})
                if "lists" in changes:
                    known = {m["id"] for m in profile.lists()}
                    chosen["lists"] = [i for i in dict.fromkeys(map(str, changes["lists"] or [])) if i in known]
                if "services" in changes:
                    known = set(profile.settings().subscriptions)
                    chosen["services"] = [n for n in dict.fromkeys(map(str, changes["services"] or [])) if n in known]
            self._save()
        return self.view(night["code"], profile_id, with_films=False)

    def _country_of_results(self, profile) -> str:
        """The country a profile's results are for, read again only when they changed (polls come every 3 s)."""
        stamp = _mtime(profile.results_path)
        cached = self._results_country.get(profile.id)
        if cached and cached[0] == stamp:
            return cached[1]
        country = profile.results().get("country", DEFAULT_COUNTRY)
        self._results_country[profile.id] = (stamp, country)
        return country

    def _warm(self, code: str) -> None:
        """Look up guests' films in the host's country before the lock: building the deck then only reads the cache."""
        if self.offers_in is None:
            return
        with self._lock:
            night = self._nights.get(str(code).strip().upper())
            if night is None or night.get("started"):
                return
            night = json.loads(json.dumps(night))
            country = self._country(night)
            todo = []
            for profile in self._profiles(night):
                if self._country_of_results(profile) != country:
                    by_list = profile.entries_by_list()
                    lists = self._choice(night, profile)[0]
                    todo.append((profile, list({e.key: e for lid in lists for e in by_list.get(lid, [])}.values())))
        for profile, entries in todo:
            self.offers_in(profile, country, entries)

    def start(self, code: str, profile_id: str) -> dict:
        self._warm(code)
        with self._lock:
            night = self._host_lobby(code, profile_id)
            deck, films = self._build(night)
            if not deck:
                raise NightError("No films match these choices.")
            path = self._frozen_path(night["code"])
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"deck": deck, "films": films}), encoding="utf-8")
            tmp.replace(path)
            self._frozen[night["code"]] = (deck, films)
            self._deck_cache.pop(night["code"], None)
            night["started"] = self.clock()
            self._save()
        return self.view(night["code"], profile_id)

    def answer(self, code: str, profile_id: str, key: str, yes: bool) -> dict:
        with self._lock:
            night = self._get(code, profile_id)
            if not night["started"]:
                raise NightError("The host hasn't started this movie night yet.")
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
        """Film keys in swipe order, and the film details.

        Fixed once the night has started; in the lobby a preview of what the
        host's choices give.
        """
        code = night["code"]
        if night["started"]:
            if code not in self._frozen:
                try:
                    stored = json.loads(self._frozen_path(code).read_text(encoding="utf-8"))
                    self._frozen[code] = (stored["deck"], stored["films"])
                except (OSError, ValueError, KeyError):  # from before decks were fixed
                    self._frozen[code] = self._build(night)
            return self._frozen[code]
        return self._build(night)

    def _profiles(self, night: dict) -> list:
        profiles = []
        for pid in night["participants"]:
            try:
                profiles.append(self.store.get(pid))
            except ProfileError:
                continue
        return profiles

    def _choice(self, night: dict, profile) -> tuple[list[str], list[str]]:
        """List ids and services that count for this participant."""
        chosen = self._options(night)["people"].get(profile.id, {})
        lists = chosen.get("lists")
        if lists is None:
            lists = [m["id"] for m in profile.lists() if m["kind"] in SOURCE_KINDS]
        services = chosen.get("services")
        if services is None:
            services = list(profile.settings().subscriptions)
        return lists, services

    def _build(self, night: dict) -> tuple[list[str], dict[str, dict]]:
        profiles = self._profiles(night)
        options = self._options(night)
        choices = {p.id: self._choice(night, p) for p in profiles}
        stamp = (json.dumps([options["free"], options["youtube"], options["rent_buy"], options["shared"], options["genres"],
                             choices, self._country(night)],
                            sort_keys=True),) + tuple(
            (p.id, _mtime(p.results_path), _mtime(p.watchlist_path), _mtime(p.settings_path), _mtime(p.lists_path))
            for p in profiles
        )
        if self.ratings is not None:
            stamp += (_mtime(self.ratings.path),)
        cached = self._deck_cache.get(night["code"])
        if cached and cached[0] == stamp:
            return cached[1], cached[2]

        services = {name for _, chosen in choices.values() for name in chosen}
        any_service = not services  # nobody set subscriptions: any streaming service counts

        def counts(offer: dict) -> bool:
            kind = offer.get("type")
            if offer.get("provider") == YOUTUBE:  # its own switch: links may be unofficial uploads
                return options["youtube"]
            if kind == "flatrate":
                return any_service or subscribed(offer.get("provider", ""), services)
            return (kind in FREE_TYPES and options["free"]) or (kind in PAID_TYPES and options["rent_buy"])

        country = self._country(night)
        genres = set(options["genres"])
        films: dict[str, dict] = {}
        owners: dict[str, set[str]] = {}  # film -> profiles that have it on a chosen list
        for profile in profiles:
            results = profile.results()
            stored = results.get("films") or {}
            if results.get("country", DEFAULT_COUNTRY) != country and self.offers_in is not None:
                # a guest from elsewhere: what their films offer where the host is
                by_list = profile.entries_by_list()
                chosen = list({e.key: e for lid in choices[profile.id][0] for e in by_list.get(lid, [])}.values())
                stored = self.offers_in(profile, country, chosen)
            titles_language = (results.get("language") or "")[:2].lower()
            show_rating = self.ratings is not None and self.wants_ratings(profile.settings())
            by_list = profile.entries_by_list()
            seen: set[str] = set()
            for list_id in choices[profile.id][0]:
                for entry in by_list.get(list_id, []):
                    if entry.key in seen:
                        continue
                    seen.add(entry.key)
                    availability = stored.get(entry.key)
                    if not availability or not any(counts(o) for o in availability.get("offers") or []):
                        continue
                    if genres and not genres.intersection(availability.get("genres") or ()):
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
                    owners.setdefault(entry.key, set()).add(profile.id)
                    if film["rating"] is None and show_rating:
                        url = film_url(entry.uri)
                        rating = self.ratings.peek(url)[1] if url else None
                        film["rating"] = rating.value if rating else None
        if options["shared"]:  # the cross-section: on a chosen list of every participant
            everyone = {p.id for p in profiles}
            films = {k: f for k, f in films.items() if owners[k] >= everyone}
        deck = sorted(films, key=lambda k: _order(night["code"], k))
        self._deck_cache[night["code"]] = (stamp, deck, films)
        return deck, films

    def _country(self, night: dict) -> str:
        """Offers in a movie night are the host's country's."""
        try:
            country = self.store.get(night["host"]).settings().country
        except ProfileError:
            return DEFAULT_COUNTRY
        return country if country in COUNTRIES else DEFAULT_COUNTRY

    def _lobby(self, night: dict) -> dict:
        """The host's choices, as everyone in the lobby sees them."""
        options = self._options(night)
        people = []
        any_service = True
        present: set[str] = set()  # genres some film of the participants has
        for profile in self._profiles(night):
            for availability in (profile.results().get("films") or {}).values():
                present.update((availability or {}).get("genres") or ())
            lists, services = self._choice(night, profile)
            any_service = any_service and not services
            people.append({
                "id": profile.id,
                "name": profile.name,
                "lists": [{**m, "on": m["id"] in lists} for m in profile.lists()],
                "services": [{"name": n, "on": n in services} for n in profile.settings().subscriptions],
            })
        return {"free": options["free"], "youtube": options["youtube"], "youtube_on": self.youtube_on(),
                "rent_buy": options["rent_buy"], "shared": options["shared"], "country": self._country(night),
                "genres": options["genres"], "genres_available": [g for g in GENRES if g in present or g in options["genres"]],
                "any_service": any_service, "people": people}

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
        self._warm(code)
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
            started = bool(night["started"])
            result = {
                "code": night["code"],
                "started": started,
                "host": names.get(night["host"], ""),
                "is_host": night["host"] == profile_id,
                "expires_at": night["created"] + NIGHT_TTL,
                "deck_version": hashlib.sha1("|".join(deck).encode()).hexdigest()[:12] if started else "lobby",
                "total": len(deck),
                "participants": [
                    {"name": names[pid], "done": len(answered[pid]), "me": pid == profile_id}
                    for pid in night["participants"]
                ],
                # films I haven't answered, in swipe order
                "queue": [k for k in deck if k not in answered[profile_id]] if started else [],
                "can_undo": bool(mine),
                "matches": matches,
                "votes": [
                    {"key": k, "yes": [names[p] for p in votes[k]], "count": len(votes[k])} for k in ranking
                ],
            }
            if not started:
                result["lobby"] = self._lobby(night)
            elif with_films:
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
