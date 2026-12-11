from datetime import date

import pytest

from watchlist2streaming.letterboxd import (
    LetterboxdClient,
    LetterboxdError,
    ScrapedFilm,
    merge_with_previous,
    parse_film_page,
    parse_watchlist_page,
    sync_watchlist,
)
from watchlist2streaming.models import WatchlistEntry
from watchlist2streaming.watchlist import parse_watchlist

from .conftest import FakeResponse, FakeSession

# Classic poster markup: slug on the poster div, title only in the <img alt>.
CLASSIC_PAGE = """
<ul class="poster-list -p125 -grid film-list">
  <li class="poster-container">
    <div class="really-lazy-load poster film-poster linked-film-poster"
         data-film-id="51568" data-film-slug="the-silence-of-the-lambs"
         data-target-link="/film/the-silence-of-the-lambs/">
      <img alt="The Silence of the Lambs" src="https://s.ltrbxd.com/empty-poster.png"/>
    </div>
  </li>
  <li class="poster-container">
    <div class="poster film-poster" data-film-slug="se7en" data-target-link="/film/se7en/">
      <img alt="Se7en" src="x.png"/>
    </div>
  </li>
</ul>
<div class="pagination">
  <div class="paginate-pages"><ul>
    <li class="paginate-page paginate-current"><span>1</span></li>
    <li class="paginate-page"><a href="/filmfan/watchlist/page/2/">2</a></li>
  </ul></div>
  <a class="next" href="/filmfan/watchlist/page/2/">Older</a>
</div>
"""

# Newer React markup: slug, title and year as data attributes.
REACT_PAGE = """
<ul class="grid -p125">
  <li class="griditem">
    <div class="react-component" data-component-class="LazyPoster"
         data-item-name="Synecdoche, New York (2008)" data-item-slug="synecdoche-new-york"
         data-item-link="/film/synecdoche-new-york/" data-film-id="123">
      <div class="poster film-poster"><img alt="Poster for Synecdoche, New York (2008)" src="x"/></div>
    </div>
  </li>
  <li class="griditem">
    <div class="react-component" data-item-name="Caché (2005)"
         data-item-slug="cache" data-item-link="/film/cache/"></div>
  </li>
</ul>
"""

FILM_PAGE = '<meta property="og:title" content="The Silence of the Lambs (1991)" />'


def test_parse_classic_markup():
    films, last_page, has_next = parse_watchlist_page(CLASSIC_PAGE)
    assert [(f.slug, f.name, f.year) for f in films] == [
        ("the-silence-of-the-lambs", "The Silence of the Lambs", None),
        ("se7en", "Se7en", None),
    ]
    assert (last_page, has_next) == (2, True)


def test_parse_react_markup():
    films, last_page, has_next = parse_watchlist_page(REACT_PAGE)
    assert [(f.slug, f.name, f.year) for f in films] == [
        ("synecdoche-new-york", "Synecdoche, New York", 2008),
        ("cache", "Caché", 2005),
    ]
    assert (last_page, has_next) == (1, False)


def test_parse_film_page():
    assert parse_film_page(FILM_PAGE) == ("The Silence of the Lambs", 1991)


def make_site(pages, film_pages=None, status=200):
    def handler(method, url, kwargs):
        if status != 200:
            return FakeResponse(None, status)
        for suffix, body in (film_pages or {}).items():
            if url.endswith(suffix):
                return FakeResponse(None) if body is None else _html(body)
        for suffix, body in pages.items():
            if url.endswith(suffix):
                return _html(body)
        return _html("<html></html>")

    return FakeSession(handler)


def _html(body):
    response = FakeResponse(None)
    response.text = body
    return response


def test_fetch_watchlist_follows_pages_and_fills_years(tmp_path):
    session = make_site(
        {"/filmfan/watchlist/": CLASSIC_PAGE, "/filmfan/watchlist/page/2/": REACT_PAGE},
        {"/film/the-silence-of-the-lambs/": FILM_PAGE,
         "/film/se7en/": '<meta property="og:title" content="Se7en (1995)">'},
    )
    client = LetterboxdClient(session=session, film_cache_path=tmp_path / "films.json", delay=0)
    films = client.fetch_watchlist("@filmfan")
    assert [(f.name, f.year) for f in films] == [
        ("The Silence of the Lambs", 1991),
        ("Se7en", 1995),
        ("Synecdoche, New York", 2008),
        ("Caché", 2005),
    ]
    fetched = [url for _, url, _ in session.calls]
    assert "https://letterboxd.com/filmfan/watchlist/page/2/" in fetched
    assert not any("page/3" in u for u in fetched)  # pagination ended at page 2

    # Second run: years come from the film cache, film pages aren't fetched again.
    session2 = make_site(
        {"/filmfan/watchlist/": CLASSIC_PAGE, "/filmfan/watchlist/page/2/": REACT_PAGE}
    )
    client2 = LetterboxdClient(session=session2, film_cache_path=tmp_path / "films.json", delay=0)
    assert [f.year for f in client2.fetch_watchlist("filmfan")] == [1991, 1995, 2008, 2005]
    assert not any("/film/" in url for _, url, _ in session2.calls)


@pytest.mark.parametrize(
    "status, message", [(404, "not found"), (403, "CSV upload")]
)
def test_http_errors_are_explained(status, message):
    client = LetterboxdClient(session=make_site({}, status=status), delay=0)
    with pytest.raises(LetterboxdError, match=message):
        client.fetch_watchlist("filmfan")


def test_empty_or_private_watchlist():
    client = LetterboxdClient(session=make_site({"/filmfan/watchlist/": "<p>private</p>"}), delay=0)
    with pytest.raises(LetterboxdError, match="private"):
        client.fetch_watchlist("filmfan")


def test_rejects_odd_usernames():
    with pytest.raises(LetterboxdError, match="username"):
        LetterboxdClient(session=make_site({}), delay=0).fetch_watchlist("../admin")


def test_merge_keeps_known_dates_and_uris():
    previous = [
        WatchlistEntry(date(2023, 1, 5), "Se7en", 1995, "https://boxd.it/29zs"),
        WatchlistEntry(date(2023, 1, 5), "Gone Girl", 2014, "https://boxd.it/6hQu"),
    ]
    films = [ScrapedFilm("se7en", "Se7en", 1995), ScrapedFilm("heat", "Heat", 1995)]
    merged = merge_with_previous(films, previous, today=date(2026, 12, 11))
    assert merged == [
        WatchlistEntry(date(2023, 1, 5), "Se7en", 1995, "https://boxd.it/29zs"),
        WatchlistEntry(date(2026, 12, 11), "Heat", 1995, "https://letterboxd.com/film/heat/"),
    ]  # Gone Girl was removed on Letterboxd, so it is dropped


def test_sync_writes_letterboxd_format_csv(tmp_path):
    session = make_site({"/filmfan/watchlist/": REACT_PAGE})
    path = tmp_path / "watchlist.csv"
    sync_watchlist("filmfan", path, client=LetterboxdClient(session=session, delay=0))
    entries = parse_watchlist(path)
    assert [(e.name, e.year) for e in entries] == [("Synecdoche, New York", 2008), ("Caché", 2005)]
    assert path.read_text().splitlines()[0] == "Date,Name,Year,Letterboxd URI"
