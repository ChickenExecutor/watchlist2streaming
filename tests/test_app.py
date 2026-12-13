"""Run the Streamlit app headlessly with a fake backend."""

import shutil

import pytest

from watchlist2streaming import backends, letterboxd, ratings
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
        localized = f"{title} ({self.language.upper()})" if self.language != "en" else title
        return Availability(found=True, title=localized, year=year, offers=offers)


@pytest.fixture(autouse=True)
def tmdb_key(monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "test-key")  # TMDB is the default source; backends are faked


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("W2S_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(backends, "make_backend", lambda *a, language="en", **k: FakeBackend(language))
    # no network: Se7en is rated 4.3, every other film 3.1
    monkeypatch.setattr(
        ratings, "fetch_rating",
        lambda session, url: ratings.Rating(4.31 if url.endswith("29zs") else 3.1, 10),
    )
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
    app.sidebar.text_input[0].input("filmfan")
    app.sidebar.button[0].click().run()
    assert not app.exception
    assert calls == ["filmfan"]
    assert "Synced 7 films" in app.success[0].value
    assert {m.label: m.value for m in app.metric}["Films on watchlist"] == "7"
    assert '"letterboxd_user": "filmfan"' in (tmp_path / "settings.json").read_text()


def test_failed_sync_falls_back_to_saved_csv(app, tmp_path, monkeypatch):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    (tmp_path / "settings.json").write_text('{"letterboxd_user": "filmfan", "letterboxd_tos_ack": true}')

    def broken_sync(username, path):
        raise letterboxd.LetterboxdError("Letterboxd refused the request (HTTP 403).")

    monkeypatch.setattr(letterboxd, "sync_watchlist", broken_sync)
    app.run()  # auto-sync on start, because it never synced before
    assert not app.exception
    assert "Showing your last saved watchlist" in app.warning[0].value
    assert {m.label: m.value for m in app.metric}["Films on watchlist"] == "7"


def test_no_auto_sync_without_tos_ack(app, tmp_path, monkeypatch):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    (tmp_path / "settings.json").write_text('{"letterboxd_user": "filmfan"}')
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


def test_more_languages_and_right_to_left(app, tmp_path):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    app.selectbox(key="language").set_value("ar").run()
    assert not app.exception
    metrics = {m.label: m.value for m in app.metric}
    assert metrics["أفلام في قائمة المشاهدة"] == "7"
    assert any("direction: rtl" in m.value for m in app.markdown)
    # TMDB answers in the chosen language
    assert any("American Psycho (AR)" in m.value for m in app.markdown)

    # JustWatch titles follow the language too
    app.selectbox(key="language").set_value("fr").run()
    app.radio(key="backend").set_value("justwatch").run()
    assert not app.exception
    assert not any("direction: rtl" in m.value for m in app.markdown)
    assert any("American Psycho (FR)" in m.value for m in app.markdown)

    # English keeps Letterboxd's titles
    app.selectbox(key="language").set_value("en").run()
    assert not any("American Psycho (" in m.value for m in app.markdown)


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


def test_letterboxd_ratings_need_consent(app, tmp_path):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    assert not app.exception
    assert app.toggle(key="show_ratings").disabled
    assert not (tmp_path / "ratings.json").exists()

    app.sidebar.checkbox(key="tos_ack").check().run()
    assert not app.exception
    assert (tmp_path / "ratings.json").exists()
    app.selectbox(key="sort").set_value("rating").run()
    first_card = [m.value for m in app.markdown if "★" in m.value][0]
    assert "Se7en" in first_card and "★ 4.3" in first_card

    app.toggle(key="show_ratings").set_value(False).run()
    assert not [m.value for m in app.markdown if "★" in m.value]
    assert '"show_ratings": false' in (tmp_path / "settings.json").read_text()


def test_swipe_through_filtered_films(app, tmp_path):
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    app.text_input(key="search").input("s").run()  # 5 films with an "s"
    shown = {m.label: m.value for m in app.metric}["Shown"]
    app.button_group(key="view").set_value("swipe").run()
    app.button(key="swipe_start").click().run()
    assert not app.exception
    seen = []
    answers = [True, False, True]
    for yes in answers:
        seen.append(next(m.value for m in app.markdown if m.value.startswith("### ")))
        app.button(key="swipe_yes" if yes else "swipe_no").click().run()
    app.button(key="swipe_undo").click().run()  # take back the last "yes"
    app.button(key="swipe_finish").click().run()
    assert not app.exception
    assert app.subheader[0].value == "You'd watch 1 film(s):"
    assert seen[0].split("### ")[1].split(" (")[0] in app.code[0].value
    app.button(key="swipe_restart").click().run()
    assert app.button(key="swipe_start").label == f"Start ({shown} films)"


def test_justwatch_is_default_and_tmdb_asks_for_a_key(app, tmp_path, monkeypatch):
    monkeypatch.delenv("TMDB_API_KEY")
    shutil.copy(SAMPLE_CSV, tmp_path / "watchlist.csv")
    app.run()
    assert not app.exception
    assert app.radio(key="backend").value == "justwatch"  # works without a key
    app.radio(key="backend").set_value("tmdb").run()
    assert "TMDB API key" in app.warning[0].value
    app.radio(key="backend").set_value("justwatch").run()
    assert {m.label: m.value for m in app.metric}["Films on watchlist"] == "7"
