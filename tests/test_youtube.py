from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from watchlist2streaming import youtube
from watchlist2streaming.cache import AvailabilityCache
from watchlist2streaming.models import Availability, Offer, WatchlistEntry
from watchlist2streaming.web.jobs import JobRunner
from watchlist2streaming.web.store import ProfileStore

from .conftest import SAMPLE_CSV


class FakeResponse:
    def __init__(self, data, status=200):
        self.data = data
        self.status_code = status

    def json(self):
        return self.data


class FakeYouTube:
    """Answers like the YouTube Data API v3 for one channel with a few uploads."""

    VIDEOS = {
        "v1": ("Heat (Action Thriller mit Al Pacino, ganzer Film auf Deutsch)", "PT2H50M", {}, "public"),
        "v2": ("Heat - Offizieller Trailer", "PT2M10S", {}, "public"),
        "v3": ("Se7en | Ganzer Film", "PT2H7M", {"blocked": ["DE", "AT"]}, "public"),
        "v4": ("Gone Girl (2014) Ganzer Film", "PT2H29M", {"allowed": ["US"]}, "public"),
        "v5": ("Die fabelhafte Welt der Amélie - Ganzer Film", "PT2H2M", {}, "public"),
        "v6": ("Psycho (1998) – Remake", "PT1H45M", {}, "public"),
        "v7": ("Drive", "PT1H40M", {}, "private"),
        "v8": ("Der Butler", "PT2H12M", {"allowed": ["DE", "AT", "CH"]}, "public"),
    }

    def __init__(self, status=200):
        self.calls = []
        self.status = status

    def get(self, url, params=None, timeout=None):
        endpoint = url.rsplit("/", 1)[1]
        self.calls.append((endpoint, dict(params)))
        if self.status != 200:
            return FakeResponse({"error": {"message": "The request cannot be completed because you have exceeded your quota."}}, self.status)
        assert params["key"] == "yt-key"
        if endpoint == "channels":
            if params["forHandle"] != "@netzkino":
                return FakeResponse({"items": []})
            return FakeResponse({"items": [{
                "snippet": {"title": "Netzkino"},
                "contentDetails": {"relatedPlaylists": {"uploads": "UUnetzkino"}},
            }]})
        if endpoint == "playlists":
            if params["id"] != "PLfree":
                return FakeResponse({"items": []})
            return FakeResponse({"items": [{"snippet": {"title": "Kostenlose Filme", "channelTitle": "YouTube Filme"}}]})
        if endpoint == "playlistItems" and params["playlistId"] == "PLfree":
            return FakeResponse({"items": [{"contentDetails": {"videoId": v}} for v in ("v8", "v1")]})
        if endpoint == "playlistItems":
            assert params["playlistId"] == "UUnetzkino"
            ids = [v for v in self.VIDEOS if v != "v8"]  # v8 is only in the playlist
            page, nxt = (ids[:4], "p2") if "pageToken" not in params else (ids[4:], None)
            data = {"items": [{"contentDetails": {"videoId": v}} for v in page]}
            if nxt:
                data["nextPageToken"] = nxt
            return FakeResponse(data)
        if endpoint == "videos":
            items = []
            for vid in params["id"].split(","):
                title, duration, region, privacy = self.VIDEOS[vid]
                details = {"duration": duration}
                if region:
                    details["regionRestriction"] = region
                items.append({"id": vid, "snippet": {"title": title}, "contentDetails": details,
                              "status": {"privacyStatus": privacy}})
            return FakeResponse({"items": items})
        raise AssertionError(endpoint)


def test_parse_duration_and_normalize():
    assert youtube.parse_duration("PT1H32M30S") == pytest.approx(92.5)
    assert youtube.parse_duration("PT45M") == 45
    assert youtube.parse_duration("P1DT2H") == 1560
    assert youtube.parse_duration("bogus") == 0
    assert youtube.normalize("Die fabelhafte Welt der Amélie!") == "die fabelhafte welt der amelie"
    assert youtube.normalize("Straße & Co.") == "strasse and co"


def test_matching():
    matcher = youtube.Matcher([
        {"id": "a", "title": "Heat (Action Thriller, ganzer Film auf Deutsch)"},
        {"id": "b", "title": "Heat Wave (Drama)"},
        {"id": "c", "title": "Das Boot | Ganzer Film"},
        {"id": "d", "title": "Psycho (1998) – Remake"},
        {"id": "e", "title": "Star Wars: Episode IV (Sci-Fi Klassiker)"},
    ])
    assert matcher.find(["Heat"], 1995)["id"] == "a"
    assert matcher.find(["Heat Wave"], 1990)["id"] == "b"
    assert matcher.find(["Wave"], 1990) is None  # the title has to start the video title
    assert matcher.find(["The Boat", "Das Boot"], 1981)["id"] == "c"  # translated title
    assert matcher.find(["Psycho"], 1960) is None  # another year: the remake
    assert matcher.find(["Psycho"], 1998)["id"] == "d"
    assert matcher.find(["Star Wars: Episode IV"], 1977)["id"] == "e"
    assert matcher.find(["", None], 2000) is None


def test_scan_keeps_full_films_that_play_in_germany():
    session = FakeYouTube()
    videos = youtube.scan("yt-key", [{"handle": "netzkino", "name": "Netzkino"}, {"handle": "gone"}], session=session)
    assert [v["id"] for v in videos] == ["v1", "v5", "v6"]  # no trailer, blocked, US-only or private videos
    assert videos[0] == {"id": "v1", "title": FakeYouTube.VIDEOS["v1"][0], "channel": "Netzkino", "minutes": 170}
    assert [c[0] for c in session.calls] == ["channels", "playlistItems", "playlistItems", "videos", "channels"]


def test_sources_from_links_handles_and_playlists():
    assert youtube.parse_source("netzkino") == {"handle": "netzkino"}
    assert youtube.parse_source("@netzkino") == {"handle": "netzkino"}
    assert youtube.parse_source("https://www.youtube.com/@netzkino/videos") == {"handle": "netzkino"}
    link = "https://www.youtube.com/watch?v=Nq9xzenEtzY&list=PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U&index=21"
    assert youtube.parse_source(link) == {"playlist": "PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U"}
    assert youtube.parse_source("PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U") == {"playlist": "PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U"}
    assert youtube.channels_from_env(" netzkino, ," + link) == [
        {"handle": "netzkino"}, {"playlist": "PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U"}]
    assert any(c.get("playlist") for c in youtube.default_channels())


def test_scan_reads_playlists():
    session = FakeYouTube()
    videos = youtube.scan("yt-key", [{"playlist": "PLfree"}, {"playlist": "PLgone"}], session=session)
    assert [(v["id"], v["channel"]) for v in videos] == [("v8", "YouTube Filme"), ("v1", "YouTube Filme")]
    assert [c[0] for c in session.calls] == ["playlists", "playlistItems", "videos", "playlists"]


def test_scan_errors_are_explained():
    with pytest.raises(youtube.YouTubeError, match="quota"):
        youtube.scan("yt-key", [{"handle": "netzkino"}], session=FakeYouTube(status=403))


def test_source_scans_weekly_and_adds_offers(tmp_path):
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [{"handle": "netzkino"}], session=FakeYouTube())
    assert source.due()
    assert source.scan() == 3
    assert not source.due()
    assert source.due(datetime.now() + timedelta(days=8))
    assert not youtube.YouTubeSource(tmp_path / "youtube.json", "", None).enabled
    # another channel list: scan again
    assert youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [{"handle": "other"}]).due()

    reread = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [{"handle": "netzkino"}])
    entries = [
        WatchlistEntry(added=None, name="Heat", year=1995, uri=""),
        WatchlistEntry(added=None, name="Amélie", year=2001, uri=""),
        WatchlistEntry(added=None, name="Psycho", year=1960, uri=""),
    ]
    results = {
        "heat|1995": Availability(found=True, title="Heat", year=1995, offers=[Offer("Netflix", "flatrate")]),
        "amelie|2001": Availability(found=True, title="Die fabelhafte Welt der Amélie", year=2001),
        "psycho|1960": Availability(found=True, title="Psycho", year=1960),
    }
    results = {e.key: results[k] for e, k in zip(entries, results)}
    out = reread.apply(entries, results)
    heat = out[entries[0].key]
    assert [(o.provider, o.type) for o in heat.offers] == [("Netflix", "flatrate"), ("YouTube", "ads")]
    assert heat.offers[1].url == "https://www.youtube.com/watch?v=v1"
    assert out[entries[1].key].offers[0].url.endswith("v=v5")  # found by the German title
    assert out[entries[2].key].offers == []  # 1998 remake only
    assert len(results[entries[0].key].offers) == 1  # the cached results are not changed
    assert len(reread.apply(entries, out)[entries[0].key].offers) == 2  # no second YouTube offer


class PlainBackend:
    id = "fake"
    country = "DE"

    def __init__(self, language="en"):
        self.language = language

    def lookup(self, title, year):
        return Availability(found=True, title=title, year=year, offers=[])


class LanguageBackend(PlainBackend):
    """German titles in German; looked-up films can be localized."""

    GERMAN = {"Se7en": "Sieben"}

    def lookup(self, title, year):
        local = self.GERMAN.get(title, title) if self.language == "de" else title
        return Availability(found=True, title=local, year=year, offers=[], ref=title)

    def localize(self, ref):
        return {"title": self.GERMAN.get(ref, ref) if self.language == "de" else ref}


@pytest.mark.parametrize("language", ["en", "de"])
def test_youtube_matches_german_titles_for_any_profile_language(tmp_path, language):
    path = tmp_path / "youtube.json"
    path.write_text(json.dumps({"scanned": datetime.now().isoformat(), "channels": ["PLfree"], "videos": [
        {"id": "sieben-id", "title": "Sieben", "channel": "YouTube", "minutes": 127},
    ]}), encoding="utf-8")
    store = ProfileStore(tmp_path)
    profile = store.create("Anna", "anna-pw")
    profile.save_watchlist(SAMPLE_CSV.read_bytes())
    settings = profile.settings()
    settings.language = language
    profile.save_settings(settings)
    made = []

    def make(*a, language="en", **k):
        made.append(language)
        return LanguageBackend(language)

    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"), make, refresh_hour=None,
                     youtube=youtube.YouTubeSource(path, "yt-key", [{"playlist": "PLfree"}]))
    jobs.run(profile.id)
    films = store.get(profile.id).results()["films"]
    assert films["se7en|1995"]["offers"][0]["url"].endswith("v=sieben-id")
    assert films["se7en|1995"]["title"] == ("Sieben" if language == "de" else "Se7en")  # cards keep the profile's language
    assert made == ([language] if language == "de" else [language, "de"])


def test_refresh_adds_youtube_films(tmp_path):
    path = tmp_path / "youtube.json"
    path.write_text(json.dumps({"scanned": datetime.now().isoformat(), "channels": ["netzkino"], "videos": [
        {"id": "se7en-id", "title": "Sieben (Se7en) | Thriller", "channel": "Netzkino", "minutes": 127},
        {"id": "x", "title": "Se7en (1995) ganzer Film", "channel": "Netzkino", "minutes": 127},
    ]}), encoding="utf-8")
    store = ProfileStore(tmp_path)
    profile = store.create("Anna", "anna-pw")
    profile.save_watchlist(SAMPLE_CSV.read_bytes())
    source = youtube.YouTubeSource(path, "yt-key", [{"handle": "netzkino"}])
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"), lambda *a, **k: PlainBackend(),
                     refresh_hour=None, youtube=source)
    jobs.run(profile.id)
    films = store.get(profile.id).results()["films"]
    offers = films["se7en|1995"]["offers"]
    assert [o["provider"] for o in offers] == ["YouTube"] and offers[0]["url"].endswith("v=x")
    assert all(not f["offers"] for k, f in films.items() if k != "se7en|1995")
    # the shared cache keeps the data source's own results
    cached = [a for k, a, _ in AvailabilityCache(tmp_path / "cache.json").fresh_items() if "se7en" in k]
    assert cached and not cached[0].offers
