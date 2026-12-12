from datetime import date

from watchlist2streaming.cache import AvailabilityCache
from watchlist2streaming.filters import (
    SHOW_ALL,
    SHOW_NONE,
    Filters,
    Row,
    apply_filters,
    included_in_subscription,
    provider_coverage,
)
from watchlist2streaming.models import Availability, Offer, WatchlistEntry
from watchlist2streaming.service import lookup_all


class CountingBackend:
    id = "fake"
    country = "DE"

    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    def lookup(self, title, year):
        self.calls.append(title)
        if title in self.fail:
            raise ConnectionError("offline")
        return Availability(found=True, title=title, year=year, offers=[Offer("Netflix", "flatrate")])


def entry(name, year=2000, added=date(2026, 1, 1)):
    return WatchlistEntry(added=added, name=name, year=year, uri="")


def test_lookup_all_uses_cache_and_does_not_cache_errors(tmp_path):
    entries = [entry("A"), entry("B")]
    cache = AvailabilityCache(tmp_path / "cache.json")

    backend = CountingBackend(fail={"B"})
    results = lookup_all(entries, backend, cache)
    assert results[entries[0].key].found
    assert results[entries[1].key].error.startswith("ConnectionError")

    # reload from disk: A is cached, B is retried
    backend2 = CountingBackend()
    lookup_all(entries, backend2, AvailabilityCache(tmp_path / "cache.json"))
    assert backend2.calls == ["B"]

    backend3 = CountingBackend()
    lookup_all(entries, backend3, AvailabilityCache(tmp_path / "cache.json"), refresh=True)
    assert sorted(backend3.calls) == ["A", "B"]


def make_rows():
    return [
        Row(entry("Heat", 1995), Availability(True, offers=[
            Offer("Disney Plus", "flatrate"), Offer("Amazon Video", "rent", 3.99)])),
        Row(entry("Caché", 2005), Availability(True, offers=[Offer("Netflix", "flatrate")])),
        Row(entry("Primer", 2004), Availability(True, offers=[Offer("Apple TV", "buy", 9.99)])),
        Row(entry("Clayface", 2026), Availability(False)),
    ]


def titles(result):
    return [row.entry.name for row, _ in result]


def test_search_is_accent_and_case_insensitive():
    assert titles(apply_filters(make_rows(), Filters(query="cache"))) == ["Caché"]
    assert titles(apply_filters(make_rows(), Filters(query="2004"))) == ["Primer"]


def test_offer_type_filter():
    assert titles(apply_filters(make_rows(), Filters(offer_types={"rent", "buy"}))) == ["Heat", "Primer"]


def test_subscriptions_only_keeps_my_services():
    f = Filters(subscriptions={"Netflix"}, subscriptions_only=True)
    result = apply_filters(make_rows(), f)
    assert titles(result) == ["Caché"]
    assert [o.provider for o in result[0][1]] == ["Netflix"]


def test_provider_filter_and_show_modes():
    f = Filters(providers={"Disney Plus"})
    assert titles(apply_filters(make_rows(), f)) == ["Heat"]
    f.show = SHOW_NONE
    assert titles(apply_filters(make_rows(), f)) == ["Caché", "Primer", "Clayface"]
    f.show = SHOW_ALL
    assert len(apply_filters(make_rows(), f)) == 4


def test_included_in_subscription_and_coverage():
    rows = make_rows()
    assert included_in_subscription(rows[0], {"Disney Plus", "Netflix"}) == ["Disney Plus"]
    assert included_in_subscription(rows[0], {"Amazon Video"}) == []  # renting isn't included
    assert provider_coverage(rows) == [("Disney Plus", 1), ("Netflix", 1)]


class LanguageBackend:
    """Titles per language; counts full lookups and title-only lookups."""

    id = "fake"
    country = "DE"

    def __init__(self, language, broken_localize=False):
        self.language = language
        self.lookups = []
        self.localized = []
        self.broken_localize = broken_localize

    def lookup(self, title, year):
        self.lookups.append(title)
        if title == "Nothing":
            return Availability.not_found()
        return Availability(found=True, title=f"{title} [{self.language}]", year=year,
                            offers=[Offer("Netflix", "flatrate")], ref=title.lower(), runtime=117)

    def localize(self, ref):
        self.localized.append(ref)
        if self.broken_localize:
            raise ConnectionError("offline")
        return {"title": f"{ref.title()} [{self.language}]"}


def test_language_change_fetches_only_titles(tmp_path):
    entries = [entry("Heat"), entry("Nothing")]
    cache = AvailabilityCache(tmp_path / "cache.json")
    lookup_all(entries, LanguageBackend("en"), cache)
    first_check = {k: t for k, _, t in cache.fresh_items()}

    french = LanguageBackend("fr")
    results = lookup_all(entries, french, cache)
    assert french.lookups == [] and french.localized == ["heat"]
    heat = results[entries[0].key]
    assert heat.title == "Heat [fr]" and heat.offers == [Offer("Netflix", "flatrate")] and heat.ref == "heat"
    assert heat.runtime == 117  # kept: the YouTube length check needs it
    assert not results[entries[1].key].found
    # the copied offers keep the time they were really checked, so they still expire on time
    stamps = {k: t for k, _, t in cache.fresh_items()}
    assert stamps["fake:DE:fr:heat|2000"] == first_check["fake:DE:en:heat|2000"]

    # a forced refresh looks everything up again
    forced = LanguageBackend("fr")
    lookup_all(entries, forced, cache, refresh=True)
    assert sorted(forced.lookups) == ["Heat", "Nothing"] and forced.localized == []


def test_title_only_lookup_falls_back_to_a_full_lookup(tmp_path):
    entries = [entry("Heat")]
    cache = AvailabilityCache(tmp_path / "cache.json")
    lookup_all(entries, LanguageBackend("en"), cache)
    german = LanguageBackend("de", broken_localize=True)
    results = lookup_all(entries, german, cache)
    assert german.localized == ["heat"] and german.lookups == ["Heat"]
    assert results[entries[0].key].title == "Heat [de]"


def test_old_cache_entries_without_ref_are_looked_up_fully(tmp_path):
    entries = [entry("Heat")]
    cache = AvailabilityCache(tmp_path / "cache.json")
    cache.set("fake:DE:en:heat|2000", Availability(True, title="Heat", offers=[]))
    italian = LanguageBackend("it")
    lookup_all(entries, italian, cache)
    assert italian.lookups == ["Heat"] and italian.localized == []
