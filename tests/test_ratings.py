import requests

from watchlist2streaming.models import WatchlistEntry
from watchlist2streaming.ratings import (
    Rating,
    RatingCache,
    fetch_ratings,
    film_url,
    parse_rating,
)

from .conftest import FakeResponse, FakeSession

JSON_LD_PAGE = """<script type="application/ld+json">
/* <![CDATA[ */
{"@type":"Movie","name":"Se7en","aggregateRating":{"bestRating":5,"reviewCount":91234,
"@type":"AggregateRating","ratingValue":4.31,"description":"x","ratingCount":1234567,"worstRating":0.5}}
/* ]]> */
</script>"""
META_PAGE = '<meta name="twitter:label2" content="Average rating"><meta name="twitter:data2" content="3.87 out of 5">'
HISTOGRAM = '<a class="tooltip display-rating" title="Weighted average of 2.95 based on 1,204&nbsp;ratings">3.0</a>'


def page(body, status=200, url="https://letterboxd.com/film/x/"):
    response = FakeResponse(None, status)
    response.text = body
    response.url = url
    return response


def entry(name, uri):
    return WatchlistEntry(None, name, 2000, uri)


def test_parse_rating_formats():
    assert parse_rating(JSON_LD_PAGE) == Rating(4.31, 1234567)
    assert parse_rating(META_PAGE) == Rating(3.87)
    assert parse_rating(HISTOGRAM) == Rating(2.95, 1204)
    assert parse_rating("<html>no ratings yet</html>") is None
    assert Rating(4.31).label() == "4.3"


def test_film_url_only_allows_letterboxd():
    assert film_url("https://boxd.it/29zs") == "https://boxd.it/29zs"
    assert film_url("https://letterboxd.com/film/se7en/") == "https://letterboxd.com/film/se7en/"
    assert film_url("http://letterboxd.com/film/se7en/") == "https://letterboxd.com/film/se7en/"
    assert film_url("https://evil.example/film/") is None
    assert film_url("https://letterboxd.com.evil.example/") is None
    assert film_url("file:///etc/passwd") is None
    assert film_url("") is None


def test_fetch_ratings_uses_cache_and_histogram(tmp_path):
    def handler(method, url, kwargs):
        if url == "https://boxd.it/a":
            return page(JSON_LD_PAGE)
        if url == "https://boxd.it/b":  # new film: rating only on the histogram fragment
            return page("<html></html>", url="https://letterboxd.com/film/new-film/")
        if url == "https://letterboxd.com/csi/film/new-film/rating-histogram/":
            return page(HISTOGRAM)
        if url == "https://boxd.it/c":
            return page("", status=404)
        raise AssertionError(url)

    session = FakeSession(handler)
    cache = RatingCache(tmp_path / "ratings.json")
    entries = [entry("A", "https://boxd.it/a"), entry("B", "https://boxd.it/b"),
               entry("C", "https://boxd.it/c"), entry("D", "")]
    progress = []
    ratings, error = fetch_ratings(entries, cache, session=session, delay=0,
                                   progress=lambda d, t: progress.append((d, t)))
    assert error is None
    assert ratings == {"a|2000": Rating(4.31, 1234567), "b|2000": Rating(2.95, 1204)}
    assert progress[-1] == (3, 3)

    # everything (including "no rating") is cached: no requests the second time
    session.calls.clear()
    again, _ = fetch_ratings(entries, RatingCache(tmp_path / "ratings.json"), session=session, delay=0)
    assert again == ratings
    assert session.calls == []

    stale = RatingCache(tmp_path / "ratings.json", ttl=-1)
    assert stale.get("https://boxd.it/a") == (False, None)  # too old: fetch again
    assert stale.peek("https://boxd.it/a") == (True, Rating(4.31, 1234567))  # but still shown
    assert stale.peek("https://boxd.it/c") == (True, None)
    assert stale.peek("https://boxd.it/zzz") == (False, None)


def test_fetch_ratings_stops_when_blocked(tmp_path):
    def handler(method, url, kwargs):
        if url.endswith("/ok"):
            return page(META_PAGE)
        raise requests.ConnectionError("blocked")

    session = FakeSession(handler)
    cache = RatingCache(tmp_path / "ratings.json")
    entries = [entry("Ok", "https://boxd.it/ok")] + [entry(f"F{i}", f"https://boxd.it/f{i}") for i in range(20)]
    ratings, error = fetch_ratings(entries, cache, session=session, delay=0, workers=1)
    assert "Could not reach Letterboxd" in error
    assert ratings == {"ok|2000": Rating(3.87)}
    # a failed film is not cached, so it is retried next time
    assert cache.get("https://boxd.it/f0") == (False, None)
    assert len(session.calls) < 10  # gave up instead of trying every film
