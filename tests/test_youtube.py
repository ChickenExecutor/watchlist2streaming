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
            assert params["type"] == "video" and len(params["regionCode"]) == 2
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


def test_scan_keeps_full_films_and_where_they_play():
    session = FakeYouTube()
    videos = youtube.scan("yt-key", [{"handle": "netzkino", "name": "Netzkino"}, {"handle": "gone"}], session=session)
    assert [v["id"] for v in videos] == ["v1", "v3", "v4", "v5", "v6"]  # no trailer or private videos
    assert videos[0] == {"id": "v1", "title": FakeYouTube.VIDEOS["v1"][0], "channel": "Netzkino",
                         "channel_id": NETZKINO, "minutes": 170}
    assert videos[1]["regions"] == {"blocked": ["DE", "AT"]} and videos[2]["regions"] == {"allowed": ["US"]}
    assert [c[0] for c in session.calls] == ["channels", "playlistItems", "playlistItems", "videos", "channels"]
    assert [v["id"] for v in videos if youtube.plays_in(v, "DE")] == ["v1", "v5", "v6"]
    assert [v["id"] for v in videos if youtube.plays_in(v, "US")] == ["v1", "v3", "v4", "v5", "v6"]
    assert [v["id"] for v in videos if youtube.plays_in(v, "AT")] == ["v1", "v5", "v6"]
    in_germany = youtube.scan("yt-key", [{"handle": "netzkino"}], country="DE", session=FakeYouTube())
    assert [v["id"] for v in in_germany] == ["v1", "v5", "v6"]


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
    assert source.scan() == 5  # also films that only play elsewhere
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

    # where the profile is: Se7en is blocked in Germany, Gone Girl plays in the US only
    elsewhere = [WatchlistEntry(added=None, name="Se7en", year=1995, uri=""),
                 WatchlistEntry(added=None, name="Gone Girl", year=2014, uri="")]
    found = {e.key: Availability(found=True, title=e.name, year=e.year) for e in elsewhere}
    def youtube_for(country):
        return [k for k, a in reread.apply(elsewhere, found, country=country).items() if a.offers]
    assert youtube_for("DE") == [] and youtube_for(None) == []
    assert youtube_for("FR") == ["se7en|1995"]
    assert youtube_for("US") == ["se7en|1995", "gone girl|2014"]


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


def test_search_finds_films_on_any_channel_but_blocked_ones(tmp_path):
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
    assert found == ["a perfect world|1993", "gone girl|2014"]  # no admin needed
    searches = [c[1] for c in session.calls[calls:] if c[0] == "search"]
    assert searches[0]["q"] == '"A Perfect World"|"Perfect World"'  # English and German title in one search
    assert searches[0]["videoDuration"] == "long"
    status = source.status()
    assert status["searches_left"] == 0 and status["searched"] == 3
    assert [(c["name"], [f["key"] for f in c["films"]]) for c in status["found_channels"]] == [
        ("Filme ganz umsonst", ["gone girl|2014"]), ("STUDIOCANAL Germany", ["a perfect world|1993"])]
    films = {"a perfect world|1993": Availability(found=True, title="A Perfect World", year=1993),
             "gone girl|2014": Availability(found=True, title="Gone Girl", year=2014)}
    entries = [entry("A Perfect World", 1993), entry("Gone Girl", 2014)]
    out = source.apply(entries, films)
    assert out["a perfect world|1993"].offers[0].url.endswith("v=s1")
    assert out["a perfect world|1993"].offers[0].quality == "STUDIOCANAL Germany"
    assert out["gone girl|2014"].offers[0].url.endswith("v=s2")

    # nothing is searched again today, and not found ones only after three weeks
    calls = len(session.calls)
    assert source.search([("drive|2011", "Drive", 2011, ["Drive"])]) == []
    assert len(session.calls) == calls
    now[0] += timedelta(days=1)
    assert not source.wants_search("heat|1995")
    now[0] += timedelta(days=21)
    assert source.wants_search("heat|1995")

    # an admin blocks a channel with fake uploads: its films go and don't come back
    with pytest.raises(youtube.YouTubeError):
        source.block("UCnothing")
    source.block(PIRATE)
    assert source.apply(entries, films)["gone girl|2014"].offers == []
    assert source.status()["blocked"] == [{"channel_id": PIRATE, "name": "Filme ganz umsonst"}]
    assert source.wants_search("gone girl|2014") is False  # searched again only after three weeks
    now[0] += timedelta(days=22)
    assert source.search([("gone girl|2014", "Gone Girl", 2014, ["Gone Girl"])]) == []
    source.unblock(PIRATE)
    assert source.status()["blocked"] == []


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
    waiting = jobs.youtube_waiting()
    keys = [f["key"] for f in waiting]
    assert "gone girl|2014" in keys and "se7en|1995" not in keys and "the lighthouse|2019" not in keys
    assert {"key": "gone girl|2014", "country": "DE", "title": "Gone Girl", "year": 2014, "searched": None,
            "profiles": ["Anna"]} in waiting
    assert jobs.search_youtube() == 1
    keys = {c[0] for c in searched}
    assert "gone girl|2014" in keys  # rent only: searched
    assert "se7en|1995" not in keys  # on Netflix, which Anna has
    assert "the lighthouse|2019" not in keys  # free with ads already
    gone_girl = next(c for c in searched if c[0] == "gone girl|2014")
    assert gone_girl[1:3] == ("Gone Girl", 2014) and "Gone Girl" in gone_girl[3]
    assert jobs.status(anna.id)["state"] == "queued"  # gets the YouTube offer


def test_old_state_is_cleaned_up(tmp_path):
    review = {"id": "RA2NEbqsI4Y", "title": "The Hunger Games: Sunrise on the Reaping (2026) - Review!",
              "channel": "Film Talk", "channel_id": "UCtalk", "minutes": 65}
    film = {"id": "f", "title": "The Interview (Komödie, ganzer Film)", "channel": "Kino", "channel_id": "UCkino"}
    store = {"id": "h", "title": "Heat", "channel": "YouTube Filme & Serien", "channel_id": "UCstore"}
    blocked = {"id": "b", "title": "Drive | Ganzer Film", "channel": "Fake", "channel_id": "UCfake"}
    (tmp_path / "youtube_state.json").write_text(json.dumps({
        "suggestions": {  # from when admins had to trust channels: they become finds
            "UCtalk": {"name": "Film Talk", "films": {"the hunger games: sunrise on the reaping|2026": {
                "name": "The Hunger Games: Sunrise on the Reaping", "year": 2026, "video": review}}},
            "UCkino": {"name": "Kino", "films": {"the interview|2014": {
                "name": "The Interview", "year": 2014, "video": film}}},
            "UCstore": {"name": "YouTube Movies", "films": {"heat|1995": {"name": "Heat", "year": 1995, "video": store}}},
            "UCfake": {"name": "Fake", "films": {"drive|2011": {"name": "Drive", "year": 2011, "video": blocked}}},
        },
        "ignored": ["UCfake"],
    }), encoding="utf-8")
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [])
    status = source.status()
    assert [c["name"] for c in status["found_channels"]] == ["Kino"]
    assert status["blocked"] == [{"channel_id": "UCfake", "name": "UCfake"}]
    state = json.loads((tmp_path / "youtube_state.json").read_text())
    assert "suggestions" not in state and "ignored" not in state
    with pytest.raises(youtube.YouTubeError):
        source.block("UClgRkhTL3_hImCAmdLfDE4g")


def test_profiles_refresh_when_youtube_finds_change(tmp_path):
    film = {"id": "f", "title": "Gone Girl | Ganzer Film", "channel": "Kino", "channel_id": "UCkino", "minutes": 149}
    (tmp_path / "youtube_state.json").write_text(json.dumps({
        "suggestions": {"UCkino": {"name": "Kino", "films": {"gone girl|2014": {
            "name": "Gone Girl", "year": 2014, "video": film}}}},
    }), encoding="utf-8")
    store = ProfileStore(tmp_path)
    anna = store.create("Anna", "anna-pw")
    anna.save_watchlist(SAMPLE_CSV.read_bytes())
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [])
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"), lambda *a, **k: PlainBackend(),
                     refresh_hour=None, youtube=source)
    assert jobs.refresh_if_youtube_changed()  # after a start: the old suggestions reach the profiles
    assert jobs.status(anna.id)["state"] == "queued"
    jobs.run(anna.id)
    offers = store.get(anna.id).results()["films"]["gone girl|2014"]["offers"]
    assert [o["url"] for o in offers] == ["https://www.youtube.com/watch?v=f"]
    assert not jobs.refresh_if_youtube_changed()  # nothing new
    source.block("UCkino")
    assert jobs.refresh_if_youtube_changed()
    jobs.run(anna.id)
    assert store.get(anna.id).results()["films"]["gone girl|2014"]["offers"] == []


def test_admins_see_search_finds_and_block_channels(tmp_path):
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
        assert status["waiting"] == []  # Anna has no films yet
        assert status["enabled"] and status["found_channels"][0]["channel_id"] == STUDIOCANAL
        assert status["found_channels"][0]["films"][0]["url"] == "https://www.youtube.com/watch?v=s1"
        assert status["last_search"]["searched"] == 1 and status["last_search"]["waiting"] == 0
        assert anna.post(a_url + "/block", json={"channel_id": "UCnothing"}).status_code == 400
        status = anna.post(a_url + "/block", json={"channel_id": STUDIOCANAL}).json()
        assert status["found_channels"] == [] and status["blocked"][0]["name"] == "STUDIOCANAL Germany"
        assert anna.post(a_url + "/unblock", json={"channel_id": STUDIOCANAL}).json()["blocked"] == []
        assert anna.post(a_url + "/trust", json={"channel_id": STUDIOCANAL}).status_code == 404
        assert anna.post(a_url + "/search", json={}).json()["searching"]
        response = anna.post(a_url + "/searchfilm", json={"key": "heat|1995"})
        assert response.status_code == 400 and "waiting" in response.json()["error"]  # not on Anna's list

        # anyone can mark a film as fake: a found uploader is blocked, a weekly channel loses that video only
        fake = base + "/api/profiles/ben/fake"
        assert ben.post(fake, json={"video_id": "../x"}).status_code == 400
        assert ben.post(fake, json={"video_id": "nothere"}).status_code == 400
        assert source.search([("gone girl|2014", "Gone Girl", 2014, ["Gone Girl"])]) == ["gone girl|2014"]
        done = ben.post(fake, json={"video_id": "s2"}).json()
        assert done["blocked"] == "Filme ganz umsonst" and done["status"]["state"] == "queued"
        assert source.status()["blocked"] == [{"channel_id": PIRATE, "name": "Filme ganz umsonst", "by": "Ben"}]
        assert ben.post(fake, json={"video_id": "v1"}).json() == {
            "hidden": "Heat (Action Thriller mit Al Pacino, ganzer Film auf Deutsch)", "status": done["status"]}
        assert [v["id"] for v in anna.get(a_url).json()["hidden"]] == ["v1"]
        heat = {"heat|1995": Availability(found=True, title="Heat", year=1995)}
        assert source.apply([entry("Heat", 1995)], heat)["heat|1995"].offers == []
        assert anna.post(a_url + "/unhide", json={"video_id": "v1"}).json()["hidden"] == []
        assert source.apply([entry("Heat", 1995)], heat)["heat|1995"].offers[0].url.endswith("v=v1")
    finally:
        server.shutdown()


def test_videos_must_be_about_as_long_as_the_film(tmp_path):
    assert youtube.runtime_fits(170, 170) and youtube.runtime_fits(160, 170)  # PAL speed-up, credits cut
    assert youtube.runtime_fits(150, 170) and not youtube.runtime_fits(145, 170)  # 12 % of 170: 20.4
    assert youtube.runtime_fits(100, 90) and not youtube.runtime_fits(101, 89)  # at least 10 minutes
    assert not youtube.runtime_fits(60, 120) and not youtube.runtime_fits(240, 120)  # half a film, a loop
    assert youtube.runtime_fits(60, None) and youtube.runtime_fits(None, 120)  # unknown: no check
    path = tmp_path / "youtube.json"
    path.write_text(json.dumps({"scanned": datetime.now().isoformat(), "channels": ["netzkino"], "videos": [
        {"id": "short", "title": "Heat | Ganzer Film", "channel": "Netzkino", "channel_id": NETZKINO, "minutes": 95},
        {"id": "full", "title": "Heat (1995) ganzer Film", "channel": "Netzkino", "channel_id": NETZKINO, "minutes": 165},
    ]}), encoding="utf-8")
    source = youtube.YouTubeSource(path, "yt-key", [{"handle": "netzkino"}])
    heat = {"heat|1995": Availability(found=True, title="Heat", year=1995, runtime=170)}
    assert source.apply([entry("Heat", 1995)], heat)["heat|1995"].offers[0].url.endswith("v=full")
    heat = {"heat|1995": Availability(found=True, title="Heat", year=1995, runtime=95)}
    assert source.apply([entry("Heat", 1995)], heat)["heat|1995"].offers[0].url.endswith("v=short")
    heat = {"heat|1995": Availability(found=True, title="Heat", year=1995, runtime=120)}
    assert source.apply([entry("Heat", 1995)], heat)["heat|1995"].offers == []

    # the search takes the runtime too: Perfect World (s1) runs 138 minutes
    session = FakeYouTube()
    source = youtube.YouTubeSource(tmp_path / "s" / "youtube.json", "yt-key", [], session=session)
    assert source.search([("a perfect world|1993", "A Perfect World", 1993, ["Perfect World"], 90)]) == []
    films = {"a perfect world|1993": Availability(found=True, title="A Perfect World", year=1993, runtime=138)}
    source = youtube.YouTubeSource(tmp_path / "t" / "youtube.json", "yt-key", [], session=session)
    assert source.search([("a perfect world|1993", "A Perfect World", 1993, ["Perfect World"], 138)]) == [
        "a perfect world|1993"]
    assert source.apply([entry("A Perfect World", 1993)], films)["a perfect world|1993"].offers
    films["a perfect world|1993"].runtime = 90  # a find stored before the check: shown only if it fits
    assert source.apply([entry("A Perfect World", 1993)], films)["a perfect world|1993"].offers == []


def test_admins_can_search_one_waiting_film_right_away(tmp_path):
    store = ProfileStore(tmp_path)
    anna = store.create("Anna", "anna-pw")
    anna.save_watchlist(SAMPLE_CSV.read_bytes())
    session = FakeYouTube()
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [], session=session, budget=1)
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"),
                     lambda *a, language="en", **k: LanguageBackend(language), refresh_hour=None, youtube=source)
    jobs.run(anna.id)
    waiting = len(jobs.youtube_waiting())
    assert jobs.search_youtube_film("gone girl|2014") is True
    assert [c[1]["q"] for c in session.calls if c[0] == "search"] == ['"Gone Girl"']  # just that film
    assert jobs.status(anna.id)["state"] == "queued"  # gets the link
    assert source.searches_left() == 0 and len(jobs.youtube_waiting()) == waiting - 1
    assert jobs.search_youtube() == 0  # the daily search keeps to the budget
    with pytest.raises(ValueError):
        jobs.search_youtube_film("gone girl|2014")  # not waiting any more
    with pytest.raises(ValueError):
        jobs.search_youtube_film("nothing|2000")
    assert jobs.search_youtube_film("se7en|1995") is False  # beyond the budget: admins may
    assert not source.wants_search("se7en|1995")
    assert source.extra_searches() == (1, youtube.QUOTA_SEARCHES - 2)
    assert source.status()["extra_searches"] == 1

    # until YouTube says the quota is used up (maybe the key is used elsewhere too)
    source.session = FakeYouTube(status=403)
    with pytest.raises(ValueError, match="quota"):
        jobs.search_youtube_film("black swan|2010")
    assert source.wants_search("black swan|2010") and source.quota_exhausted()
    assert source.extra_searches() == (1, 0) and source.searches_left() == 0
    with pytest.raises(ValueError, match="quota"):
        jobs.search_youtube_film("black swan|2010")


def test_searches_are_per_country(tmp_path):
    session = FakeYouTube()
    source = youtube.YouTubeSource(tmp_path / "youtube.json", "yt-key", [], session=session)
    # Perfect World (s1) plays everywhere: found for France, it counts in Germany too
    assert source.search([("a perfect world|1993", "A Perfect World", 1993, ["Perfect World"], None, "FR")]) == [
        "a perfect world|1993"]
    search = [c[1] for c in session.calls if c[0] == "search"][-1]
    assert search["regionCode"] == "FR" and search["relevanceLanguage"] == "fr"
    assert not source.wants_search("a perfect world|1993", "DE")
    films = {"a perfect world|1993": Availability(found=True, title="A Perfect World", year=1993)}
    assert source.apply([entry("A Perfect World", 1993)], films, country="DE")["a perfect world|1993"].offers
    state = json.loads((tmp_path / "youtube_state.json").read_text())
    assert list(state["films"]) == ["FR::a perfect world|1993"]
    assert source.status()["found_channels"][0]["films"][0]["country"] == "FR"

    # not found in Austria: Germany still gets its own search
    assert source.search([("heat|1995", "Heat", 1995, ["Heat"], None, "AT")]) == []
    assert not source.wants_search("heat|1995", "AT") and source.wants_search("heat|1995", "DE")
    assert source.last_searched("heat|1995", "AT") and source.last_searched("heat|1995") is None

    # a video that only plays in the US is only shown there
    us_only = {"id": "u", "title": "Gone Girl | Ganzer Film", "channel": "X", "channel_id": "UCx", "minutes": 149,
               "regions": {"allowed": ["US"]}}
    source._state["films"]["US::gone girl|2014"] = {"checked": "2026-12-12T00:00:00", "video": us_only}
    gone = {"gone girl|2014": Availability(found=True, title="Gone Girl", year=2014)}
    assert source.apply([entry("Gone Girl", 2014)], gone, country="US")["gone girl|2014"].offers
    assert source.apply([entry("Gone Girl", 2014)], gone, country="DE")["gone girl|2014"].offers == []
    assert source.wants_search("gone girl|2014", "DE") and not source.wants_search("gone girl|2014", "US")


def test_old_scans_and_finds_count_for_germany_only_until_scanned_again(tmp_path):
    path = tmp_path / "youtube.json"
    path.write_text(json.dumps({"scanned": datetime.now().isoformat(), "channels": ["netzkino"], "videos": [
        {"id": "v1", "title": "Heat | Ganzer Film", "channel": "Netzkino", "channel_id": NETZKINO, "minutes": 170},
    ]}), encoding="utf-8")
    (tmp_path / "youtube_state.json").write_text(json.dumps({"films": {"gone girl|2014": {
        "checked": "2026-12-01T00:00:00",
        "video": {"id": "s2", "title": "Gone Girl | Ganzer Film", "channel": "X", "channel_id": "UCx", "minutes": 149},
    }}}), encoding="utf-8")
    source = youtube.YouTubeSource(path, "yt-key", [{"handle": "netzkino"}])
    assert source.due()  # scanned for Germany only
    films = {"heat|1995": Availability(found=True, title="Heat", year=1995),
             "gone girl|2014": Availability(found=True, title="Gone Girl", year=2014)}
    entries = [entry("Heat", 1995), entry("Gone Girl", 2014)]
    assert all(a.offers for a in source.apply(entries, films, country="DE").values())
    assert not any(a.offers for a in source.apply(entries, films, country="FR").values())
