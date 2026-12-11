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
