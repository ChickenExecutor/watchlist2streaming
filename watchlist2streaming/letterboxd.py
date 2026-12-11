"""Read a member's public watchlist straight from letterboxd.com.

Letterboxd has no public API without a key, so this reads the watchlist pages
(``/<username>/watchlist/page/N/``) like a browser would. It only works for
public watchlists, and it depends on the site's HTML: if Letterboxd changes
it, sync fails with a clear error and the CSV upload keeps working.

The result is written as a Letterboxd-format ``watchlist.csv``, so the rest of
the app does not care where the watchlist came from.
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

import requests

from .backends.base import new_session, request_with_retry
from .models import WatchlistEntry
from .watchlist import parse_watchlist

SITE = "https://letterboxd.com"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")
YEAR_SUFFIX_RE = re.compile(r"^(?P<name>.*?)\s*\((?P<year>\d{4})\)\s*$")
MAX_PAGES = 200


class LetterboxdError(RuntimeError):
    pass


@dataclass
class ScrapedFilm:
    slug: str
    name: str | None = None
    year: int | None = None

    @property
    def url(self) -> str:
        return f"{SITE}/film/{self.slug}/"


def _split_year(text: str | None) -> tuple[str | None, int | None]:
    if not text:
        return None, None
    text = text.strip()
    m = YEAR_SUFFIX_RE.match(text)
    if m:
        return m.group("name"), int(m.group("year"))
    return text, None


def _slug_from_link(link: str | None) -> str | None:
    m = re.match(r"^(?:https?://letterboxd\.com)?/film/([^/]+)/?", link or "")
    return m.group(1) if m else None


class _PosterParser(HTMLParser):
    """Collects film posters from a watchlist page.

    Handles both the classic markup (``data-film-slug`` on a poster div, title
    in the ``<img alt>``) and the newer React markup (``data-item-slug`` and
    ``data-item-name="Title (Year)"``).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.films: dict[str, ScrapedFilm] = {}
        self._current: ScrapedFilm | None = None
        self.next_page = False
        self.max_page = 1

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {k: (v or "") for k, v in attrs_list}

        if tag == "a":
            if "next" in attrs.get("class", "").split():
                self.next_page = True
            m = re.search(r"/watchlist/(?:.*/)?page/(\d+)/?$", attrs.get("href", ""))
            if m:
                self.max_page = max(self.max_page, int(m.group(1)))

        slug = (
            attrs.get("data-item-slug")
            or attrs.get("data-film-slug")
            or _slug_from_link(attrs.get("data-item-link"))
            or _slug_from_link(attrs.get("data-target-link"))
        )
        if slug:
            film = self.films.setdefault(slug, ScrapedFilm(slug))
            name, year = _split_year(
                attrs.get("data-item-full-display-name")
                or attrs.get("data-item-name")
                or attrs.get("data-film-name")
            )
            film.name = film.name or name
            year_attr = attrs.get("data-film-release-year") or attrs.get("data-item-release-year") or ""
            film.year = film.year or year or (int(year_attr) if year_attr.isdigit() else None)
            self._current = film
            return

        if tag == "img" and self._current is not None and not self._current.name:
            name, year = _split_year(attrs.get("alt"))
            if name and not name.lower().startswith("poster for"):
                self._current.name = name
            self._current.year = self._current.year or year


def parse_watchlist_page(html_text: str) -> tuple[list[ScrapedFilm], int, bool]:
    """Return the films on one page, the highest page number linked, and whether a "next" link exists."""
    parser = _PosterParser()
    parser.feed(html_text)
    return list(parser.films.values()), parser.max_page, parser.next_page


def parse_film_page(html_text: str) -> tuple[str | None, int | None]:
    """Title and year from a film page's ``og:title`` ("Title (Year)")."""
    m = re.search(
        r'<meta\s+property="og:title"\s+content="([^"]+)"', html_text
    ) or re.search(r'<meta\s+content="([^"]+)"\s+property="og:title"', html_text)
    if not m:
        return None, None
    return _split_year(html.unescape(m.group(1)))


class LetterboxdClient:
    def __init__(
        self,
        session: requests.Session | None = None,
        film_cache_path: str | Path | None = None,
        delay: float = 0.5,
    ) -> None:
        self.session = session or new_session()
        self.session.headers.setdefault("Accept", "text/html")
        self.film_cache_path = Path(film_cache_path) if film_cache_path else None
        self.delay = delay
        self._film_cache: dict[str, list] = {}
        if self.film_cache_path and self.film_cache_path.exists():
            try:
                self._film_cache = json.loads(self.film_cache_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self._film_cache = {}

    def _get(self, url: str) -> requests.Response:
        try:
            return request_with_retry(self.session, "GET", url, retries=2)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status == 404:
                raise LetterboxdError("Letterboxd user not found (check the username).") from exc
            if status == 403:
                raise LetterboxdError(
                    "Letterboxd refused the request (HTTP 403). Use the CSV upload instead."
                ) from exc
            raise LetterboxdError(f"Letterboxd request failed: {exc}") from exc
        except requests.RequestException as exc:
            raise LetterboxdError(f"Could not reach Letterboxd ({type(exc).__name__}).") from exc

    def fetch_watchlist(self, username: str) -> list[ScrapedFilm]:
        username = username.strip().lstrip("@")
        if not USERNAME_RE.match(username):
            raise LetterboxdError("That doesn't look like a Letterboxd username.")

        films: dict[str, ScrapedFilm] = {}
        last_page = 1
        page = 1
        while page <= min(last_page, MAX_PAGES):
            url = f"{SITE}/{username}/watchlist/" + (f"page/{page}/" if page > 1 else "")
            page_films, linked_last, has_next = parse_watchlist_page(self._get(url).text)
            new = [f for f in page_films if f.slug not in films]
            for film in new:
                films[film.slug] = film
            if not new:
                break
            last_page = max(last_page, linked_last, page + 1 if has_next else 0)
            page += 1
            if page <= last_page:
                time.sleep(self.delay)

        if not films:
            raise LetterboxdError(
                "No films found. Is the watchlist empty or private? "
                "(Letterboxd → Settings → Privacy)"
            )
        self._complete(list(films.values()))
        return list(films.values())

    def _complete(self, films: list[ScrapedFilm]) -> None:
        """Fill in missing titles/years from each film's own page (cached by slug)."""
        missing = [f for f in films if not f.name or not f.year]
        for film in missing:
            cached = self._film_cache.get(film.slug)
            if cached:
                film.name = film.name or cached[0]
                film.year = film.year or cached[1]
        todo = [f for f in missing if not f.name or not f.year]

        def fetch(film: ScrapedFilm) -> None:
            try:
                name, year = parse_film_page(self._get(film.url).text)
            except LetterboxdError:
                return
            film.name = film.name or name
            film.year = film.year or year

        if todo:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(fetch, todo))

        for film in films:
            if not film.name:
                film.name = film.slug.replace("-", " ").title()
            if film.name and film.year:
                self._film_cache[film.slug] = [film.name, film.year]
        if self.film_cache_path and todo:
            self.film_cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.film_cache_path.write_text(json.dumps(self._film_cache, ensure_ascii=False), encoding="utf-8")


def merge_with_previous(
    films: list[ScrapedFilm], previous: list[WatchlistEntry], today: date | None = None
) -> list[WatchlistEntry]:
    """Turn scraped films into entries, keeping 'date added' from the previous watchlist.

    The watchlist pages don't show when a film was added, so films that were
    already known keep their date and new ones get today's date.
    """
    today = today or date.today()
    by_key = {e.key: e for e in previous}
    by_uri = {e.uri.rstrip("/"): e for e in previous if e.uri}
    entries = []
    for film in films:
        candidate = WatchlistEntry(added=today, name=film.name or film.slug, year=film.year, uri=film.url)
        old = by_uri.get(film.url.rstrip("/")) or by_key.get(candidate.key)
        entries.append(
            WatchlistEntry(
                added=(old.added if old and old.added else today),
                name=candidate.name,
                year=candidate.year,
                uri=old.uri if old and old.uri else candidate.uri,
            )
        )
    return entries


def to_csv(entries: list[WatchlistEntry]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Date", "Name", "Year", "Letterboxd URI"])
    for e in entries:
        writer.writerow([e.added.isoformat() if e.added else "", e.name, e.year or "", e.uri])
    return out.getvalue()


def sync_watchlist(
    username: str,
    watchlist_path: str | Path,
    client: LetterboxdClient | None = None,
) -> list[WatchlistEntry]:
    """Fetch the public watchlist and overwrite ``watchlist_path`` with it."""
    watchlist_path = Path(watchlist_path)
    client = client or LetterboxdClient(film_cache_path=watchlist_path.parent / "letterboxd_films.json")
    films = client.fetch_watchlist(username)
    previous = parse_watchlist(watchlist_path) if watchlist_path.exists() else []
    entries = merge_with_previous(films, previous)
    watchlist_path.parent.mkdir(parents=True, exist_ok=True)
    watchlist_path.write_text(to_csv(entries), encoding="utf-8")
    return entries
