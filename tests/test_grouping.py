from watchlist2streaming.filters import Filters, Row, apply_filters, included_in_subscription
from watchlist2streaming.grouping import group_availability, group_offers, group_provider, subscribed
from watchlist2streaming.models import Availability, Offer, WatchlistEntry


def test_group_provider():
    assert group_provider("Paramount Plus Amazon Channel") == "Amazon Channels"
    assert group_provider("MGM Plus Amazon Channel") == "Amazon Channels"
    assert group_provider("Paramount+ Apple TV Channel") == "Apple TV Channels"
    assert group_provider("Netflix basic with Ads") == "Netflix"
    assert group_provider("Netflix Standard with Ads") == "Netflix"
    assert group_provider("Amazon Prime Video with Ads") == "Amazon Prime Video"
    # stores and main services stay as they are
    for name in ("Amazon Prime Video", "Amazon Video", "Apple TV", "Apple TV Plus", "Netflix", "WOW"):
        assert group_provider(name) == name


def test_one_service_spelled_differently_counts_as_one():
    # TMDB and JustWatch name services differently, and rebrandings change names: the first
    # dialog stores "HBO Max" etc., which must also match what the data source says
    assert group_provider("Max") == "HBO Max" and group_provider("max") == "HBO Max"
    assert group_provider("HBO Max Basic with Ads") == "HBO Max"
    assert group_provider("Disney+") == "Disney Plus" and group_provider("Prime Video") == "Amazon Prime Video"
    assert subscribed("Max", {"HBO Max"}) and subscribed("Disney+", {"Disney Plus"})
    assert subscribed("Netflix Standard with Ads", {"Netflix"})
    # the stores (rent/buy) are not the subscription
    assert not subscribed("Amazon Video", {"Amazon Prime Video"})
    assert not subscribed("Apple TV", {"Disney Plus", "HBO Max"})


def test_group_offers_keeps_cheapest_per_group_and_type():
    offers = [
        Offer("Paramount Plus Amazon Channel", "flatrate"),
        Offer("MGM Plus Amazon Channel", "flatrate"),
        Offer("Amazon Video", "rent", 4.99),
        Offer("Amazon Video", "rent", 3.99),
        Offer("Netflix basic with Ads", "flatrate"),
        Offer("Netflix", "flatrate"),
    ]
    grouped = [(o.provider, o.type, o.price) for o in group_offers(offers)]
    assert grouped == [
        ("Amazon Channels", "flatrate", None),
        ("Netflix", "flatrate", None),
        ("Amazon Video", "rent", 3.99),
    ]


def test_subscription_to_group_or_single_service():
    assert subscribed("Paramount Plus Amazon Channel", {"Amazon Channels"})
    assert subscribed("Netflix basic with Ads", {"Netflix"})
    assert not subscribed("Amazon Prime Video", {"Amazon Channels"})


def test_filters_with_grouped_rows():
    entry = WatchlistEntry(None, "Heat", 1995, "")
    row = Row(entry, Availability(True, offers=[Offer("Paramount Plus Amazon Channel", "flatrate")]))
    grouped = Row(entry, group_availability(row.availability))
    result = apply_filters([grouped], Filters(providers={"Amazon Channels"}))
    assert len(result) == 1
    assert included_in_subscription(grouped, {"Amazon Channels"}) == ["Amazon Channels"]
    # a single-channel subscription made with grouping off still counts once grouped
    assert included_in_subscription(row, {"Amazon Channels"}) == ["Paramount Plus Amazon Channel"]
