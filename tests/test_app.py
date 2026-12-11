"""Run the Streamlit app headlessly with a fake backend."""

import shutil

import pytest

from watchlist2streaming import backends, letterboxd
from watchlist2streaming.models import Availability, Offer

from .conftest import ROOT, SAMPLE_CSV

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402


class FakeBackend:
    id = "fake"
    country = "DE"

    def lookup(self, title, year):
        offers = [Offer("Netflix", "flatrate")] if "Psycho" in title else [Offer("Apple TV", "rent", 3.99)]
        return Availability(found=True, title=title, year=year, offers=offers)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("W2S_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(backends, "make_backend", lambda *a, **k: FakeBackend())
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)


def test_app_without_watchlist_asks_for_upload(app):
    app.run()
    assert not app.exception
    assert "upload" in app.info[0].value


def test_app_lists_films_and_filters(app, tmp_path):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Films on watchlist"] == "7"
    assert metrics["Shown"] == "7"

    app.text_input(key="search").input("psycho").run()
    assert {m.label: m.value for m in app.metric}["Shown"] == "1"

    app.text_input(key="search").input("").run()
    # Subscribe to Netflix, then show only films on my subscriptions
    app.sidebar.multiselect[0].set_value(["Netflix"]).run()
    app.sidebar.toggle[0].set_value(True).run()
    assert not app.exception
    assert {m.label: m.value for m in app.metric}["Shown"] == "1"
    assert {m.label: m.value for m in app.metric}["In my subscriptions"] == "1"
    assert (tmp_path / "settings.json").read_text().count("Netflix") == 1


def test_sync_from_letterboxd_writes_watchlist(app, tmp_path, monkeypatch):
    calls = []

    def fake_sync(username, path):
        calls.append(username)
        shutil.copy(SAMPLE_CSV, path)
        return [None] * 7

    monkeypatch.setattr(letterboxd, "sync_watchlist", fake_sync)
    app.run()
    app.sidebar.text_input[0].input("keanude")
    app.sidebar.button[0].click().run()
    assert not app.exception
    assert calls == ["keanude"]
    assert "Synced 7 films" in app.success[0].value
    assert {m.label: m.value for m in app.metric}["Films on watchlist"] == "7"
    assert '"letterboxd_user": "keanude"' in (tmp_path / "settings.json").read_text()


def test_failed_sync_falls_back_to_saved_csv(app, tmp_path, monkeypatch):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    (tmp_path / "settings.json").write_text('{"letterboxd_user": "keanude"}')

    def broken_sync(username, path):
        raise letterboxd.LetterboxdError("Letterboxd refused the request (HTTP 403).")

    monkeypatch.setattr(letterboxd, "sync_watchlist", broken_sync)
    app.run()  # auto-sync on start, because it never synced before
    assert not app.exception
    assert "Showing your last saved watchlist" in app.warning[0].value
    assert {m.label: m.value for m in app.metric}["Films on watchlist"] == "7"
