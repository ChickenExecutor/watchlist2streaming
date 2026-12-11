"""Run the Streamlit app headlessly with a fake backend."""

import shutil

import pytest

from watchlist2streaming import backends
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
    assert "Upload" in app.info[0].value


def test_app_lists_films_and_filters(app, tmp_path):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Films on watchlist"] == "7"
    assert metrics["Shown"] == "7"

    app.text_input[0].input("psycho").run()
    assert {m.label: m.value for m in app.metric}["Shown"] == "1"

    app.text_input[0].input("").run()
    # Subscribe to Netflix, then show only films on my subscriptions
    app.sidebar.multiselect[0].set_value(["Netflix"]).run()
    app.sidebar.toggle[0].set_value(True).run()
    assert not app.exception
    assert {m.label: m.value for m in app.metric}["Shown"] == "1"
    assert {m.label: m.value for m in app.metric}["In my subscriptions"] == "1"
    assert (tmp_path / "settings.json").read_text().count("Netflix") == 1
