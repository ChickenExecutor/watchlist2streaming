"""Full films that official channels put on YouTube for free.

Rights holders publish whole films on their own YouTube channels, in Germany
e.g. Netzkino or STUDIOCANAL. Two ways to find them, both with the YouTube Data
API (needs ``YOUTUBE_API_KEY``):

* Scan: once a week all uploads of the channels (and playlists) in
  ``youtube_channels.json`` (or ``W2S_YOUTUBE_CHANNELS``) are read into
  ``youtube.json``.
* Search: films no profile can watch with its subscriptions or for free are
  searched for by title (German and English in one query), up to ``budget``
  searches a day (a search costs 100 of the 10,000 daily quota units). A film
  that is not found is searched again after three weeks. Search finds can be
  unofficial (pirated or fake) uploads: the app says so next to YouTube links,
  and an admin can block a channel. Kept in ``youtube_state.json``.

Only public videos of at least 45 minutes that play in the country count. A film
matches when a video title starts with the film's title (original, translated, or
in the country's language) followed by a separator such as "(", "|" or " - ", and
any year in the video title fits the film's year, and the video is about as long as
the film (its runtime on TMDB/JustWatch, ±10 minutes or ±12 %). Matches are added as a
free-with-ads offer from "YouTube".
"""

from __future__ import annotations

import json
import logging
import re
import threading
import unicodedata
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

import requests

from .countries import country_language
from .models import Availability, Offer

log = logging.getLogger(__name__)

API = "https://www.googleapis.com/youtube/v3"
PROVIDER = "YouTube"
OFFER_TYPE = "ads"
MIN_MINUTES = 45
SCAN_EVERY = timedelta(days=7)
MAX_VIDEOS_PER_CHANNEL = 20000
SEARCH_BUDGET = 90  # searches a day
QUOTA_SEARCHES = 100  # what YouTube's 10,000 daily units allow at most (100 each), minus the scan
NOT_FOUND_AGAIN = timedelta(days=21)
CHANNELS_FILE = Path(__file__).with_name("youtube_channels.json")

# where a film title can end inside a video title
_SEPARATOR_RE = re.compile(r"\s*(?:\(|\[|\||｜|:|\s[-–—]\s|\s[-–—]$|,\s|\s/\s)")
_YEAR_RE = re.compile(r"(?<!\d)(19\d\d|20\d\d)(?!\d)")
_DURATION_RE = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:[.,]\d+)?S)?$")

# videos about a film rather than the film: checked in the video title after the film's title
NOT_A_FILM = re.compile(r"\b(?:" + "|".join([
    r"reviews?", r"film ?kritik", r"kritik", r"rezension", r"critique", r"recension[ei]?", r"resena", r"recensione",
    r"reactions?", r"react(?:s|ing|ion)?", r"reaktion(?:en)?", r"reagier\w*", r"first time watching",
    r"analys[ie]s", r"analyse", r"filmanalyse", r"explained", r"explanation", r"erklart", r"erklaert", r"erklarung",
    r"ending", r"breakdown", r"recaps?", r"summary", r"summari[sz]ed", r"zusammenfassung", r"in \d+ minut\w*",
    r"trailers?", r"teaser", r"featurette", r"making of", r"behind the scenes", r"hinter den kulissen",
    r"deleted scenes?", r"bloopers?", r"outtakes", r"podcast", r"video essay", r"essay", r"commentary",
    r"kommentar", r"easter eggs", r"fun facts", r"facts", r"fakten", r"top \d+", r"ranking", r"ranked",
    r"parod(?:y|ie)", r"honest trailers?", r"fan ?film", r"soundtrack", r"filmmusik", r"score suite",
    r"hor(?:spiel|buch)", r"hoer(?:spiel|buch)", r"audiobook", r"audio drama", r"let s play", r"gameplay",
    r"walkthrough", r"livestream", r"stream highlights", r"unboxing", r"vlog",
]) + r")\b")
# YouTube's own store sells and rents films: never free
STORE_CHANNEL_IDS = {"UClgRkhTL3_hImCAmdLfDE4g"}  # "YouTube Movies"; other languages by name
_STORE_NAME_RE = re.compile(r"^youtube (?:movies|filme|films|film|peliculas|movies and tv|filme and serien)\b")


def is_store_channel(channel_id: str | None, name: str | None = "") -> bool:
    return (channel_id or "") in STORE_CHANNEL_IDS or bool(_STORE_NAME_RE.match(normalize(name or "")))


def about_the_film(rest_of_title: str) -> bool:
    """True if the rest of a video title (after the film's title) says it's a review, trailer, ..."""
    return bool(NOT_A_FILM.search(normalize(rest_of_title)))


class YouTubeError(Exception):
    pass


def default_channels() -> list[dict]:
    try:
        return json.loads(CHANNELS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


_PLAYLIST_RE = re.compile(r"^(?:PL|UU|OL|FL|LL|RD)[A-Za-z0-9_-]{10,}$")
_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_LIST_PARAM_RE = re.compile(r"[?&]list=([A-Za-z0-9_-]+)")
_HANDLE_URL_RE = re.compile(r"youtube\.com/@([A-Za-z0-9._-]+)")
_CHANNEL_URL_RE = re.compile(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})")


def parse_source(text: str) -> dict | None:
    """A channel handle or id, a playlist id, or a YouTube link to one -> source entry."""
    text = text.strip()
    if not text:
        return None
    m = _LIST_PARAM_RE.search(text)
    if m:
        return {"playlist": m.group(1)}
    m = _HANDLE_URL_RE.search(text)
    if m:
        return {"handle": m.group(1)}
    m = _CHANNEL_URL_RE.search(text)
    if m:
        return {"channel_id": m.group(1)}
    if _CHANNEL_ID_RE.match(text):
        return {"channel_id": text}
    if _PLAYLIST_RE.match(text):
        return {"playlist": text}
    return {"handle": text.lstrip("@")}


def channels_from_env(value: str) -> list[dict]:
    """``"netzkino, @other, PL..."`` -> source entries."""
    return [s for s in (parse_source(part) for part in value.split(",")) if s]


def source_id(source: dict) -> str:
    return source.get("playlist") or source.get("channel_id") or source.get("handle") or ""


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.replace("ß", "ss").replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^\w]+", " ", text).replace("_", " ").split())


def title_heads(video_title: str) -> set[str]:
    """Every start of the video title that ends at a separator, and the whole title, normalized."""
    heads = {normalize(video_title)}
    for m in _SEPARATOR_RE.finditer(video_title):
        if m.start() > 0:
            heads.add(normalize(video_title[: m.start()]))
    heads.discard("")
    return heads


def parse_duration(value: str) -> float:
    """ISO 8601 duration ("PT1H32M10S") in minutes."""
    m = _DURATION_RE.match(value or "")
    if not m:
        return 0.0
    days, hours, minutes, seconds = (int(x or 0) for x in m.groups())
    return days * 1440 + hours * 60 + minutes + seconds / 60


def available_in(details: dict, country: str) -> bool:
    return plays_in({"regions": (details.get("contentDetails") or {}).get("regionRestriction")}, country)


def plays_in(video: dict, country: str | None) -> bool:
    """Does a video (as stored, with its "regions" restriction) play in the country?"""
    restriction = video.get("regions") or {}
    if country is None:
        return True
    if "allowed" in restriction and country not in restriction["allowed"]:
        return False
    return country not in restriction.get("blocked", [])


_SEARCH_KEY_RE = re.compile(r"^([A-Z]{2})::(.*)$", re.S)


# ---------------------------------------------------------------- the API
def _get(session: requests.Session, endpoint: str, **params) -> dict:
    try:
        response = session.get(f"{API}/{endpoint}", params=params, timeout=20)
    except requests.RequestException as exc:
        raise YouTubeError(f"YouTube is not reachable: {exc}") from exc
    if response.status_code != 200:
        try:
            reason = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            reason = f"HTTP {response.status_code}"
        raise YouTubeError(f"YouTube API: {reason}")
    return response.json()


def _films(
    session: requests.Session, api_key: str, ids: list[str], country: str | None, min_minutes: float = MIN_MINUTES
) -> list[dict]:
    """Details of these videos, keeping public full-length ones that play in the country (None: anywhere)."""
    films = []
    for start in range(0, len(ids), 50):
        batch = _get(
            session, "videos", part="snippet,contentDetails,status", id=",".join(ids[start:start + 50]),
            maxResults=50, key=api_key,
        )
        for item in batch.get("items") or []:
            minutes = parse_duration((item.get("contentDetails") or {}).get("duration", ""))
            if minutes < min_minutes or (item.get("status") or {}).get("privacyStatus") != "public":
                continue
            if country is not None and not available_in(item, country):
                continue
            regions = (item.get("contentDetails") or {}).get("regionRestriction") or {}
            snippet = item.get("snippet") or {}
            if is_store_channel(snippet.get("channelId"), snippet.get("channelTitle")):
                continue  # films to buy or rent
            films.append({
                "id": item["id"],
                "title": snippet.get("title", ""),
                "channel": snippet.get("channelTitle", ""),
                "channel_id": snippet.get("channelId", ""),
                "minutes": round(minutes),
                **({"regions": {k: v for k, v in regions.items() if k in ("allowed", "blocked")}} if regions else {}),
            })
    return films


def scan(
    api_key: str,
    channels: Iterable[dict],
    *,
    country: str | None = None,
    session: requests.Session | None = None,
    min_minutes: float = MIN_MINUTES,
    found_channels: dict | None = None,
) -> list[dict]:
    """Full-length videos of the channels and playlists: [{"id", "title", "channel", "channel_id", "minutes"}].

    ``found_channels`` is filled with source id -> {"channel_id", "name"}.
    """
    session = session or requests.Session()
    videos: list[dict] = []
    for source in channels:
        if source.get("playlist"):
            playlist = source["playlist"]
            found = _get(session, "playlists", part="snippet", id=playlist, key=api_key)
            items = found.get("items") or []
            if not items:
                log.warning("YouTube playlist %s not found", playlist)
                continue
            snippet = items[0].get("snippet") or {}
            name = source.get("name") or snippet.get("channelTitle") or snippet.get("title") or "YouTube"
            channel_id = snippet.get("channelId", "")
            label = f"playlist {snippet.get('title') or playlist}"
        else:
            if source.get("channel_id"):
                found = _get(session, "channels", part="contentDetails,snippet", id=source["channel_id"], key=api_key)
                label = source["channel_id"]
            else:
                handle = str(source.get("handle", "")).lstrip("@")
                if not handle:
                    continue
                found = _get(session, "channels", part="contentDetails,snippet", forHandle="@" + handle, key=api_key)
                label = f"@{handle}"
            items = found.get("items") or []
            if not items:
                log.warning("YouTube channel %s not found", label)
                continue
            name = source.get("name") or items[0].get("snippet", {}).get("title") or label
            channel_id = items[0].get("id", source.get("channel_id", ""))
            playlist = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        if found_channels is not None:
            found_channels[source_id(source)] = {"channel_id": channel_id, "name": name}

        ids: list[str] = []
        token = None
        while len(ids) < MAX_VIDEOS_PER_CHANNEL:
            params = {"part": "contentDetails", "playlistId": playlist, "maxResults": 50, "key": api_key}
            if token:
                params["pageToken"] = token
            page = _get(session, "playlistItems", **params)
            ids += [i["contentDetails"]["videoId"] for i in page.get("items") or [] if i.get("contentDetails")]
            token = page.get("nextPageToken")
            if not token:
                break
        ids = list(dict.fromkeys(ids))
        films = _films(session, api_key, ids, country, min_minutes)
        for film in films:
            film["channel"] = name
        videos += films
        log.info("YouTube %s: %d videos, %d full-length films", label, len(ids), len(films))
    return videos


def search(
    api_key: str, titles: Iterable[str], *, country: str = "DE", session: requests.Session | None = None
) -> list[dict]:
    """Full-length films that a YouTube search for any of the titles finds (costs 100 quota units)."""
    session = session or requests.Session()
    query = "|".join(f'"{t}"' for t in titles)
    found = _get(
        session, "search", part="snippet", q=query, type="video", videoDuration="long", regionCode=country,
        relevanceLanguage=country_language(country), maxResults=10, key=api_key,
    )
    ids = [i["id"]["videoId"] for i in found.get("items") or [] if (i.get("id") or {}).get("videoId")]
    return _films(session, api_key, ids, country) if ids else []


def quota_day(now: datetime | None = None) -> str:
    """The YouTube quota resets at midnight Pacific time."""
    try:
        from zoneinfo import ZoneInfo

        return (now or datetime.now()).astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
    except Exception:  # no time zone data
        return ((now or datetime.now()).astimezone() - timedelta(hours=8)).date().isoformat()


# ---------------------------------------------------------------- matching
RUNTIME_SLACK_MINUTES = 10  # credits cut, PAL speed-up (4 %), an intro ...
RUNTIME_SLACK_SHARE = 0.12


def runtime_fits(minutes: float | None, runtime: int | None) -> bool:
    """Is a video about as long as the film (its runtime on TMDB/JustWatch)? Unknown: yes."""
    if not minutes or not runtime:
        return True
    return abs(minutes - runtime) <= max(RUNTIME_SLACK_MINUTES, runtime * RUNTIME_SLACK_SHARE)


class Matcher:
    def __init__(self, videos: Iterable[dict]) -> None:
        self._by_head: dict[str, list[dict]] = {}
        for video in videos:
            if is_store_channel(video.get("channel_id"), video.get("channel")):
                continue
            title = video.get("title", "")
            years = [int(y) for y in _YEAR_RE.findall(title)]
            normalized = normalize(title)
            for head in title_heads(title):
                self._by_head.setdefault(head, []).append({**video, "years": years, "_norm": normalized})

    def find(
        self, titles: Iterable[str | None], year: int | None, hidden: set[str] = frozenset(),
        runtime: int | None = None, country: str | None = None,
    ) -> dict | None:
        for title in titles:
            key = normalize(title or "")
            if len(key) < 2:
                continue
            for video in self._by_head.get(key, []):
                if video.get("id") in hidden or video.get("channel_id") in hidden:
                    continue  # marked as fake
                if not plays_in(video, country):
                    continue  # not in this country
                years = video["years"]
                if year and years and not any(abs(y - year) <= 1 for y in years):
                    continue  # another film with the same title
                if about_the_film(video["_norm"][len(key):]):
                    continue  # a review, trailer, reaction, ...
                if not runtime_fits(video.get("minutes"), runtime):
                    continue  # a cut version, a loop, another film ...
                return {k: v for k, v in video.items() if k != "_norm"}
        return None


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def unique_titles(titles: Iterable[str | None]) -> list[str]:
    seen, out = set(), []
    for title in titles:
        key = normalize(title or "")
        if len(key) >= 2 and key not in seen:
            seen.add(key)
            out.append(title.strip())
    return out


class YouTubeSource:
    """Free films on YouTube: the weekly scan, the daily search, and adding offers to results."""

    def __init__(
        self,
        path: str | Path,
        api_key: str,
        channels: list[dict] | None = None,
        *,
        country: str = "DE",
        language: str = "de",
        session: requests.Session | None = None,
        budget: int = SEARCH_BUDGET,
        clock=datetime.now,
    ) -> None:
        self.path = Path(path)
        self.state_path = self.path.with_name(self.path.stem + "_state.json")
        self.language = language  # video titles are mostly in the country's language
        self.api_key = api_key
        self.channels = channels if channels is not None else default_channels()
        self.country = country
        self.session = session
        self.budget = budget
        self.clock = clock
        self._lock = threading.RLock()
        self._data = self._read(self.path)
        self._state = self._read(self.state_path)
        # goes up whenever the films found change: profiles then need the new links
        self.version = 1
        self._forget_store_channel()
        self._old_scan_for_home_only()
        self._matcher = Matcher(self._data.get("videos") or [])

    def _old_scan_for_home_only(self) -> None:
        """Scans before countries were kept only have videos that play here: only here, till the next scan."""
        if self._data.get("videos") and not self._data.get("all_countries"):
            for video in self._data["videos"]:
                video.setdefault("regions", {"allowed": [self.country]})
        for skey, record in self._state.get("films", {}).items():
            if record.get("video") and "regions" not in record["video"]:
                record["video"]["regions"] = {"allowed": [self.split_key(skey)[0]]}

    # ------------------------------------------------------------- countries
    def search_key(self, key: str, country: str | None = None) -> str:
        """Where a film's search is kept: films searched for another country are kept apart."""
        country = country or self.country
        return key if country == self.country else f"{country}::{key}"

    def split_key(self, skey: str) -> tuple[str, str]:
        m = _SEARCH_KEY_RE.match(skey)
        return (m.group(1), m.group(2)) if m else (self.country, skey)

    def language_for(self, country: str | None) -> str:
        """The language most video titles are in, in the country."""
        return self.language if not country or country == self.country else country_language(country)

    @staticmethod
    def _not_a_film(name: str | None, video: dict) -> bool:
        """A review, trailer, ... of the film called ``name`` (checked after the film's title)."""
        title = normalize(video.get("title", ""))
        key = normalize(name or "")
        rest = title[len(key):] if key and title.startswith(key) else title
        return about_the_film(rest)

    def _forget_store_channel(self) -> None:
        """Clean up older state: suggestions become finds; the store, reviews etc. and blocked channels go."""
        changed = False
        films = self._state.setdefault("films", {})
        for suggestion in self._state.pop("suggestions", {}).values():  # from when admins had to trust
            changed = True
            for key, film in suggestion.get("films", {}).items():
                if film.get("video"):
                    films[key] = {"checked": self.clock().isoformat(timespec="seconds"), "video": film["video"]}
        if "ignored" in self._state:  # ids only, from before "blocked" had names
            blocked = self._state.setdefault("blocked", [])
            for channel_id in self._state.pop("ignored"):
                if not any(b["channel_id"] == channel_id for b in blocked):
                    blocked.append({"channel_id": channel_id, "name": channel_id})
            changed = True
        blocked = self.blocked_ids()
        for key, record in self._state.get("films", {}).items():
            video = record.get("video")
            if video and (is_store_channel(video.get("channel_id"), video.get("channel"))
                          or video.get("channel_id") in blocked
                          or self._not_a_film(key.rpartition("|")[0], video)):
                record["video"] = None
                changed = True
        if changed:
            self._save_state(changed=True)

    # ------------------------------------------------------------- storage
    @staticmethod
    def _read(path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def _save_state(self, changed: bool = False) -> None:
        self._write(self.state_path, self._state)
        if changed:
            self.version += 1

    def _section(self, name: str, default):
        return self._state.setdefault(name, default)

    # ------------------------------------------------------------- sources
    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    @property
    def sources(self) -> list[dict]:
        """Configured sources plus channels an admin trusted (in earlier versions)."""
        with self._lock:
            out = list(self.channels)
            known = {source_id(s) for s in out}
            for channel in self._state.get("trusted", []):
                if channel["channel_id"] not in known:
                    out.append(channel)
            return out

    def trusted_channel_ids(self) -> set[str]:
        with self._lock:
            ids = {c.get("channel_id") for c in (self._data.get("source_channels") or {}).values()}
            ids |= {s["channel_id"] for s in self.sources if s.get("channel_id")}
            ids.discard("")
            ids.discard(None)
            return ids

    def blocked_ids(self) -> set[str]:
        return {b["channel_id"] for b in self._state.get("blocked", [])}

    def due(self, now: datetime | None = None) -> bool:
        if not self.enabled or not self.sources:
            return False
        try:
            scanned = datetime.fromisoformat(self._data["scanned"])
        except (KeyError, TypeError, ValueError):
            return True
        if self._data.get("channels") != [source_id(c) for c in self.sources]:
            return True  # the list of sources changed
        if not self._data.get("all_countries"):
            return True  # scanned for one country only
        return (now or self.clock()) - scanned >= SCAN_EVERY

    def scan(self) -> int:
        """Read the sources again; returns the number of films found. Raises YouTubeError."""
        sources = self.sources
        found_channels: dict = {}
        videos = scan(self.api_key, sources, country=None, session=self.session, found_channels=found_channels)
        data = {
            "scanned": self.clock().isoformat(timespec="seconds"),
            "all_countries": True,  # each video keeps where it plays
            "channels": [source_id(c) for c in sources],
            "source_channels": found_channels,
            "videos": videos,
        }
        self._write(self.path, data)
        with self._lock:
            self._data = data
            self._matcher = Matcher(videos)
            self.version += 1
        self._check_search_finds()
        return len(videos)

    def _check_search_finds(self) -> None:
        """Films found by searching: still there? (1 quota unit per 50 films)"""
        with self._lock:
            films = self._section("films", {})
            ids = list({r["video"]["id"] for r in films.values() if r.get("video")})
        if not ids:
            return
        try:
            still = {v["id"]: v for v in _films(self.session or requests.Session(), self.api_key, ids, None)}
        except YouTubeError as exc:
            log.warning("YouTube: could not check films found by searching: %s", exc)
            return
        with self._lock:
            now = self.clock().isoformat(timespec="seconds")
            for skey, record in films.items():
                video = record.get("video")
                if not video:
                    continue
                current = still.get(video["id"])
                if current is None or not plays_in(current, self.split_key(skey)[0]):
                    record["video"] = None  # gone, or not in that country any more
                    record["checked"] = now
                elif current.get("regions"):
                    video["regions"] = current["regions"]
                else:
                    video.pop("regions", None)
            self._save_state(changed=True)

    # ------------------------------------------------------------- searching
    def searches_left(self) -> int:
        with self._lock:
            quota = self._state.get("quota") or {}
            if quota.get("day") != quota_day(self.clock()):
                return self.budget
            return 0 if quota.get("exhausted") else max(0, self.budget - quota.get("used", 0))

    def _used_today(self) -> dict:
        quota = self._state.get("quota") or {}
        return quota if quota.get("day") == quota_day(self.clock()) else {}

    def quota_exhausted(self) -> bool:
        """YouTube itself said no more today (the key's real quota, maybe also used elsewhere)."""
        with self._lock:
            return bool(self._used_today().get("exhausted"))

    def extra_searches(self) -> tuple[int, int]:
        """Searches beyond the daily budget today (admins), and about how many more YouTube allows."""
        with self._lock:
            quota = self._used_today()
            used = quota.get("used", 0)
            left = 0 if quota.get("exhausted") else max(0, QUOTA_SEARCHES - max(used, self.budget))
            return max(0, used - self.budget), left

    def _count_search(self, used_up: bool = False) -> None:
        day = quota_day(self.clock())
        quota = self._state.get("quota") or {}
        if quota.get("day") != day:
            quota = {"day": day, "used": 0}
        if used_up:  # YouTube said so: nothing more today, also not beyond the budget
            quota["used"] = max(quota["used"], self.budget)
            quota["exhausted"] = True
        else:
            quota["used"] += 1
        self._state["quota"] = quota

    def _found_for(self, key: str, country: str | None) -> list[dict]:
        """Videos searches found for the film (for any country) that play in the country, its own first."""
        country = country or self.country
        films = self._state.get("films", {})
        own = self.search_key(key, country)
        out = []
        for skey in [own] + [k for k in films if k != own]:
            record = films.get(skey) or {}
            video = record.get("video")
            if video and self.split_key(skey)[1] == key and plays_in(video, country):
                out.append(video)
        return out

    def wants_search(self, key: str, country: str | None = None) -> bool:
        if self._found_for(key, country):
            return False  # found (maybe by a search for another country): checked with the weekly scan
        record = self._state.get("films", {}).get(self.search_key(key, country))
        if record is None:
            return True
        if record.get("video"):
            return False  # found: checked again with the weekly scan
        try:
            return self.clock() - datetime.fromisoformat(record["checked"]) >= NOT_FOUND_AGAIN
        except (KeyError, TypeError, ValueError):
            return True

    def last_searched(self, key: str, country: str | None = None) -> str | None:
        """When the film was last searched for (and not found), or None if never."""
        return (self._state.get("films", {}).get(self.search_key(key, country)) or {}).get("checked")

    def search(self, candidates: Iterable[tuple], *, beyond_budget: bool = False) -> list[str]:
        """Search films (key, name, year, titles[, runtime[, country]]) not yet found; returns the keys found.

        Never-searched films first, then the ones searched longest ago; stops when
        today's searches are used up. ``beyond_budget`` (an admin asked for these films):
        only YouTube's own quota stops it.
        """
        if not self.enabled:
            return []
        with self._lock:
            films = self._section("films", {})
            todo = [c for c in candidates if self.wants_search(c[0], c[5] if len(c) > 5 else None)]
        todo.sort(key=lambda c: films.get(self.search_key(c[0], c[5] if len(c) > 5 else None), {}).get("checked", ""))
        found = []
        searched = 0
        session = self.session or requests.Session()
        for candidate in todo:
            key, name, year, titles = candidate[:4]
            runtime = candidate[4] if len(candidate) > 4 else None
            country = (candidate[5] if len(candidate) > 5 else None) or self.country
            titles = unique_titles(titles)[:3]
            if not titles or (self.quota_exhausted() if beyond_budget else self.searches_left() <= 0):
                break
            try:
                results = search(self.api_key, titles, country=country, session=session)
            except YouTubeError as exc:
                with self._lock:
                    if "quota" in str(exc).lower():
                        self._count_search(used_up=True)
                    self._save_state()
                log.warning("YouTube search stopped: %s", exc)
                break
            searched += 1
            video = Matcher(results).find(titles, year, runtime=runtime)
            with self._lock:
                self._count_search()
                record = {"checked": self.clock().isoformat(timespec="seconds"), "video": None}
                if video is not None and video["channel_id"] not in self.blocked_ids():
                    record["video"] = {k: v for k, v in video.items() if k != "years"}
                    found.append(key)
                films[self.search_key(key, country)] = record
                self._save_state(changed=record["video"] is not None)
        if beyond_budget:  # one film for an admin: the daily search's summary stays
            return found
        with self._lock:
            self._state["last_search"] = {
                "at": self.clock().isoformat(timespec="seconds"),
                "searched": searched,
                "found": len(found),
                "waiting": max(0, len(todo) - searched),
            }
            self._save_state()
        if searched:
            log.info("YouTube search: %d film(s) searched, %d found, %d searches left today",
                     searched, len(found), self.searches_left())
        return found

    # ------------------------------------------------------------- admin choices
    def block(self, channel_id: str, by: str = "") -> None:
        """Films from this channel are never shown again (fake or wrong uploads)."""
        with self._lock:
            films = self._section("films", {})
            name = next((r["video"].get("channel") for r in films.values()
                         if r.get("video") and r["video"].get("channel_id") == channel_id), None)
            if name is None:
                raise YouTubeError("No films from this channel.")
            now = self.clock().isoformat(timespec="seconds")
            for record in films.values():
                if record.get("video") and record["video"].get("channel_id") == channel_id:
                    record["video"] = None
                    record["checked"] = now
            blocked = self._section("blocked", [])
            if not any(b["channel_id"] == channel_id for b in blocked):
                blocked.append({"channel_id": channel_id, "name": name, **({"by": by} if by else {})})
            self._save_state(changed=True)

    def report_fake(self, video_id: str, by: str = "") -> dict:
        """Someone marked a found video as fake.

        A channel the search found gets blocked; on a channel we read every week only that video goes.
        Returns what happened: {"blocked": channel name} or {"hidden": video title}.
        """
        with self._lock:
            video = next((r["video"] for r in self._state.get("films", {}).values()
                          if r.get("video") and r["video"].get("id") == video_id), None)
            if video is None:
                video = next((v for v in self._data.get("videos") or [] if v.get("id") == video_id), None)
                if video is None:
                    raise YouTubeError("Unknown video.")
                hidden = self._section("hidden", [])
                if not any(v["id"] == video_id for v in hidden):
                    hidden.append({"id": video_id, "title": video.get("title", ""), "channel": video.get("channel", ""),
                                   "by": by})
                self._save_state(changed=True)
                return {"hidden": video.get("title", "")}
            channel_id = video.get("channel_id")
            self.block(channel_id, by=by)
            return {"blocked": video.get("channel", "")}

    def unhide(self, video_id: str) -> None:
        with self._lock:
            self._state["hidden"] = [v for v in self._section("hidden", []) if v["id"] != video_id]
            self._save_state(changed=True)

    def unblock(self, channel_id: str) -> None:
        with self._lock:
            self._state["blocked"] = [b for b in self._section("blocked", []) if b["channel_id"] != channel_id]
            self._save_state(changed=True)

    def untrust(self, channel_id: str) -> None:
        with self._lock:
            trusted = self._section("trusted", [])
            self._state["trusted"] = [c for c in trusted if c["channel_id"] != channel_id]
            for record in self._section("films", {}).values():
                if record.get("video") and record["video"].get("channel_id") == channel_id:
                    record["video"] = None
            self._save_state(changed=True)

    def status(self) -> dict:
        with self._lock:
            names = self._data.get("source_channels") or {}
            trusted = {c["channel_id"] for c in self._state.get("trusted", [])}
            films = self._state.get("films", {})
            return {
                "enabled": self.enabled,
                "scanned": self._data.get("scanned"),
                "films": len(self._data.get("videos") or []) + sum(1 for r in films.values() if r.get("video")),
                "sources": [
                    {
                        "id": source_id(s),
                        "name": s.get("name") or (names.get(source_id(s)) or {}).get("name") or source_id(s),
                        "removable": s.get("channel_id") in trusted,
                    }
                    for s in self.sources
                ],
                "searches_left": self.searches_left(),
                "extra_searches": self.extra_searches()[0],
                "extra_left": self.extra_searches()[1],
                "quota_exhausted": self.quota_exhausted(),
                "budget": self.budget,
                "searched": len(films),
                "last_search": self._state.get("last_search"),
                "found_channels": self._found_channels(films),
                "blocked": list(self._state.get("blocked", [])),
                "hidden": list(self._state.get("hidden", [])),
            }

    @staticmethod
    def _found_channels(films: dict) -> list[dict]:
        """Films found by searching, by channel, most films first."""
        channels: dict[str, dict] = {}
        for skey, record in films.items():
            video = record.get("video")
            if not video:
                continue
            country, key = _SEARCH_KEY_RE.match(skey).groups() if _SEARCH_KEY_RE.match(skey) else (None, skey)
            channel = channels.setdefault(video["channel_id"], {
                "channel_id": video["channel_id"], "name": video.get("channel", ""),
                "url": f"https://www.youtube.com/channel/{video['channel_id']}", "films": []})
            name, _, year = key.rpartition("|")
            channel["films"].append({"key": key, "country": country, "url": video_url(video["id"]),
                                     "title": video.get("title", ""),
                                     "minutes": video.get("minutes"), "year": int(year) if year.isdigit() else None})
        return sorted(channels.values(), key=lambda c: (-len(c["films"]), c["name"].lower()))

    # ------------------------------------------------------------- results
    def apply(
        self, entries, results: dict[str, Availability], extra_titles: dict[str, str | None] | None = None,
        country: str | None = None,
    ) -> dict[str, Availability]:
        """Results with a YouTube offer added to films found on YouTube (new objects).

        ``extra_titles``: more titles per entry key to look for, e.g. in the country's language.
        ``country``: where the profile is (default: this source's country); videos must play there.
        """
        extra_titles = extra_titles or {}
        country = country or self.country
        with self._lock:
            matcher = self._matcher
            searched = {e.key: self._found_for(e.key, country) for e in entries}
            blocked = self.blocked_ids()
            hidden = {v["id"] for v in self._state.get("hidden", [])}
        out = dict(results)
        for entry in entries:
            availability = results.get(entry.key)
            if availability is None:
                continue
            titles = [entry.name, availability.title, extra_titles.get(entry.key)]
            runtime = availability.runtime
            video = matcher.find(titles, entry.year or availability.year, hidden | blocked, runtime, country)
            if video is None:
                video = next((v for v in searched.get(entry.key, [])
                              if v.get("channel_id") not in blocked and v.get("id") not in hidden
                              and runtime_fits(v.get("minutes"), runtime)), None)
            if video is None:
                continue
            offers = [o for o in availability.offers if not (o.provider == PROVIDER and o.type == OFFER_TYPE)]
            # the channel goes where the quality usually is: the offer's tooltip shows it
            offers.append(Offer(PROVIDER, OFFER_TYPE, url=video_url(video["id"]), quality=video.get("channel")))
            out[entry.key] = replace(availability, found=True, offers=offers)
        return out
