"""Full films that official channels put on YouTube for free.

Some rights holders publish whole films on their own YouTube channels (in
Germany e.g. Netzkino), and YouTube itself shows films for free with ads, collected
in playlists. Once a week the channels' uploads and the playlists in
``youtube_channels.json`` (or ``W2S_YOUTUBE_CHANNELS``) are read with the
YouTube Data API (needs ``YOUTUBE_API_KEY``) into ``youtube.json``: only public
videos of at least 45 minutes that are not blocked in the country.

A film counts as on YouTube when a video title starts with the film's title
(original, translated, or in the country's language) followed by a separator
such as "(", "|" or " - ", and any year in the video title fits the film's year.
Matches are added as a free-with-ads offer from "YouTube".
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

from .models import Availability, Offer

log = logging.getLogger(__name__)

API = "https://www.googleapis.com/youtube/v3"
PROVIDER = "YouTube"
OFFER_TYPE = "ads"
MIN_MINUTES = 45
SCAN_EVERY = timedelta(days=7)
MAX_VIDEOS_PER_CHANNEL = 20000
CHANNELS_FILE = Path(__file__).with_name("youtube_channels.json")

# where a film title can end inside a video title
_SEPARATOR_RE = re.compile(r"\s*(?:\(|\[|\||｜|:|\s[-–—]\s|\s[-–—]$|,\s|\s/\s)")
_YEAR_RE = re.compile(r"(?<!\d)(19\d\d|20\d\d)(?!\d)")
_DURATION_RE = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


class YouTubeError(Exception):
    pass


def default_channels() -> list[dict]:
    try:
        return json.loads(CHANNELS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


_PLAYLIST_RE = re.compile(r"^(?:PL|UU|OL|FL|LL|RD)[A-Za-z0-9_-]{10,}$")
_LIST_PARAM_RE = re.compile(r"[?&]list=([A-Za-z0-9_-]+)")
_HANDLE_URL_RE = re.compile(r"youtube\.com/@([A-Za-z0-9._-]+)")


def parse_source(text: str) -> dict | None:
    """A channel handle, a playlist id, or a YouTube link to either -> source entry."""
    text = text.strip()
    if not text:
        return None
    m = _LIST_PARAM_RE.search(text)
    if m:
        return {"playlist": m.group(1)}
    m = _HANDLE_URL_RE.search(text)
    if m:
        return {"handle": m.group(1)}
    if _PLAYLIST_RE.match(text):
        return {"playlist": text}
    return {"handle": text.lstrip("@")}


def channels_from_env(value: str) -> list[dict]:
    """``"netzkino, @other, PL..."`` -> source entries."""
    return [s for s in (parse_source(part) for part in value.split(",")) if s]


def source_id(source: dict) -> str:
    return source.get("playlist") or source.get("handle") or ""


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
    restriction = (details.get("contentDetails") or {}).get("regionRestriction") or {}
    if "allowed" in restriction and country not in restriction["allowed"]:
        return False
    return country not in restriction.get("blocked", [])


# ---------------------------------------------------------------- scanning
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


def scan(
    api_key: str,
    channels: Iterable[dict],
    *,
    country: str = "DE",
    session: requests.Session | None = None,
    min_minutes: float = MIN_MINUTES,
) -> list[dict]:
    """Full-length videos of the channels: [{"id", "title", "channel", "minutes"}]."""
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
            label = f"playlist {snippet.get('title') or playlist}"
        else:
            handle = str(source.get("handle", "")).lstrip("@")
            if not handle:
                continue
            found = _get(session, "channels", part="contentDetails,snippet", forHandle="@" + handle, key=api_key)
            items = found.get("items") or []
            if not items:
                log.warning("YouTube channel @%s not found", handle)
                continue
            name = source.get("name") or items[0].get("snippet", {}).get("title") or handle
            playlist = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
            label = f"@{handle}"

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

        kept = readable = 0
        for start in range(0, len(ids), 50):
            batch = _get(
                session, "videos", part="snippet,contentDetails,status", id=",".join(ids[start:start + 50]),
                maxResults=50, key=api_key,
            )
            for item in batch.get("items") or []:
                readable += 1
                minutes = parse_duration((item.get("contentDetails") or {}).get("duration", ""))
                if minutes < min_minutes or (item.get("status") or {}).get("privacyStatus") != "public":
                    continue
                if not available_in(item, country):
                    continue
                videos.append({
                    "id": item["id"],
                    "title": (item.get("snippet") or {}).get("title", ""),
                    "channel": name,
                    "minutes": round(minutes),
                })
                kept += 1
        log.info("YouTube %s: %d videos (%d with details), %d full-length films available here",
                 label, len(ids), readable, kept)
    return videos


# ---------------------------------------------------------------- matching
class Matcher:
    def __init__(self, videos: Iterable[dict]) -> None:
        self._by_head: dict[str, list[dict]] = {}
        for video in videos:
            years = [int(y) for y in _YEAR_RE.findall(video.get("title", ""))]
            for head in title_heads(video.get("title", "")):
                self._by_head.setdefault(head, []).append({**video, "years": years})

    def find(self, titles: Iterable[str | None], year: int | None) -> dict | None:
        for title in titles:
            key = normalize(title or "")
            if len(key) < 2:
                continue
            for video in self._by_head.get(key, []):
                years = video["years"]
                if year and years and not any(abs(y - year) <= 1 for y in years):
                    continue  # another film with the same title
                return video
        return None


def video_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


class YouTubeSource:
    """The stored index of free films, its weekly scan, and adding offers to results."""

    def __init__(
        self,
        path: str | Path,
        api_key: str,
        channels: list[dict] | None = None,
        *,
        country: str = "DE",
        language: str = "de",
        session: requests.Session | None = None,
    ) -> None:
        self.path = Path(path)
        self.language = language  # video titles are mostly in the country's language
        self.api_key = api_key
        self.channels = channels if channels is not None else default_channels()
        self.country = country
        self.session = session
        self._lock = threading.Lock()
        self._data = self._load()
        self._matcher = Matcher(self._data.get("videos") or [])

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.channels)

    def due(self, now: datetime | None = None) -> bool:
        if not self.enabled:
            return False
        try:
            scanned = datetime.fromisoformat(self._data["scanned"])
        except (KeyError, TypeError, ValueError):
            return True
        if self._data.get("channels") != [source_id(c) for c in self.channels]:
            return True  # the channel list changed
        return (now or datetime.now()) - scanned >= SCAN_EVERY

    def scan(self) -> int:
        """Read the channels again; returns the number of films found. Raises YouTubeError."""
        videos = scan(self.api_key, self.channels, country=self.country, session=self.session)
        data = {
            "scanned": datetime.now().isoformat(timespec="seconds"),
            "channels": [source_id(c) for c in self.channels],
            "videos": videos,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        with self._lock:
            self._data = data
            self._matcher = Matcher(videos)
        return len(videos)

    def apply(
        self, entries, results: dict[str, Availability], extra_titles: dict[str, str | None] | None = None
    ) -> dict[str, Availability]:
        """Results with a YouTube offer added to films found on the channels (new objects).

        ``extra_titles``: more titles per entry key to look for, e.g. in the country's language.
        """
        extra_titles = extra_titles or {}
        with self._lock:
            matcher = self._matcher
        out = dict(results)
        for entry in entries:
            availability = results.get(entry.key)
            if availability is None:
                continue
            titles = [entry.name, availability.title, extra_titles.get(entry.key)]
            video = matcher.find(titles, entry.year or availability.year)
            if video is None:
                continue
            offers = [o for o in availability.offers if not (o.provider == PROVIDER and o.type == OFFER_TYPE)]
            # the channel goes where the quality usually is: the offer's tooltip shows it
            offers.append(Offer(PROVIDER, OFFER_TYPE, url=video_url(video["id"]), quality=video.get("channel")))
            out[entry.key] = replace(availability, found=True, offers=offers)
        return out
