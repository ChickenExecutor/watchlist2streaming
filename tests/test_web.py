"""End-to-end tests of the lightweight server, on a real local port with a fake backend."""

from __future__ import annotations

import threading
import time

import pytest
import requests

from watchlist2streaming import letterboxd, ratings
from watchlist2streaming.cache import AvailabilityCache
from watchlist2streaming.models import Availability, Offer
from watchlist2streaming.web.jobs import JobRunner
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


def start(tmp_path, password="", with_ratings=False):
    store = ProfileStore(tmp_path)
    jobs = JobRunner(
        store,
        AvailabilityCache(tmp_path / "cache.json"),
        lambda *a, language="en", **k: FakeBackend(language),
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
    session.post(base + "/api/profiles", json={"name": "Ben", "password": "pw1234"})
    assert [p["id"] for p in session.get(base + "/api/profiles").json()] == ["anna-muller", "ben"]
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
    assert session.put(url, json={"language": "fr"}).status_code == 400
    assert session.put(url, json={"backend": "evil"}).status_code == 400
    assert session.put(url, json={"letterboxd_user": "../admin"}).status_code == 400
    assert session.put(url, json={"page_size": 7}).json()["page_size"] == 24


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
    assert listed[0] == {"id": "anna", "name": "Anna", "has_password": True}
    for method, path in [("GET", ""), ("GET", "/status"), ("PUT", "/settings"), ("POST", "/watchlist"),
                         ("POST", "/sync"), ("POST", "/refresh"), ("PUT", "/password")]:
        response = other.request(method, url + path, json={})
        assert response.status_code == 403 and response.json()["locked"], path

    assert other.post(url + "/unlock", json={"password": "ben-pw"}).status_code == 403
    assert other.post(url + "/unlock", json={"password": "anna-pw"}).status_code == 200
    assert other.get(url).status_code == 200
    assert other.get(base + "/api/profiles/ben").status_code == 403  # Anna's login doesn't open Ben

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
