"""Read a member's public watchlist (or any public list) straight from letterboxd.com.

Letterboxd has no public API without a key, so this reads the watchlist pages
(``/<username>/watchlist/page/N/``) and list pages (``/<username>/list/<name>/``)
like a browser would. It only works for public watchlists and lists, and it
depends on the site's HTML: if Letterboxd changes it, sync fails with a clear
error and the CSV upload keeps working.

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
LIST_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?letterboxd\.com/(?P<user>[A-Za-z0-9_]{1,40})/list/(?P<slug>[a-z0-9-]{1,120})/?"
    r"(?:(?:by|page|detail)/.*)?$"
)


def parse_list_url(url: str) -> tuple[str, str]:
    """(username, list slug) from a list link; raises LetterboxdError for anything else."""
    m = LIST_URL_RE.match((url or "").strip().split("?", 1)[0].split("#", 1)[0])
    if not m:
        raise LetterboxdError("That isn't a Letterboxd list link (letterboxd.com/<user>/list/<name>/).")
    return m.group("user"), m.group("slug")


def list_url(username: str, slug: str) -> str:
    return f"{SITE}/{username}/list/{slug}/"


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

    def __init__(self, section: str = "/watchlist/") -> None:
        super().__init__(convert_charrefs=True)
        self.films: dict[str, ScrapedFilm] = {}
        self._current: ScrapedFilm | None = None
        self.next_page = False
        self.max_page = 1
        self._page_link = re.compile(re.escape(section) + r"(?:.*/)?page/(\d+)/?$")
        self.title: str | None = None

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {k: (v or "") for k, v in attrs_list}

        if tag == "meta" and attrs.get("property") == "og:title" and self.title is None:
            self.title = attrs.get("content", "").strip() or None

        if tag == "a":
            if "next" in attrs.get("class", "").split():
                self.next_page = True
            m = self._page_link.search(attrs.get("href", ""))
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


def parse_watchlist_page(html_text: str, section: str = "/watchlist/") -> tuple[list[ScrapedFilm], int, bool]:
    """Return the films on one page, the highest page number linked, and whether a "next" link exists."""
    parser = _PosterParser(section)
    parser.feed(html_text)
    return list(parser.films.values()), parser.max_page, parser.next_page


def parse_list_title(html_text: str) -> str | None:
    parser = _PosterParser()
    parser.feed(html_text)
    return parser.title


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

    def _get(self, url: str, not_found: str = "Letterboxd user not found (check the username).") -> requests.Response:
        try:
            return request_with_retry(self.session, "GET", url, retries=2)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status == 404:
                raise LetterboxdError(not_found) from exc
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

        films, _ = self._fetch_pages(f"/{username}/watchlist/", "Letterboxd user not found (check the username).")
        if not films:
            raise LetterboxdError(
                "No films found. Is the watchlist empty or private? "
                "(Letterboxd → Settings → Privacy)"
            )
        self._complete(films)
        return films

    def fetch_list(self, url: str) -> tuple[str | None, list[ScrapedFilm]]:
        """The title and films of a public list, from its link."""
        username, slug = parse_list_url(url)
        films, title = self._fetch_pages(f"/{username}/list/{slug}/", "Letterboxd list not found (check the link).")
        if not films:
            raise LetterboxdError("No films found. Is the list empty or private?")
        self._complete(films)
        return title, films

    def _fetch_pages(self, path: str, not_found: str) -> tuple[list[ScrapedFilm], str | None]:
        films: dict[str, ScrapedFilm] = {}
        title = None
        last_page = 1
        page = 1
        while page <= min(last_page, MAX_PAGES):
            url = f"{SITE}{path}" + (f"page/{page}/" if page > 1 else "")
            text = self._get(url, not_found).text
            if page == 1:
                title = parse_list_title(text)
            page_films, linked_last, has_next = parse_watchlist_page(text, path)
            new = [f for f in page_films if f.slug not in films]
            for film in new:
                films[film.slug] = film
            if not new:
                break
            last_page = max(last_page, linked_last, page + 1 if has_next else 0)
            page += 1
            if page <= last_page:
                time.sleep(self.delay)
        return list(films.values()), title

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


def sync_list(
    url: str,
    list_path: str | Path,
    client: LetterboxdClient | None = None,
) -> tuple[str | None, list[WatchlistEntry]]:
    """Fetch a public list and overwrite ``list_path`` with it; returns its title and films."""
    list_path = Path(list_path)
    client = client or LetterboxdClient(film_cache_path=list_path.parent.parent / "letterboxd_films.json")
    title, films = client.fetch_list(url)
    previous = parse_watchlist(list_path) if list_path.exists() else []
    entries = merge_with_previous(films, previous)
    list_path.parent.mkdir(parents=True, exist_ok=True)
    list_path.write_text(to_csv(entries), encoding="utf-8")
    return _clean_list_title(title), entries


def _clean_list_title(title: str | None) -> str | None:
    """og:title of a list page; drop a trailing " | Letterboxd" or similar."""
    if not title:
        return None
    title = html.unescape(title).strip()
    title = re.sub(r"\s*[|•‧-]\s*Letterboxd\s*$", "", title)
    title = re.sub(r",\s*a list of films by .*$", "", title)
    return title[:120] or None


# ----------------------------------------------------------------- lists from the official export
MAX_EXPORT_LISTS = 100
MAX_EXPORT_FILE = 2 * 1024 * 1024
EXPORT_LIST_RE = re.compile(r"^(?:[^/]+/)?lists/[^/]+\.csv$")


def parse_export_list(text: str) -> tuple[str | None, list[WatchlistEntry]]:
    """One list CSV from Letterboxd's data export: its name and films.

    The file has a short header block (Date, Name, Tags, URL, Description of the
    list), an empty line, then one row per film (Position, Name, Year, URL, ...).
    """
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    name = None
    added = None
    entries: list[WatchlistEntry] = []
    i = 0
    while i < len(rows):
        row = [c.strip() for c in rows[i]]
        header = [c.lower() for c in row]
        if "name" in header and "tags" in header and i + 1 < len(rows) and name is None:
            values = dict(zip(header, rows[i + 1]))
            name = (values.get("name") or "").strip() or None
            try:
                added = date.fromisoformat((values.get("date") or "").strip())
            except ValueError:
                added = None
            i += 2
            continue
        if "name" in header and "year" in header:
            columns = header
            seen = set()
            for film in rows[i + 1:]:
                values = dict(zip(columns, film))
                title = (values.get("name") or "").strip()
                if not title:
                    continue
                year = (values.get("year") or "").strip()
                entry = WatchlistEntry(
                    added=added,
                    name=title,
                    year=int(year) if year.isdigit() else None,
                    uri=(values.get("url") or values.get("letterboxd uri") or "").strip(),
                )
                if entry.key not in seen:
                    seen.add(entry.key)
                    entries.append(entry)
            break
        i += 1
    return name, entries


def parse_export_zip(raw: bytes) -> list[tuple[str, list[WatchlistEntry]]]:
    """Every list in a Letterboxd data export zip, as (name, films), sorted by name."""
    import zipfile

    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise LetterboxdError("That isn't a Letterboxd export (.zip).") from exc
    found = []
    with archive:
        for info in archive.infolist():
            if not EXPORT_LIST_RE.match(info.filename) or info.file_size > MAX_EXPORT_FILE:
                continue
            text = archive.read(info).decode("utf-8", errors="replace")
            name, entries = parse_export_list(text)
            if entries:
                fallback = Path(info.filename).stem.replace("-", " ")
                found.append(((name or fallback)[:120], entries))
            if len(found) >= MAX_EXPORT_LISTS:
                break
    if not found:
        raise LetterboxdError("No lists found in this file. Use the zip from Letterboxd → Settings → Data → Export.")
    return sorted(found, key=lambda x: x[0].casefold())
