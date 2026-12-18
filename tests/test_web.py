"""End-to-end tests of the lightweight server, on a real local port with a fake backend."""

from __future__ import annotations

import json
import threading
import time

import pytest
import requests

from watchlist2streaming import letterboxd, ratings
from watchlist2streaming.cache import AvailabilityCache
from watchlist2streaming.models import Availability, Offer
from watchlist2streaming.web.jobs import JobRunner, needs_refresh
from watchlist2streaming.web.server import App, make_server
from watchlist2streaming.web.store import ProfileStore

from .conftest import SAMPLE_CSV


class FakeBackend:
    id = "fake"
    country = "DE"

    def __init__(self, language="en"):
        self.language = language

    def lookup(self, title, year):
        offers = [Offer("Netflix", "flatrate")] if "Psycho" in title else [Offer("Apple TV", "rent", 3.99)]
        return Availability(found=True, title=title, year=year, offers=offers)


def _backend(cls, language, country):
    made = cls(language)
    made.country = country  # where offers are looked up
    return made


def start(tmp_path, password="", with_ratings=False, backend=None):
    store = ProfileStore(tmp_path)
    jobs = JobRunner(
        store,
        AvailabilityCache(tmp_path / "cache.json"),
        lambda *a, language="en", country="DE", **k: _backend(backend or FakeBackend, language, country),
        refresh_hour=None,
        ratings=ratings.RatingCache(tmp_path / "ratings.json") if with_ratings else None,
    )
    app = App(tmp_path, password=password, jobs=jobs)
    jobs.start()
    server = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = requests.Session()
    session.trust_env = False  # never send localhost through a proxy
    base = f"http://127.0.0.1:{server.server_address[1]}"
    return server, session, base


@pytest.fixture
def web(tmp_path):
    server, session, base = start(tmp_path)
    yield session, base
    server.shutdown()


def wait_idle(session, url, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = session.get(url + "/status").json()
        if status["state"] == "idle":
            return status
        time.sleep(0.05)
    raise AssertionError("refresh did not finish")


def test_serves_page_and_static_files_only(web):
    session, base = web
    page = session.get(base + "/")
    assert page.status_code == 200 and "app.js" in page.text
    assert session.get(base + "/app.js").headers["Content-Type"].startswith("text/javascript")
    for path in ("/../server.py", "/static/../server.py", "/etc/passwd", "/api/nope"):
        assert session.get(base + path).status_code == 404
    strings = session.get(base + "/api/i18n").json()
    assert strings["de"]["choose_profile"] == "Wer schaut?"
    config = session.get(base + "/api/config").json()
    assert config["backends"] == ["justwatch"]  # TMDB hidden without a key
    assert config["auth_required"] is False


def test_profiles_upload_and_refresh(web):
    session, base = web
    assert session.post(base + "/api/profiles", json={"name": "Anna Müller", "password": "pw1234"}).json() == {
        "id": "anna-muller", "name": "Anna Müller"}
    assert session.post(base + "/api/profiles", json={"name": "anna müller", "password": "pw1234"}).status_code == 400
    session.post(base + "/api/profiles", json={"name": "Ben", "password": "pw1234", "language": "ar"})
    assert [p["id"] for p in session.get(base + "/api/profiles").json()] == ["anna-muller", "ben"]
    assert session.get(base + "/api/profiles/ben").json()["settings"]["language"] == "ar"
    assert session.get(base + "/api/profiles/anna-muller").json()["settings"]["language"] == "en"
    assert session.get(base + "/api/profiles/nobody").status_code == 404

    url = base + "/api/profiles/anna-muller"
    assert session.post(url + "/watchlist", data=b"not,a\nwatchlist,csv\n").status_code == 400
    response = session.post(url + "/watchlist", data=SAMPLE_CSV.read_bytes())
    assert response.json() == {"count": 7}
    wait_idle(session, url)

    view = session.get(url).json()
    assert view["refreshed_at"]
    films = {f["name"]: f for f in view["films"]}
    assert films["American Psycho"]["availability"]["offers"][0]["provider"] == "Netflix"
    assert all(f["availability"] for f in view["films"])
    # Ben's profile is untouched
    assert session.get(base + "/api/profiles/ben").json()["films"] == []


def test_settings_validation(web):
    session, base = web
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna/settings"
    saved = session.put(url, json={
        "subscriptions": ["Netflix", "netflix", "Disney Plus", ""], "language": "de", "page_size": 48,
        "last_sync": "hacked",  # not settable
    }).json()
    assert saved["subscriptions"] == ["Disney Plus", "Netflix", "netflix"]  # sorted case-insensitively, stable
    assert saved["language"] == "de" and saved["page_size"] == 48 and saved["last_sync"] == ""
    assert session.put(url, json={"language": "xx"}).status_code == 400
    assert session.put(url, json={"backend": "evil"}).status_code == 400
    assert session.put(url, json={"letterboxd_user": "../admin"}).status_code == 400
    assert session.put(url, json={"page_size": 7}).json()["page_size"] == 24
    assert session.get(base + "/api/profiles/anna").json()["settings"]["show_youtube"] is True  # on by default
    assert session.put(url, json={"show_youtube": 0}).json()["show_youtube"] is False
    assert session.put(url, json={"show_youtube": True}).json()["show_youtube"] is True


def test_subscription_question_is_asked_until_it_was_answered(web, tmp_path):
    session, base = web
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna"
    assert session.get(url).json()["settings"]["subscriptions_asked"] is False  # new profiles are asked
    # a profile from before the question existed has no such setting stored: asked too
    session.put(url + "/settings", json={"language": "en"})  # writes the file
    path = tmp_path / "profiles" / "anna" / "settings.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored.pop("subscriptions_asked", None)
    stored["subscriptions"] = ["Netflix", "MUBI"]
    path.write_text(json.dumps(stored), encoding="utf-8")
    settings = session.get(url).json()["settings"]
    assert settings["subscriptions_asked"] is False and settings["subscriptions"] == ["Netflix", "MUBI"]
    saved = session.put(url + "/settings", json={"subscriptions_asked": 1}).json()
    assert saved["subscriptions_asked"] is True and saved["subscriptions"] == ["Netflix", "MUBI"]
    # a service stored the old way ("Max") is read, and saved, as "HBO Max"
    stored.update(subscriptions=["Max", "MUBI"], subscriptions_asked=True)
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert session.get(url).json()["settings"]["subscriptions"] == ["HBO Max", "MUBI"]
    assert session.put(url + "/settings", json={"subscriptions": ["Disney+", "Max", "Disney Plus"]}).json()[
        "subscriptions"] == ["Disney Plus", "HBO Max"]
    session.put(url + "/settings", json={"subscriptions": ["Netflix", "MUBI"]})
    assert session.get(url).json()["settings"]["subscriptions_asked"] is True


def test_sync_needs_tos_ack_and_runs_in_background(web, monkeypatch):
    session, base = web
    calls = []

    def fake_sync(username, path):
        calls.append(username)
        path.write_bytes(SAMPLE_CSV.read_bytes())

    monkeypatch.setattr(letterboxd, "sync_watchlist", fake_sync)
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna"
    session.put(url + "/settings", json={"letterboxd_user": "filmfan"})
    assert session.post(url + "/sync").status_code == 400  # Terms of Use not acknowledged

    session.put(url + "/settings", json={"letterboxd_tos_ack": True})
    assert session.post(url + "/sync").json()["state"] in ("queued", "running", "idle")
    wait_idle(session, url)
    assert calls == ["filmfan"]
    view = session.get(url).json()
    assert len(view["films"]) == 7 and view["settings"]["last_sync"]


def test_failed_sync_keeps_old_watchlist(web, monkeypatch):
    session, base = web

    def broken(username, path):
        raise letterboxd.LetterboxdError("Letterboxd refused the request (HTTP 403).")

    monkeypatch.setattr(letterboxd, "sync_watchlist", broken)
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna"
    session.post(url + "/watchlist", data=SAMPLE_CSV.read_bytes())
    wait_idle(session, url)
    session.put(url + "/settings", json={"letterboxd_user": "filmfan", "letterboxd_tos_ack": True})
    session.post(url + "/sync")
    status = wait_idle(session, url)
    assert "403" in status["warning"]
    assert len(session.get(url).json()["films"]) == 7


def test_password(tmp_path):
    server, session, base = start(tmp_path, password="popcorn")
    try:
        assert session.get(base + "/api/config").json()["authenticated"] is False
        assert session.get(base + "/api/profiles").status_code == 401
        assert session.post(base + "/api/login", json={"password": "nope"}).status_code == 403
        assert session.post(base + "/api/login", json={"password": "popcorn"}).status_code == 200
        assert session.cookies.get("w2s_auth")
        assert session.get(base + "/api/profiles").status_code == 200
        session.cookies.set("w2s_auth", "forged")
        assert session.get(base + "/api/profiles").status_code == 401
    finally:
        server.shutdown()


def test_tmdb_offered_and_used_when_key_is_set(tmp_path):
    seen = []

    def factory(backend_id, *, tmdb_key="", country="DE", language="en"):
        seen.append((backend_id, tmdb_key, language))
        return FakeBackend(language)

    store = ProfileStore(tmp_path)
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"), factory,
                     tmdb_key="dummy-key", refresh_hour=None)
    app = App(tmp_path, tmdb_key="dummy-key", jobs=jobs)
    assert app.config(True)["backends"] == ["justwatch", "tmdb"]

    store.create("Anna", "pw1234").save_watchlist(SAMPLE_CSV.read_bytes())
    app.update_settings("anna", {"backend": "tmdb", "language": "de"})
    jobs.run("anna")
    assert seen[-1] == ("tmdb", "dummy-key", "de")
    assert store.get("anna").results()["backend"] == "tmdb"


def test_more_languages_and_title_language(tmp_path):
    from watchlist2streaming.backends import backend_language

    def factory(backend_id, *, tmdb_key="", country="DE", language="en"):
        return FakeBackend(backend_language(backend_id, language))  # like make_backend

    store = ProfileStore(tmp_path)
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"), factory,
                     tmdb_key="dummy-key", refresh_hour=None)
    app = App(tmp_path, tmdb_key="dummy-key", jobs=jobs)
    config = app.config(True)
    assert {"fr", "es", "it", "nl", "pt", "uk", "ru", "ar", "fa"} <= set(config["languages"])
    assert config["rtl_languages"] == ["ar", "fa"]

    store.create("Anna", "pw1234").save_watchlist(SAMPLE_CSV.read_bytes())
    app.update_settings("anna", {"backend": "tmdb", "language": "fa"})
    jobs.run("anna")
    assert app.profile_view("anna")["titles_language"] == "fa"

    app.update_settings("anna", {"language": "uk"})
    assert needs_refresh(store.get("anna"))  # TMDB titles are fetched again in Ukrainian
    app.update_settings("anna", {"backend": "justwatch"})
    jobs.run("anna")
    assert app.profile_view("anna")["titles_language"] == "uk"
    app.update_settings("anna", {"language": "nl"})
    assert needs_refresh(store.get("anna"))  # JustWatch titles follow the language too

    with pytest.raises(ValueError):
        app.update_settings("anna", {"language": "xx"})


def test_load_env_file(tmp_path, monkeypatch):
    from watchlist2streaming.web.server import load_env_file

    env = tmp_path / "w2s.env"
    env.write_text('# comment\nTMDB_API_KEY="abc123"\nW2S_PORT=9000\n#W2S_PASSWORD=x\nEMPTY=\n', encoding="utf-8")
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    monkeypatch.setenv("W2S_PORT", "8080")  # already set: not overridden
    assert load_env_file(env) == ["TMDB_API_KEY"]
    import os
    assert os.environ["TMDB_API_KEY"] == "abc123" and os.environ["W2S_PORT"] == "8080"
    monkeypatch.delenv("TMDB_API_KEY")
    assert load_env_file(tmp_path / "missing.env") == []


def new_session():
    s = requests.Session()
    s.trust_env = False
    return s


def test_profile_passwords_lock_profiles(web, monkeypatch):
    from watchlist2streaming.web.server import Throttle

    session, base = web
    assert session.post(base + "/api/profiles", json={"name": "Anna"}).status_code == 400  # password required
    assert session.post(base + "/api/profiles", json={"name": "Anna", "password": "abc"}).status_code == 400
    assert session.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"}).status_code == 201
    session.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
    url = base + "/api/profiles/anna"
    assert session.get(url).status_code == 200  # creator is logged in

    other = new_session()
    listed = other.get(base + "/api/profiles").json()
    assert listed[0] == {"id": "anna", "name": "Anna", "has_password": True, "admin": True}
    for method, path in [("GET", ""), ("GET", "/status"), ("PUT", "/settings"), ("POST", "/watchlist"),
                         ("POST", "/sync"), ("POST", "/refresh"), ("PUT", "/password")]:
        response = other.request(method, url + path, json={})
        assert response.status_code == 403 and response.json()["locked"], path

    assert other.post(url + "/unlock", json={"password": "ben-pw"}).status_code == 403
    assert other.post(url + "/unlock", json={"password": "anna-pw"}).status_code == 200
    assert other.get(url).status_code == 200
    assert other.get(base + "/api/profiles/ben").status_code == 200  # Anna is an admin: she opens every profile

    # forged cookie
    forged = new_session()
    forged.cookies.set("w2s_p_anna", "0" * 64)
    assert forged.get(url).status_code == 403

    # changing the password logs out other devices
    assert session.put(url + "/password", json={"current": "nope", "new": "new-pw"}).status_code == 403
    assert session.put(url + "/password", json={"current": "anna-pw", "new": "new-pw"}).status_code == 200
    assert session.get(url).status_code == 200
    assert other.get(url).status_code == 403

    # log out
    session.post(url + "/lock")
    assert session.get(url).status_code == 403

    # too many wrong passwords
    monkeypatch.setattr(Throttle, "MAX_FAILURES", 4)  # one wrong attempt (Ben's password) happened above
    for _ in range(3):
        assert other.post(url + "/unlock", json={"password": "guess"}).status_code == 403
    blocked = other.post(url + "/unlock", json={"password": "new-pw"})
    assert blocked.status_code == 429 and blocked.json()["retry_after"] > 0


def test_old_profile_without_password_must_set_one(tmp_path):
    import json as _json

    (tmp_path / "profiles" / "old").mkdir(parents=True)
    (tmp_path / "profiles.json").write_text(_json.dumps([{"id": "old", "name": "Old"}]))
    server, session, base = start(tmp_path)
    try:
        url = base + "/api/profiles/old"
        assert session.get(url).json()["has_password"] is False
        assert session.put(url + "/password", json={"new": "fresh-pw"}).status_code == 200
        assert session.get(url).json()["has_password"] is True
        assert new_session().get(url).status_code == 403
    finally:
        server.shutdown()


def test_secure_cookie_behind_https_proxy(web):
    session, base = web
    response = session.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"},
                            headers={"X-Forwarded-Proto": "https"})
    assert "Secure" in response.headers["Set-Cookie"] and "HttpOnly" in response.headers["Set-Cookie"]
    plain = session.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
    assert "Secure" not in plain.headers["Set-Cookie"]
    assert "frame-ancestors 'none'" in session.get(base + "/").headers["Content-Security-Policy"]


def test_reset_password_command(tmp_path, monkeypatch, capsys):
    from watchlist2streaming.web import server as server_module

    store = ProfileStore(tmp_path)
    store.create("Anna", "old-pw")
    answers = iter(["new-pw", "new-pw"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    server_module.main(["--data-dir", str(tmp_path), "--reset-password", "anna"])
    assert store.get("anna").check_password("new-pw")
    assert not store.get("anna").check_password("old-pw")
    assert "changed" in capsys.readouterr().out


def test_simplify_services_setting_and_groups(web):
    session, base = web
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
    url = base + "/api/profiles/anna"
    saved = session.put(url + "/settings", json={"simplify_services": True,
                                                 "subscriptions": ["MGM Plus Amazon Channel"]}).json()
    assert saved["simplify_services"] is True
    groups = session.get(url).json()["provider_groups"]
    assert groups["MGM Plus Amazon Channel"] == "Amazon Channels"


def test_letterboxd_ratings(tmp_path, monkeypatch):
    fetched = []

    def fake_fetch(session, url):
        fetched.append(url)
        return ratings.Rating(4.31, 10) if url.endswith("29zs") else None  # Se7en rated, others not

    monkeypatch.setattr(ratings, "fetch_rating", fake_fetch)
    monkeypatch.setattr(ratings.time, "sleep", lambda s: None)
    server, session, base = start(tmp_path, with_ratings=True)
    try:
        session.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        url = base + "/api/profiles/anna"
        session.post(url + "/watchlist", data=SAMPLE_CSV.read_bytes())
        wait_idle(session, url)
        assert fetched == []  # not without the Letterboxd notice confirmed
        assert all(f["rating"] is None for f in session.get(url).json()["films"])

        session.put(url + "/settings", json={"letterboxd_tos_ack": True})  # starts a refresh
        wait_idle(session, url)
        assert len(fetched) == 7
        films = {f["name"]: f["rating"] for f in session.get(url).json()["films"]}
        assert films["Se7en"] == 4.31 and films["American Psycho"] is None

        session.post(url + "/refresh")
        wait_idle(session, url)
        assert len(fetched) == 7  # cached for a week

        session.put(url + "/settings", json={"show_ratings": False})
        assert all(f["rating"] is None for f in session.get(url).json()["films"])
    finally:
        server.shutdown()


class StreamingBackend(FakeBackend):
    """Everything streams somewhere, except The Lighthouse (rent only)."""

    def lookup(self, title, year):
        if title == "The Lighthouse":
            return Availability(found=True, title=title, year=year, offers=[Offer("Apple TV", "rent", 3.99)])
        return Availability(found=True, title=title, year=year, offers=[Offer("Netflix", "flatrate")])


def test_movie_night(tmp_path, monkeypatch):
    server, anna, base = start(tmp_path, backend=StreamingBackend)
    ben = requests.Session()
    ben.trust_env = False
    cleo = requests.Session()
    cleo.trust_env = False
    try:
        a_url, b_url, c_url = (base + "/api/profiles/" + n for n in ("anna", "ben", "cleo"))
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        cleo.post(base + "/api/profiles", json={"name": "Cleo", "password": "cleo-pw"})
        anna.post(a_url + "/watchlist", data=SAMPLE_CSV.read_bytes())  # 7 films, 6 streaming
        ben.post(b_url + "/watchlist", data=(
            "Date,Name,Year,Letterboxd URI\n2024-01-01,Se7en,1995,https://boxd.it/29zs\n"
            "2024-01-01,Heat,1995,https://boxd.it/heat\n").encode())
        wait_idle(anna, a_url)
        wait_idle(ben, b_url)

        night = anna.post(a_url + "/night", json={}).json()
        code = night["code"]
        assert len(code) == 4 and night["is_host"] and night["total"] == 6
        assert anna.get(a_url).json()["nights"] == [code]

        # joining needs the right code, and only your own (unlocked) profile
        assert ben.post(b_url + "/night", json={"code": "ZZZZ"}).status_code == 400
        assert cleo.post(b_url + "/night", json={"code": code}).status_code == 403
        joined = ben.post(b_url + "/night", json={"code": code.lower()}).json()
        assert joined["total"] == 7 and not joined["started"]  # Heat added from Ben's list
        assert [p["name"] for p in joined["participants"]] == ["Anna", "Ben"]
        assert joined["queue"] == [] and "films" not in joined  # still in the lobby
        assert ben.post(b_url + f"/night/{code}/answer", json={"key": "heat|1995", "yes": True}).status_code == 400
        assert ben.post(b_url + f"/night/{code}/start").status_code == 400  # only the host starts
        joined = anna.post(a_url + f"/night/{code}/start").json()
        assert joined["started"] and joined["total"] == 7
        joined = ben.get(b_url + "/night/" + code).json()
        heat = joined["films"]["heat|1995"]
        assert heat["on_lists_of"] == ["Ben"] and joined["films"]["se7en|1995"]["on_lists_of"] == ["Anna", "Ben"]
        assert "the lighthouse|2019" not in joined["films"]  # rent only
        assert "titles_language" in heat  # the card's title may be in Ben's language

        # everyone sees the same order
        a_view = anna.get(a_url + "/night/" + code).json()
        assert a_view["queue"] == joined["queue"]
        assert "films" not in anna.get(a_url + "/night/" + code + "?films=0").json()

        first, second = a_view["queue"][:2]
        r = anna.post(a_url + f"/night/{code}/answer", json={"key": first, "yes": True}).json()
        assert r["new_match"] is None and r["queue"][0] == second
        assert anna.post(a_url + f"/night/{code}/answer", json={"key": first, "yes": True}).status_code == 400
        r = ben.post(b_url + f"/night/{code}/answer", json={"key": first, "yes": True}).json()
        assert r["new_match"] == first and r["matches"] == [first]

        anna.post(a_url + f"/night/{code}/answer", json={"key": second, "yes": True})
        r = ben.post(b_url + f"/night/{code}/answer", json={"key": second, "yes": False}).json()
        assert r["new_match"] is None
        assert [v["count"] for v in r["votes"]] == [2, 1]
        assert r["votes"][0]["yes"] == ["Anna", "Ben"]
        r = ben.post(b_url + f"/night/{code}/undo").json()
        assert r["queue"][0] == second
        r = ben.post(b_url + f"/night/{code}/answer", json={"key": second, "yes": True}).json()
        assert r["new_match"] == second and r["matches"] == [first, second]

        # nobody can join after the start
        assert "already started" in cleo.post(c_url + "/night", json={"code": code}).json()["error"]
        assert cleo.get(c_url).json()["nights"] == []
        assert anna.get(a_url + "/night/" + code).json()["matches"] == [first, second]

        # nights end after 24 hours
        later = time.time() + 25 * 3600
        monkeypatch.setattr(server.RequestHandlerClass.app.nights, "clock", lambda: later)
        assert anna.get(a_url + "/night/" + code).status_code == 400
        assert anna.get(a_url).json()["nights"] == []
    finally:
        server.shutdown()


class MixedBackend(FakeBackend):
    """Se7en on Netflix, Heat on MUBI, Gone Girl free with ads, Black Swan on YouTube, The Lighthouse to rent."""

    OFFERS = {
        "Se7en": Offer("Netflix", "flatrate"),
        "Heat": Offer("MUBI", "flatrate"),
        "Gone Girl": Offer("Pluto TV", "ads"),
        "Black Swan": Offer("YouTube", "ads", url="https://www.youtube.com/watch?v=bs"),
        "The Lighthouse": Offer("Apple TV", "rent", 3.99),
    }

    def lookup(self, title, year):
        offer = self.OFFERS.get(title)
        return Availability(found=True, title=title, year=year, offers=[offer] if offer else [])


def test_movie_night_lobby_options(tmp_path):
    server, anna, base = start(tmp_path, backend=MixedBackend)
    ben = requests.Session()
    ben.trust_env = False
    try:
        a_url, b_url = base + "/api/profiles/anna", base + "/api/profiles/ben"
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        anna.post(a_url + "/watchlist", data=SAMPLE_CSV.read_bytes())  # Se7en, Gone Girl, Lighthouse, ...
        ben.post(b_url + "/watchlist", data=(
            "Date,Name,Year,Letterboxd URI\n2024-01-01,Heat,1995,https://boxd.it/heat\n").encode())
        anna.put(a_url + "/settings", json={"subscriptions": ["Netflix"]})
        ben.put(b_url + "/settings", json={"subscriptions": ["MUBI", "Disney Plus"]})
        wait_idle(anna, a_url)
        wait_idle(ben, b_url)
        # Ben keeps a second list: a saved swipe result (off by default in the lobby)
        saved = ben.post(b_url + "/saved", json={"keys": ["heat|1995"]}).json()["id"]

        code = anna.post(a_url + "/night", json={}).json()["code"]
        view = ben.post(b_url + "/night", json={"code": code}).json()
        # default: everyone's subscriptions plus free films, source lists only
        assert view["total"] == 4  # Se7en (Netflix), Heat (Ben's MUBI), Gone Girl (free with ads), Black Swan (YouTube)
        lobby = view["lobby"]
        assert lobby == {**lobby, "free": True, "youtube": True, "rent_buy": False, "any_service": False}
        assert lobby["youtube_on"] is False  # YouTube is off on this server: no switch shown
        ben_lobby = lobby["people"][1]
        assert ben_lobby["id"] == "ben"
        assert [(m["kind"], m["on"]) for m in ben_lobby["lists"]] == [("watchlist", True), ("swipe", False)]
        assert ben_lobby["services"] == [{"name": "Disney Plus", "on": True}, {"name": "MUBI", "on": True}]

        opts = a_url + f"/night/{code}/options"
        assert ben.post(b_url + f"/night/{code}/options", json={"free": False}).status_code == 400  # host only
        assert anna.post(opts, json={"free": False}).json()["total"] == 3  # YouTube has its own switch
        assert anna.post(opts, json={"youtube": False}).json()["total"] == 2
        assert anna.post(opts, json={"rent_buy": True}).json()["total"] == 3  # The Lighthouse to rent
        view = anna.post(opts, json={"person": "ben", "services": ["Disney Plus", "Nonsense"]}).json()
        assert view["total"] == 2  # Heat is only on MUBI now
        assert [s["on"] for s in view["lobby"]["people"][1]["services"]] == [True, False]
        view = anna.post(opts, json={"person": "anna", "lists": []}).json()
        assert view["total"] == 0  # Anna's watchlist left out, Heat needs MUBI
        assert "No films" in anna.post(a_url + f"/night/{code}/start").json()["error"]
        anna.post(opts, json={"person": "ben", "lists": ["watchlist", saved], "services": ["MUBI"]})

        started = anna.post(a_url + f"/night/{code}/start").json()
        assert started["queue"] == ["heat|1995"] and started["films"]["heat|1995"]["on_lists_of"] == ["Ben"]
        # fixed now: no more changes, later list changes don't change the deck
        assert anna.post(opts, json={"free": True}).status_code == 400
        ben.put(b_url + "/settings", json={"subscriptions": []})
        assert ben.get(b_url + "/night/" + code).json()["queue"] == ["heat|1995"]
        assert list(tmp_path.rglob(f"nights/{code}.json"))
    finally:
        server.shutdown()


def test_movie_night_join_is_throttled(tmp_path, monkeypatch):
    from watchlist2streaming.web.server import Throttle

    monkeypatch.setattr(Throttle, "MAX_FAILURES", 3)
    monkeypatch.setattr("watchlist2streaming.web.server.time.sleep", lambda s: None, raising=False)
    server, session, base = start(tmp_path)
    try:
        session.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        url = base + "/api/profiles/anna/night"
        codes = [session.post(url, json={"code": "QQQ" + c}).status_code for c in "ABCD"]
        assert codes == [400, 400, 400, 429]
    finally:
        server.shutdown()


def test_delete_profile(tmp_path):
    server, anna, base = start(tmp_path, backend=StreamingBackend)
    ben = requests.Session()
    ben.trust_env = False
    try:
        a_url, b_url = base + "/api/profiles/anna", base + "/api/profiles/ben"
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        anna.post(a_url + "/watchlist", data=SAMPLE_CSV.read_bytes())
        wait_idle(anna, a_url)
        code = anna.post(a_url + "/night", json={}).json()["code"]
        ben.post(b_url + "/night", json={"code": code})

        # only from an unlocked profile, and only with its password
        assert ben.post(a_url + "/delete", json={"password": "anna-pw"}).status_code == 403
        assert anna.post(a_url + "/delete", json={"password": "wrong"}).status_code == 403
        assert (tmp_path / "profiles" / "anna" / "watchlist.csv").exists()

        r = anna.post(a_url + "/delete", json={"password": "anna-pw"})
        assert r.status_code == 200 and "Max-Age=0" in r.headers["Set-Cookie"]
        assert [p["name"] for p in anna.get(base + "/api/profiles").json()] == ["Ben"]
        assert not (tmp_path / "profiles" / "anna").exists()
        assert anna.get(a_url).status_code == 404
        night = ben.get(b_url + "/night/" + code).json()
        assert [p["name"] for p in night["participants"]] == ["Ben"]
        assert night["total"] == 0  # Anna's films left with her

        # the name can be used again, starting empty
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "new-pw"})
        assert anna.get(a_url).json()["films"] == []
    finally:
        server.shutdown()


def test_delete_profile_command(tmp_path, monkeypatch, capsys):
    from watchlist2streaming.web import server as server_module

    store = ProfileStore(tmp_path)
    store.create("Anna", "anna-pw")
    monkeypatch.setattr("builtins.input", lambda prompt="": "nope")
    with pytest.raises(SystemExit):
        server_module.main(["--data-dir", str(tmp_path), "--delete-profile", "anna"])
    assert store.exists("anna")
    monkeypatch.setattr("builtins.input", lambda prompt="": "anna")
    server_module.main(["--data-dir", str(tmp_path), "--delete-profile", "Anna"])
    assert not store.exists("anna") and not (tmp_path / "profiles" / "anna").exists()
    assert "Deleted Anna" in capsys.readouterr().out


def test_admin_manages_profiles(tmp_path):
    server, admin, base = start(tmp_path)
    ben = requests.Session()
    ben.trust_env = False
    try:
        a_url, b_url = base + "/api/profiles/anna", base + "/api/profiles/ben"
        admin.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})  # first: admin
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        ben.post(base + "/api/profiles", json={"name": "Cleo", "password": "cleo-pw"})
        assert admin.get(a_url).json()["is_admin"] is True
        assert ben.get(b_url).json()["is_admin"] is False
        assert [p["admin"] for p in admin.get(a_url + "/admin").json()] == [True, False, False]

        # not for non-admins, and not without the admin's own profile unlocked
        assert ben.get(b_url + "/admin").status_code == 403
        assert ben.post(b_url + "/admin/cleo/delete").status_code == 403
        assert ben.get(a_url + "/admin").status_code == 403  # Anna's profile is locked for Ben

        # the admin opens other profiles without their password
        assert admin.get(b_url).json()["by_admin"] is True

        # new password: Ben is logged out everywhere and needs the new one
        assert admin.post(a_url + "/admin/ben/password", json={"new": "ab"}).status_code == 400
        assert admin.post(a_url + "/admin/ben/password", json={"new": "fresh-pw"}).status_code == 200
        assert ben.get(b_url).status_code == 403
        assert ben.post(b_url + "/unlock", json={"password": "fresh-pw"}).status_code == 200

        listed = admin.post(a_url + "/admin/ben/rename", json={"name": "Benjamin"}).json()
        assert [p["name"] for p in listed] == ["Anna", "Benjamin", "Cleo"]
        assert admin.post(a_url + "/admin/ben/rename", json={"name": "cleo"}).status_code == 400
        assert ben.get(b_url).json()["name"] == "Benjamin"  # same id, still logged in

        # admin rights; the last admin can't be removed
        assert admin.post(a_url + "/admin/anna/admin", json={"admin": False}).status_code == 400
        admin.post(a_url + "/admin/ben/admin", json={"admin": True})
        assert ben.get(b_url + "/admin").status_code == 200
        admin.post(a_url + "/admin/anna/admin", json={"admin": False})
        assert admin.get(a_url + "/admin").status_code == 403

        # delete
        assert ben.post(b_url + "/admin/ben/delete").status_code == 400  # own profile: in its settings
        assert ben.post(b_url + "/admin/cleo/delete").status_code == 200
        assert [p["name"] for p in ben.get(base + "/api/profiles").json()] == ["Anna", "Benjamin"]

        # the last admin deletes their profile: the oldest remaining profile takes over
        ben.post(b_url + "/delete", json={"password": "fresh-pw"})
        assert admin.get(a_url).json()["is_admin"] is True
    finally:
        server.shutdown()


def test_oldest_profile_becomes_admin_on_old_installs(tmp_path):
    store = ProfileStore(tmp_path)
    store.create("Anna", "anna-pw")
    store.create("Ben", "ben-pw")
    import json
    index = json.loads((tmp_path / "profiles.json").read_text())
    for entry in index:
        entry.pop("admin", None)
    (tmp_path / "profiles.json").write_text(json.dumps(index))
    assert not store.is_admin("anna")
    App(tmp_path, jobs=JobRunner(store, AvailabilityCache(tmp_path / "c.json"), None, refresh_hour=None))
    assert store.is_admin("anna") and not store.is_admin("ben")


def test_new_profiles_use_tmdb_or_justwatch_without_key(tmp_path):
    used = []

    def factory(backend_id, **kwargs):
        used.append(backend_id)
        return FakeBackend()

    store = ProfileStore(tmp_path)
    store.create("Anna", "anna-pw").save_watchlist(SAMPLE_CSV.read_bytes())
    assert store.get("anna").settings().backend == "justwatch"  # the default
    chosen = store.get("anna").settings()
    chosen.backend = "tmdb"
    store.get("anna").save_settings(chosen)

    jobs = JobRunner(store, AvailabilityCache(tmp_path / "c.json"), factory, refresh_hour=None)  # no key
    jobs.run("anna")
    assert used == ["justwatch"]
    assert store.get("anna").results()["backend"] == "justwatch"
    assert not needs_refresh(store.get("anna"), tmdb_available=False)  # no endless refreshes

    keyed = JobRunner(store, AvailabilityCache(tmp_path / "c.json"), factory, tmdb_key="k", refresh_hour=None)
    assert needs_refresh(store.get("anna"), tmdb_available=True)  # key added: switch to TMDB
    keyed.run("anna")
    assert used[-1] == "tmdb"


def test_language_change_refreshes_only_titles(tmp_path):
    calls = {"lookup": 0, "localize": 0}

    class Backend(FakeBackend):
        def lookup(self, title, year):
            calls["lookup"] += 1
            result = super().lookup(title, year)
            result.ref, result.title = title, f"{title} [{self.language}]"
            return result

        def localize(self, ref):
            calls["localize"] += 1
            return {"title": f"{ref} [{self.language}]"}

    store = ProfileStore(tmp_path)
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "cache.json"),
                     lambda backend_id, language="en", **k: Backend(language), refresh_hour=None)
    app = App(tmp_path, jobs=jobs)
    store.create("Anna", "pw1234").save_watchlist(SAMPLE_CSV.read_bytes())
    app.update_settings("anna", {"backend": "justwatch"})
    jobs.run("anna")
    assert calls == {"lookup": 7, "localize": 0}

    app.update_settings("anna", {"language": "fr"})
    assert needs_refresh(store.get("anna"))
    jobs.run("anna")
    assert calls == {"lookup": 7, "localize": 7}
    view = app.profile_view("anna")
    assert view["titles_language"] == "fr"
    psycho = next(f for f in view["films"] if f["name"] == "American Psycho")
    assert psycho["availability"]["title"] == "American Psycho [fr]"
    assert psycho["availability"]["offers"][0]["provider"] == "Netflix"


def test_saved_swipe_results(web):
    session, base = web
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna"
    session.post(url + "/watchlist", data=SAMPLE_CSV.read_bytes())
    wait_idle(session, url)
    view = session.get(url).json()
    assert [m["id"] for m in view["lists"]] == ["watchlist"] and view["lists"][0]["count"] == 7
    assert all(f["lists"] == ["watchlist"] for f in view["films"])
    keys = [f["key"] for f in view["films"]][:3]

    saved = session.post(url + "/saved", json={
        "keys": keys + ["not|a film"], "filters": {"types": ["flatrate"]}, "swiped": 5}).json()
    assert saved["kind"] == "swipe" and saved["count"] == 3 and saved["filters"] == {"types": ["flatrate"]}
    view = session.get(url).json()
    assert view["lists"][1]["id"] == saved["id"] and view["lists"][1]["swiped"] == 5
    assert sum(saved["id"] in f["lists"] for f in view["films"]) == 3
    assert len(view["films"]) == 7  # no duplicates

    # undo + finish again updates the same saved result; no yes at all removes it
    again = session.post(url + "/saved", json={"keys": keys[:1], "id": saved["id"]}).json()
    assert again["id"] == saved["id"] and again["count"] == 1
    assert session.post(url + "/saved", json={"keys": [], "id": saved["id"]}).json() == {"id": None}
    assert [m["id"] for m in session.get(url).json()["lists"]] == ["watchlist"]

    lid = session.post(url + "/saved", json={"keys": keys[:1]}).json()["id"]
    # a saved list can be named; the name survives re-saving; empty restores the default
    assert session.put(url + "/lists/" + lid, json={"name": "  Friday   picks " + "x" * 80}).json()["name"].startswith("Friday picks x")
    meta = [m for m in session.get(url).json()["lists"] if m["id"] == lid][0]
    assert len(meta["name"]) == 60
    session.post(url + "/saved", json={"keys": keys[:2], "id": lid})
    assert [m for m in session.get(url).json()["lists"] if m["id"] == lid][0]["name"] == meta["name"]
    assert session.put(url + "/lists/" + lid, json={"name": ""}).json()["name"] == ""
    assert session.put(url + "/lists/watchlist", json={"name": "x"}).status_code >= 400

    session.post(url + "/saved", json={"keys": keys[1:2]})
    assert session.delete(url + "/lists/" + lid).json() == {"deleted": 1}
    assert session.delete(url + "/lists/watchlist").json() == {"deleted": 0}  # the watchlist stays
    assert session.delete(url + "/lists?kind=saved").json() == {"deleted": 1}
    assert [m["id"] for m in session.get(url).json()["lists"]] == ["watchlist"]


def test_movie_night_matches_are_saved_for_everyone(tmp_path):
    server, anna, base = start(tmp_path, backend=StreamingBackend)
    ben = requests.Session()
    ben.trust_env = False
    try:
        a_url, b_url = base + "/api/profiles/anna", base + "/api/profiles/ben"
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        anna.post(a_url + "/watchlist", data=SAMPLE_CSV.read_bytes())
        ben.post(b_url + "/watchlist", data=(
            "Date,Name,Year,Letterboxd URI\n2024-01-01,Heat,1995,https://boxd.it/heat\n").encode())
        wait_idle(anna, a_url)
        wait_idle(ben, b_url)
        code = anna.post(a_url + "/night", json={}).json()["code"]
        ben.post(b_url + "/night", json={"code": code})
        queue = anna.post(a_url + f"/night/{code}/start").json()["queue"]
        assert "heat|1995" in queue

        for key in ("heat|1995", "se7en|1995"):
            anna.post(a_url + f"/night/{code}/answer", json={"key": key, "yes": True})
            ben.post(b_url + f"/night/{code}/answer", json={"key": key, "yes": True})
        for s, u in ((anna, a_url), (ben, b_url)):
            wait_idle(s, u)
            view = s.get(u).json()
            night = [m for m in view["lists"] if m["kind"] == "night"]
            assert len(night) == 1 and night[0]["count"] == 2 and night[0]["code"] == code
            assert night[0]["people"] == ["Anna", "Ben"]
        # Heat came from Ben's list: Anna's profile now has it too, looked up
        heat = next(f for f in anna.get(a_url).json()["films"] if f["key"] == "heat|1995")
        assert heat["availability"]["found"]

        # Ben deletes his copy: a later match doesn't bring it back; Anna's keeps growing
        ben_list = next(m for m in ben.get(b_url).json()["lists"] if m["kind"] == "night")
        ben.delete(b_url + "/lists/" + ben_list["id"])
        anna.post(a_url + f"/night/{code}/answer", json={"key": "gone girl|2014", "yes": True})
        ben.post(b_url + f"/night/{code}/answer", json={"key": "gone girl|2014", "yes": True})
        assert not [m for m in ben.get(b_url).json()["lists"] if m["kind"] == "night"]
        assert [m["count"] for m in anna.get(a_url).json()["lists"] if m["kind"] == "night"] == [3]

        # undoing a match takes it out again
        anna.post(a_url + f"/night/{code}/undo", json={})
        assert [m["count"] for m in anna.get(a_url).json()["lists"] if m["kind"] == "night"] == [2]
    finally:
        server.shutdown()


def test_letterboxd_lists(web, monkeypatch):
    session, base = web
    synced = []

    def fake_sync_list(url, path):
        synced.append(url)
        if "broken" in url:
            raise letterboxd.LetterboxdError("Letterboxd list not found (check the link).")
        rows = "2024-01-01,Heat,1995,https://boxd.it/heat\n2024-01-01,Se7en,1995,https://boxd.it/29zs\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Date,Name,Year,Letterboxd URI\n" + rows, encoding="utf-8")
        return "Neo-noir", letterboxd.parse_watchlist(path)

    monkeypatch.setattr(letterboxd, "sync_list", fake_sync_list)
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna"
    session.post(url + "/watchlist", data=SAMPLE_CSV.read_bytes())
    wait_idle(session, url)

    link = "https://letterboxd.com/filmfan/list/neo-noir/"
    assert session.post(url + "/lists", json={"url": link}).status_code == 400  # Terms of Use first
    session.put(url + "/settings", json={"letterboxd_tos_ack": True})
    wait_idle(session, url)
    assert session.post(url + "/lists", json={"url": "https://evil.com/x/list/y/"}).status_code == 400
    meta = session.post(url + "/lists", json={"url": link + "by/name/"}).json()
    assert meta["kind"] == "letterboxd" and meta["url"] == link and meta["owner"] == "filmfan"
    assert session.post(url + "/lists", json={"url": link}).status_code == 400  # already added
    wait_idle(session, url)

    view = session.get(url).json()
    lists = {m["id"]: m for m in view["lists"]}
    assert lists[meta["id"]]["name"] == "Neo-noir" and lists[meta["id"]]["count"] == 2
    assert lists[meta["id"]]["last_sync"]
    films = {f["key"]: f for f in view["films"]}
    assert len(films) == 8  # Heat is new, Se7en was already on the watchlist
    assert films["se7en|1995"]["lists"] == ["watchlist", meta["id"]]
    assert films["heat|1995"]["availability"]["found"]  # looked up after the sync

    # a broken list shows its error, the others still sync
    bad = session.post(url + "/lists", json={"url": "https://letterboxd.com/filmfan/list/broken/"}).json()
    wait_idle(session, url)
    lists = {m["id"]: m for m in session.get(url).json()["lists"]}
    assert "not found" in lists[bad["id"]]["error"]
    assert "not found" in session.get(url + "/status").json()["warning"]

    session.delete(url + "/lists/" + meta["id"])
    session.delete(url + "/lists/" + bad["id"])
    view = session.get(url).json()
    assert [m["id"] for m in view["lists"]] == ["watchlist"] and len(view["films"]) == 7


def test_import_lists_from_letterboxd_export(web):
    import io
    import zipfile

    session, base = web
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna"

    def export(comfort_rows):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, rows in (("Comfort films", comfort_rows), ("Noir", "1,Heat,1995,https://boxd.it/heat,\n")):
                z.writestr(f"export/lists/{name.lower().replace(' ', '-')}.csv",
                           f"Letterboxd list export v7\nDate,Name,Tags,URL,Description\n"
                           f"2024-03-01,{name},,https://boxd.it/x,\n\nPosition,Name,Year,URL,Description\n{rows}")
        return buf.getvalue()

    raw = export("1,Paddington 2,2017,https://boxd.it/aaaa,\n")
    preview = session.post(url + "/lists/import?preview=1", data=raw).json()
    assert preview == {"lists": [{"index": 0, "name": "Comfort films", "count": 1},
                                 {"index": 1, "name": "Noir", "count": 1}]}
    assert session.post(url + "/lists/import?preview=1", data=b"nope").status_code == 400

    imported = session.post(url + "/lists/import?pick=0", data=raw).json()["lists"]
    assert [(m["kind"], m["name"], m["count"]) for m in imported] == [("import", "Comfort films", 1)]
    wait_idle(session, url)
    assert [f["name"] for f in session.get(url).json()["films"]] == ["Paddington 2"]

    # importing a newer export replaces the list of the same name
    raw = export("1,Paddington 2,2017,https://boxd.it/aaaa,\n2,Amélie,2001,https://boxd.it/bbbb,\n")
    again = session.post(url + "/lists/import?pick=0,1", data=raw).json()["lists"]
    assert again[0]["id"] == imported[0]["id"] and again[0]["count"] == 2
    kinds = [m["kind"] for m in session.get(url).json()["lists"]]
    assert kinds == ["watchlist", "import", "import"]


class CountryBackend(FakeBackend):
    """Heat is on MUBI in Germany and on Netflix in France; other films aren't anywhere."""

    def lookup(self, title, year):
        offers = {("Heat", "DE"): [Offer("MUBI", "flatrate")], ("Heat", "FR"): [Offer("Netflix", "flatrate")]}
        return Availability(found=True, title=title, year=year, offers=offers.get((title, self.country), []))


def test_profiles_choose_their_country_and_movie_nights_use_the_hosts(tmp_path):
    server, anna, base = start(tmp_path, backend=CountryBackend)
    ben = requests.Session()
    ben.trust_env = False
    try:
        a_url, b_url = base + "/api/profiles/anna", base + "/api/profiles/ben"
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        assert "FR" in anna.get(base + "/api/config").json()["countries"]
        heat = "Date,Name,Year,Letterboxd URI\n2024-01-01,Heat,1995,https://boxd.it/heat\n".encode()
        ben.post(b_url + "/watchlist", data=heat)
        wait_idle(ben, b_url)
        assert ben.get(b_url).json()["settings"]["country"] == "DE"  # the default
        assert ben.put(b_url + "/settings", json={"country": "XX"}).status_code == 400
        assert ben.put(b_url + "/settings", json={"country": "FR", "subscriptions": ["MUBI"]}).json()["country"] == "FR"
        wait_idle(ben, b_url)
        offers = ben.get(b_url).json()["films"][0]["availability"]["offers"]
        assert [o["provider"] for o in offers] == ["Netflix"]  # looked up again, for France

        # Anna hosts in Germany: Ben's Heat counts with his MUBI there
        code = anna.post(a_url + "/night", json={}).json()["code"]
        view = ben.post(b_url + "/night", json={"code": code}).json()
        assert view["lobby"]["country"] == "DE"
        assert view["total"] == 1
        started = anna.post(a_url + f"/night/{code}/start").json()
        assert [o["provider"] for o in started["films"]["heat|1995"]["availability"]["offers"]] == ["MUBI"]
        # Ben's own page stays French
        assert [o["provider"] for o in ben.get(b_url).json()["films"][0]["availability"]["offers"]] == ["Netflix"]
    finally:
        server.shutdown()


def test_responses_are_compressed_and_static_files_revalidate(web):
    import gzip as gz

    session, base = web
    plain = {"Accept-Encoding": "identity"}
    packed = {"Accept-Encoding": "gzip"}
    for path in ("/app.js", "/app.css", "/api/i18n"):
        raw = session.get(base + path, headers=plain)
        assert "Content-Encoding" not in raw.headers
        small = session.get(base + path, headers=packed, stream=True)
        assert small.headers["Content-Encoding"] == "gzip" and small.headers["Vary"] == "Accept-Encoding"
        body = small.raw.read(decode_content=False)
        assert len(body) < len(raw.content) / 2 and gz.decompress(body) == raw.content
        # asking again with the ETag: unchanged, nothing is sent
        etag = small.headers["ETag"]
        assert raw.headers["ETag"] == etag
        again = session.get(base + path, headers={**packed, "If-None-Match": etag})
        assert again.status_code == 304 and again.content == b""
        assert session.get(base + path, headers={**packed, "If-None-Match": '"other"'}).status_code == 200
    # data is compressed too (a profile's films are big), small answers are left alone
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    session.post(base + "/api/profiles/anna/watchlist", data=SAMPLE_CSV.read_bytes())
    wait_idle(session, base + "/api/profiles/anna")
    big = session.get(base + "/api/profiles/anna", headers=packed, stream=True)
    assert big.headers["Content-Encoding"] == "gzip" and big.headers["ETag"]
    assert json.loads(gz.decompress(big.raw.read(decode_content=False)))["films"]
    # unchanged page: the browser keeps its copy (the same answer again, nothing sent)
    assert session.get(base + "/api/profiles/anna", headers={**packed, "If-None-Match": big.headers["ETag"]}).status_code == 304
    assert "Content-Encoding" not in session.get(base + "/api/config", headers=packed).headers


def test_movie_night_can_use_only_films_on_everyones_lists(tmp_path):
    server, anna, base = start(tmp_path, backend=MixedBackend)
    ben = requests.Session()
    ben.trust_env = False
    try:
        a_url, b_url = base + "/api/profiles/anna", base + "/api/profiles/ben"
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        anna.post(a_url + "/watchlist", data=SAMPLE_CSV.read_bytes())  # Se7en, Gone Girl, Black Swan, ...
        ben.post(b_url + "/watchlist", data=(
            "Date,Name,Year,Letterboxd URI\n2024-01-01,Heat,1995,https://boxd.it/heat\n"
            "2024-01-01,Se7en,1995,https://boxd.it/se7en\n2024-01-01,Gone Girl,2014,https://boxd.it/gg\n").encode())
        anna.put(a_url + "/settings", json={"subscriptions": ["Netflix"]})
        ben.put(b_url + "/settings", json={"subscriptions": ["MUBI"]})
        wait_idle(anna, a_url)
        wait_idle(ben, b_url)

        code = anna.post(a_url + "/night", json={}).json()["code"]
        opts = a_url + f"/night/{code}/options"
        view = ben.post(b_url + "/night", json={"code": code}).json()
        assert view["lobby"]["shared"] is False
        union = view["total"]  # everything either of them could watch
        assert union >= 4

        assert ben.post(b_url + f"/night/{code}/options", json={"shared": True}).status_code == 400  # host only
        view = anna.post(opts, json={"shared": True}).json()
        assert view["lobby"]["shared"] is True
        assert view["total"] == 2  # Se7en and Gone Girl are on both watchlists; Heat only on Ben's
        started = anna.post(a_url + f"/night/{code}/start").json()
        assert sorted(started["queue"]) == ["gone girl|2014", "se7en|1995"]
        assert started["films"]["se7en|1995"]["on_lists_of"] == ["Anna", "Ben"]

        # switched off again: everything counts
        code2 = anna.post(a_url + "/night", json={}).json()["code"]
        ben.post(b_url + "/night", json={"code": code2})
        assert anna.post(a_url + f"/night/{code2}/options", json={"shared": True}).json()["total"] == 2
        assert anna.post(a_url + f"/night/{code2}/options", json={"shared": False}).json()["total"] == union
        # a list left out of the choice leaves the film out of the cross-section too
        anna.post(a_url + f"/night/{code2}/options", json={"shared": True})
        assert anna.post(a_url + f"/night/{code2}/options", json={"person": "ben", "lists": []}).json()["total"] == 0
    finally:
        server.shutdown()


def test_go_redirects_to_the_services_own_film_page(tmp_path):
    class Linked(FakeBackend):
        def lookup(self, title, year):
            return Availability(found=True, title=title, year=year, link="https://www.justwatch.com/de/film/x", offers=[
                Offer("Netflix", "flatrate", url="https://www.netflix.com/title/123"),
                Offer("Amazon Prime Video", "rent", url="https://www.amazon.de/dp/B0"),
            ])

    server, session, base = start(tmp_path, backend=Linked)
    try:
        session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
        go = base + "/api/profiles/anna/go?title=Heat&year=1995&country=DE&provider="
        shown = session.get(go + "Netflix&type=flatrate", allow_redirects=False)
        assert shown.status_code == 302 and shown.headers["Location"] == "https://www.netflix.com/title/123"
        amazon = session.get(go + "Prime%20Video&type=rent", allow_redirects=False)
        assert amazon.headers["Location"] == "https://www.amazon.de/dp/B0"
        other = session.get(go + "Mubi&type=flatrate", allow_redirects=False)  # not offered: the JustWatch page
        assert other.headers["Location"] == "https://www.justwatch.com/de/film/x"
        assert session.get(base + "/api/profiles/anna/go?provider=x", allow_redirects=False).status_code == 400
    finally:
        server.shutdown()


def test_tmdb_offers_are_checked_against_justwatch():
    from watchlist2streaming.backends.crosscheck import CrossCheckBackend, merge

    tmdb = Availability(found=True, offers=[Offer("Disney Plus", "flatrate"), Offer("Netflix", "flatrate"),
                                            Offer("Apple TV", "rent", 3.99)])
    jw = Availability(found=True, runtime=170, offers=[Offer("Netflix", "flatrate", url="https://netflix.com/t/1", audio=["de"]),
                                                       Offer("Apple TV", "rent"), Offer("Max", "flatrate")])
    merged = {(o.provider, o.type): o.check for o in merge(tmdb, jw).offers}
    assert merged == {("Disney Plus", "flatrate"): "tmdb_only", ("Netflix", "flatrate"): None,
                      ("Apple TV", "rent"): None, ("HBO Max", "flatrate"): "jw_only"}
    assert merge(tmdb, jw).runtime == 170
    netflix = [o for o in merge(tmdb, jw).offers if o.provider == "Netflix"][0]
    assert netflix.audio == ["de"] and netflix.url == "https://netflix.com/t/1"  # confirmed offers take JustWatch's details
    assert merge(tmdb, Availability(found=False)) is tmdb  # JustWatch does not know the film: no judgement

    class Down(FakeBackend):
        def lookup(self, title, year):
            raise RuntimeError("blocked")

    class Primary(FakeBackend):
        id = "tmdb"

    both = CrossCheckBackend(Primary(), Down())
    assert both.id == "tmdb+fake" and both.lookup("Heat", 1995).found  # a failing second opinion changes nothing


def test_library_card_services_are_memberships_not_free():
    from watchlist2streaming.models import dedupe_offers

    offers = dedupe_offers([Offer("Filmfriend", "free"), Offer("Pluto TV", "ads"), Offer("Netflix", "flatrate")])
    assert {o.provider: o.type for o in offers} == {"Filmfriend": "flatrate", "Pluto TV": "ads", "Netflix": "flatrate"}
    old = Availability.from_dict({"found": True, "offers": [{"provider": "filmfriend", "type": "free"}]})
    assert old.offers[0].type == "flatrate"  # results stored before the change


def test_tmdb_fills_gaps_left_by_justwatch():
    from watchlist2streaming.backends.fallback import FallbackBackend

    class JW(FakeBackend):
        id = "justwatch"

        def lookup(self, title, year):
            if title == "Unknown":
                return Availability.not_found()
            if title == "Down":
                raise RuntimeError("blocked")
            return Availability(found=True, title=title, year=year, ref="jw1", offers=[Offer("Netflix", "flatrate")])

    class TM(FakeBackend):
        id = "tmdb"

        def lookup(self, title, year):
            return Availability(found=True, title=title, year=year, poster="https://img/p.jpg", runtime=170, ref="9",
                                offers=[Offer("Disney Plus", "flatrate")])

    both = FallbackBackend(JW(), TM())
    gap = both.lookup("Heat", 1995)
    assert gap.poster == "https://img/p.jpg" and gap.runtime == 170
    assert [o.provider for o in gap.offers] == ["Netflix"] and gap.ref == "jw1"  # offers stay JustWatch's
    for title in ("Unknown", "Down"):  # not found / lookup failed: TMDB answers, without its foreign id
        whole = both.lookup(title, 2000)
        assert whole.found and whole.ref is None and whole.runtime == 170
    assert both.cache_id == "justwatch+tmdb" and both.id == "justwatch"


def test_justwatch_audio_and_subtitle_languages_with_fallback():
    from watchlist2streaming.backends.justwatch import JustWatchBackend

    node = {"objectType": "MOVIE", "id": "m1", "content": {"title": "Heat", "originalReleaseYear": 1995},
            "offers": [{"monetizationType": "FLATRATE", "package": {"clearName": "Netflix"},
                        "audioLanguages": ["de", "en"], "subtitleLanguages": ["de"]}]}
    sent = []

    class Answer:
        def __init__(self, data):
            self.data = data

        def json(self):
            return self.data

    def fake(session, method, url, **kw):
        sent.append(kw["json"]["query"])
        if "audioLanguages" in kw["json"]["query"] and refuse:
            return Answer({"errors": [{"message": "Cannot query field audioLanguages"}]})
        return Answer({"data": {"popularTitles": {"edges": [{"node": node}]}}})

    import watchlist2streaming.backends.justwatch as jw
    jw._BROKEN.clear()
    original = jw.request_with_retry
    jw.request_with_retry = fake
    try:
        refuse = False
        offer = JustWatchBackend(country="DE", language="en").lookup("Heat", 1995).offers[0]
        assert offer.audio == ["de", "en"] and offer.subtitles == ["de"]
        refuse = True  # JustWatch refuses the fields: plain query, and no more tries with them
        backend = JustWatchBackend(country="DE", language="en")
        assert backend.lookup("Heat", 1995).found
        sent.clear()
        backend.lookup("Heat", 1995)
        assert len(sent) == 1 and "audioLanguages" not in sent[0]
    finally:
        jw.request_with_retry = original


def test_a_persons_refresh_goes_before_automatic_ones(tmp_path, monkeypatch):
    monkeypatch.setattr("watchlist2streaming.web.jobs.WORKERS", 1)  # one at a time: the order shows
    store = ProfileStore(tmp_path)
    for name in ("Anna", "Ben", "Cleo"):
        store.create(name, "pw1234")
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "c.json"), lambda *a, **k: FakeBackend(), refresh_hour=None)
    order = []
    jobs.run = lambda pid, **kw: (order.append(pid), jobs._set(pid, state="idle"))  # no worker thread yet
    for pid in ("anna", "ben"):
        jobs.enqueue(pid, background=True)
    jobs.enqueue("cleo")
    jobs.enqueue("ben")  # a person asks for Ben too: he moves up
    jobs.start()
    deadline = time.time() + 5
    while len(order) < 3 and time.time() < deadline:
        time.sleep(0.05)
    assert order[:2] == ["cleo", "ben"] and sorted(order) == ["anna", "ben", "cleo"]


def test_a_queued_refresh_says_who_it_waits_for(tmp_path):
    store = ProfileStore(tmp_path)
    jobs = JobRunner(store, AvailabilityCache(tmp_path / "c.json"), lambda *a, **k: FakeBackend(), refresh_hour=None)
    jobs._set("big", state="running", done=40, total=900)
    jobs.enqueue("anna")
    assert jobs.status("anna")["behind"] == {"profile": "big", "done": 40, "total": 900}


def test_justwatch_language_fields_refused_with_http_error():
    import requests
    import watchlist2streaming.backends.justwatch as jw

    node = {"objectType": "MOVIE", "id": "m1", "content": {"title": "Heat", "originalReleaseYear": 1995}, "offers": []}
    sent = []

    class Answer:
        def json(self):
            return {"data": {"popularTitles": {"edges": [{"node": node}]}}}

    def fake(session, method, url, **kw):
        sent.append(kw["json"]["query"])
        if "audioLanguages" in kw["json"]["query"]:
            raise requests.HTTPError("400 Client Error")
        return Answer()

    jw._BROKEN.clear()
    original, jw.request_with_retry = jw.request_with_retry, fake
    try:
        backend = jw.JustWatchBackend(country="DE", language="en")
        assert backend.lookup("Heat", 1995).found
        sent.clear()
        backend.lookup("Heat", 1995)
        assert len(sent) == 1 and "audioLanguages" not in sent[0]  # not asked for again
        sent.clear()

        def down(session, method, url, **kw):  # a real outage (403): the error is raised, languages stay on
            raise requests.HTTPError("403 Forbidden")
        jw._BROKEN.clear()
        jw.request_with_retry = down
        other = jw.JustWatchBackend(country="DE", language="en")
        try:
            other.lookup("Heat", 1995)
            raise AssertionError("expected an error")
        except requests.HTTPError:
            pass
        assert not jw._BROKEN  # an outage is not a refused field
    finally:
        jw.request_with_retry = original


def test_shown_languages_setting(web):
    session, base = web
    session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
    url = base + "/api/profiles/anna"
    assert session.get(url).json()["settings"]["shown_languages"] == []  # none chosen: all shown
    done = session.put(url + "/settings", json={"shown_languages": ["en", " de ", "en", ""]}).json()
    assert done["shown_languages"] == ["de", "en"]
    assert session.get(url).json()["settings"]["shown_languages"] == ["de", "en"]


def test_check_a_title_saves_nothing(tmp_path):
    class Searching(FakeBackend):
        def search_titles(self, title):
            return [Availability(found=True, title=title.title(), year=2020, kind="show", offers=[Offer("Netflix", "flatrate")])]

    server, session, base = start(tmp_path, backend=Searching)
    try:
        session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
        url = base + "/api/profiles/anna"
        before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())
        found = session.get(url + "/check", params={"q": "  the   bear "}).json()["results"]
        assert found[0]["name"] == "The Bear" and found[0]["kind"] == "show"
        assert found[0]["availability"]["offers"][0]["provider"] == "Netflix"
        assert session.get(url + "/check", params={"q": "x"}).status_code == 400
        after = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())
        assert before == after  # no cache, results or list files appeared
        assert session.get(url).json()["films"] == []
    finally:
        server.shutdown()


def test_backends_search_films_and_series():
    import watchlist2streaming.backends.justwatch as jw
    from watchlist2streaming.backends.tmdb import TMDBBackend

    nodes = [{"objectType": "SHOW", "id": "s1", "content": {"title": "The Bear", "originalReleaseYear": 2022},
              "offers": [{"monetizationType": "FLATRATE", "package": {"clearName": "Disney Plus"}}]},
             {"objectType": "MOVIE", "id": "m1", "content": {"title": "Bear", "originalReleaseYear": 2010}, "offers": []}]
    seen = {}

    class Answer:
        def json(self):
            return {"data": {"popularTitles": {"edges": [{"node": n} for n in nodes]}}}

    def fake(session, method, url, **kw):
        seen["kinds"] = kw["json"]["variables"]["searchTitlesFilter"]["objectTypes"]
        return Answer()

    original, jw.request_with_retry = jw.request_with_retry, fake
    try:
        found = jw.JustWatchBackend(country="DE", language="en").search_titles("bear")
    finally:
        jw.request_with_retry = original
    assert seen["kinds"] == ["MOVIE", "SHOW"]
    assert [(a.title, a.kind) for a in found] == [("The Bear", "show"), ("Bear", "movie")]

    tmdb = TMDBBackend("key", country="DE")

    def get(path, **params):
        if path == "/search/multi":
            return {"results": [{"media_type": "person", "id": 1}, {"media_type": "tv", "id": 7}]}
        assert path == "/tv/7"
        return {"name": "The Bear", "first_air_date": "2022-06-23", "poster_path": "/p.jpg", "episode_run_time": [30],
                "watch/providers": {"results": {"DE": {"link": "https://tmdb/x", "flatrate": [{"provider_name": "Disney Plus"}]}}}}

    tmdb._get = get
    show = tmdb.search_titles("bear")[0]
    assert (show.title, show.year, show.kind, show.runtime) == ("The Bear", 2022, "show", 30)
    assert [o.provider for o in show.offers] == ["Disney Plus"]


def test_admins_can_open_every_profile(tmp_path):
    server, anna, base = start(tmp_path)
    ben, cleo, nobody = requests.Session(), requests.Session(), requests.Session()
    for s in (ben, cleo, nobody):
        s.trust_env = False
    try:
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})  # the first one is admin
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        cleo.post(base + "/api/profiles", json={"name": "Cleo", "password": "cleo-pw"})
        assert anna.get(base + "/api/profiles/anna").json()["is_admin"]
        assert not ben.get(base + "/api/profiles/ben").json()["is_admin"]

        # the admin opens Ben's profile without his password, and is told so
        seen = anna.get(base + "/api/profiles/ben")
        assert seen.status_code == 200 and seen.json()["by_admin"] is True
        assert "by_admin" not in ben.get(base + "/api/profiles/ben").json()
        assert anna.put(base + "/api/profiles/ben/settings", json={"country": "AT"}).status_code == 200
        assert ben.get(base + "/api/profiles/ben").json()["settings"]["country"] == "AT"

        # nobody else can: another member, or someone with no login at all
        assert ben.get(base + "/api/profiles/cleo").status_code == 403
        assert nobody.get(base + "/api/profiles/ben").status_code == 403
    finally:
        server.shutdown()


def test_compact_availability_roundtrips():
    offer = Offer("Netflix", "flatrate", url="https://n/x", audio=["de"], check="tmdb_only")
    full = Availability(found=True, title="Heat", year=1995, poster="p", link="l", offers=[offer, Offer("MUBI", "rent", 3.5)],
                        ref="r", runtime=170, kind="movie")
    compact = full.to_compact_dict()
    assert "error" not in compact and "price" not in compact["offers"][0]
    assert Availability.from_dict(compact) == full  # nothing lost
    assert Availability.from_dict(Availability(found=False).to_compact_dict()) == Availability(found=False)


def test_profile_page_is_rebuilt_only_when_something_changed(tmp_path):
    server, session, base = start(tmp_path)
    try:
        server_app = server.RequestHandlerClass.app
        session.post(base + "/api/profiles", json={"name": "Anna", "password": "pw1234"})
        url = base + "/api/profiles/anna"
        session.post(url + "/watchlist", data=SAMPLE_CSV.read_bytes())
        wait_idle(session, url)
        built = []
        original = server_app._gather
        server_app._gather = lambda profile: (built.append(1), original(profile))[1]
        session.get(url)
        before = len(built)
        again = session.get(url).json()
        assert len(built) == before and again["films"]  # the second visit used the first one's work
        session.post(url + "/watchlist", data=SAMPLE_CSV.read_bytes())  # a change: worked out again
        wait_idle(session, url)
        session.get(url)
        assert len(built) > before
    finally:
        server.shutdown()


def test_genres_from_both_sources():
    from watchlist2streaming.backends.tmdb import TMDBBackend
    from watchlist2streaming.models import genres_from_justwatch, with_christmas

    # JustWatch: short names; "thriller" brings "mystery" along; unknown ones (sport, reality) are ignored
    assert genres_from_justwatch([{"shortName": "trl"}, {"shortName": "cmy"}, {"shortName": "spt"}, None]) == [
        "comedy", "thriller", "mystery"]
    assert with_christmas(["comedy"], "Die Weihnachtsfeier") == ["comedy", "christmas"]
    assert with_christmas(["comedy"], "Heat") == ["comedy"]

    tmdb = TMDBBackend("key", country="DE")

    def get(path, **params):
        if path.startswith("/search"):
            return {"results": [{"id": 1, "title": "Die Hard", "original_title": "Die Hard", "release_date": "1988-07-15"}]}
        return {"title": "Die Hard", "genres": [{"id": 28}, {"id": 53}], "keywords": {"keywords": [{"name": "christmas"}]}}

    tmdb._get = get
    found = tmdb.lookup("Die Hard", 1988)
    assert found.genres == ["thriller", "action", "christmas"]  # the keyword, not the title, says Christmas
    assert Availability.from_dict(found.to_compact_dict()).genres == found.genres


class GenreBackend(MixedBackend):
    GENRES = {"Se7en": ["thriller", "mystery"], "Heat": ["thriller", "action"], "Gone Girl": ["drama", "thriller"]}

    def lookup(self, title, year):
        found = super().lookup(title, year)
        found.genres = self.GENRES.get(title, [])
        return found


def test_movie_night_can_be_limited_to_genres(tmp_path):
    server, anna, base = start(tmp_path, backend=GenreBackend)
    ben = requests.Session()
    ben.trust_env = False
    try:
        a_url, b_url = base + "/api/profiles/anna", base + "/api/profiles/ben"
        anna.post(base + "/api/profiles", json={"name": "Anna", "password": "anna-pw"})
        ben.post(base + "/api/profiles", json={"name": "Ben", "password": "ben-pw"})
        anna.post(a_url + "/watchlist", data=SAMPLE_CSV.read_bytes())
        wait_idle(anna, a_url)
        code = anna.post(a_url + "/night", json={}).json()["code"]
        opts = a_url + f"/night/{code}/options"
        ben.post(b_url + "/night", json={"code": code})
        lobby = anna.get(a_url + f"/night/{code}").json()["lobby"]
        assert lobby["genres"] == [] and {"thriller", "drama", "mystery"} <= set(lobby["genres_available"])
        everything = anna.get(a_url + f"/night/{code}").json()["total"]

        view = anna.post(opts, json={"genres": ["drama", "nonsense"]}).json()  # unknown keys are dropped
        assert view["lobby"]["genres"] == ["drama"] and view["total"] == 1  # Gone Girl only
        assert anna.post(opts, json={"genres": ["drama", "mystery"]}).json()["total"] == 2  # any of them
        assert ben.post(b_url + f"/night/{code}/options", json={"genres": []}).status_code == 400  # host only
        assert anna.post(opts, json={"genres": []}).json()["total"] == everything
    finally:
        server.shutdown()
