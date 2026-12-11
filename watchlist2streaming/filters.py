"""Filtering and summaries behind the GUI, kept free of Streamlit so they can be tested."""

from __future__ import annotations

import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from .grouping import subscribed
from .models import Availability, Offer, WatchlistEntry

SHOW_MATCHING = "matching"  # films with at least one offer that passes the filters
SHOW_ALL = "all"
SHOW_NONE = "none"  # films with no offer that passes the filters


@dataclass
class Row:
    entry: WatchlistEntry
    availability: Availability

    @property
    def title(self) -> str:
        return self.entry.name


@dataclass
class Filters:
    query: str = ""
    offer_types: set[str] = field(default_factory=lambda: {"flatrate", "free", "ads", "rent", "buy"})
    providers: set[str] = field(default_factory=set)  # empty = any provider
    subscriptions: set[str] = field(default_factory=set)
    subscriptions_only: bool = False
    show: str = SHOW_MATCHING


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()


def matches_query(row: Row, query: str) -> bool:
    q = _fold(query.strip())
    if not q:
        return True
    haystack = [row.entry.name, row.availability.title or "", str(row.entry.year or "")]
    return any(q in _fold(h) for h in haystack)


def offer_passes(offer: Offer, f: Filters) -> bool:
    if offer.type not in f.offer_types:
        return False
    if f.providers and offer.provider not in f.providers:
        return False
    if f.subscriptions_only and not subscribed(offer.provider, f.subscriptions):
        return False
    return True


def matching_offers(row: Row, f: Filters) -> list[Offer]:
    return [o for o in row.availability.offers if offer_passes(o, f)]


def apply_filters(rows: list[Row], f: Filters) -> list[tuple[Row, list[Offer]]]:
    out = []
    for row in rows:
        if not matches_query(row, f.query):
            continue
        offers = matching_offers(row, f)
        if f.show == SHOW_MATCHING and not offers:
            continue
        if f.show == SHOW_NONE and offers:
            continue
        out.append((row, offers))
    return out


def included_in_subscription(row: Row, subscriptions: set[str]) -> list[str]:
    """Services from `subscriptions` where the film streams at no extra cost."""
    return sorted(
        {
            o.provider
            for o in row.availability.offers
            if o.type == "flatrate" and subscribed(o.provider, subscriptions)
        }
    )


def all_providers(rows: list[Row]) -> list[str]:
    return sorted({o.provider for r in rows for o in r.availability.offers}, key=str.casefold)


def provider_coverage(rows: list[Row], offer_type: str = "flatrate") -> list[tuple[str, int]]:
    """How many watchlist films each service offers with the given offer type, most first."""
    counts: Counter[str] = Counter()
    for row in rows:
        for provider in {o.provider for o in row.availability.offers if o.type == offer_type}:
            counts[provider] += 1
    return counts.most_common()
