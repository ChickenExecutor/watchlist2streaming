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

    def __init__(self, language="en"):
        self.language = language

    def lookup(self, title, year):
        offers = [Offer("Netflix", "flatrate")] if "Psycho" in title else [Offer("Apple TV", "rent", 3.99)]
        localized = f"{title} (DE)" if self.language == "de" else title
        return Availability(found=True, title=localized, year=year, offers=offers)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("W2S_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(backends, "make_backend", lambda *a, language="en", **k: FakeBackend(language))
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
    app.toggle(key="subscriptions_only").set_value(True).run()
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
    # Syncing stays disabled until the Terms of Use warning is acknowledged.
    assert "Terms of Use" in app.sidebar.warning[0].value
    assert app.sidebar.button[0].disabled
    app.sidebar.checkbox(key="tos_ack").check().run()
    assert not app.sidebar.warning
    app.sidebar.text_input[0].input("keanude")
    app.sidebar.button[0].click().run()
    assert not app.exception
    assert calls == ["keanude"]
    assert "Synced 7 films" in app.success[0].value
    assert {m.label: m.value for m in app.metric}["Films on watchlist"] == "7"
    assert '"letterboxd_user": "keanude"' in (tmp_path / "settings.json").read_text()


def test_failed_sync_falls_back_to_saved_csv(app, tmp_path, monkeypatch):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    (tmp_path / "settings.json").write_text('{"letterboxd_user": "keanude", "letterboxd_tos_ack": true}')

    def broken_sync(username, path):
        raise letterboxd.LetterboxdError("Letterboxd refused the request (HTTP 403).")

    monkeypatch.setattr(letterboxd, "sync_watchlist", broken_sync)
    app.run()  # auto-sync on start, because it never synced before
    assert not app.exception
    assert "Showing your last saved watchlist" in app.warning[0].value
    assert {m.label: m.value for m in app.metric}["Films on watchlist"] == "7"


def test_no_auto_sync_without_tos_ack(app, tmp_path, monkeypatch):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    (tmp_path / "settings.json").write_text('{"letterboxd_user": "keanude"}')
    monkeypatch.setattr(letterboxd, "sync_watchlist", lambda *a: pytest.fail("synced without consent"))
    app.run()
    assert not app.exception


def test_german_interface_and_titles(app, tmp_path):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    app.selectbox(key="language").set_value("de").run()
    assert not app.exception
    assert app.title[0].value.startswith("Wo kann ich")
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["Filme auf der Watchlist"] == "7"
    # localized title on the card, Letterboxd title underneath
    assert any("American Psycho (DE)" in m.value for m in app.markdown)
    assert any(c.value == "American Psycho" for c in app.caption)
    assert '"language": "de"' in (tmp_path / "settings.json").read_text()


def test_films_per_page(app, tmp_path):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    assert not app.number_input  # 7 films fit on one page of 24

    app.selectbox(key="page_size").set_value(12).run()
    assert not app.number_input

    # 17 films need two pages of 12
    rows = (tmp_path / "watchlist.csv").read_text().splitlines()
    extra = [f"2026-12-01,Film {i},2000,https://boxd.it/x{i}" for i in range(10)]
    (tmp_path / "watchlist.csv").write_text("\n".join(rows + extra) + "\n")
    app.run()
    page = app.number_input(key="page")
    assert page.max == 2 and page.label == "Page (of 2)"
    page.set_value(2).run()
    assert not app.exception

    app.selectbox(key="page_size").set_value(0).run()  # all on one page
    assert not app.exception
    assert not app.number_input
    assert '"page_size": 0' in (tmp_path / "settings.json").read_text()


def test_simplify_services_groups_channels(tmp_path, monkeypatch):
    class ChannelBackend(FakeBackend):
        def lookup(self, title, year):
            offers = [Offer("Paramount Plus Amazon Channel", "flatrate"), Offer("MGM Plus Amazon Channel", "flatrate")]
            return Availability(found=True, title=title, year=year, offers=offers)

    monkeypatch.setenv("W2S_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(backends, "make_backend", lambda *a, **k: ChannelBackend())
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    (tmp_path / "settings.json").write_text('{"subscriptions": ["MGM Plus Amazon Channel"]}')
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)
    app.run()
    assert set(app.multiselect(key="provider_filter").options) == {
        "MGM Plus Amazon Channel", "Paramount Plus Amazon Channel"}

    app.toggle(key="simplify_services").set_value(True).run()
    assert not app.exception
    assert app.multiselect(key="provider_filter").options == ["Amazon Channels"]
    # the single-channel subscription shows as the group
    assert app.multiselect(key="subscriptions").value == ["Amazon Channels"]
    assert {m.label: m.value for m in app.metric}["In my subscriptions"] == "7"
    assert '"simplify_services": true' in (tmp_path / "settings.json").read_text()

    # removing the group removes the channels it stands for
    app.multiselect(key="subscriptions").set_value([]).run()
    assert '"subscriptions": []' in (tmp_path / "settings.json").read_text()

    app.toggle(key="simplify_services").set_value(False).run()
    assert not app.exception
    assert len(app.multiselect(key="provider_filter").options) == 2
