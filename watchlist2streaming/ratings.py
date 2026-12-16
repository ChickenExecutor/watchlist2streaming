"""Average Letterboxd ratings for watchlist films.

Letterboxd has no public API without a key, so the rating is read from each
film's page (``letterboxd.com/film/<slug>/``), like a browser would. That is
one request per film, so results are cached for a week and fetched slowly.
Like the watchlist sync this may go against Letterboxd's Terms of Use; the
GUIs only fetch ratings after the user confirmed that notice.
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import requests

from .backends.base import new_session, request_with_retry
from .models import WatchlistEntry

RATING_TTL = 7 * 24 * 3600
ALLOWED_HOSTS = {"letterboxd.com", "www.letterboxd.com", "boxd.it"}
SLUG_RE = re.compile(r"^https://letterboxd\.com/film/([^/?#]+)/?")


@dataclass(frozen=True)
class Rating:
    value: float | None  # average out of 5; None = not enough ratings yet
    count: int | None = None

    def label(self) -> str:
        return f"{self.value:.1f}" if self.value is not None else ""


class RatingError(RuntimeError):
    """Letterboxd can't be reached or refuses requests: stop trying for now."""


def film_url(uri: str | None) -> str | None:
    """The Letterboxd link of a watchlist entry, if it is one (no other hosts are fetched)."""
    if not uri:
        return None
    parsed = urlparse(uri.strip())
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ALLOWED_HOSTS:
        return None
    return "https://" + parsed.hostname + (parsed.path or "/")


def _number(text: str) -> float | None:
    try:
        return float(text.replace(",", ""))
    except ValueError:
        return None


def parse_rating(page: str) -> Rating | None:
    """Rating from a film page; None if the page has none (e.g. too few ratings)."""
    # JSON-LD: "aggregateRating": {"ratingValue": 3.93, "ratingCount": 123456, ...}
    block = re.search(r'"aggregateRating"\s*:\s*\{([^{}]*)\}', page)
    if block:
        value = re.search(r'"ratingValue"\s*:\s*"?([0-9.]+)', block.group(1))
        count = re.search(r'"ratingCount"\s*:\s*"?([0-9]+)', block.group(1))
        if value and _number(value.group(1)) is not None:
            return Rating(round(float(value.group(1)), 2), int(count.group(1)) if count else None)
    # <meta name="twitter:data2" content="3.93 out of 5">
    meta = re.search(r'content="([0-9.]+) out of 5"', page)
    if meta and _number(meta.group(1)) is not None:
        return Rating(round(float(meta.group(1)), 2))
    # rating histogram: title="Weighted average of 3.93 based on 123,456 ratings"
    hist = re.search(r"average of ([0-9.]+) based on ([0-9,.]+)", html.unescape(page))
    if hist and _number(hist.group(1)) is not None:
        count = _number(hist.group(2))
        return Rating(round(float(hist.group(1)), 2), int(count) if count else None)
    return None


class RatingCache:
    """JSON file: Letterboxd URL -> rating, with the time it was fetched."""

    def __init__(self, path: str | Path, ttl: float = RATING_TTL) -> None:
        self.path = Path(path)
        self.ttl = ttl
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self.version = 0  # counts changes: pages built from ratings know when to be built again
        self._data: dict[str, dict] = {}
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._data = {}

    def get(self, url: str) -> tuple[bool, Rating | None]:
        """(found in cache and fresh, rating)."""
        with self._lock:
            item = self._data.get(url)
        if not item or time.time() - item.get("t", 0) > self.ttl:
            return False, None
        value = item.get("v")
        return True, (Rating(value, item.get("n")) if value is not None else None)

    def peek(self, url: str) -> tuple[bool, Rating | None]:
        """(known at all, rating), however old: for showing, not for deciding what to fetch."""
        with self._lock:
            item = self._data.get(url)
        if not item:
            return False, None
        value = item.get("v")
        return True, (Rating(value, item.get("n")) if value is not None else None)

    def set(self, url: str, rating: Rating | None) -> None:
        with self._lock:
            self.version += 1
            self._data[url] = {
                "t": time.time(),
                "v": rating.value if rating else None,
                "n": rating.count if rating else None,
            }

    def save(self) -> None:
        with self._save_lock:  # two refreshes may save at once: one temp file at a time
            with self._lock:
                payload = json.dumps(self._data)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(self.path)


def fetch_rating(session: requests.Session, url: str) -> Rating | None:
    """Rating for one film page. Raises RatingError if Letterboxd can't be used right now."""
    try:
        response = request_with_retry(session, "GET", url, retries=2)
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status == 404:
            return None  # film page gone: nothing to show
        raise RatingError(f"Letterboxd returned HTTP {status}") from exc
    except requests.RequestException as exc:
        raise RatingError(f"Could not reach Letterboxd ({type(exc).__name__})") from exc
    rating = parse_rating(response.text)
    if rating is None:
        # older or very new films: the average is only on the histogram fragment
        slug = SLUG_RE.match(response.url or "")
        if slug:
            hist_url = f"https://letterboxd.com/csi/film/{slug.group(1)}/rating-histogram/"
            try:
                rating = parse_rating(request_with_retry(session, "GET", hist_url, retries=1).text)
            except requests.RequestException:
                rating = None
    return rating


ProgressCallback = Callable[[int, int], None]


def fetch_ratings(
    entries: list[WatchlistEntry],
    cache: RatingCache,
    *,
    session: requests.Session | None = None,
    workers: int = 2,
    delay: float = 0.3,
    progress: ProgressCallback | None = None,
) -> tuple[dict[str, Rating], str | None]:
    """Ratings per entry key from the cache, fetching what's missing.

    Returns the ratings and an error message if Letterboxd stopped answering
    (what was fetched until then is kept and cached).
    """
    ratings: dict[str, Rating] = {}
    todo: dict[str, list[WatchlistEntry]] = {}
    for entry in entries:
        url = film_url(entry.uri)
        if not url:
            continue
        fresh, rating = cache.get(url)
        if fresh:
            if rating:
                ratings[entry.key] = rating
        else:
            todo.setdefault(url, []).append(entry)
    if not todo:
        return ratings, None

    session = session or new_session()
    session.headers.setdefault("Accept", "text/html")
    stop = threading.Event()
    error: list[str] = []

    def work(url: str) -> Rating | None:
        if stop.is_set():
            raise RatingError("stopped")
        try:
            return fetch_rating(session, url)
        finally:
            time.sleep(delay)  # be gentle

    done, total = 0, len(todo)
    if progress:
        progress(0, total)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(work, url): url for url in todo}
        for future in as_completed(futures):
            url = futures[future]
            try:
                rating = future.result()
            except CancelledError:
                continue
            except RatingError as exc:
                if not stop.is_set():
                    error.append(str(exc))
                    stop.set()
                    for f in futures:
                        f.cancel()
                continue
            cache.set(url, rating)
            if rating:
                for entry in todo[url]:
                    ratings[entry.key] = rating
            done += 1
            if progress:
                progress(done, total)
    cache.save()
    return ratings, (error[0] if error else None)
