from __future__ import annotations

import json
from dataclasses import replace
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


NETZKINO = "UCnetzkino" + "A" * 14
STUDIOCANAL = "UC8mnCoCi6eTQN0t8zapHYrA"
PIRATE = "UCpirate" + "B" * 16
CHANNEL_NAMES = {NETZKINO: "Netzkino", STUDIOCANAL: "STUDIOCANAL Germany", PIRATE: "Filme ganz umsonst"}


class FakeYouTube:
    """Answers like the YouTube Data API v3: two channels, a playlist and a search."""

    VIDEOS = {
        "v1": ("Heat (Action Thriller mit Al Pacino, ganzer Film auf Deutsch)", "PT2H50M", {}, "public", NETZKINO),
        "v2": ("Heat - Offizieller Trailer", "PT2M10S", {}, "public", NETZKINO),
        "v3": ("Se7en | Ganzer Film", "PT2H7M", {"blocked": ["DE", "AT"]}, "public", NETZKINO),
        "v4": ("Gone Girl (2014) Ganzer Film", "PT2H29M", {"allowed": ["US"]}, "public", NETZKINO),
        "v5": ("Die fabelhafte Welt der Amélie - Ganzer Film", "PT2H2M", {}, "public", NETZKINO),
        "v6": ("Psycho (1998) – Remake", "PT1H45M", {}, "public", NETZKINO),
        "v7": ("Drive", "PT1H40M", {}, "private", NETZKINO),
        "v8": ("Der Butler", "PT2H12M", {"allowed": ["DE", "AT", "CH"]}, "public", STUDIOCANAL),
        # only found by searching
        "s1": ("Perfect World | Ganzer Film", "PT2H18M", {}, "public", STUDIOCANAL),
        "s2": ("Gone Girl - Ganzer Film Deutsch HD", "PT2H29M", {}, "public", PIRATE),
        "s3": ("Gone Girl – Trailer", "PT2M", {}, "public", STUDIOCANAL),
    }
    UPLOADS = {
        NETZKINO: ["v1", "v2", "v3", "v4", "v5", "v6", "v7"],
        STUDIOCANAL: ["v8", "s1", "s3"],
        PIRATE: ["s2"],
    }
    SEARCH = {"Perfect World": ["s1"], "Gone Girl": ["s3", "s2"]}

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
            channel = NETZKINO if params.get("forHandle") == "@netzkino" else params.get("id")
            if channel not in self.UPLOADS:
                return FakeResponse({"items": []})
            return FakeResponse({"items": [{
                "id": channel,
                "snippet": {"title": CHANNEL_NAMES[channel]},
                "contentDetails": {"relatedPlaylists": {"uploads": "UU" + channel[2:]}},
            }]})
        if endpoint == "playlists":
            if params["id"] != "PLfree":
                return FakeResponse({"items": []})
            return FakeResponse({"items": [{"snippet": {
                "title": "Kostenlose Filme", "channelTitle": "YouTube Filme", "channelId": STUDIOCANAL}}]})
        if endpoint == "playlistItems" and params["playlistId"] == "PLfree":
            return FakeResponse({"items": [{"contentDetails": {"videoId": v}} for v in ("v8", "v1")]})
        if endpoint == "playlistItems":
            ids = self.UPLOADS["UC" + params["playlistId"][2:]]
            page, nxt = (ids[:4], "p2") if "pageToken" not in params and len(ids) > 4 else (ids[4:] if "pageToken" in params else ids, None)
            data = {"items": [{"contentDetails": {"videoId": v}} for v in page]}
            if nxt:
                data["nextPageToken"] = nxt
            return FakeResponse(data)
        if endpoint == "search":
            assert params["type"] == "video" and params["regionCode"] == "DE"
            ids = [v for title, found in self.SEARCH.items() if f'"{title}"' in params["q"] for v in found]
            return FakeResponse({"items": [{"id": {"kind": "youtube#video", "videoId": v}} for v in ids]})
        if endpoint == "videos":
            items = []
            for vid in params["id"].split(","):
                if vid not in self.VIDEOS:  # deleted: the API leaves it out
                    continue
                title, duration, region, privacy, channel = self.VIDEOS[vid]
                details = {"duration": duration}
                if region:
                    details["regionRestriction"] = region
                items.append({"id": vid, "snippet": {"title": title, "channelId": channel,
                                                     "channelTitle": CHANNEL_NAMES[channel]},
                              "contentDetails": details, "status": {"privacyStatus": privacy}})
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
    assert videos[0] == {"id": "v1", "title": FakeYouTube.VIDEOS["v1"][0], "channel": "Netzkino",
                         "channel_id": NETZKINO, "minutes": 170}
    assert [c[0] for c in session.calls] == ["channels", "playlistItems", "playlistItems", "videos", "channels"]


def test_reviews_trailers_and_the_store_are_left_out():
    matcher = youtube.Matcher([
        {"id": "r", "title": "Heat (1995) | Filmkritik"},
        {"id": "x", "title": "HEAT - Reaction!!"},
        {"id": "e", "title": "Heat – Ending Explained"},
        {"id": "s", "title": "Heat", "channel": "YouTube Filme & Serien", "channel_id": "UCstore"},
        {"id": "m", "title": "Heat", "channel": "Some name", "channel_id": "UClgRkhTL3_hImCAmdLfDE4g"},
        {"id": "o", "title": "The Interview (Komödie, ganzer Film)"},
        {"id": "b", "title": "Berlin Ost | Ganzer Film"},
    ])
    assert matcher.find(["Heat"], 1995) is None
    assert matcher.find(["The Interview"], 2014)["id"] == "o"  # the word is the film's title
    assert matcher.find(["Berlin Ost"], 1990)["id"] == "b"
    assert youtube.parse_duration("PT1H2M3.5S") == pytest.approx(62.05)


def test_sources_from_links_handles_and_playlists():
    assert youtube.parse_source("netzkino") == {"handle": "netzkino"}
    assert youtube.parse_source("@netzkino") == {"handle": "netzkino"}
    assert youtube.parse_source("https://www.youtube.com/@netzkino/videos") == {"handle": "netzkino"}
    link = "https://www.youtube.com/watch?v=Nq9xzenEtzY&list=PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U&index=21"
    assert youtube.parse_source(link) == {"playlist": "PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U"}
    assert youtube.parse_source("PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U") == {"playlist": "PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U"}
    assert youtube.channels_from_env(" netzkino, ," + link) == [
        {"handle": "netzkino"}, {"playlist": "PLwmzCUfjU8CYALIACpzxlo2kgX6n-Z12U"}]
    assert youtube.parse_source(STUDIOCANAL) == {"channel_id": STUDIOCANAL}
    assert youtube.parse_source(f"https://www.youtube.com/channel/{STUDIOCANAL}") == {"channel_id": STUDIOCANAL}
    assert {"channel_id": STUDIOCANAL, "name": "STUDIOCANAL Germany"} in youtube.default_channels()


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


def entry(name, year):
    return WatchlistEntry(added=None, name=name, year=year, uri="")


def test_search_finds_films_on_trusted_channels_and_suggests_others(tmp_path):
    session = FakeYouTube()
    now = [datetime(2026, 12, 12, 12, 0)]
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [{"channel_id": NETZKINO}],
                                   session=session, budget=3, clock=lambda: now[0])
    source.scan()
    calls = len(session.calls)
    found = source.search([
        ("a perfect world|1993", "A Perfect World", 1993, ["A Perfect World", "Perfect World", "A Perfect World"]),
        ("gone girl|2014", "Gone Girl", 2014, ["Gone Girl", "Gone Girl"]),
        ("heat|1995", "Heat", 1995, ["Heat"]),
    ])
    assert found == []  # STUDIOCANAL isn't trusted here, the other channel never is on its own
    searches = [c[1] for c in session.calls[calls:] if c[0] == "search"]
    assert searches[0]["q"] == '"A Perfect World"|"Perfect World"'  # English and German title in one search
    assert searches[0]["videoDuration"] == "long"
    status = source.status()
    assert status["searches_left"] == 0 and status["searched"] == 3
    assert [(s["name"], [f["name"] for f in s["films"]]) for s in status["suggestions"]] == [
        ("STUDIOCANAL Germany", ["A Perfect World"]), ("Filme ganz umsonst", ["Gone Girl"])]

    # nothing is searched again today, and not found ones only after three weeks
    calls = len(session.calls)
    assert source.search([("drive|2011", "Drive", 2011, ["Drive"])]) == []
    assert len(session.calls) == calls
    now[0] += timedelta(days=1)
    assert not source.wants_search("heat|1995")
    now[0] += timedelta(days=21)
    assert source.wants_search("heat|1995")

    # the admin trusts STUDIOCANAL: the film shows up now, the channel is scanned from now on
    source.trust(STUDIOCANAL)
    source.ignore(PIRATE)
    assert source.status()["suggestions"] == []
    assert {"channel_id": STUDIOCANAL, "name": "STUDIOCANAL Germany"} in source.sources and source.due()
    films = {"a perfect world|1993": Availability(found=True, title="A Perfect World", year=1993),
             "gone girl|2014": Availability(found=True, title="Gone Girl", year=2014)}
    out = source.apply([entry("A Perfect World", 1993), entry("Gone Girl", 2014)], films)
    assert out["a perfect world|1993"].offers[0].url.endswith("v=s1")
    assert out["a perfect world|1993"].offers[0].quality == "STUDIOCANAL Germany"
    assert out["gone girl|2014"].offers == []  # ignored channel
    assert [s["removable"] for s in source.status()["sources"]] == [False, True]

    # an ignored channel isn't suggested again
    now[0] += timedelta(days=30)
    source.search([("gone girl|2014", "Gone Girl", 2014, ["Gone Girl"])])
    assert source.status()["suggestions"] == []

    source.untrust(STUDIOCANAL)
    assert source.apply([entry("A Perfect World", 1993)], films)["a perfect world|1993"].offers == []


def test_search_stops_when_the_quota_is_used_up(tmp_path):
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [], session=FakeYouTube(status=403))
    assert source.search([("heat|1995", "Heat", 1995, ["Heat"]), ("drive|2011", "Drive", 2011, ["Drive"])]) == []
    assert source.searches_left() == 0
    assert source.wants_search("heat|1995")  # not counted as searched


def test_weekly_scan_checks_films_found_by_searching(tmp_path):
    session = FakeYouTube()
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [{"channel_id": NETZKINO}], session=session)
    source.scan()
    source.search([("a perfect world|1993", "A Perfect World", 1993, ["Perfect World"])])
    source.trust(STUDIOCANAL)
    del FakeYouTube.VIDEOS["s1"]  # taken down
    try:
        session.UPLOADS = {**FakeYouTube.UPLOADS, STUDIOCANAL: ["v8"]}
        source.scan()
    finally:
        FakeYouTube.VIDEOS["s1"] = ("Perfect World | Ganzer Film", "PT2H18M", {}, "public", STUDIOCANAL)
    films = {"a perfect world|1993": Availability(found=True, title="A Perfect World", year=1993)}
    assert source.apply([entry("A Perfect World", 1993)], films)["a perfect world|1993"].offers == []


def test_refresh_jobs_search_films_nobody_can_watch(tmp_path):
    store = ProfileStore(tmp_path)
    anna = store.create("Anna", "anna-pw")
    anna.save_watchlist(SAMPLE_CSV.read_bytes())  # incl. Se7en, Gone Girl, The Lighthouse ...
    settings = anna.settings()
    settings.subscriptions = ["Netflix"]
    anna.save_settings(settings)

    class Backend(LanguageBackend):
        def lookup(self, title, year):
            offers = {"Se7en": [Offer("Netflix", "flatrate")], "Gone Girl": [Offer("Apple TV", "rent", 3.99)],
                      "The Lighthouse": [Offer("Pluto TV", "ads")]}.get(title, [])
            return replace(super().lookup(title, year), offers=offers)

    searched = []

    class Source(youtube.YouTubeSource):
        def search(self, candidates):
            candidates = list(candidates)
            searched.extend(candidates)
            return ["gone girl|2014"]

    source = Source(tmp_path / "youtube.json", "yt-key", [])
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"), lambda *a, language="en", **k: Backend(language),
                     refresh_hour=None, youtube=source)
    jobs.run(anna.id)
    assert jobs.search_youtube() == 1
    keys = {c[0] for c in searched}
    assert "gone girl|2014" in keys  # rent only: searched
    assert "se7en|1995" not in keys  # on Netflix, which Anna has
    assert "the lighthouse|2019" not in keys  # free with ads already
    gone_girl = next(c for c in searched if c[0] == "gone girl|2014")
    assert gone_girl[1:3] == ("Gone Girl", 2014) and "Gone Girl" in gone_girl[3]
    assert jobs.status(anna.id)["state"] == "queued"  # gets the YouTube offer


def test_the_store_is_never_suggested_or_trusted(tmp_path):
    (tmp_path / "youtube_state.json").write_text(json.dumps({
        "suggestions": {"UCstore": {"name": "YouTube Movies", "films": {}}},
        "films": {"heat|1995": {"checked": "2026-12-01T00:00:00", "video": {
            "id": "h", "title": "Heat", "channel": "YouTube Filme & Serien", "channel_id": "UCstore"}}},
    }), encoding="utf-8")
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [])
    assert source.status()["suggestions"] == [] and source.status()["films"] == 0
    with pytest.raises(youtube.YouTubeError):
        source.trust("UClgRkhTL3_hImCAmdLfDE4g")


def test_old_suggestions_of_reviews_are_dropped(tmp_path):
    review = {"id": "RA2NEbqsI4Y", "title": "The Hunger Games: Sunrise on the Reaping (2026) - Review!",
              "channel": "Film Talk", "channel_id": "UCtalk", "minutes": 65}
    film = {"id": "f", "title": "The Interview (Komödie, ganzer Film)", "channel": "Kino", "channel_id": "UCkino"}
    (tmp_path / "youtube_state.json").write_text(json.dumps({
        "suggestions": {
            "UCtalk": {"name": "Film Talk", "films": {"the hunger games: sunrise on the reaping|2026": {
                "name": "The Hunger Games: Sunrise on the Reaping", "year": 2026, "video": review}}},
            "UCkino": {"name": "Kino", "films": {"the interview|2014": {
                "name": "The Interview", "year": 2014, "video": film}}},
        },
        "films": {"the interview|2014": {"checked": "2026-12-01T00:00:00", "video": film},
                  "the hunger games: sunrise on the reaping|2026": {"checked": "2026-12-01T00:00:00", "video": review}},
    }), encoding="utf-8")
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [])
    assert [s["name"] for s in source.status()["suggestions"]] == ["Kino"]
    films = json.loads((tmp_path / "youtube_state.json").read_text())["films"]
    assert films["the interview|2014"]["video"] and not films["the hunger games: sunrise on the reaping|2026"]["video"]


def test_admins_trust_or_ignore_suggested_channels(tmp_path):
    import requests

    from .test_web import start

    server, anna, base = start(tmp_path)
    ben = requests.Session()
    ben.trust_env = False
    try:
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})  # first profile: admin
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        a_url = base + "/api/profiles/anna/admin/YouTube"
        assert anna.get(a_url).json() == {"enabled": False}

        app = server.RequestHandlerClass.app
        source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [{"channel_id": NETZKINO}],
                                       session=FakeYouTube())
        source.scan()
        source.search([("a perfect world|1993", "A Perfect World", 1993, ["Perfect World"])])
        app.jobs.youtube = source

        assert ben.get(base + "/api/profiles/ben/admin/YouTube").status_code == 403
        status = anna.get(a_url).json()
        assert status["enabled"] and status["suggestions"][0]["channel_id"] == STUDIOCANAL
        assert status["suggestions"][0]["films"][0]["url"] == "https://www.youtube.com/watch?v=s1"
        assert anna.post(a_url + "/trust", json={"channel_id": "UCnothing"}).status_code == 400
        status = anna.post(a_url + "/trust", json={"channel_id": STUDIOCANAL}).json()
        assert status["suggestions"] == [] and status["sources"][-1]["removable"]
        status = anna.post(a_url + "/untrust", json={"channel_id": STUDIOCANAL}).json()
        assert len(status["sources"]) == 1
        assert status["last_search"]["searched"] == 1 and status["last_search"]["waiting"] == 0
        assert anna.post(a_url + "/search", json={}).json()["searching"]
        assert anna.post(a_url + "/bogus", json={}).status_code == 404
    finally:
        server.shutdown()
